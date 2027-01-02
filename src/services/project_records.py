"""Editable project tables. ACL and transaction lifetime belong to project_scope."""

from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, select

from ..memory.models import RecordField, RecordRow, RecordTable, RecordView
from ..memory.models.tasks import task_audit_iso
from .record_values import materialize_record_row, record_field_key
from .task_management._shared import TaskManagementError


def fail(detail, code=409):
    raise TaskManagementError(detail, status_code=code)


def stamp(previous=None):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return max(now, previous + timedelta(microseconds=1)) if previous else now


def check(entity, expected):
    if entity is None:
        fail("項目がありません。", 404)
    if expected is not None and expected != entity.updated_at:
        fail("ほかの画面で変更されました。再読み込みしてください。")


def required(value):
    if not isinstance(value, str) or not value.strip():
        fail("名前を入力してください。", 422)
    return value.strip()


def summary(table, count=None):
    return {"id": str(table.id), "name": table.name, "description": table.description,
            "updated_at": task_audit_iso(table.updated_at), "updatedAt": task_audit_iso(table.updated_at),
            "schema_version": table.schema_version, **({"row_count": count} if count is not None else {})}


def field_view(field):
    return {"id": str(field.id), "tableId": str(field.table_id), "key": field.key,
            "label": field.label, "fieldType": field.field_type, "sortOrder": field.sort_order,
            "isTitle": field.is_title, "isDue": field.is_due, "required": bool(field.required),
            "updatedAt": task_audit_iso(field.updated_at)}


def row_view(row, keys):
    return {"id": str(row.id), "title": row.title, "createdAt": task_audit_iso(row.created_at),
            "updatedAt": task_audit_iso(row.updated_at),
            "values": {k: v for k, v in (row.values or {}).items() if k in keys}}


class ProjectRecords:
    def __init__(self, session, project_id: UUID, actor: UUID):
        self.db, self.project, self.actor = session, project_id, actor

    async def tables(self):
        counts = select(RecordRow.table_id, func.count().label("total")).where(
            RecordRow.project_id == self.project, RecordRow.deleted_at.is_(None)
        ).group_by(RecordRow.table_id).subquery()
        rows = await self.db.execute(
            select(RecordTable, counts.c.total)
            .outerjoin(counts, RecordTable.id == counts.c.table_id)
            .where(RecordTable.project_id == self.project, RecordTable.deleted_at.is_(None))
            .order_by(RecordTable.sort_order, RecordTable.id)
        )
        return {"tables": [summary(table, count or 0) for table, count in rows]}

    async def table(self, tid, *, write=False, expected=None):
        stmt = select(RecordTable).where(
            RecordTable.project_id == self.project, RecordTable.id == tid, RecordTable.deleted_at.is_(None)
        )
        table = await self.db.scalar(stmt.with_for_update() if write else stmt)
        check(table, expected)
        return table

    async def fields(self, table):
        return (await self.db.scalars(
            select(RecordField).where(RecordField.table_id == table.id, RecordField.deleted_at.is_(None))
            .order_by(RecordField.sort_order, RecordField.id)
        )).all()

    def active_rows(self, tid):
        return select(RecordRow).where(RecordRow.project_id == self.project,
                                      RecordRow.table_id == tid, RecordRow.deleted_at.is_(None))

    async def detail(self, tid, offset=0, limit=None):
        table = await self.table(tid)
        fields = await self.fields(table)
        keys = {f.key for f in fields}
        stmt = self.active_rows(tid).order_by(RecordRow.created_at, RecordRow.id).offset(offset)
        if limit:
            stmt = stmt.limit(limit + 1)
        rows = (await self.db.scalars(stmt)).all()
        return {"table": summary(table), "fields": [field_view(f) for f in fields],
                "rows": [row_view(row, keys) for row in rows[:limit]],
                "more": bool(limit and len(rows) > limit)}

    async def create(self, payload):
        order = await self.db.scalar(select(func.max(RecordTable.sort_order)).where(
            RecordTable.project_id == self.project
        ))
        table = RecordTable(project_id=self.project, name=required(payload.name), created_by=self.actor,
                            description=payload.description, sort_order=(order or 0) + 1)
        self.db.add(table)
        await self.db.flush()
        field = RecordField(table_id=table.id, key="title", label="Title", field_type="text", is_title=True)
        view = RecordView(table_id=table.id, name="Grid", view_type="grid", created_by=self.actor)
        self.db.add_all([field, view])
        await self.db.flush()
        return {"table": summary(table, 0), "fields": [field_view(field)],
                "views": [{"id": str(view.id), "name": view.name, "viewType": view.view_type}]}

    async def change(self, tid, expected, patch):
        table = await self.table(tid, write=True, expected=expected)
        table.updated_at = stamp(table.updated_at)
        if patch is None:
            table.deleted_at = table.updated_at
            return {"success": True}
        if "name" in patch:
            table.name = required(patch["name"])
        if "description" in patch:
            table.description = patch["description"]
        return {"table": summary(table)}

    async def field(self, tid, field_id, expected, patch):
        table = await self.table(tid, write=True)
        fields = await self.fields(table)
        if field_id is None:
            label = required(patch.get("label"))
            # A removed key may still exist in encrypted historical rows.
            taken = set(await self.db.scalars(select(RecordField.key).where(RecordField.table_id == tid)))
            base = record_field_key(label)[:108]
            key = base
            suffix = 1
            while key in taken or key in {"constructor", "prototype", "__proto__"}:
                suffix += 1
                key = f"{base}_{suffix}"
            field = RecordField(table_id=tid, key=key, label=label, field_type="text",
                                sort_order=max((f.sort_order for f in fields), default=0) + 1)
            self.db.add(field)
        else:
            field = next((f for f in fields if f.id == field_id), None)
            check(field, expected)
        table.schema_version = (table.schema_version or 0) + 1
        table.updated_at = stamp(table.updated_at)
        if patch is None:
            if field.is_title:
                fail("先に別の列をタイトルに指定してください。")
            field.deleted_at = field.updated_at = stamp(field.updated_at)
        else:
            if "label" in patch:
                field.label = required(patch["label"])
            if patch.get("field_type"):
                field.field_type = patch["field_type"]
            for flag in ("is_title", "is_due"):
                if patch.get(flag) is True:
                    for other in fields:
                        if other is not field and getattr(other, flag):
                            setattr(other, flag, False)
                            other.updated_at = stamp(other.updated_at)
                    setattr(field, flag, True)
                elif patch.get(flag) is False:
                    if flag == "is_title" and field.is_title:
                        fail("別の列をタイトルに指定してください。")
                    setattr(field, flag, False)
            if field.is_due and field.field_type != "date":
                fail("期限には日付の列を指定してください。", 422)
            field.updated_at = stamp(field.updated_at)
        await self.db.flush()
        if patch is None or "is_title" in patch or "is_due" in patch:
            live = await self.fields(table)
            for row in await self.db.scalars(self.active_rows(tid).with_for_update()):
                self.materialize(row, live, row.values or {})
        return {"success": True} if patch is None else {"field": field_view(field)}

    @staticmethod
    def materialize(row, fields, values):
        computed = materialize_record_row(values, fields)
        row.title = computed["title"]
        row.search_text = computed["search_text"]
        due = next((values.get(f.key) for f in fields if f.is_due), None)
        try:
            row.due_at = datetime.combine(date.fromisoformat(str(due)), time()) if due else None
        except ValueError:
            row.due_at = None
        row.updated_at = stamp(row.updated_at)

    async def row(self, tid, row_id, expected, data):
        table = await self.table(tid, write=True)
        if row_id is None:
            row = RecordRow(table_id=tid, project_id=self.project, created_by=self.actor)
            self.db.add(row)
        else:
            row = await self.db.scalar(self.active_rows(tid).where(RecordRow.id == row_id).with_for_update())
            check(row, expected)
        table.updated_at = stamp(table.updated_at)
        if data is None:
            row.deleted_at = row.updated_at = stamp(row.updated_at)
            return {"success": True}
        if data.schema_version is not None and data.schema_version != table.schema_version:
            fail("列の構成が変わりました。再読み込みしてください。")
        fields = await self.fields(table)
        keys = {f.key for f in fields}
        if data.values.keys() - keys:
            fail("存在しない列が含まれています。", 422)
        values = {**(row.values or {}), **data.values}
        for field in fields:
            if field.required and values.get(field.key) in (None, ""):
                fail("必須列の値が空です。", 422)
            if field.unique_value and field.key in data.values and values[field.key] not in (None, ""):
                others = self.active_rows(tid)
                if row_id is not None:
                    others = others.where(RecordRow.id != row_id)
                if any((r.values or {}).get(field.key) == values[field.key] for r in await self.db.scalars(others)):
                    fail("一意の列に重複した値があります。")
        row.values = values
        self.materialize(row, fields, values)
        await self.db.flush()
        return {"row": row_view(row, keys)}
