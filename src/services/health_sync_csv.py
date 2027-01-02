"""Normalize explicitly mapped health CSV rows, without inferring export units.

Health Sync exports overlapping day/week/month files. A measurement's identity
does not include the filename or export window. This module is deliberately
source-agnostic until the actual Health Sync CSV headers have been verified.
It does not authorize cloud access, persist data, or send data to an LLM.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Iterable, Literal

UTC = timezone.utc
Kind = Literal["sample", "daily_total", "interval_total"]


class HealthCsvError(ValueError):
    """Invalid, ambiguous or conflicting input; never includes raw values."""


@dataclass(frozen=True)
class CsvLayout:
    metric: str
    source: str
    unit: str
    value_column: str
    start_columns: tuple[str, ...]
    timestamp_format: str
    local_timezone: tzinfo
    kind: Kind = "sample"
    end_columns: tuple[str, ...] = ()
    delimiter: str = ","


@dataclass(frozen=True)
class Measurement:
    metric: str
    source: str
    unit: str
    kind: Kind
    start: datetime
    end: datetime
    value: Decimal

    @property
    def identity(self) -> tuple:
        return self.metric, self.source, self.unit, self.kind, self.start, self.end


def _parse_time(row: dict, columns: tuple[str, ...], layout: CsvLayout) -> datetime:
    # Timestamp syntax and local zone are supplied by the verified adapter.
    value = " ".join(row[name].strip() for name in columns)
    result = datetime.strptime(value, layout.timestamp_format)
    if result.tzinfo is None:
        result = result.replace(tzinfo=layout.local_timezone)
    if result.utcoffset() is None:
        raise ValueError("timezone required")
    return result


def parse_csv(text: str, layout: CsvLayout) -> list[Measurement]:
    """Parse one export, rejecting unsupported layouts and malformed rows."""
    if (
        not all((layout.metric, layout.source, layout.unit, layout.value_column,
                 layout.start_columns, layout.timestamp_format))
        or layout.kind not in ("sample", "daily_total", "interval_total")
        or (layout.kind == "interval_total") != bool(layout.end_columns)
        or len(layout.delimiter) != 1
        or layout.local_timezone is None
    ):
        raise HealthCsvError("invalid CSV layout")
    reader = csv.DictReader(
        io.StringIO(text.lstrip("\ufeff"), newline=""),
        delimiter=layout.delimiter,
        strict=True,
    )
    required = {*layout.start_columns, *layout.end_columns, layout.value_column}
    result = []
    try:
        headers = reader.fieldnames or []
        if not required.issubset(headers) or len(headers) != len(set(headers)):
            raise HealthCsvError("unexpected CSV headers")
        for row in reader:
            if None in row or any(row.get(name) is None for name in required):
                raise HealthCsvError("invalid CSV row shape")
            try:
                start = _parse_time(row, layout.start_columns, layout)
                end = start
                if layout.kind == "daily_total":
                    if any((start.hour, start.minute, start.second, start.microsecond)):
                        raise ValueError("daily record must begin at midnight")
                    end = start + timedelta(days=1)
                elif layout.kind == "interval_total":
                    end = _parse_time(row, layout.end_columns, layout)
                start, end = start.astimezone(UTC), end.astimezone(UTC)
                if layout.kind != "sample" and end <= start:
                    raise ValueError("invalid interval")
                value = Decimal(row[layout.value_column].strip())
                if not value.is_finite() or value < 0:
                    raise ValueError("invalid numeric value")
            except (ValueError, InvalidOperation, OverflowError, AttributeError):
                raise HealthCsvError(f"invalid measurement at CSV row {reader.line_num}") from None
            result.append(Measurement(
                layout.metric, layout.source, layout.unit, layout.kind, start, end, value
            ))
    except csv.Error:
        raise HealthCsvError("invalid CSV syntax") from None
    return result


def merge_measurements(records: Iterable[Measurement]) -> list[Measurement]:
    """Deduplicate exports and reject conflicting values for the same identity."""
    merged: dict[tuple, Measurement] = {}
    for record in records:
        previous = merged.get(record.identity)
        if previous is not None and previous.value != record.value:
            raise HealthCsvError("conflicting measurements; reconciliation required")
        merged[record.identity] = record
    return sorted(merged.values(), key=lambda record: record.identity)


def summarize_measurements(records: Iterable[Measurement]) -> list[dict]:
    """Return independent source/unit summaries; do not mix or double-count totals.

    Sample statistics are sample-weighted, not time-weighted. Missing days are
    not treated as zero. Totals are only summed when intervals do not overlap.
    Callers should select the desired date/time range before summarization.
    Decimal statistics are emitted as strings to preserve numeric precision.
    """
    groups = defaultdict(list)
    for record in merge_measurements(records):
        groups[(record.metric, record.source, record.unit, record.kind)].append(record)
    summaries = []
    for (metric, source, unit, kind), rows in groups.items():
        values = [row.value for row in rows]
        summary = {
            "metric": metric,
            "source": source,
            "unit": unit,
            "kind": kind,
            "count": len(values),
            "first_at": rows[0].start.isoformat(),
            "last_at": max(row.end for row in rows).isoformat(),
            "min": str(min(values)),
            "max": str(max(values)),
            "mean": str(sum(values) / len(values)),
        }
        if kind != "sample":
            if any(right.start < left.end for left, right in zip(rows, rows[1:])):
                raise HealthCsvError("overlapping total intervals; reconciliation required")
            summary["total"] = str(sum(values))
        summaries.append(summary)
    return summaries


# Explicit interchange layouts used by synthetic fixtures. Unverified vendor
# headers, units and time zones are never inferred from filenames or values.
JST = timezone(timedelta(hours=9))
_LAYOUTS = {
    ("timestamp_jst", "heart_rate_bpm"): CsvLayout(
        "heart_rate", "Health Sync", "bpm", "heart_rate_bpm",
        ("timestamp_jst",), "%Y-%m-%d %H:%M:%S", JST,
    ),
    ("timestamp_jst", "spo2_percent"): CsvLayout(
        "spo2", "Health Sync", "%", "spo2_percent",
        ("timestamp_jst",), "%Y-%m-%d %H:%M:%S", JST,
    ),
    ("date_jst", "steps"): CsvLayout(
        "steps", "Health Sync", "steps", "steps", ("date_jst",), "%Y-%m-%d", JST, "daily_total",
    ),
    ("date_jst", "sleep_minutes"): CsvLayout(
        "sleep", "Health Sync", "minutes", "sleep_minutes", ("date_jst",), "%Y-%m-%d", JST, "daily_total",
    ),
}
HEALTH_METRICS = frozenset(layout.metric for layout in _LAYOUTS.values())


def parse_health_export(payload: bytes, metrics: frozenset[str]) -> list[Measurement]:
    try:
        text = payload.decode("utf-8-sig")
        headers = tuple(next(csv.reader(io.StringIO(text), strict=True), ()))
    except (UnicodeError, csv.Error):
        raise HealthCsvError("invalid export") from None
    layout = _LAYOUTS.get(headers)
    if layout is None:
        raise HealthCsvError("unknown export")
    if layout.metric not in metrics:
        return []
    records = parse_csv(text, layout)
    if any(abs(row.value.as_tuple().exponent) > 12 or len(row.value.as_tuple().digits) > 18 for row in records):
        raise HealthCsvError("invalid precision")
    return records


def summarize_periods(records: Iterable[Measurement], *, period: str, start: date,
                      end: date, now: datetime) -> list[dict]:
    """Inclusive JST range. Calendar weeks start Monday. Never impute absent days."""
    today = now.astimezone(JST).date()
    if period not in ("day", "week", "month") or not start <= end <= today or (end - start).days >= 366:
        raise HealthCsvError("invalid period")
    groups = defaultdict(list)
    for row in records:
        day = row.start.astimezone(JST).date()
        if not start <= day <= end or row.start > now:
            continue
        if period == "week":
            left = day - timedelta(days=day.weekday())
            right = left + timedelta(days=6)
        elif period == "month":
            left = day.replace(day=1)
            right = (left + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        else:
            left = right = day
        groups[(max(start, left), min(end, right), row.metric, row.source, row.unit, row.kind)].append(row)
    result = []
    for (first, last, *_), rows in sorted(groups.items()):
        summary, = summarize_measurements(rows)
        days = {row.start.astimezone(JST).date() for row in rows}
        completed = (last - first).days + int(last != today)
        # A total still being counted today would pull the daily average down.
        finished = [row.value for row in merge_measurements(rows)
                    if row.kind == "daily_total" and row.start.astimezone(JST).date() != today]
        result.append({
            "start": first.isoformat(), "end": last.isoformat(),
            "days": len(days), "missing_days": completed - len(days - {today}),
            "partial": last == today, "total": summary.get("total"),
            "completed_mean": str(sum(finished) / len(finished)) if finished else None,
            **{key: summary[key] for key in ("metric", "unit", "count", "min", "max", "mean")},
        })
    return result


def resolve_snapshots(snapshots: Iterable[tuple[datetime, list[Measurement]]]) -> list[Measurement]:
    """Drop daily totals that a later export of the same day has overtaken.

    Each item is an export's last modification time (timezone aware) and its
    rows. A daily total written before its day ended is a snapshot of a counter
    still in progress: only the newest such value counts, and any value written
    after the day ended replaces it. Values written after the day ended that
    disagree, and all samples, are kept so that they are reported as conflicts.
    """
    records: list[Measurement] = []
    totals: dict[tuple, tuple[datetime, list[Measurement]]] = {}
    for written_at, rows in snapshots:
        for row in rows:
            if row.kind != "daily_total":
                records.append(row)
                continue
            rank = min(written_at, row.end)
            best = totals.get(row.identity)
            if best is None or rank > best[0]:
                totals[row.identity] = (rank, [row])
            elif rank == best[0]:
                best[1].append(row)
    for _, rows in totals.values():
        records.extend(rows)
    return records


def summarize_health(
    snapshots: Iterable[tuple[datetime, list[Measurement]]], *, metrics: frozenset[str],
    period: str, start: date, end: date, now: datetime,
) -> tuple[list[dict], list[dict], list[str]]:
    """Return period rows, day coverage per metric, and the conflicting metrics.

    A conflict withholds only its own metric. Coverage counts finished days of
    the whole range, so a week or month without any record is not silently lost.
    """
    records = resolve_snapshots(snapshots)
    today = now.astimezone(JST).date()
    rows: list[dict] = []
    coverage: list[dict] = []
    conflicts: list[str] = []
    for metric in sorted(metrics):
        selected = [row for row in records if row.metric == metric]
        try:
            rows.extend(summarize_periods(selected, period=period, start=start, end=end, now=now))
        except HealthCsvError:
            conflicts.append(metric)
            continue
        days = {row.start.astimezone(JST).date() for row in selected if row.start <= now}
        days = {day for day in days if start <= day <= end}
        completed = (end - start).days + int(end != today)
        recorded = len(days - {today})
        coverage.append({
            "metric": metric, "recorded_days": recorded, "missing_days": completed - recorded,
            "today_recorded": today in days if end == today else None,
        })
    rows.sort(key=lambda row: (row["start"], row["metric"]))
    return rows, coverage, conflicts
