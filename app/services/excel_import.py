from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from flask import current_app
from openpyxl import load_workbook
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename
from app import db
from app.services.uid_service import normalize_premise_heading
from app.models import Project, SyncLog, Task, WorkPoint
from app.time_utils import utc_now
from app.services.task_service import (
    VISIBLE_WORK_POINT_NUMBERS,
    find_header_row,
    is_index_number_row,
    map_base_columns,
    map_work_point_columns,
    merge_header_rows,
    looks_like_apartment_identifier,
    normalize_apartment_number_cell,
    normalize_number_cell,
    normalize_header_row,
    normalize_text,
    select_primary_work_point_columns,
    set_setting,
    sync_rows,
    value_at,
)
from app.services.changelog_service import log_change
from app.services.sync_rollback import build_project_rollback_data, try_prune_sync_history

STALE_RUNNING_SYNC_AFTER = timedelta(minutes=12)
SYNC_INTERRUPTED_MESSAGE = "Синхронизация не завершилась: процесс импорта был прерван или превысил допустимое время ожидания."


def _set_sync_log_error(sync_log_id: int | None, exc: BaseException) -> None:
    if not sync_log_id:
        return
    try:
        db.session.rollback()
        failed_log = db.session.get(SyncLog, sync_log_id)
        if failed_log is None:
            return
        failed_log.status = "error"
        failed_log.error_message = (
            SYNC_INTERRUPTED_MESSAGE if isinstance(exc, (SystemExit, KeyboardInterrupt)) else str(exc)
        )
        failed_log.finished_at = utc_now()
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to mark sync log as error")


def mark_stale_running_sync_logs(
    project_id: int | None = None,
    *,
    stale_after: timedelta = STALE_RUNNING_SYNC_AFTER,
    now: datetime | None = None,
) -> int:
    now = now or utc_now()
    cutoff = now - stale_after
    query = SyncLog.query.filter(
        SyncLog.status == "running",
        SyncLog.started_at < cutoff,
    )
    if project_id is not None:
        query = query.filter(SyncLog.project_id == project_id)
    stale_logs = query.all()
    for log in stale_logs:
        log.status = "error"
        log.finished_at = log.finished_at or now
        log.error_message = (
            log.error_message
            or SYNC_INTERRUPTED_MESSAGE
        )
    if stale_logs:
        db.session.commit()
    return len(stale_logs)


def _cell_rgb(cell: Any) -> tuple[int, int, int] | None:
    fill = getattr(cell, "fill", None)
    if not fill or not getattr(fill, "fill_type", None):
        return None
    color = getattr(fill, "fgColor", None)
    if not color:
        return None
    rgb = None
    if getattr(color, "type", None) == "rgb":
        rgb = getattr(color, "rgb", None)
    elif getattr(color, "type", None) == "indexed":
        # openpyxl indexed palette: index 52 is a common orange/yellow fill.
        indexed = getattr(color, "indexed", None)
        indexed_map = {52: "F4B183", 53: "FCE4D6", 44: "FFC000", 45: "FFFF00"}
        rgb = indexed_map.get(indexed)
    elif getattr(color, "type", None) == "theme":
        workbook = getattr(getattr(cell, "parent", None), "parent", None)
        theme_xml = getattr(workbook, "loaded_theme", None)
        theme_index = getattr(color, "theme", None)
        if theme_xml and isinstance(theme_index, int):
            resolved = _theme_color_rgb(theme_xml, theme_index)
            if resolved:
                return _apply_tint(resolved, getattr(color, "tint", 0.0))
    if not rgb or not isinstance(rgb, str):
        return None
    rgb = rgb[-6:]
    try:
        return int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16)
    except ValueError:
        return None


@lru_cache(maxsize=32)
def _theme_color_rgb(theme_xml: bytes | str, theme_index: int) -> tuple[int, int, int] | None:
    theme_names = (
        "lt1", "dk1", "lt2", "dk2", "accent1", "accent2",
        "accent3", "accent4", "accent5", "accent6", "hlink", "folHlink",
    )
    if theme_index < 0 or theme_index >= len(theme_names):
        return None
    try:
        root = ElementTree.fromstring(theme_xml)
    except (ElementTree.ParseError, TypeError, ValueError):
        return None
    namespace = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    color_node = root.find(f".//{namespace}clrScheme/{namespace}{theme_names[theme_index]}")
    if color_node is None or not list(color_node):
        return None
    rgb = list(color_node)[0].attrib.get("val") or list(color_node)[0].attrib.get("lastClr")
    if not rgb or len(rgb) < 6:
        return None
    rgb = rgb[-6:]
    try:
        return int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16)
    except ValueError:
        return None


def _apply_tint(rgb: tuple[int, int, int], tint: Any) -> tuple[int, int, int]:
    try:
        tint_value = max(-1.0, min(1.0, float(tint or 0.0)))
    except (TypeError, ValueError):
        tint_value = 0.0
    if tint_value == 0.0:
        return rgb
    from colorsys import hls_to_rgb, rgb_to_hls

    red, green, blue = (component / 255 for component in rgb)
    hue, lightness, saturation = rgb_to_hls(red, green, blue)
    if tint_value < 0:
        lightness *= 1 + tint_value
    else:
        lightness += (1 - lightness) * tint_value
    tinted = hls_to_rgb(hue, lightness, saturation)
    return tuple(round(component * 255) for component in tinted)


def _is_orange_unsold_fill(cell: Any) -> bool:
    rgb = _cell_rgb(cell)
    if not rgb:
        return False
    r, g, b = rgb
    # Orange/yellow fills used in spreadsheets for unsold premises.
    return r >= 210 and 95 <= g <= 215 and b <= 120


def save_upload(file: FileStorage) -> Path:
    folder = Path(current_app.config["UPLOAD_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)
    filename = secure_filename(file.filename or "table.xlsx")
    timestamp = utc_now().strftime("%Y%m%d_%H%M%S")
    target = folder / f"{timestamp}_{filename}"
    file.save(target)
    return target


def worksheet_to_rows(path: Path, sheet_name: str | None = None) -> tuple[str, list[list[Any]]]:
    # For imports we need computed values, not formulas like "=A113+1".
    # If the file was saved from Excel/Sheets, cached results are typically present.
    wb = load_workbook(path, data_only=True)
    ws = wb[sheet_name] if sheet_name else wb.active
    rows = [[cell.value for cell in row] for row in ws.iter_rows()]
    return ws.title, rows


def worksheet_to_rows_with_strikes(path: Path, sheet_name: str | None = None) -> tuple[str, list[list[Any]], set[tuple[int, int]], set[tuple[int, int]]]:
    """
    Return (sheet_title, rows, struck_cells, orange_cells).
    Coordinates are (row_index_1_based, col_index_1_based).
    """
    wb = load_workbook(path, data_only=True)
    ws = wb[sheet_name] if sheet_name else wb.active
    rows: list[list[Any]] = []
    struck: set[tuple[int, int]] = set()
    orange: set[tuple[int, int]] = set()
    for r_idx, row in enumerate(ws.iter_rows(), start=1):
        out_row: list[Any] = []
        for c_idx, cell in enumerate(row, start=1):
            out_row.append(cell.value)
            if getattr(getattr(cell, "font", None), "strike", False):
                struck.add((r_idx, c_idx))
            if _is_orange_unsold_fill(cell):
                orange.add((r_idx, c_idx))
        rows.append(out_row)
    return ws.title, rows, struck, orange


def workbook_sheets_to_rows_with_strikes(path: Path) -> list[tuple[str, list[list[Any]], set[tuple[int, int]], set[tuple[int, int]]]]:
    """Читает все листы Excel, чтобы квартиры и коммерция попадали в CRM одним импортом."""
    wb = load_workbook(path, data_only=True)
    result: list[tuple[str, list[list[Any]], set[tuple[int, int]], set[tuple[int, int]]]] = []
    for ws in wb.worksheets:
        rows: list[list[Any]] = []
        struck: set[tuple[int, int]] = set()
        orange: set[tuple[int, int]] = set()
        for r_idx, row in enumerate(ws.iter_rows(), start=1):
            out_row: list[Any] = []
            for c_idx, cell in enumerate(row, start=1):
                out_row.append(cell.value)
                if getattr(getattr(cell, "font", None), "strike", False):
                    struck.add((r_idx, c_idx))
                if _is_orange_unsold_fill(cell):
                    orange.add((r_idx, c_idx))
            rows.append(out_row)
        if any(any(str(value or "").strip() for value in row) for row in rows) and _worksheet_looks_importable(ws.title, rows):
            result.append((ws.title, rows, struck, orange))
    if result:
        return result

    active_title = wb.active.title
    for ws in wb.worksheets:
        # Fallback for legacy files: if structure detection found nothing,
        # keep the previous rule of importing the active sheet plus commercial.
        if ws.title != active_title and "коммер" not in (ws.title or "").strip().lower():
            continue
        rows = []
        struck = set()
        orange = set()
        for r_idx, row in enumerate(ws.iter_rows(), start=1):
            out_row = []
            for c_idx, cell in enumerate(row, start=1):
                out_row.append(cell.value)
                if getattr(getattr(cell, "font", None), "strike", False):
                    struck.add((r_idx, c_idx))
                if _is_orange_unsold_fill(cell):
                    orange.add((r_idx, c_idx))
            rows.append(out_row)
        if any(any(str(value or "").strip() for value in row) for row in rows):
            result.append((ws.title, rows, struck, orange))
    return result


def _rows_look_like_remark_sheet(rows: list[list[Any]]) -> bool:
    if not rows:
        return False
    try:
        header_index = find_header_row(rows)
    except Exception:
        return False
    if header_index >= len(rows):
        return False
    if header_index > 0 and is_index_number_row(rows[header_index]):
        header_index -= 1
    headers = normalize_header_row(rows[header_index])
    if header_index > 0:
        headers = merge_header_rows(rows[header_index - 1], rows[header_index])
    base_mapping = map_base_columns(headers)
    point_columns = map_work_point_columns(headers, base_mapping)
    data_start = header_index + 1
    if data_start < len(rows) and is_index_number_row(rows[data_start]):
        base_indexes = set(base_mapping.values())
        indexed_points: dict[int, str] = {}
        for col_idx, raw in enumerate(rows[data_start]):
            if col_idx in base_indexes:
                continue
            point_number = str(raw or "").strip()
            value = point_number.replace(",", ".").replace(" ", "")
            if value.endswith(".0"):
                value = value[:-2]
            if value.isdigit():
                header = headers[col_idx] if col_idx < len(headers) else ""
                if header:
                    indexed_points[col_idx] = f"{value}. {header}"
        if indexed_points:
            point_columns = indexed_points
    if point_columns:
        point_columns = select_primary_work_point_columns(headers, point_columns)
    anchor_col = min(point_columns) if point_columns else None
    anchored_mapping = map_base_columns(headers, anchor_before_col=anchor_col)
    if anchored_mapping.get("apartment_number") is None and anchored_mapping.get("construction_number") is None:
        return False
    if data_start < len(rows) and is_index_number_row(rows[data_start]):
        data_start += 1
    has_valid_premise_row = False
    for row in rows[data_start:]:
        if not any(str(value or "").strip() for value in row):
            continue
        if is_index_number_row(row):
            continue
        apartment_number = normalize_apartment_number_cell(value_at(row, anchored_mapping.get("apartment_number")))
        construction_number = normalize_number_cell(value_at(row, anchored_mapping.get("construction_number")))
        if looks_like_apartment_identifier(apartment_number) or looks_like_apartment_identifier(construction_number):
            has_valid_premise_row = True
        if point_columns and any(str(value_at(row, col_idx) or "").strip() for col_idx in point_columns):
            return True
    # A newly prepared project workbook can legitimately contain apartments
    # and storerooms before the first remark is entered.
    return has_valid_premise_row


def _worksheet_looks_importable(sheet_name: str | None, rows: list[list[Any]]) -> bool:
    normalized_sheet_name = normalize_premise_heading(sheet_name)
    if normalized_sheet_name == "авр" and any(
        [normalize_text(cell) for cell in normalize_header_row(row)[:3]] == ["обозначение в журнале", "контрольная дата", "заметка"]
        for row in rows[:10]
    ):
        return False
    if _rows_look_like_remark_sheet(rows):
        return True
    if not any(
        marker in normalized_sheet_name
        for marker in ("квартир", "коммер", "клад", "паркинг", "парков", "машиномест")
    ):
        return False
    first_non_empty = next((row for row in rows if any(str(value or "").strip() for value in row)), [])
    headers = normalize_header_row(first_non_empty)
    base_mapping = map_base_columns(headers)
    if base_mapping.get("apartment_number") is None:
        return False
    data_start = rows.index(first_non_empty) + 1 if first_non_empty in rows else 1
    for row in rows[data_start:]:
        if looks_like_apartment_identifier(normalize_apartment_number_cell(value_at(row, base_mapping.get("apartment_number")))):
            return True
    return False


def inspect_remarks_workbook(path: Path) -> dict[str, Any]:
    wb = load_workbook(path, data_only=True)
    matched_sheets: list[str] = []
    for ws in wb.worksheets:
        rows = [[cell.value for cell in row] for row in ws.iter_rows()]
        if not any(any(str(value or "").strip() for value in row) for row in rows):
            continue
        if _worksheet_looks_importable(ws.title, rows):
            matched_sheets.append(ws.title)
    return {
        "ok": bool(matched_sheets),
        "matched_sheets": matched_sheets,
        "sheet_count": len(wb.worksheets),
    }


def mark_missing_tasks(project_id: int, seen_uids: set[str]) -> int:
    if not seen_uids:
        return 0
    from app.services.reopened_remarks import preserved_reopened_task_clause
    query = Task.query.filter(Task.project_id == project_id).filter(~preserved_reopened_task_clause())
    query = query.filter(Task.is_archived.is_(False))
    query = query.filter((Task.source_sheet_name.is_(None)) | (Task.source_sheet_name != "manual_retired_point"))
    query = query.filter(Task.work_point.has(WorkPoint.point_number.in_(VISIBLE_WORK_POINT_NUMBERS)))
    if seen_uids:
        query = query.filter(~Task.source_uid.in_(seen_uids))
    missing_count = 0
    for task in query.all():
        if not task.is_missing_in_latest_sync:
            task.is_missing_in_latest_sync = True
            log_change(task, "missing_in_latest_sync", "is_missing_in_latest_sync", False, True)
        missing_count += 1
    return missing_count


def preview_excel(path: Path, limit: int = 20) -> dict:
    wb = load_workbook(path, read_only=True, data_only=True)
    result = {"sheets": [], "active_sheet": wb.active.title, "rows": []}
    for ws in wb.worksheets:
        result["sheets"].append({"title": ws.title, "max_row": ws.max_row, "max_column": ws.max_column})
    for idx, row in enumerate(wb.active.iter_rows(values_only=True), start=1):
        result["rows"].append(["" if value is None else value for value in row])
        if idx >= limit:
            break
    return result


def sync_excel_file(path: Path, sheet_name: str | None = None, project_name: str = "100 Квартал 7 очередь") -> dict:
    project = Project.query.filter_by(name=project_name).first()
    sync_log = SyncLog(source_type="excel", source_name=str(path), started_at=utc_now(), status="running", project_id=project.id if project else None)
    sync_log.rollback_data = build_project_rollback_data(project.id if project else None)
    db.session.add(sync_log)
    db.session.commit()
    try_prune_sync_history()
    sync_log_id = sync_log.id
    try:
        if sheet_name:
            sheets = [worksheet_to_rows_with_strikes(path, sheet_name=sheet_name)]
        else:
            sheets = workbook_sheets_to_rows_with_strikes(path)

        total_result = {"created_count": 0, "updated_count": 0, "missing_count": 0, "seen_uids": set()}
        for actual_sheet_name, rows, struck_cells, orange_cells in sheets:
            result = sync_rows(
                rows,
                sheet_name=actual_sheet_name,
                project_name=project_name,
                source_name=f"{path.name} / {actual_sheet_name}",
                struck_cells=struck_cells,
                unsold_color_cells=orange_cells,
                mark_missing=False,
            )
            total_result["created_count"] += int(result.get("created_count", 0))
            total_result["updated_count"] += int(result.get("updated_count", 0))
            total_result["seen_uids"].update(result.get("seen_uids", set()) or set())

        project = Project.query.filter_by(name=project_name).first()
        sync_log.project_id = project.id if project else sync_log.project_id
        if project:
            total_result["missing_count"] = mark_missing_tasks(project.id, total_result["seen_uids"])

        set_setting("latest_excel_path", str(path))
        sync_log.created_count = int(total_result.get("created_count", 0))
        sync_log.updated_count = int(total_result.get("updated_count", 0))
        sync_log.missing_count = int(total_result.get("missing_count", 0))
        sync_log.status = "success"
        sync_log.finished_at = utc_now()
        db.session.commit()
        return total_result
    except BaseException as exc:
        try:
            _set_sync_log_error(sync_log_id, exc)
        except Exception:
            current_app.logger.exception("Failed to mark Excel sync log as error")
            db.session.rollback()
        raise
