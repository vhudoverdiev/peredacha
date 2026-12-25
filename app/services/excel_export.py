from __future__ import annotations

from copy import copy
from datetime import datetime
from math import ceil
from pathlib import Path
import re
from typing import Iterable
from uuid import uuid4

from flask import current_app
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from app.services.uid_service import normalize_premise_heading
from app.models import Apartment, SyncLog, Task, STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR, STATUS_GUARANTEE, STATUS_CONCESSION
from app.services.excel_import import inspect_remarks_workbook
from app.services.filename import safe_filename_part
from app.services.xml_text import strip_invalid_xml_chars
from app.services.task_service import get_setting
from app.work_points import display_point_number, is_retired_point_label
from app.services.uid_service import extract_point_number
from app.work_points import WORK_POINT_LABELS


EXCEL_HEADER_FILL_COLOR = "FFE2F0D9"
HEADER_FILL = PatternFill(fill_type="solid", start_color=EXCEL_HEADER_FILL_COLOR, end_color=EXCEL_HEADER_FILL_COLOR)
REPORT_HEADER_FILL = PatternFill(fill_type="solid", start_color=EXCEL_HEADER_FILL_COLOR, end_color=EXCEL_HEADER_FILL_COLOR)
THIN_BORDER = Border(left=Side(style="thin", color="000000"), right=Side(style="thin", color="000000"), top=Side(style="thin", color="000000"), bottom=Side(style="thin", color="000000"))


def _style_header_row(ws, fill: PatternFill) -> None:
    ws.row_dimensions[1].height = 32
    for cell in ws[1]:
        cell.font = Font(bold=True, color="111827")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER


def style_header_row(ws) -> None:
    _style_header_row(ws, HEADER_FILL)


def style_report_header_row(ws) -> None:
    _style_header_row(ws, REPORT_HEADER_FILL)


def apply_borders(ws) -> None:
    for row in ws.iter_rows():
        for cell in row:
            cell.border = THIN_BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def enable_wrap_text(ws) -> None:
    for row in ws.iter_rows():
        for cell in row:
            alignment = copy(cell.alignment)
            alignment.wrap_text = True
            if not alignment.vertical:
                alignment.vertical = "top"
            cell.alignment = alignment


def set_column_widths(ws, widths) -> None:
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width


def estimate_excel_row_height(values, widths, *, minimum: float = 30) -> float:
    """Estimate enough Excel row height for every wrapped line in the row."""
    max_lines = 1
    for index, value in enumerate(values):
        text = str(value or "")
        width = float(widths[index] if index < len(widths) else 13)
        usable_chars = max(1, int(width * 0.92))
        visual_lines = sum(
            max(1, ceil(len(line) / usable_chars))
            for line in (text.splitlines() or [""])
        )
        max_lines = max(max_lines, visual_lines)
    # Excel's row-height limit is 409.5 points.
    return min(409.5, max(float(minimum), 6 + max_lines * 15))


def auto_adjust_row_heights(ws, *, min_row: int = 2) -> None:
    widths = [
        ws.column_dimensions[get_column_letter(column_idx)].width or 13
        for column_idx in range(1, ws.max_column + 1)
    ]
    for row_idx, row in enumerate(ws.iter_rows(min_row=min_row), min_row):
        height = estimate_excel_row_height(
            [cell.value for cell in row],
            widths,
        )
        current_height = ws.row_dimensions[row_idx].height or 0
        ws.row_dimensions[row_idx].height = max(current_height, height)


def apply_worksheet_style(ws, widths=None, report_header: bool = False) -> None:
    if report_header:
        style_report_header_row(ws)
    else:
        style_header_row(ws)
    apply_borders(ws)
    if widths:
        set_column_widths(ws, widths)
    ws.freeze_panes = "A2"
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions
    auto_adjust_row_heights(ws)


def build_export_path(filename_prefix: str, cache_key: str | None = None) -> Path:
    folder = Path(current_app.config["EXPORT_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{_safe_filename_part(filename_prefix)}_{datetime.now().strftime('%Y-%m-%d')}"
    if cache_key:
        stem = f"{stem}_{_safe_filename_part(cache_key)}"
    return folder / f"{stem}.xlsx"


def _write_only_header_row(ws, headers: list[str], fill: PatternFill) -> None:
    row = []
    for value in headers:
        cell = WriteOnlyCell(ws, value=strip_invalid_xml_chars(value) if isinstance(value, str) else value)
        cell.font = Font(bold=True, color="111827")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
        row.append(cell)
    ws.append(row)


def _write_only_data_row(ws, values: list[str], widths: list[float], row_index: int) -> None:
    ws.row_dimensions[row_index].height = estimate_excel_row_height(values, widths)
    row = []
    for value in values:
        cell = WriteOnlyCell(ws, value=strip_invalid_xml_chars(value) if isinstance(value, str) else value)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        cell.border = THIN_BORDER
        row.append(cell)
    ws.append(row)


EXPORT_HEADERS = [
    "Помещение",
    "Строительный номер",
    "Собственник",
    "Телефон",
    "Вид отделки",
    "Пункт",
    "Название пункта",
    "Текст замечания",
    "Ответственный",
    "Статус",
    "Приоритет",
    "Плановая дата",
    "Фактическая дата",
    "Примечание",
    "Нет в новой таблице",
]
SOURCE_EXPORT_HEADERS = EXPORT_HEADERS[:9]

EXPORT_STATUS_SUFFIXES = {
    STATUS_DONE: "(лб)",
    STATUS_FINISHERS: "(чистовики)",
    STATUS_CONTRACTOR: "(подрядчик)",
    STATUS_CONCESSION: "(отступное)",
    STATUS_GUARANTEE: "(гарантия)",
}


def export_tasks_to_excel(tasks: Iterable[Task], filename_prefix: str = "tasks_export") -> Path:
    path = build_export_path(filename_prefix)

    wb = Workbook()
    ws = wb.active
    ws.title = "Задачи CRM"
    ws.append(EXPORT_HEADERS)

    for task in tasks:
        ws.append(
            [
                (_excel_premise_label(task.apartment) if task.apartment else ""),
                task.apartment.construction_number if task.apartment else "",
                task.apartment.owner_name if task.apartment else "",
                task.apartment.phone if task.apartment else "",
                task.apartment.finishing_type if task.apartment else "",
                task.work_point.display_number,
                task.work_point.display_name,
                task.description or task.source_cell_value,
                task.responsible.full_name if task.responsible else "",
                task.status_label(),
                task.priority,
                task.planned_date.isoformat() if task.planned_date else "",
                task.completed_date.isoformat(sep=" ", timespec="minutes") if task.completed_date else "",
                task.comment,
                "Да" if task.is_missing_in_latest_sync else "Нет",
            ]
        )
        if task.is_done:
            for cell in ws[ws.max_row]:
                new_font = copy(cell.font)
                new_font.strike = True
                cell.font = new_font

    apply_worksheet_style(ws, [18, 18, 28, 18, 18, 10, 30, 100, 28, 20, 14, 18, 20, 42, 18])
    wb.save(path)
    return path


def _journal_key(point):
    from app.services.remark_catalog import point_keys
    if not point:
        return "25"
    label = getattr(point, "display_name", "")
    keys = point_keys(label)
    if len(keys) == 1:
        return keys[0]
    if _export_point_name(label).startswith("отступное тмц"):
        return "26"
    key = str(point.point_number)
    return key if key in WORK_POINT_LABELS and int(key) >= 10 else (label or "25")


def _legacy_parking(a):
    parts = (getattr(a, "source_row_id", None) or "").split("|")
    return (len(parts) == 5 and parts[1] == "apartment" and parts[3].startswith("row-")
            and a.premise_type == "apartment" and "машиномест" in normalize_premise_heading(parts[2]))


def _premise_aliases(apartments):
    """Resolve legacy imports only when one canonical record exists in the same project."""
    from collections import defaultdict

    canonical = defaultdict(list)
    legacy = {}
    for a in apartments:
        number = str(a.apartment_number or "").strip().lower()
        if not number:
            continue
        if _legacy_parking(a) or a.premise_type == "parking":
            number = re.sub(r"^(?:п|м/м|мм)\.?\s*", "", number)
            key = (a.project_id, "parking", a.building or "", number)
            if _legacy_parking(a):
                legacy[a.id] = key
            else:
                canonical[key].append(a.id)
        elif a.premise_type == "commercial":
            match = re.fullmatch(r"(\d+)(?:\s*\((\d+)\))?\s*ком\.?", number)
            building = str(a.building or "1")
            if match:
                legacy[a.id] = (a.project_id, "commercial", "2" if match[2] else building, match[2] or match[1])
            else:
                canonical[a.project_id, "commercial", building, number].append(a.id)
    return {old: canonical[key][0] for old, key in legacy.items() if len(canonical[key]) == 1}


def _assignment_aliases(premises):
    """Match duplicate contractor assignments without changing the source records."""
    from collections import defaultdict

    aliases = _premise_aliases(premises)
    groups = defaultdict(list)
    for a in premises:
        if a.id not in aliases and a.apartment_number and not _legacy_parking(a):
            groups[a.project_id, a.premise_type, a.building or "", _excel_premise_label(a)].append(a)
    for group in groups.values():
        if len(group) < 2:
            continue
        if len({a.construction_number for a in group if a.construction_number}) > 1:
            continue
        primary = min(group, key=lambda a: (not a.construction_number, a.id))
        for a in group:
            if a.id != primary.id:
                aliases[a.id] = primary.id
    return {old: aliases.get(new, new) for old, new in aliases.items()}


def _premise_ranges(premises):
    """Compress only consecutive numbers within one building and premise type."""
    from collections import defaultdict

    groups = defaultdict(list)
    other = []
    for a in premises:
        label = _excel_premise_label(a)
        match = re.fullmatch(r"(Кв |П|Кл |Коммерция )([1-9]\d*)(?:/корпус (.+))?", label)
        if not match:
            other.append(label)
            continue
        groups[match[1], match[3] or a.building or ""].append(int(match[2]))
    lines = []
    names = {"Кв ": "Квартиры", "П": "Машино-места", "Кл ": "Кладовые", "Коммерция ": "Коммерция"}
    for (prefix, building), numbers in groups.items():
        spans = []
        start = end = None
        for n in sorted(set(numbers)):
            if end is None or n != end + 1:
                if end is not None:
                    spans.append(str(start) if start == end else f"с {start} по {end}")
                start = n
            end = n
        spans.append(str(start) if start == end else f"с {start} по {end}")
        title = names[prefix] + (f", корпус {building}" if building else "")
        lines.append(title + " — " + ", ".join(spans))
    return "\n".join(lines + other)


def _build_project_matrix(wb, tasks, apartments, project_name):
    from collections import defaultdict
    from app.work_points import display_point_number

    ws = wb.create_sheet("Таблица" if "Таблица" not in wb.sheetnames else "Журнал CRM", 0)
    wb.active = ws
    points = {k: v for k, v in WORK_POINT_LABELS.items() if int(k) >= 10}
    grouped = defaultdict(list)
    aliases = _assignment_aliases(apartments)
    premises = {a.id: a for a in apartments if a.id not in aliases}
    for task in tasks:
        key = _journal_key(task.work_point)
        points.setdefault(key, key)
        identity = aliases.get(task.apartment_id, task.apartment_id)
        premises.setdefault(identity, task.apartment)
        grouped[identity, key].append(task)
    from app.routes import (_apartment_group_contact_values, _apartment_inspection_date,
                            _group_remark_deadline, _group_avr_signed_date)
    groups = defaultdict(list)
    for a in apartments:
        groups[aliases.get(a.id, a.id)].append(a)
    headers = ["№ помещения", "Стр. №", "Собственник", "Номер телефона", "Вид отделки",
               "Дата осмотра", "АПП", "Срок устранения замечаний", "АВР"]
    ws.append(["Журнал замечаний по объекту строительства"])
    ws.append([project_name])
    ws.append(headers + list(points.values()))
    ws.append(list(range(1, 10)) + [display_point_number(k) if k in WORK_POINT_LABELS else "" for k in points])
    for col, width in enumerate([19, 15, 36, 23, 18, 18, 15, 22, 15] + [36]*len(points), 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    for row in ws.iter_rows(max_row=4):
        for cell in row:
            cell.fill = PatternFill("solid", fgColor="93C47D")
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[3].height = 64
    for i in (1, 2):
        ws.merge_cells(start_row=i, end_row=i, start_column=1, end_column=9)
    def order(item):
        a = item[1]
        number = str(a.apartment_number or "") if a else ""
        return (a.premise_type or "" if a else "unknown", int(number) if number.isdecimal() else 10**10, number)

    for row, (identity, a) in enumerate(sorted(premises.items(), key=order), 5):
        values = ["Без помещения"]
        if a:
            group = groups.get(identity) or [a]
            phones = _apartment_group_contact_values(group, "phone")
            owners = _apartment_group_contact_values(group, "owner_name")
            signed = min((item.deadline_date for item in group
                          if item.is_app_mode and item.deadline_date), default=None)
            values = [_excel_premise_label(a), a.construction_number,
                      "\n".join(owners) or a.owner_name, "\n".join(phones),
                      a.finishing_type or next((item.finishing_type for item in group if item.finishing_type), None),
                      _apartment_inspection_date(group), signed,
                      _group_remark_deadline(group), _group_avr_signed_date(group)]
            ws.row_dimensions[row].height = min(408, 18 * max(1, len(phones),
                sum(max(1, ceil(len(line) / 30)) for line in owners)))
        for col, value in enumerate(values, 1):
            cell = ws.cell(row, col, strip_invalid_xml_chars(value) if isinstance(value, str) else value)
            if 6 <= col <= 9 and value is not None:
                cell.number_format = "dd.mm.yy"
            if isinstance(value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        for col, key in enumerate(points, 10):
            if (identity, key) in grouped:
                _write_journal_cell(ws, ws.cell(row, col), grouped[identity, key])
    ws.freeze_panes = "C5"
    ws.auto_filter.ref = f"A4:{get_column_letter(ws.max_column)}{ws.max_row}"


def project_journal_workbook(project):
    """Build a clean workbook independent of source template XML and cached formulas."""
    from io import BytesIO
    from sqlalchemy.orm import selectinload

    apartments = Apartment.query.filter_by(project_id=project.id).all()
    tasks = (Task.query.filter_by(project_id=project.id, is_archived=False, is_missing_in_latest_sync=False)
             .options(selectinload(Task.work_point), selectinload(Task.apartment)).order_by(Task.id).all())
    book = Workbook()
    book.remove(book.active)
    _build_project_matrix(book, tasks, apartments, strip_invalid_xml_chars(project.name))
    book.active.title = "Журнал CRM"
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream


def export_source_excel_reconstructed(tasks: Iterable[Task], filename_prefix: str) -> Path:
    tasks = list(tasks)
    path = build_export_path(filename_prefix)
    wb = Workbook()
    wb.remove(wb.active)
    apartments = Apartment.query.filter_by(project_id=tasks[0].project_id).all() if tasks else []
    _build_project_matrix(wb, tasks, apartments, filename_prefix)
    wb.save(path)
    return path


def _excel_premise_label(apartment: Apartment | None) -> str:
    if apartment is None:
        return ""
    number = str(apartment.apartment_number or apartment.construction_number or f"ID {apartment.id}").strip()
    if _legacy_parking(apartment):
        return f"П{number}"
    if apartment.premise_type == "commercial":
        return _normalize_report_export_text(_excel_commercial_label(number, apartment.building))
    return _normalize_report_export_text(apartment.label())


def _excel_premise_type_label(apartment: Apartment | None) -> str:
    if apartment is None:
        return ""
    premise_type = apartment.premise_type or "apartment"
    if premise_type == "commercial":
        return "Коммерция"
    if premise_type == "storeroom":
        return "Кладовка"
    if premise_type == "parking":
        return "Парковка"
    return "Квартира"


def _excel_commercial_label(number: str | None, building: str | None = None) -> str:
    text = str(number or "").strip()
    text = re.sub(r"^коммерци[яи]\s*", "", text, flags=re.IGNORECASE).strip()
    building_text = str(building or "").strip()

    pair_match = re.match(r"^к?\s*(\d+)\s*/\s*(?:к|корпус)?\s*(\d+)\s*$", text, flags=re.IGNORECASE)
    if pair_match:
        commercial_number, parsed_building = pair_match.groups()
        return f"коммерция {commercial_number}/корпус {building_text or parsed_building}"

    simple_match = re.match(r"^к?\s*(\d+)\s*$", text, flags=re.IGNORECASE)
    if simple_match:
        commercial_number = simple_match.group(1)
        if building_text:
            return f"коммерция {commercial_number}/корпус {building_text}"
        return f"коммерция {commercial_number}"

    if building_text and "корпус" not in text.lower() and "/" not in text:
        return f"коммерция {text}/корпус {building_text}".strip()
    return f"коммерция {text}".strip()


def _excel_premise_finish_label(apartment: Apartment | None) -> str:
    premise = _excel_premise_label(apartment) or "—"
    finish = (apartment.finishing_type or "").strip() if apartment else ""
    return f"{premise}\n{finish}" if finish else premise


def _excel_finish_label(apartment: Apartment | None) -> str:
    return (apartment.finishing_type or "").strip() if apartment else ""


def _task_group_key(task: Task) -> tuple[int, str]:
    apartment = task.apartment
    if apartment:
        return (apartment.id, _excel_premise_label(apartment))
    return (0, "")


def _group_tasks_by_apartment(tasks: Iterable[Task]) -> list[tuple[Apartment | None, list[Task]]]:
    groups: dict[tuple[int, str], dict[str, object]] = {}
    for task in tasks:
        key = _task_group_key(task)
        if key not in groups:
            groups[key] = {"apartment": task.apartment, "tasks": []}
        groups[key]["tasks"].append(task)
    return [(group["apartment"], group["tasks"]) for group in groups.values()]


def _task_remark_text(task: Task) -> str:
    text = str(task.description or task.source_cell_value or "").strip()
    if not text:
        return ""

    point = task.work_point
    if not point:
        return text

    prefix_candidates = []
    if point.display_name:
        prefix_candidates.append(str(point.display_name).strip())
    if point.original_column_name:
        prefix_candidates.append(str(point.original_column_name).strip())
    if point.short_name:
        prefix_candidates.append(str(point.short_name).strip())

    def strip_point_name_prefix(value: str) -> str:
        for prefix in sorted({item for item in prefix_candidates if item}, key=len, reverse=True):
            if value.lower().startswith(prefix.lower()):
                cleaned = value[len(prefix):].lstrip(" .:-–—\t")
                if cleaned:
                    return cleaned.strip()
        return value

    text = strip_point_name_prefix(text)

    point_number = re.escape(str(point.point_number).strip()) if point.point_number else r"\d{1,3}"
    text = re.sub(
        rf"^\s*(?:пункт|п\.?)?\s*№?\s*{point_number}\s*(?:[.)]|[:\-–—])?\s*",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    )
    return strip_point_name_prefix(text.strip())


def _combined_task_lines(tasks: list[Task], include_status: bool = True, include_point: bool = False) -> str:
    lines = []
    for index, task in enumerate(tasks, start=1):
        point = task.work_point.display_name if include_point and task.work_point else ""
        text = _task_remark_text(task)
        status = f" ({task.status_label()})" if include_status else ""
        prefix = f"{index}. " if len(tasks) > 1 else ""
        if point:
            lines.append(f"{prefix}{point}: {text}{status}".strip())
        else:
            lines.append(f"{prefix}{text}{status}".strip())
    return "\n".join(lines)


def _task_completed_by_label(task: Task) -> str:
    if task.status in {STATUS_DONE, STATUS_FINISHERS}:
        return "Личная бригада"
    if task.status == STATUS_CONCESSION:
        return "Отступные"
    if task.status == STATUS_GUARANTEE:
        contractor_names = str(task.status_label() or "").strip()
        if contractor_names and contractor_names.lower() != "гарантия":
            return contractor_names
        return "Подрядчик не указан"
    if task.status == STATUS_CONTRACTOR:
        return "Подрядчик"
    return ""


def _combined_completed_by(tasks: list[Task]) -> str:
    labels = []
    seen = set()
    for task in tasks:
        label = _task_completed_by_label(task)
        if label and label not in seen:
            seen.add(label)
            labels.append(label)
    return "\n".join(labels)


def export_simple_tasks_excel(tasks: Iterable[Task], filename_prefix: str, title: str = "Задачи", *, report_header: bool = False, include_point_in_remarks: bool = False) -> Path:
    tasks = list(tasks)
    path = build_export_path(filename_prefix)

    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(["Помещение", "Отделка", "Замечания"])
    for apartment, group_tasks in _group_tasks_by_apartment(tasks):
        ws.append(
            [
                strip_invalid_xml_chars(_excel_premise_label(apartment) or "—"),
                strip_invalid_xml_chars(_excel_finish_label(apartment)),
                strip_invalid_xml_chars(_combined_task_lines(group_tasks, include_point=include_point_in_remarks)),
            ]
        )
    apply_worksheet_style(ws, [24, 24, 120], report_header=report_header)
    wb.save(path)
    return path


def _style_remark_export_title(ws, column_count: int) -> None:
    if column_count <= 0:
        return
    if column_count > 1:
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=column_count)
    ws.row_dimensions[1].height = 32
    title_cell = ws.cell(row=1, column=1)
    title_cell.font = Font(bold=True, size=14, color="111827")
    title_cell.fill = REPORT_HEADER_FILL
    title_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for col_idx in range(1, column_count + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.border = THIN_BORDER
        if col_idx > 1:
            cell.fill = REPORT_HEADER_FILL

    ws.row_dimensions[2].height = 32
    for cell in ws[2]:
        cell.font = Font(bold=True, color="111827")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER

    ws.freeze_panes = "A3"
    if ws.max_row >= 2 and ws.max_column >= 1:
        ws.auto_filter.ref = f"A2:{get_column_letter(ws.max_column)}{ws.max_row}"


def export_remark_tasks_excel(
    tasks: Iterable[Task], filename_prefix: str, title: str = "Замечания", *,
    empty_apartments: Iterable[Apartment] = (), unique_file: bool = False,
) -> Path:
    tasks = list(tasks)
    path = build_export_path(filename_prefix, cache_key=uuid4().hex if unique_file else None)

    wb = Workbook()
    ws_open = wb.active
    ws_open.title = "Не выполненные"
    ws_done = wb.create_sheet("Выполненные")
    open_headers = ["Помещение", "Отделка", "Замечания"]
    done_headers = [*open_headers, "Кем выполнено"]
    if title:
        ws_open.append([strip_invalid_xml_chars(title)])
        ws_done.append([strip_invalid_xml_chars(title)])
    ws_open.append(open_headers)
    ws_done.append(done_headers)

    sheet_groups = (
        (ws_open, [task for task in tasks if not task.is_done], False),
        (ws_done, [task for task in tasks if task.is_done], True),
    )
    for ws, grouped_tasks, include_completed_by in sheet_groups:
        for apartment, group_tasks in _group_tasks_by_apartment(grouped_tasks):
            remark_text = strip_invalid_xml_chars(_combined_task_lines(group_tasks, include_status=False, include_point=False))
            row = [
                strip_invalid_xml_chars(_excel_premise_label(apartment) or "—"),
                strip_invalid_xml_chars(_excel_finish_label(apartment)),
                remark_text,
            ]
            if include_completed_by:
                row.append(strip_invalid_xml_chars(_combined_completed_by(group_tasks)))
            ws.append(row)
            _apply_remark_strike_style(ws.cell(row=ws.max_row, column=3), remark_text)

    for apartment in empty_apartments:
        ws_open.append([
            strip_invalid_xml_chars(_excel_premise_label(apartment) or "—"),
            strip_invalid_xml_chars(_excel_finish_label(apartment)),
            "Замечаний нет",
        ])

    for ws, headers, widths in (
        (ws_open, open_headers, [24, 24, 120]),
        (ws_done, done_headers, [24, 24, 100, 28]),
    ):
        apply_worksheet_style(ws, widths)
        if title:
            _style_remark_export_title(ws, len(headers))
    wb.save(path)
    return path


def _apply_remark_strike_style(cell, value: object) -> None:
    text = "" if value is None else str(value)
    if not text:
        return
    if text.lstrip().startswith("-"):
        new_font = copy(cell.font)
        new_font.strike = True
        cell.font = new_font
        return
    rich_value = _quoted_strike_rich_text(text)
    if rich_value is not None:
        cell.value = rich_value


def _quoted_strike_rich_text(text: str) -> CellRichText | None:
    quote_pairs = {'"': '"', "«": "»"}
    parts = []
    plain_buffer = []
    index = 0
    found = False

    def flush_plain() -> None:
        if plain_buffer:
            parts.append("".join(plain_buffer))
            plain_buffer.clear()

    while index < len(text):
        opener = text[index]
        closer = quote_pairs.get(opener)
        if not closer:
            plain_buffer.append(text[index])
            index += 1
            continue
        end = text.find(closer, index + 1)
        if end == -1:
            plain_buffer.append(text[index])
            index += 1
            continue
        flush_plain()
        parts.append(opener)
        inner = text[index + 1:end]
        if inner:
            parts.append(TextBlock(InlineFont(strike=True), inner))
            found = True
        parts.append(closer)
        index = end + 1
    flush_plain()
    return CellRichText(parts) if found else None


def _clean_report_remark(value: object) -> str:
    return _normalize_report_export_text(value)


def _normalize_report_export_text(value: object) -> str:
    text = "" if value is None else str(value).strip()
    text = re.sub(r"^\s*-\s*", "", text)
    text = re.sub(r"\(\s*лб\s*\)", "", text, flags=re.IGNORECASE)
    text = text.replace('"', "")
    text = re.sub(r"\s{2,}", " ", text).strip(" -\u2013\u2014")
    if not text:
        return ""
    return text[:1].upper() + text[1:]


def _report_task_remark(task: Task) -> str:
    remark = _clean_report_remark(task.description or task.source_cell_value)
    if task.status == STATUS_CONCESSION:
        return f"{remark} (Выданы отступные)" if remark else "Выданы отступные"
    return remark


REPORT_STATUS_SHEETS = (
    ("Выполненные", STATUS_DONE),
    ("Не выполненные", None),
    ("Отступные", STATUS_CONCESSION),
    ("Подрядчики", STATUS_CONTRACTOR),
    ("Гарантия", STATUS_GUARANTEE),
    ("Чистовики", STATUS_FINISHERS),
)


def _report_status_sheet(task: Task) -> str:
    for sheet_name, status in REPORT_STATUS_SHEETS:
        if status is not None and task.status == status:
            return sheet_name
    return "Не выполненные"


def _report_status_label(task: Task) -> str:
    label = str(task.status_label() or task.status or "").strip()
    if task.status == STATUS_GUARANTEE and label and label.lower() != "гарантия":
        return f"Гарантия: {label}"
    return label


def _report_task_executor(task: Task) -> str:
    if task.status != STATUS_DONE or not task.responsible:
        return ""
    return str(task.responsible.full_name or task.responsible.username or "").strip()


def _report_task_row(task: Task, *, include_executor: bool = False) -> list[str]:
    row = [
        (_excel_premise_label(task.apartment) if task.apartment else ""),
        _report_task_remark(task),
        _report_status_label(task),
    ]
    if include_executor:
        row.append(_report_task_executor(task))
    row.append(task.completed_date.strftime("%d.%m.%Y") if task.completed_date else "")
    return row


def export_report_tasks_excel(
    tasks: Iterable[Task],
    filename_prefix: str,
    cache_key: str | None = None,
    *,
    split_by_status: bool = False,
    include_executor: bool = False,
) -> Path:
    path = build_export_path(filename_prefix, cache_key=cache_key)
    tasks = list(tasks)

    wb = Workbook(write_only=True)
    if split_by_status:
        grouped_tasks = {sheet_name: [] for sheet_name, _ in REPORT_STATUS_SHEETS}
        for task in tasks:
            grouped_tasks[_report_status_sheet(task)].append(task)
        for sheet_name, _ in REPORT_STATUS_SHEETS:
            sheet_has_executor = include_executor and sheet_name == "Выполненные"
            headers = ["Помещение", "Замечание", "Статус"]
            widths = [18, 110, 28]
            if sheet_has_executor:
                headers.append("Исполнитель")
                widths.append(28)
            headers.append("Дата выполнения")
            widths.append(20)
            ws = wb.create_sheet(title=sheet_name)
            set_column_widths(ws, widths)
            _write_only_header_row(ws, headers, REPORT_HEADER_FILL)
            for row_index, task in enumerate(grouped_tasks[sheet_name], start=2):
                _write_only_data_row(
                    ws,
                    _report_task_row(task, include_executor=sheet_has_executor),
                    widths,
                    row_index,
                )
    else:
        ws = wb.create_sheet(title="Отчет")
        simple_headers = ["Помещение", "Замечание"]
        simple_widths = [18, 110]
        if include_executor:
            simple_headers.append("Исполнитель")
            simple_widths.append(28)
        simple_headers.append("Дата выполнения")
        simple_widths.append(20)
        set_column_widths(ws, simple_widths)
        _write_only_header_row(ws, simple_headers, REPORT_HEADER_FILL)
        for row_index, task in enumerate(tasks, start=2):
            row = [
                (_excel_premise_label(task.apartment) if task.apartment else ""),
                _report_task_remark(task),
            ]
            if include_executor:
                row.append(_report_task_executor(task))
            row.append(task.completed_date.strftime("%d.%m.%Y") if task.completed_date else "")
            _write_only_data_row(ws, row, simple_widths, row_index)
    wb.save(path)
    return path


def _append_status_suffix(value: object, suffix: str) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        return suffix
    # Если отметка уже была в исходнике/предыдущем экспорте — заменяем её на актуальную,
    # а не добавляем второй хвост.
    known_suffixes = sorted((s for s in EXPORT_STATUS_SUFFIXES.values()), key=len, reverse=True)
    changed = True
    while changed:
        changed = False
        lower = text.lower().rstrip()
        for existing_suffix in known_suffixes:
            if lower.endswith(existing_suffix.lower()):
                text = text[: -len(existing_suffix)].rstrip()
                changed = True
                break
    return f"{text} {suffix}"


def _prefix_dash_for_struck_cell(value: object) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        return "-"
    return text if text.startswith("-") else f"- {text}"


def _task_export_value(task: Task, current_cell_value: object, *, prefix_dash: bool = True) -> str:
    # Если текст правили в CRM — выгружаем именно актуальный текст из CRM.
    base = task.description or task.source_cell_value or current_cell_value or ""
    suffix = EXPORT_STATUS_SUFFIXES.get(task.status)
    value = _append_status_suffix(base, suffix) if suffix else str(base)
    return _prefix_dash_for_struck_cell(value) if prefix_dash else value


def _apartment_task_export_value(task: Task) -> str:
    """Keep the one-premise workbook markers identical to the source-table convention."""
    text = str(task.description or task.source_cell_value or "").strip()
    suffixes = {
        STATUS_FINISHERS: "(чистовики)",
        STATUS_CONCESSION: "(отступное)",
        STATUS_GUARANTEE: "(гарантия)",
        STATUS_CONTRACTOR: "(подрядчик)",
    }
    suffix = suffixes.get(task.status)
    if suffix:
        return _append_status_suffix(text, suffix)
    if task.status == STATUS_DONE:
        return _prefix_dash_for_struck_cell(text)
    return text


def _is_tmc_column(ws, column_index: int) -> bool:
    for row_idx in range(1, min(ws.max_row, 8) + 1):
        value = str(ws.cell(row=row_idx, column=column_index).value or "").lower()
        normalized = value.replace("ё", "е")
        if "отступ" in normalized and "тмц" in normalized:
            return True
    return False


def _normalize_source_work_point_headers(wb) -> dict[str, int]:
    inserted_columns_by_sheet: dict[str, int] = {}
    canonical_numbers = [21, 22, 23, 24, 25]

    def editable_cell(ws, row_index: int, column_index: int):
        for merged_range in list(ws.merged_cells.ranges):
            if (
                merged_range.min_row <= row_index <= merged_range.max_row
                and merged_range.min_col <= column_index <= merged_range.max_col
            ):
                ws.unmerge_cells(str(merged_range))
        # insert_cols can shift merged placeholders away from their old ranges.
        from openpyxl.cell import MergedCell
        if isinstance(ws.cell(row_index, column_index), MergedCell):
            del ws[f"{get_column_letter(column_index)}{row_index}"]
        return ws.cell(row=row_index, column=column_index)

    for ws in wb.worksheets:
        old_combined_header: tuple[int, int] | None = None
        for row_index in range(1, min(ws.max_row, 8) + 1):
            for column_index in range(1, ws.max_column + 1):
                value = str(ws.cell(row=row_index, column=column_index).value or "").lower().replace("ё", "е")
                if "отоплен" in value and "канализа" in value:
                    old_combined_header = (row_index, column_index)
                    break
            if old_combined_header:
                break

        number_row_limit = min(max(ws.max_row, (old_combined_header[0] + 1) if old_combined_header else 0), 8)
        for number_row in range(1, number_row_limit + 1):
            columns_by_number: dict[int, int] = {}
            for column_index in range(1, ws.max_column + 1):
                value = ws.cell(row=number_row, column=column_index).value
                try:
                    number = int(str(value).strip())
                except (TypeError, ValueError):
                    continue
                if number == 20 or number in canonical_numbers:
                    columns_by_number[number] = column_index

            # Already exported journals use public numbers 20/21 for heat and water.
            # Do not insert a second water column on re-export.
            heat = columns_by_number.get(20)
            if heat and number_row > 1 and columns_by_number.get(21) == heat + 1:
                left = str(ws.cell(number_row - 1, heat).value).lower()
                right = str(ws.cell(number_row - 1, heat + 1).value).lower()
                if "отоплен" in left and "канализа" in right:
                    break
            column_21 = columns_by_number.get(21)
            if not column_21 and old_combined_header:
                label_candidate_row, label_candidate_column = old_combined_header
                if number_row == label_candidate_row + 1:
                    column_21 = label_candidate_column
            if not column_21:
                continue

            label_row = old_combined_header[0] if old_combined_header and old_combined_header[1] == column_21 else max(1, number_row - 1)
            if old_combined_header and old_combined_header[1] == column_21 and number_row <= label_row:
                number_row = label_row + 1
            column_22 = columns_by_number.get(22)
            column_22_label = str(ws.cell(row=label_row, column=column_22).value or "").lower() if column_22 else ""
            needs_canalization_column = "канализа" not in column_22_label
            if needs_canalization_column:
                for merged_range in list(ws.merged_cells.ranges):
                    if (
                        merged_range.min_row <= label_row <= merged_range.max_row
                        and merged_range.min_col <= column_21 <= merged_range.max_col
                    ):
                        ws.unmerge_cells(str(merged_range))
                insert_at = column_21 + 1
                ws.insert_cols(insert_at)
                inserted_columns_by_sheet[ws.title] = insert_at
                source_column = get_column_letter(column_21)
                target_column = get_column_letter(insert_at)
                ws.column_dimensions[target_column].width = ws.column_dimensions[source_column].width
                for row_index in range(1, ws.max_row + 1):
                    source_cell = ws.cell(row=row_index, column=column_21)
                    target_cell = ws.cell(row=row_index, column=insert_at)
                    if source_cell.has_style:
                        target_cell._style = copy(source_cell._style)
                    target_cell.font = copy(source_cell.font)
                    target_cell.fill = copy(source_cell.fill)
                    target_cell.border = copy(source_cell.border)
                    target_cell.alignment = copy(source_cell.alignment)
                    target_cell.number_format = source_cell.number_format
                    target_cell.protection = copy(source_cell.protection)

            for offset, point_number in enumerate(canonical_numbers):
                column_index = column_21 + offset
                label_cell = editable_cell(ws, label_row, column_index)
                number_cell = editable_cell(ws, number_row, column_index)
                label_cell.value = WORK_POINT_LABELS[str(point_number)]
                number_cell.value = int(display_point_number(point_number))
                label_cell.alignment = copy(label_cell.alignment)
                label_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                number_cell.alignment = copy(number_cell.alignment)
                number_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            break

    return inserted_columns_by_sheet


def _source_export_column_index(task: Task, inserted_columns_by_sheet: dict[str, int]) -> int | None:
    column_index = task.source_column_index
    if not task.source_sheet_name or column_index is None:
        return column_index
    inserted_at = inserted_columns_by_sheet.get(task.source_sheet_name)
    if inserted_at is None or column_index < inserted_at:
        return column_index
    point_number = str(task.work_point.point_number if task.work_point else "").strip()
    if point_number.isdigit() and int(point_number) >= 23:
        return column_index + 1
    return column_index


def _safe_filename_part(value: str | None) -> str:
    return safe_filename_part(value, fallback="object")


def _remarks_source_quality(path: Path) -> tuple[int, int] | None:
    try:
        if not path.exists():
            return None
        info = inspect_remarks_workbook(path)
        if not info.get("ok"):
            return None
        matched_sheets = info.get("matched_sheets") or []
        return (len(matched_sheets), int(info.get("sheet_count") or 0))
    except Exception:
        return None


def resolve_source_excel_with_strikes_path(source_path: str | None = None, project_id: int | None = None) -> Path:
    if source_path:
        direct_source = Path(source_path)
        if direct_source.exists():
            return direct_source

    candidates: list[Path] = []
    seen: set[str] = set()

    def add_candidate(candidate: str | Path | None) -> None:
        if not candidate:
            return
        path = Path(candidate)
        key = str(path)
        if key in seen:
            return
        seen.add(key)
        candidates.append(path)

    add_candidate(source_path)
    if project_id is not None:
        add_candidate(get_setting(f"latest_excel_path_project_{project_id}"))
        recent_logs = (
            SyncLog.query.filter(
                SyncLog.project_id == project_id,
                SyncLog.source_type == "excel",
                SyncLog.status == "success",
                SyncLog.source_name.isnot(None),
            )
            .order_by(SyncLog.started_at.desc(), SyncLog.id.desc())
            .limit(25)
            .all()
        )
        for log in recent_logs:
            add_candidate(log.source_name)
    add_candidate(get_setting("latest_excel_path"))

    best_candidate: Path | None = None
    best_quality: tuple[int, int] = (-1, -1)
    for candidate in candidates:
        quality = _remarks_source_quality(candidate)
        if quality and quality > best_quality:
            best_candidate = candidate
            best_quality = quality

    if best_candidate is not None:
        return best_candidate

    if source_path:
        source_file = Path(source_path)
        if not source_file.exists():
            raise FileNotFoundError(f"Файл не найден: {source_file}")
    raise FileNotFoundError("Не найден корректный исходный Excel замечаний для полного экспорта. Загрузите исходный файл замечаний заново.")


def _shift_deleted_column_references(workbook, sheet_name, deleted_column):
    """Apply structural column deletion to A1 formula references, not literals.

    openpyxl deliberately does not update dependent formulae on delete_cols.
    Resolve sheet names explicitly so unrelated sheets and external books stay
    intact. A reference exclusively to the removed work point becomes zero.
    """
    from openpyxl.formula.tokenizer import Tokenizer
    cell_pattern = re.compile(r'^(\$?)([A-Za-z]{1,3})(\$?\d+)?$')

    def reference(value, current_sheet):
        if '!' in value:
            qualifier, address = value.rsplit('!', 1)
            target = qualifier.strip("'").replace("''", "'")
            prefix = qualifier + '!'
        else:
            address, target, prefix = value, current_sheet, ''
        if target != sheet_name or '[' in target:
            return value
        parts = address.split(':')
        if len(parts) > 2:
            return value
        matches = [cell_pattern.fullmatch(part) for part in parts]
        if not all(matches):
            return value
        columns = [column_index_from_string(match.group(2)) for match in matches]
        if len(columns) == 1 and columns[0] == deleted_column:
            return '0'
        if len(columns) == 2 and columns[0] == columns[1] == deleted_column:
            return '0'
        shifted = []
        for index, (column, match) in enumerate(zip(columns, matches)):
            if column > deleted_column or (index == 1 and column == deleted_column):
                column -= 1
            shifted.append(match.group(1) + get_column_letter(column) + (match.group(3) or ''))
        return prefix + ':'.join(shifted)

    for sheet in workbook:
        for row in sheet:
            for cell in row:
                if cell.data_type != 'f' or not isinstance(cell.value, str):
                    continue
                tokens = Tokenizer(cell.value).items
                for token in tokens:
                    if token.type == 'OPERAND' and token.subtype == 'RANGE':
                        token.value = reference(token.value, sheet.title)
                cell.value = '=' + ''.join(token.value for token in tokens)
    for defined in workbook.defined_names.values():
        if defined.attr_text:
            defined.attr_text = reference(defined.attr_text, '')
    sheet = workbook[sheet_name]
    if sheet.auto_filter.ref:
        sheet.auto_filter.ref = reference(sheet.auto_filter.ref, sheet_name)


def _remove_retired_columns(workbook):
    from app.services.task_service import is_index_number_row
    if workbook.calculation:
        workbook.calculation.fullCalcOnLoad = True
        workbook.calculation.forceFullCalc = True
        workbook.calculation.calcMode = 'auto'
    for sheet in list(workbook.worksheets):
        if is_retired_point_label(sheet.title):
            if len(workbook.worksheets) > 1:
                from openpyxl.formula.tokenizer import Tokenizer
                for other in workbook:
                    if other is sheet:
                        continue
                    for row in other:
                        for cell in row:
                            if cell.data_type != 'f' or not isinstance(cell.value, str):
                                continue
                            tokens = Tokenizer(cell.value).items
                            for token in tokens:
                                if token.type == 'OPERAND' and token.subtype == 'RANGE' and '!' in token.value:
                                    qualifier = token.value.rsplit('!', 1)[0].strip("'").replace("''", "'")
                                    if qualifier == sheet.title:
                                        token.value = '0'
                            cell.value = '=' + ''.join(token.value for token in tokens)
                workbook.remove(sheet)
                continue
            sheet.title = 'Замечания'
        columns = {cell.column for row in sheet.iter_rows(min_row=1, max_row=min(8, sheet.max_row))
                   for cell in row if is_retired_point_label(cell.value)}
        for column in sorted(columns, reverse=True):
            _shift_deleted_column_references(workbook, sheet.title, column)
            merged = []
            for region in list(sheet.merged_cells.ranges):
                left, top, right, bottom = region.bounds
                sheet.unmerge_cells(str(region))
                if left == right == column:
                    continue
                if left > column:
                    left -= 1
                if right >= column:
                    right -= 1
                merged.append((left, top, right, bottom))
            widths = {index:sheet.column_dimensions[get_column_letter(index)].width
                      for index in range(column + 1, sheet.max_column + 1)}
            sheet.delete_cols(column)
            for index, width in widths.items():
                sheet.column_dimensions[get_column_letter(index - 1)].width = width
            for left, top, right, bottom in merged:
                if right >= left:
                    sheet.merge_cells(start_row=top, start_column=left, end_row=bottom, end_column=right)
        from app.services.remark_catalog import point_keys
        for row in sheet.iter_rows(min_row=1, max_row=min(8, sheet.max_row)):
            for cell in row:
                keys = point_keys(cell.value)
                if len(keys) != 1:
                    continue
                public = display_point_number(keys[0])
                value = str(cell.value or '')
                if re.match(r'^\s*\d+[.)]\s*', value):
                    cell.value = re.sub(r'^\s*\d+([.)])\s*', public + r'\1 ', value, count=1)
                below = cell.row + 1
                if below <= sheet.max_row and is_index_number_row([c.value for c in sheet[below]]):
                    sheet.cell(below, cell.column).value = int(public)


def _journal_targets(wb):
    """Index blank project journals even when no task originated in Excel."""
    from collections import defaultdict
    from app.services.remark_catalog import point_keys

    from app.services.task_service import map_base_columns, is_index_number_row

    targets = defaultdict(set)
    for ws in wb.worksheets:
        for header, values in enumerate(ws.iter_rows(max_row=min(20, ws.max_row), values_only=True), 1):
            base = map_base_columns(list(values))
            if "apartment_number" in base and ("owner_name" in base or "construction_number" in base):
                break
        else:
            continue
        number_col = base["apartment_number"] + 1
        points = {}
        start = header + 1
        for line in ws.iter_rows(min_row=header, max_row=min(header + 2, ws.max_row)):
            if is_index_number_row([x.value for x in line]):
                start = line[0].row + 1
                break
            if line[0].row > header and line[number_col - 1].value is not None:
                break
            for cell in line:
                if cell.column <= number_col or not cell.value:
                    continue
                label = _export_point_name(cell.value)
                keys = point_keys(cell.value)
                if label.startswith("отступное тмц"):
                    points[cell.column] = "26"
                elif len(keys) == 1 and not label.startswith(("стоимость", "виновная")):
                    points[cell.column] = keys[0]
            start = line[0].row + 1
        if not points:
            continue
        def section(text):
            return next((kind for token, kind in (("коммерц", "commercial"), ("кладов", "storeroom"),
                         ("машино", "parking"), ("парков", "parking"), ("квартир", "apartment"))
                         if token in text), None)

        kind = section(ws.title.lower()) or "apartment"
        building = "1"
        for (cell,) in ws.iter_rows(min_row=start, min_col=number_col, max_col=number_col):
            value = str(cell.value or "").strip().lower()
            if not value:
                continue
            if not re.search(r"\d", value):
                kind = section(value) or kind
                continue
            corpus = re.fullmatch(r"(?:корпус\s*(\d+)|(\d+)\s*корпус)", value)
            if corpus:
                building = corpus[1] or corpus[2]
                continue
            match = re.fullmatch(r"(\d+)(?:\s*\((\d+)\))?\s*ком\.?", value)
            if match:
                # Second building uses the local number in parentheses.
                identity = ("commercial", match[2] or match[1], "2" if match[2] else building)
            else:
                number = re.sub(r"^(?:кв|кл|м/м|мм)\.?\s*", "", value)
                identity = (kind, number, building if kind == "commercial" else "")
            for col, key in points.items():
                targets[identity, key].add((ws.title, cell.row, col))
    return targets


def _journal_candidates(targets, apartment, point):
    if not apartment or not point:
        return ()
    kind = "parking" if _legacy_parking(apartment) else apartment.premise_type or "apartment"
    building = str(apartment.building or "").strip() if kind == "commercial" else ""
    number = str(apartment.apartment_number or "").strip().lower()
    if kind == "parking":
        number = re.sub(r"^п\s*(?=\d)", "", number)
    identity = (kind, re.sub(r"^(?:кв|кл|м/м|мм)\.?\s*", "", number), building)
    if kind == "commercial":
        match = re.search(r"(\d+)/корпус (\d+)", _excel_premise_label(apartment))
        if match:
            identity = (kind, match[1], match[2])
    return targets.get((identity, _journal_key(point)), ())


def _write_journal_cell(ws, cell, cell_tasks):
    lines = [
        (strip_invalid_xml_chars(_apartment_task_export_value(task)),
         task.status == STATUS_DONE)
        for task in cell_tasks
    ]
    cell.value = "\n".join(value for value, _ in lines)
    cell.data_type = "s"
    font = copy(cell.font)
    font.strike = all(done for _, done in lines)
    cell.font = font
    if any(done for _, done in lines) and not font.strike:
        parts = []
        for index, (value, done) in enumerate(lines):
            # Keep line breaks inside a formatted run for Excel on macOS.
            parts.append(TextBlock(InlineFont(rFont="Calibri", sz=11, strike=done),
                                   ("\n" if index else "") + value))
        cell.value = CellRichText(parts)
    _fit_journal_cell(ws, cell)
    if font.strike:
        cell.fill = PatternFill("solid", fgColor="34A853")


def _fit_journal_cell(ws, cell):
    alignment = copy(cell.alignment)
    alignment.wrap_text = True
    alignment.vertical = "top"
    cell.alignment = alignment
    dim = ws.column_dimensions[cell.column_letter]
    dim.width = max(dim.width or 0, 36)
    lines = sum(max(1, ceil(len(line) / (dim.width * .75))) for line in str(cell.value).splitlines())
    row = ws.row_dimensions[cell.row]
    row.height = max(row.height or 0, min(408, lines * 21 + 6))


def export_source_excel_with_strikes(source_path: str | None = None, project_name: str | None = None, project_id: int | None = None) -> Path:
    """Return a copy of the latest source Excel with CRM statuses applied to source cells."""
    source_file = resolve_source_excel_with_strikes_path(source_path=source_path, project_id=project_id)

    folder = Path(current_app.config["EXPORT_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    target = folder / f"{_safe_filename_part(project_name)}_{today}.xlsx"

    wb = load_workbook(source_file)
    if not wb.views:
        from openpyxl.workbook.views import BookView
        wb.views = [BookView()]
    inserted_columns_by_sheet = _normalize_source_work_point_headers(wb)
    query = Task.query.filter(Task.is_archived.is_(False), Task.is_missing_in_latest_sync.is_(False))
    if project_id is not None:
        query = query.filter(Task.project_id == project_id)
    elif project_name:
        query = query.filter(Task.project.has(name=project_name))
    tasks = query.order_by(Task.id.asc()).all()

    # Imported tasks supply the premise rows and work-point columns in the
    # original workbook. New CRM remarks can reuse unambiguous coordinates.
    from collections import defaultdict

    rows = defaultdict(set)
    columns = defaultdict(set)
    cells = defaultdict(list)
    unmatched = []
    targets = _journal_targets(wb)
    for task in tasks:
        # Old imports can have shifted column numbers and stale cell text.
        # Use the current journal's premise and work label before old coordinates.
        mapped = _journal_candidates(targets, task.apartment, task.work_point)
        if len(mapped) == 1:
            cells[next(iter(mapped))].append(task)
            continue
        sheet = task.source_sheet_name
        if sheet not in wb.sheetnames or not task.source_row_index or not task.source_column_index:
            unmatched.append(task)
            continue
        column = _source_export_column_index(task, inserted_columns_by_sheet)
        if column is None:
            unmatched.append(task)
            continue
        rows[task.apartment_id].add((sheet, task.source_row_index))
        columns[(sheet, task.work_point_id)].add(column)
        cells[(sheet, task.source_row_index, column)].append(task)

    manual_tasks = []
    for task in unmatched:
        candidates = [
            (sheet, row, column)
            for sheet, row in rows.get(task.apartment_id, ())
            for column in columns.get((sheet, task.work_point_id), ())
        ]
        if task.apartment_id is not None and len(candidates) == 1:
            cells[candidates[0]].append(task)
        else:
            manual_tasks.append(task)

    for (sheet, row, column), cell_tasks in cells.items():
        ws = wb[sheet]
        _write_journal_cell(ws, ws.cell(row=row, column=column), cell_tasks)
    _remove_retired_columns(wb)
    # Imported templates can have stale or empty APP columns even on rows without tasks.
    has_app = project_id and Apartment.query.filter_by(project_id=project_id, is_app_mode=True).first() is not None
    if has_app or manual_tasks or ("Таблица" in wb.sheetnames and any(key[0] != "Таблица" for key in cells)):
        apartments = Apartment.query.filter_by(project_id=project_id).all() if project_id else []
        _build_project_matrix(wb, tasks, apartments, project_name)
    elif cells:
        wb.active = wb["Таблица"] if "Таблица" in wb.sheetnames else wb[next(iter(cells))[0]]
    wb.save(target)
    return target


def export_glass_measurements_excel(rows: Iterable[dict], filename_prefix: str = "glass_measurements") -> Path:
    """Export rows from the glass measurement screen.

    rows is a list of dictionaries with keys: task, measurement, status/status_label.
    """
    folder = Path(current_app.config["EXPORT_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe_filename_part(filename_prefix)}_{datetime.now().strftime('%Y-%m-%d')}.xlsx"

    wb = Workbook()
    ws = wb.active
    ws.title = "Сделать замер"
    ws.append([
        "№ квартиры/помещения",
        "Корпус",
        "Тип помещения",
        "Текст замечания",
        "Подрядчик / категория",
        "Статус по стеклам",
        "Ширина",
        "Высота",
        "Количество",
        "Тип стеклопакета/стекла",
        "Комментарий",
    ])
    for row in rows:
        task = row.get("task")
        measurement = row.get("measurement")
        apartment = task.apartment if task else None
        ws.append([
            _excel_premise_label(apartment) if apartment else "",
            getattr(apartment, "building", "") or "",
            _excel_premise_type_label(apartment),
            (task.description or task.source_cell_value or "") if task else "",
            task.work_point.display_name if task and task.work_point else "",
            row.get("status_label") or (measurement.status_label() if measurement else "Без замера"),
            getattr(measurement, "width", None) or "",
            getattr(measurement, "height", None) or "",
            getattr(measurement, "quantity", None) or "",
            getattr(measurement, "glass_type", None) or "",
            getattr(measurement, "comment", None) or "",
        ])
    apply_worksheet_style(ws, [20, 14, 16, 100, 30, 22, 14, 14, 14, 28, 42])
    wb.save(path)
    return path


def _export_point_name(value) -> str:
    """Compare semantic labels across imports without using their changing numbers."""
    text = str(value or '').casefold().replace('ё', 'е')
    text = re.sub(r'^\s*(?:(?:пункт|п\.)\s*)?№?\s*\d+(?:[.,]\d+)*\s*[.):\-–—]?\s*', '', text)
    return re.sub(r'[^\w]+', ' ', text).strip()


def _is_premise_export_summary(value) -> bool:
    name = _export_point_name(value)
    return bool(re.match(r'^(?:всего|итого|передано|не передано|непередано)(?:\s|$)', name))


def export_apartment_source_table(apartments: Iterable[Apartment], tasks: Iterable[Task], filename_prefix: str) -> Path:
    """Export current remarks by point name, without workbook summary blocks."""
    from collections import Counter
    from app.services.task_service import (find_header_row, is_index_number_row, is_work_point_header,
                                          map_base_columns, map_work_point_columns,
                                          normalize_header_row)
    apartments=list(apartments); tasks=list(tasks)
    if not apartments:
        raise ValueError('Помещение не найдено.')
    apartment=apartments[0]
    workbook=Workbook(); output=workbook.active
    template=None; source=None; base_mapping={}; point_columns={}; header_count=1
    known_names = {_export_point_name(label) for label in WORK_POINT_LABELS.values()}
    for task in tasks:
        if task.work_point:
            known_names.update(_export_point_name(value) for value in
                               (task.work_point.short_name, task.work_point.original_column_name) if value)
    known_names.discard('')
    try:
        source_path=resolve_source_excel_with_strikes_path(
            source_path=get_setting(f'latest_excel_path_project_{apartment.project_id}'),project_id=apartment.project_id)
        source=load_workbook(source_path)
        # Do not rewrite source labels from canonical numbers: their numbering
        # may belong to a different import than the CRM work points.
        preferred=Counter(task.source_sheet_name for task in tasks if task.source_sheet_name in source.sheetnames)
        sheets=sorted(source.worksheets,key=lambda ws:-preferred[ws.title])
        for sheet in sheets:
            rows=[[cell.value for cell in row] for row in sheet.iter_rows(min_row=1,max_row=min(sheet.max_row,32))]
            header_index=find_header_row(rows)
            if header_index>0 and is_index_number_row(rows[header_index]):
                header_index-=1
            # The shared importer heuristic can select a small table's data
            # row (a premise number also looks like a point number). Require
            # named point headers and a premise field to accept its result.
            for candidate in [header_index, *range(len(rows))]:
                candidate_headers=normalize_header_row(rows[candidate])
                candidate_base=set(map_base_columns(candidate_headers).values())
                named_columns=[col for col,label in enumerate(candidate_headers)
                               if _export_point_name(label) and
                               (is_work_point_header(label,col) or
                                (col not in candidate_base and _export_point_name(label) in known_names))]
                if named_columns and 'apartment_number' in map_base_columns(candidate_headers, anchor_before_col=min(named_columns)):
                    header_index=candidate
                    break
            headers=['' if _is_premise_export_summary(value) else value
                     for value in normalize_header_row(rows[header_index])]
            if header_index>0:
                # Only fill absent business labels from a preceding header row;
                # never copy the report's totals/status block above the table.
                upper=['' if _is_premise_export_summary(value) else value
                       for value in normalize_header_row(rows[header_index-1])]
                upper_base=set(map_base_columns(upper).values())
                headers=[value or (upper[col] if col in upper_base else '')
                         for col,value in enumerate(headers)]
            base_candidates=set(map_base_columns(headers).values())
            first_point = next((idx for idx, header in enumerate(headers)
                                if is_work_point_header(header, idx)
                                or (idx not in base_candidates and _export_point_name(header) in known_names)), None)
            mapping=map_base_columns(headers, anchor_before_col=first_point)
            points=map_work_point_columns(headers,mapping)
            for column,header in enumerate(headers):
                if column not in mapping.values() and _export_point_name(header) in known_names:
                    points[column]=header
            if header_index+1<len(rows) and is_index_number_row(rows[header_index+1]):
                for column,value in enumerate(rows[header_index+1]):
                    if column not in mapping.values() and str(value or '').removesuffix('.0').isdigit() and headers[column]:
                        if _export_point_name(headers[column]):
                            points[column]=headers[column]
            points={column:header for column,header in points.items() if _export_point_name(header) and not is_retired_point_label(header)}
            if mapping.get('apartment_number') is not None and points:
                template=sheet
                # Copy only business columns and one header row. Summary rows,
                # summary columns, other premises and formulas stay out.
                selected=sorted(set(mapping.values()) | set(points))
                remap={old:new for new,old in enumerate(selected)}
                base_mapping={field:remap[col] for field,col in mapping.items()}
                point_columns={remap[col]:header for col,header in points.items()}
                output.title=sheet.title
                for old,new in remap.items():
                    original=sheet.cell(header_index+1,old+1)
                    # A vertically merged header stores its fill/font in the
                    # top-left anchor, not in the empty lower MergedCell.
                    for merged in sheet.merged_cells.ranges:
                        if merged.min_row <= header_index+1 <= merged.max_row and merged.min_col <= old+1 <= merged.max_col:
                            original=sheet.cell(merged.min_row,merged.min_col)
                            break
                    target=output.cell(1,new+1,headers[old])
                    if original.has_style:
                        for attribute in ('font','fill','border','alignment','protection'):
                            setattr(target,attribute,copy(getattr(original,attribute)))
                        target.number_format=original.number_format
                    target.data_type='s'
                    output.column_dimensions[get_column_letter(new+1)].width=sheet.column_dimensions[get_column_letter(old+1)].width
                output.row_dimensions[1].height=sheet.row_dimensions[header_index+1].height
                if header_index+1<len(rows) and is_index_number_row(rows[header_index+1]):
                    header_count=2
                    for old,new in remap.items():
                        original=sheet.cell(header_index+2,old+1)
                        target=output.cell(2,new+1,new+1)
                        for attribute in ('font','fill','border','alignment','protection'):
                            setattr(target,attribute,copy(getattr(original,attribute)))
                        target.number_format=original.number_format
                    output.row_dimensions[2].height=sheet.row_dimensions[header_index+2].height
                output.freeze_panes=f'A{header_count+1}'
                output.sheet_view.zoomScale=sheet.sheet_view.zoomScale
                break
    except (FileNotFoundError,ValueError):
        template=None
    if template is None:
        output.title='Таблица помещения'
        base_mapping={'apartment_number':0,'construction_number':1,'owner_name':2,'phone':3,'finishing_type':4}
        headers=['№ квартиры / помещения','Строительный номер','Собственник','Телефон','Отделка']
        for number,label in WORK_POINT_LABELS.items():
            point_columns[len(headers)]=label; headers.append(f'{display_point_number(number)}. {label}')
        output.append(headers)
        apply_worksheet_style(output,[18,18,28,22,20]+[45]*len(point_columns))
    from app.services.remark_catalog import point_keys
    for column, label in point_columns.items():
        keys = point_keys(label)
        if len(keys) == 1 and re.match(r'^\s*\d+[.)]\s*', str(output.cell(1, column + 1).value or '')):
            output.cell(1, column + 1).value = re.sub(
                r'^\s*\d+([.)])\s*', display_point_number(keys[0]) + r'\1 ',
                str(output.cell(1, column + 1).value), count=1)
    if header_count == 2:
        for column, label in point_columns.items():
            keys = point_keys(label)
            if len(keys) == 1:
                output.cell(2, column + 1).value = int(display_point_number(keys[0]))
    data_row=header_count+1
    def literal(column,value):
        cell=output.cell(data_row,column+1,value)
        if isinstance(value,str):
            cell.data_type='s'
        return cell
    for field,column in base_mapping.items():
        values=[]
        for member in apartments:
            value=getattr(member,field,None)
            if value is not None and str(value).strip() and value not in values:
                values.append(value)
        value=values[0] if len(values)==1 else '\n'.join(map(str,values))
        literal(column,value if values else '')
    by_column={}
    unmatched_columns={}
    canonical_order={_export_point_name(label):int(number) for number,label in WORK_POINT_LABELS.items()
                     if _export_point_name(label)}

    def insert_point_column(label):
        nonlocal point_columns, by_column, unmatched_columns
        rank=canonical_order.get(_export_point_name(label))
        ranked=[(col,canonical_order[_export_point_name(header)]) for col,header in point_columns.items()
                if _export_point_name(header) in canonical_order]
        following=[col for col,order in ranked if rank is not None and order>rank]
        column=min(following) if following else (max(col for col,_ in ranked)+1 if rank is not None and ranked else output.max_column)
        # Insert missing named work points among the work columns, before the
        # administrative register fields. Never use a source point number.
        if column < output.max_column:
            widths={i:output.column_dimensions[get_column_letter(i)].width for i in range(1,output.max_column+1)}
            output.insert_cols(column+1)
            for old,width in widths.items():
                output.column_dimensions[get_column_letter(old+1 if old>column else old)].width=width
            point_columns={col+(col>=column):value for col,value in point_columns.items()}
            by_column={col+(col>=column):value for col,value in by_column.items()}
            unmatched_columns={key:col+(col>=column) for key,col in unmatched_columns.items()}
        target=output.cell(1,column+1,label)
        target.data_type='s'
        neighbour=output.cell(1,column if column else column+2)
        for attribute in ('font','fill','border','alignment','protection'):
            setattr(target,attribute,copy(getattr(neighbour,attribute)))
        if header_count==2:
            number=output.cell(2,column+1)
            for attribute in ('font','fill','border','alignment','protection'):
                setattr(number,attribute,copy(getattr(target,attribute)))
        output.column_dimensions[get_column_letter(column+1)].width=45
        return column

    for task in tasks:
        point=task.work_point
        if not point:
            continue
        column=None
        # Prefer the CRM display label; use the imported full label as an alias.
        for label in (point.display_name, point.original_column_name):
            name=_export_point_name(label)
            matches=[col for col,header in point_columns.items() if name and _export_point_name(header)==name]
            if len(matches)==1:
                column=matches[0]
                break
        if column is None:
            # A renamed/missing/ambiguous template column must not lose remarks
            # or silently assign them to a different point with the same number.
            key=_export_point_name(point.display_name) or ('point', point.id if point.id is not None else id(point))
            column=unmatched_columns.get(key)
            if column is None:
                label=point.display_name
                column=insert_point_column(label)
                unmatched_columns[key]=column
        by_column.setdefault(column,[]).append(task)
    if header_count==2:
        for column in range(1,output.max_column+1):
            keys = point_keys(output.cell(1, column).value)
            number = int(display_point_number(keys[0])) if len(keys) == 1 else column
            output.cell(2, column, number)
    for column,point_tasks in by_column.items():
        lines=[];seen=set()
        for task in point_tasks:
            value=_apartment_task_export_value(task)
            struck=task.status == STATUS_DONE
            key=(value,struck)
            if key not in seen:
                seen.add(key);lines.append((value,struck))
        cell=literal(column,'\n'.join(value for value,_ in lines))
        if lines and all(done for _,done in lines):
            cell.font=Font(name='Arial',size=11,color='000000',strike=True)
        elif any(done for _,done in lines):
            parts=[]
            for index,(value,done) in enumerate(lines):
                if index: parts.append('\n')
                parts.append(TextBlock(InlineFont(strike=done,color='000000'),value))
            cell.value=CellRichText(parts)
    for cell in output[data_row]:
        cell.alignment=Alignment(vertical='top',wrap_text=True)
        cell.border=THIN_BORDER
    widths=[output.column_dimensions[get_column_letter(column)].width or 20 for column in range(1,output.max_column+1)]
    output.row_dimensions[data_row].height=estimate_excel_row_height([str(cell.value or '') for cell in output[data_row]],widths,minimum=52)
    output.auto_filter.ref=f'A{header_count}:{get_column_letter(output.max_column)}{data_row}'
    output.print_area=f'A1:{get_column_letter(output.max_column)}{data_row}'
    output.print_options.horizontalCentered=True
    output.page_setup.orientation='landscape';output.page_setup.fitToWidth=1;output.page_setup.fitToHeight=0
    output.sheet_properties.pageSetUpPr.fitToPage=True
    # Keep the physical UTF-8 filename below filesystem limits, including
    # the date and per-request suffix for simultaneous downloads.
    safe_prefix = _safe_filename_part(filename_prefix).encode('utf-8')[:160].decode('utf-8', errors='ignore')
    path=build_export_path(safe_prefix, cache_key=uuid4().hex)
    workbook.save(path)
    if source is not None: source.close()
    workbook.close()
    return path


def contractor_directory_workbook(contractors, tasks, project_id):
    """Keep one row per point/premise assignment, including those without tasks."""
    import json
    from collections import Counter
    from io import BytesIO

    counts = Counter((t.work_point_id, t.apartment_id) for t in tasks if t.project_id == project_id)
    book = Workbook()
    directory = book.active
    directory.title = "Подрядчики"
    directory.append(["Подрядчик", "Директор", "Юридический адрес", "№ договора", "Дата договора",
                      "Электронная почта", "Пунктов", "Помещений", "Замечаний", "Добавлен", "Обновлён"])
    points = book.create_sheet("По пунктам")
    points.append(["№ пункта", "Вид работ", "Подрядчик", "Помещений", "Замечаний", "Помещения"])
    details = book.create_sheet("По помещениям")
    details.append(["Помещение", "Корпус", "Стр. №", "Этаж", "Отделка", "№ пункта", "Вид работ",
                    "Подрядчик", "№ договора", "Замечаний"])

    for contractor in contractors:
        if contractor.project_id != project_id:
            continue
        scopes = json.loads(contractor.point_apartments_json) if contractor.point_apartments_json else None
        premises = {a.id: a for a in contractor.apartments if a.project_id == project_id}
        all_aliases = _assignment_aliases(premises.values())
        assigned = set()
        total = 0
        for point in sorted(contractor.work_points, key=lambda p: p.display_number.zfill(5)):
            ids = scopes.get(str(point.id), []) if scopes is not None else premises
            selected = [premises[i] for i in set(map(int, ids)) if i in premises]
            aliases = _assignment_aliases(selected)
            selected = [a for a in selected if a.id not in aliases]
            selected.sort(key=lambda a: (a.premise_type or "", a.building or "", (a.apartment_number or "").zfill(8)))
            name = WORK_POINT_LABELS.get(str(point.point_number), point.display_name)
            subtotal = 0
            for a in selected:
                assigned.add(all_aliases.get(a.id, a.id))
                count = counts[point.id, a.id] + sum(counts[point.id, old] for old, new in aliases.items() if new == a.id)
                subtotal += count
                details.append([_excel_premise_label(a), a.building, a.construction_number, a.floor,
                                a.finishing_type, point.display_number, name, contractor.name,
                                contractor.contract_number, count])
            total += subtotal
            points.append([point.display_number, name, contractor.name, len(selected), subtotal,
                           _premise_ranges(selected)])
        directory.append([contractor.name, contractor.director_full_name, contractor.legal_address,
                          contractor.contract_number, contractor.contract_date, contractor.formatted_emails,
                          len(contractor.work_points), len(assigned), total, contractor.created_at, contractor.updated_at])

    for sheet, widths in [(directory, [38, 30, 46, 22, 18, 42, 14, 16, 16, 22, 22]),
                          (points, [15, 46, 36, 16, 16, 90]), (details, [22, 14, 16, 10, 18, 14, 44, 36, 20, 16])]:
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        apply_worksheet_style(sheet, widths)
        for dimension in sheet.row_dimensions.values():
            dimension.height = min(408, dimension.height or 24)
        sheet.freeze_panes = "B2"
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream
