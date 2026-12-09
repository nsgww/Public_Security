"""Validation helpers for editable F03 school calendars."""
from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo


_FIELDS = {
    "timezone", "workdays", "holidays", "temporary_school_days",
    "periods", "date_overrides",
}


def _date(value, field: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须使用 YYYY-MM-DD 日期") from exc


def _clock(value, field: str) -> str:
    text = str(value)
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"{field} 必须使用 HH:MM 时间")
    try:
        hour, minute = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(f"{field} 必须使用 HH:MM 时间") from exc
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError(f"{field} 超出有效时间范围")
    return f"{hour:02d}:{minute:02d}"


def _periods(value, field: str = "periods") -> list[dict]:
    if not isinstance(value, list):
        raise ValueError(f"{field} 必须是数组")
    result = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ValueError(f"{field}[{index}] 必须是对象")
        name = str(raw.get("name", raw.get("id", ""))).strip()
        if not name or len(name) > 64:
            raise ValueError(f"{field}[{index}].name 必须为 1-64 字符")
        crossing = raw.get("crossing", True)
        warning = raw.get("warning", False)
        if not isinstance(crossing, bool) or not isinstance(warning, bool):
            raise ValueError(
                f"{field}[{index}].crossing/warning 必须是布尔值")
        result.append({
            "name": name,
            "start": _clock(raw.get("start", "00:00"),
                            f"{field}[{index}].start"),
            "end": _clock(raw.get("end", "23:59"),
                          f"{field}[{index}].end"),
            "crossing": crossing,
            "warning": warning,
        })
    return result


def normalize_calendar(raw: dict) -> dict:
    """Return a strict, JSON-serializable school calendar."""
    if not isinstance(raw, dict):
        raise ValueError("calendar 必须是对象")
    unknown = set(raw) - _FIELDS
    if unknown:
        raise ValueError(f"不支持的日历字段: {', '.join(sorted(unknown))}")

    timezone = str(raw.get("timezone", "Asia/Shanghai")).strip()
    try:
        ZoneInfo(timezone)
    except Exception as exc:
        raise ValueError(f"timezone 无效: {timezone}") from exc

    workdays = raw.get("workdays", [1, 2, 3, 4, 5])
    if not isinstance(workdays, list) or any(
            isinstance(item, bool) or not isinstance(item, int)
            or item < 1 or item > 7 for item in workdays):
        raise ValueError("workdays 必须是 1-7 的整数数组")

    holidays = raw.get("holidays", [])
    temporary = raw.get("temporary_school_days", [])
    if not isinstance(holidays, list):
        raise ValueError("holidays 必须是日期数组")
    if not isinstance(temporary, list):
        raise ValueError("temporary_school_days 必须是日期数组")

    overrides = raw.get("date_overrides", [])
    if not isinstance(overrides, list):
        raise ValueError("date_overrides 必须是数组")
    clean_overrides = []
    seen_dates = set()
    for index, override in enumerate(overrides):
        if not isinstance(override, dict):
            raise ValueError(f"date_overrides[{index}] 必须是对象")
        unknown_override = set(override) - {"date", "school_day", "periods"}
        if unknown_override:
            raise ValueError(
                f"date_overrides[{index}] 含不支持字段: "
                f"{', '.join(sorted(unknown_override))}")
        day = _date(override.get("date"), f"date_overrides[{index}].date")
        if day in seen_dates:
            raise ValueError(f"date_overrides 日期重复: {day}")
        seen_dates.add(day)
        school_day = override.get("school_day", True)
        if not isinstance(school_day, bool):
            raise ValueError(
                f"date_overrides[{index}].school_day 必须是布尔值")
        clean = {"date": day, "school_day": school_day}
        if "periods" in override:
            clean["periods"] = _periods(
                override["periods"], f"date_overrides[{index}].periods")
        clean_overrides.append(clean)

    return {
        "timezone": timezone,
        "workdays": sorted(set(workdays)),
        "holidays": sorted({_date(item, "holidays") for item in holidays}),
        "temporary_school_days": sorted({
            _date(item, "temporary_school_days") for item in temporary
        }),
        "periods": _periods(raw.get("periods", [])),
        "date_overrides": sorted(
            clean_overrides, key=lambda item: item["date"]),
    }
