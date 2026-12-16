"""Safe local parsing for AI-prepared or CSV prefect imports."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import json
import re
from typing import Any

from nicegui_app.services.directory_import import source_key
from nicegui_app.services.roster_workflow import PrefectInput
from nicegui_app.utils.prefect_import_limits import (
    PrefectImportLimitError,
    check_import_bytes,
    check_import_cell,
    check_import_column_count,
    check_import_row_count,
    check_json_nesting,
    validate_import_headers,
)
from roster_policy import is_chinese_display_name


@dataclass(frozen=True)
class ImportPreview:
    rows: tuple[PrefectInput, ...]
    issues: tuple[str, ...]
    format_error: str | None = None


def _unreadable(error: Exception) -> ImportPreview:
    code = error.code if isinstance(error, PrefectImportLimitError) else "format"
    return ImportPreview((), (f"Import format could not be read: {error}",), code)


FIELD_ALIASES = {
    "source_namespace": ("source_namespace", "來源命名空間", "來源系統"),
    "source_key": ("source_key", "來源識別碼", "來源編號"),
    "name_zh": ("name_zh", "name", "姓名", "中文姓名", "風紀姓名"),
    "form": ("form", "級別", "年級"),
    "class_name": ("class", "class_name", "班別", "班級"),
    "role": ("role", "職務", "職位"),
    "available_days": ("available_days", "available", "可當值日", "可值班日", "可用日"),
    "remarks": ("remarks", "備註"),
}

DAY_ALIASES = {
    "MONDAY": "MONDAY",
    "星期一": "MONDAY",
    "週一": "MONDAY",
    "TUESDAY": "TUESDAY",
    "星期二": "TUESDAY",
    "週二": "TUESDAY",
    "WEDNESDAY": "WEDNESDAY",
    "星期三": "WEDNESDAY",
    "週三": "WEDNESDAY",
    "THURSDAY": "THURSDAY",
    "星期四": "THURSDAY",
    "週四": "THURSDAY",
    "FRIDAY": "FRIDAY",
    "星期五": "FRIDAY",
    "週五": "FRIDAY",
}


def prefect_import_template_csv() -> bytes:
    """Return a fictional, Traditional-Chinese CSV example for safe local import practice."""
    return (
        "\ufeff姓名,年級,班別,職務,可當值日,備註\n"
        "範例風紀甲,F.3,3A,導學風紀,星期一、星期三、星期五,請以本校資料取代此示例\n"
        "範例風紀乙,F.5,5B,助理首席導學風紀,星期二、星期四,常規只安排 Assist. in charge；CP 另按活動安排\n"
        "範例風紀丙,F.6,6A,首席導學風紀,,首席不參加常規排班；CP 按實際日期安排\n"
    ).encode("utf-8")


def parse_prefect_import_text(raw_text: str) -> ImportPreview:
    """Parse an AI-prepared JSON array/object or a header-based CSV without network access."""
    try:
        check_import_bytes(raw_text.encode("utf-8"))
    except (PrefectImportLimitError, UnicodeError) as error:
        return _unreadable(error)
    source = raw_text.strip().lstrip("\ufeff")
    if not source:
        return ImportPreview((), ("Import text is empty.",))
    try:
        if source.startswith(("[", "{")):
            check_json_nesting(source)
            raw_rows = _load_json_rows(source)
        else:
            raw_rows = _load_csv_rows(source)
    except (json.JSONDecodeError, csv.Error, PrefectImportLimitError, RecursionError, ValueError) as error:
        return _unreadable(error)
    return parse_prefect_import_rows(raw_rows)


def parse_prefect_import_rows(
    raw_rows: list[dict[str, Any]],
    *,
    target_to_source: dict[str, str] | None = None,
) -> ImportPreview:
    """Normalize locally parsed rows after an operator-reviewed column mapping."""
    try:
        _check_raw_rows(raw_rows)
    except (PrefectImportLimitError, ValueError) as error:
        return _unreadable(error)
    rows: list[PrefectInput] = []
    issues: list[str] = []
    seen: set[tuple[str, str]] = set()
    for index, raw_row in enumerate(raw_rows, start=1):
        try:
            normalized_input = (
                {target: raw_row.get(source) for target, source in target_to_source.items()}
                if target_to_source is not None
                else raw_row
            )
            row = _normalize_row(normalized_input)
            source_key(row, seen=seen)
            rows.append(row)
        except ValueError as error:
            issues.append(f"Row {index}: {error}")
    return ImportPreview(tuple(rows), tuple(issues))


def _load_json_rows(source: str) -> list[dict[str, Any]]:
    payload = json.loads(source)
    if isinstance(payload, dict):
        payload = payload.get("prefects", [])
    if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
        raise ValueError("JSON must be an array of prefects or an object with a prefects array.")
    return payload


def _normalize_header(value: str) -> str:
    return re.sub(r"[^0-9a-z\u3400-\u9fff]", "", value.casefold())


def _load_csv_rows(source: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(source))
    raw_headers = reader.fieldnames
    if not raw_headers:
        return []
    headers = validate_import_headers(raw_headers)
    # Use the same headings as file import. Pasted data has no manual mapping step.
    aliases = {_normalize_header(label): field for field, labels in FIELD_ALIASES.items() for label in labels}
    reader.fieldnames = [aliases.get(_normalize_header(header), header) for header in headers]
    if len(set(reader.fieldnames)) != len(headers):
        raise ValueError("Two columns refer to the same field. Keep one or upload the file to choose columns.")
    raw_rows: list[dict[str, Any]] = []
    for index, row in enumerate(reader, start=1):
        check_import_row_count(index)
        overflow = row.pop(None, None)
        if overflow and any(str(value or "").strip() for value in overflow):
            raise PrefectImportLimitError(
                "extra_csv_values",
                "A CSV row has more values than headings.",
            )
        check_import_column_count(len(row))
        for value in row.values():
            check_import_cell(value)
        raw_rows.append(row)
    return raw_rows


def _check_raw_rows(raw_rows: list[dict[str, Any]]) -> None:
    check_import_row_count(len(raw_rows))
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            raise ValueError("Every imported row must be an object with named fields.")
        check_import_column_count(len(raw_row))
        for key, value in raw_row.items():
            check_import_cell(key)
            check_import_cell(value)


def _normalize_row(row: dict[str, Any]) -> PrefectInput:
    name_zh = _value(row, "name_zh")
    form = _normalize_form(_value(row, "form"))
    class_name = _value(row, "class_name")
    role_code = _normalize_role(_value(row, "role"))
    available_days = _normalize_days(_value(row, "available_days"))
    if not name_zh:
        raise ValueError("Chinese name is required.")
    if not is_chinese_display_name(name_zh):
        raise ValueError("The authoritative prefect display name must be Chinese.")
    if not form:
        raise ValueError("Form is required.")
    if not class_name:
        raise ValueError("Class is required.")
    # A verified roster can be prepared before questionnaire responses exist.
    # Empty input is unknown availability, not invented weekday consent.
    return PrefectInput(
        name_zh=name_zh,
        form=form,
        class_name=class_name,
        role_code=role_code,
        available_days=available_days,
        remarks=_value(row, "remarks"),
        source_namespace=_value(row, "source_namespace") or None,
        source_key=_value(row, "source_key") or None,
    )


def _value(row: dict[str, Any], field: str) -> str:
    for alias in FIELD_ALIASES[field]:
        if alias in row and row[alias] is not None:
            value = row[alias]
            if isinstance(value, list):
                return "、".join(str(item) for item in value)
            return str(value).strip()
    return ""


def _normalize_form(value: str) -> str:
    candidate = value.strip().upper().replace("FORM", "F.").replace("F", "F.")
    candidate = re.sub(r"F\.\.+", "F.", candidate)
    if candidate in {"F.3", "F.4", "F.5", "F.6"}:
        return candidate
    raise ValueError("Form must be F.3, F.4, F.5, or F.6.")


def _normalize_role(value: str) -> str:
    normalized = re.sub(r"\s+", " ", value.strip()).casefold()
    aliases = {
        "head": {"head", "head_study_prefect", "head study prefect", "head prefect", "hp", "首席導學風紀", "首席导学风纪", "首席導學風紀員"},
        "assistant_head": {"assistant_head", "assistant_head_study_prefect", "assistant head", "assistant head study prefect", "ahp", "助理首席導學風紀", "助理首席导学风纪", "助理首席導學風紀員"},
        "study_prefect": {"study_prefect", "study prefect", "prefect", "導學風紀", "导学风纪", "導學風紀員"},
    }
    for role, choices in aliases.items():
        if normalized in choices:
            return role
    raise ValueError("Role must explicitly identify Head, Assistant Head or Study Prefect; ambiguous labels need review.")


def _normalize_days(value: str) -> tuple[str, ...]:
    pieces = [piece.strip().upper() for piece in re.split(r"[,;、/|\s]+", value) if piece.strip()]
    normalized: list[str] = []
    for piece in pieces:
        mapped = DAY_ALIASES.get(piece, DAY_ALIASES.get(piece.replace("週", "星期")))
        if mapped is None:
            raise ValueError(f"Unknown available day: {piece}")
        if mapped not in normalized:
            normalized.append(mapped)
    return tuple(normalized)
