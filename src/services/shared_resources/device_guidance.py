"""Short device-availability guidance for the Job lead.

The resource ledger already tracks phones/emulators (discovery writes
kind="device" rows with snapshot online/adb_state). The lead never saw
that state, so a job could plan real-device QA, discover ADB was
unreachable mid-run, and stall. This returns one short prompt line the
harness attaches for the lead: if no physical phone is online, use an
emulator and do not make real-device confirmation a completion gate.
"""
from __future__ import annotations


def guidance_from_rows(rows) -> str | None:
    """rows: iterable of (resource_id, snapshot dict) for kind=device."""
    physical_online = False
    emulator_online = False
    seen = False
    for rid, snapshot in rows:
        seen = True
        snap = snapshot or {}
        online = bool(snap.get("online")) and snap.get("adb_state") in (None, "device")
        if not online:
            continue
        if str(rid).startswith("device:emulator-"):
            emulator_online = True
        else:
            physical_online = True
    if physical_online:
        return None
    if not seen:
        return ("リソース状況: スマホ実機は未登録/未接続です。Android確認はエミュレータで実施し、"
                "実機確認を完了条件にしないでください（実機でしか測れない値は未測定と明記）。")
    emu = "エミュレータは接続中です。" if emulator_online else "必要ならエミュレータを起動してください。"
    return ("リソース状況: スマホ実機はオフラインです。" + emu +
            "Android確認はエミュレータで実施し、実機確認を完了条件にしないでください"
            "（実機でしか測れない値は未測定と明記）。")


async def device_guidance(session_factory) -> str | None:
    # 専用sessionで読んですぐ閉じる。呼び出し側のsessionで読むと、
    # lead実行中ずっとtransactionが開いたままになり、snapshotが
    # VACUUMのdead tuple回収を止めてDB肥大の原因になる。
    try:
        from sqlalchemy import select
        from src.memory.models.shared_resources import Resource
        async with session_factory() as session:
            result = await session.execute(
                select(Resource.id, Resource.snapshot).where(Resource.kind == "device"))
            rows = result.all()
            await session.rollback()
        return guidance_from_rows(rows)
    except Exception:
        return None
