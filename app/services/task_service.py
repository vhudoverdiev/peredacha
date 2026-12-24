from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Any, Iterable

from sqlalchemy import Integer, cast, case, func, or_, and_
from app import db
from app.services.uid_service import normalize_premise_heading
from app.models import (
    AppSetting,
    Apartment,
    Project,
    SyncConflict,
    Task,
    User,
    WorkCategory,
    WorkPoint,
    STATUS_DONE,
    STATUS_FINISHERS,
    STATUS_CONTRACTOR,
    DONE_STATUSES,
    STATUS_NOT_STARTED,
)
from app.services.changelog_service import log_change
from app.services.mapping_service import (
    DOP_AGREEMENT_LABEL,
    DOP_AGREEMENT_POINT_NUMBER,
    DOP_AGREEMENT_POINT_NUMBERS,
    ensure_default_categories,
    apply_default_point_mapping,
    is_dop_agreement_header,
)
from app.services.remark_format import is_fully_quoted_remark_text
from app.services.uid_service import (
    build_source_fragment_uid,
    build_task_uid,
    cell_hash,
    extract_point_number,
    normalize_text,
    split_cell_remarks,
)
from app.time_utils import utc_now


def _asc_nulls_last(column):
    return column.is_(None).asc(), column.asc()


def _desc_nulls_last(column):
    return column.is_(None).asc(), column.desc()


APARTMENT_HEADERS = {
    "apartment_number": ["квартира", "кв", "кв/№", "кв №", "№ пом", "№ кл", "№ клад", "факт/№", "дду", "помещение", "номер квартиры", "№ ком", "ком.", "коммерц", "паркинг", "парковка", "машиноместо", "м/м"],
    "construction_number": ["строительный", "стр. №", "строительный номер"],
    "owner_name": ["собственник", "владелец", "фио", "дольщик"],
    "phone": ["телефон", "тел", "контакт"],
    "finishing_type": ["отделка", "вид отделки"],
    "entrance": ["подъезд", "секция"],
    "floor": ["этаж"],
    "inspection_date": ["дата осмотра", "осмотр"],
    "reinspection_date": ["повтор", "переосмотр"],
    "app_signed_date": ["дата подписания апп", "апп"],
    "deadline_date": ["срок передачи", "дата передачи"],
    "remark_deadline_date": ["срок устранения замечаний по апп"],
    "comment": ["комментарий", "примечание"],
}

IGNORED_POINT_HEADER_PARTS = [
    "квартира",
    "помещение",
    "строительный",
    "собственник",
    "телефон",
    "отделка",
    "подъезд",
    "секция",
    "этаж",
    "дата",
    "комментарий",
    "примечание",
    "авр",
    "сертификат",
]

# Cyrillic aliases for matching real Excel headers.
APARTMENT_HEADERS_RU = {
    "apartment_number": ["квартира", "кв", "кв/№", "кв №", "№ пом", "№ кл", "№ клад", "факт/№", "дду", "помещение", "номер квартиры", "№ ком", "ком.", "коммерц", "паркинг", "парковка", "машиноместо", "м/м"],
    "construction_number": ["строительный", "стр. №", "строительный номер", "стр №", "стр.№"],
    "owner_name": ["собственник", "владелец", "фио", "дольщик"],
    "phone": ["телефон", "тел", "контакт"],
    "finishing_type": ["отделка", "вид отделки"],
    "entrance": ["подъезд", "секция"],
    "floor": ["этаж"],
    "inspection_date": ["дата осмотра", "осмотр"],
    "reinspection_date": ["повтор", "переосмотр"],
    "app_signed_date": ["дата подписания апп", "апп"],
    "deadline_date": ["срок передачи", "дата передачи"],
    "remark_deadline_date": ["срок устранения замечаний по апп"],
    "comment": ["комментарий", "примечание"],
}

IGNORED_POINT_HEADER_PARTS_RU = [
    "квартира",
    "помещение",
    "строительный",
    "собственник",
    "телефон",
    "отделка",
    "подъезд",
    "секция",
    "этаж",
    "дата",
    "комментарий",
    "примечание",
    "авр",
    "сертификат",
]

APARTMENT_IMPORT_CONFLICT_LABELS = {
    "owner_name": "Собственник",
    "is_unsold": "Не продано",
    "phone": "Телефон",
    "finishing_type": "Вид отделки",
    "entrance": "Подъезд / секция",
    "floor": "Этаж",
    "inspection_date": "Дата осмотра",
    "reinspection_date": "Повторный осмотр",
    "deadline_date": "Дата АПП / срок передачи",
    "remark_deadline_date": "Срок устранения замечаний по АПП",
    "app_deadline_date": "Срок устранения замечаний по АПП",
    "app_deadline_raw": "Срок устранения замечаний по АПП",
    "app_deadline_status": "Статус срока АПП",
    "is_app_mode": "Режим АПП",
    "avr_status": "АВР",
    "avr_signed_date": "Дата подписания АВР",
    "comment": "Комментарий",
    "inspection_note": "Комментарий осмотра",
}

# Основные рабочие замечания для вкладки "Все" и рабочих разделов: пункты 10-25.
MAIN_WORK_POINT_NUMBERS = {str(number) for number in range(10, 26)} - {"16"}
# Импортировать можно основные замечания + доп. соглашение, но во вкладку "Все" попадают только 10-25.
VISIBLE_WORK_POINT_NUMBERS = MAIN_WORK_POINT_NUMBERS | DOP_AGREEMENT_POINT_NUMBERS

AVR_STATUS_NEEDED = "needed"
AVR_STATUS_SIGNED = "signed"
APP_DEADLINE_NORMAL = "normal"
APP_DEADLINE_EXPIRING = "expiring"
APP_DEADLINE_EXPIRED = "expired"
APP_DEADLINE_NO_REMARKS = "no_remarks"
UNSOLD_OWNER_MARKERS = ("не продано", "непродано", "не продан", "не продана", "нет собственника")
SERVICE_PREMISE_WORDS = ("корпус", "подъезд", "очеред", "секц", "итог", "дом")

CONSTRUCTION_QUERY_RE = re.compile(r"\b\d+-\d+-\d+\b")
PREMISE_PAIR_QUERY_RE = re.compile(
    r"\b(?:кв|к|комм|коммерция|помещение|пом)?\s*(\d+)\s*/\s*(?:к|корпус)?\s*(\d+)\b",
    re.IGNORECASE,
)
PREMISE_QUERY_RE = re.compile(r"\b(кв|квартира|к|комм|коммерция|помещение|пом)\D{0,12}(\d+)\b", re.IGNORECASE)
PREMISE_SUFFIX_QUERY_RE = re.compile(r"\b(\d+)\s*(?:к|кв|комм)\b", re.IGNORECASE)
TYPED_PREMISE_QUERY_RE = re.compile(
    r"\b(кл|кладовка|кладовая|п|парковка|паркинг|машиноместо)\.?\s*(\d*)\b",
    re.IGNORECASE,
)
PREMISE_SEARCH_MODES = {
    "premise_range",
    "construction_number",
    "commercial_pair",
    "premise_number",
    "premise_number_or_building",
    "premise_type",
    "typed_premise_number",
}
LEADING_MULTI_PREMISE_RE = re.compile(
    r"""
    ^\s*
    (
        \d+-\d+-\d+
        |
        \d+\s*[-–—]\s*\d+(?![\d/-])
        |
        (?:кв|к|комм|коммерция|помещение|пом)?\s*\d+\s*/\s*(?:к|корпус)?\s*\d+
        |
        (?:кв|квартира|к|комм|коммерция|помещение|пом)\D{0,12}\d+
        |
        (?:кл|кладовка|кладовая|п|парковка|паркинг|машиноместо)\.?(?=\s*\d|$)\s*\d*
        |
        \d+\s*(?:к|кв|комм)
        |
        \d+
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)


def detect_search_mode(query: str | None) -> tuple[str, str]:
    """Возвращает режим поиска: по номеру помещения или обычный текстовый поиск."""
    text = str(query or "").strip()
    if not text:
        return "text", ""
    range_match = re.fullmatch(r"(\d{1,9})\s*[-–—]\s*(\d{1,9})", text)
    if range_match:
        low, high = sorted(map(int, range_match.groups()))
        return "premise_range", f"{low}|{high}"
    normalized = normalize_text(text).replace("ё", "е")
    if CONSTRUCTION_QUERY_RE.fullmatch(normalized):
        return "construction_number", normalized
    match = PREMISE_PAIR_QUERY_RE.search(normalized)
    if match:
        return "commercial_pair", f"{match.group(1)}|{match.group(2)}"
    if text.isdigit():
        return "premise_number", text
    match = TYPED_PREMISE_QUERY_RE.fullmatch(normalized)
    if match:
        prefix, number = match.group(1), match.group(2)
        premise_type = "parking" if prefix in {"п", "парковка", "паркинг", "машиноместо"} else "storeroom"
        if number:
            return "typed_premise_number", f"{premise_type}|{number}"
        return "premise_type", premise_type
    match = PREMISE_QUERY_RE.search(normalized)
    if match:
        prefix, number = match.group(1), match.group(2)
        if prefix == "к":
            return "premise_number_or_building", number
        return "premise_number", number
    match = PREMISE_SUFFIX_QUERY_RE.search(normalized)
    if match:
        return "premise_number", match.group(1)
    return "text", text


def parse_multi_premise_search(query: str | None) -> tuple[list[tuple[str, str]], str]:
    text = str(query or "").strip()
    if not text:
        return [], ""
    selectors: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    cursor = 0
    while cursor < len(text):
        separator_match = re.match(r"\s*(?:[;,]\s*)?", text[cursor:])
        if separator_match:
            cursor += separator_match.end()
        if cursor >= len(text):
            break
        match = LEADING_MULTI_PREMISE_RE.match(text[cursor:])
        if not match:
            break
        part = match.group(1).strip()
        mode, value = detect_search_mode(part)
        if mode not in PREMISE_SEARCH_MODES or not str(value or "").strip():
            break
        selector = (mode, str(value).strip())
        if selector not in seen:
            seen.add(selector)
            selectors.append(selector)
        cursor += match.end()
    if not selectors:
        return [], text
    return selectors, text[cursor:].strip(" \t,;")


def get_multi_param_values(params, key: str) -> list[str]:
    values: list[object] = []
    if hasattr(params, "getlist"):
        try:
            values = list(params.getlist(key))
        except TypeError:
            values = []
    if not values:
        raw = params.get(key) if hasattr(params, "get") else None
        if isinstance(raw, (list, tuple, set)):
            values = list(raw)
        elif raw not in {None, ""}:
            values = [raw]
    result: list[str] = []
    for value in values:
        cleaned = str(value or "").strip()
        if not cleaned:
            continue
        result.extend([part.strip() for part in cleaned.split(",") if part.strip()])
    return result


def premise_matches_selector(apartment: Apartment | None, selector: tuple[str, str]) -> bool:
    mode, value = selector
    return premise_matches_search(apartment, mode, value)


def premise_selector_value(selector: tuple[str, str]) -> str:
    mode, value = selector
    if mode == "premise_range":
        return str(value).replace("|", "-")
    if mode == "commercial_pair":
        number, _, building = str(value).partition("|")
        return f"{number}/{building}".strip("/")
    return str(value or "").strip()


def premise_selector_clause(selector: tuple[str, str]):
    mode, value = selector
    if mode == "premise_range":
        low, high = map(int, value.split("|"))
        number = func.trim(Apartment.apartment_number)
        number = case(
            (Apartment.premise_type == "storeroom", func.replace(func.replace(number, "КЛ", ""), "кл", "")),
            (Apartment.premise_type == "parking", func.replace(func.replace(number, "П", ""), "п", "")),
            else_=number,
        )
        number = func.trim(number)
        remainder = number
        for digit in "0123456789":
            remainder = func.replace(remainder, digit, "")
        return and_(number != "", remainder == "", cast(number, Integer).between(low, high))

    if mode == "commercial_pair":
        number, _, building = str(value).partition("|")
        return and_(
            Apartment.premise_type == "commercial",
            Apartment.apartment_number == number,
            Apartment.building == building,
        )
    if mode == "construction_number":
        return Apartment.construction_number == value
    if mode == "premise_number_or_building":
        return or_(
            Apartment.apartment_number == value,
            and_(Apartment.premise_type == "commercial", Apartment.building == value),
        )
    if mode == "premise_type":
        return Apartment.premise_type == value
    if mode == "typed_premise_number":
        premise_type, _, number = str(value).partition("|")
        if premise_type == "storeroom":
            normalized_number = normalize_storeroom_number(number)
        elif premise_type == "parking":
            normalized_number = normalize_parking_number(number)
        else:
            normalized_number = normalize_number_cell(number)
        return and_(
            Apartment.premise_type == premise_type,
            or_(
                Apartment.apartment_number == normalized_number,
                Apartment.construction_number == normalized_number,
                Apartment.contract_number == normalize_number_cell(number),
            ),
        )
    if mode == "premise_number":
        return Apartment.apartment_number == value
    return None


def premise_matches_search(apartment: Apartment | None, mode: str, value: str | None) -> bool:
    if not apartment or not value:
        return False
    value = str(value).strip()
    if mode == "premise_range":
        low, high = map(int, value.split("|"))
        number = str(apartment.apartment_number or "").strip()
        if apartment.premise_type == "storeroom":
            number = re.sub(r"^кл", "", number, flags=re.I).strip()
        elif apartment.premise_type == "parking":
            number = re.sub(r"^п", "", number, flags=re.I).strip()
        return bool(re.fullmatch(r"[0-9]+", number)) and low <= int(number) <= high
    if mode == "commercial_pair":
        number, _, building = value.partition("|")
        return (
            (apartment.premise_type or "apartment") == "commercial"
            and str(apartment.apartment_number or "").strip() == number
            and str(apartment.building or "").strip() == building
        )
    if mode == "construction_number":
        return str(apartment.construction_number or "").strip() == value
    if mode == "premise_number_or_building":
        if str(apartment.apartment_number or "").strip() == value:
            return True
        return (apartment.premise_type or "apartment") == "commercial" and str(apartment.building or "").strip() == value
    if mode == "premise_type":
        return (apartment.premise_type or "apartment") == value
    if mode == "typed_premise_number":
        premise_type, _, number = value.partition("|")
        if (apartment.premise_type or "apartment") != premise_type:
            return False
        if premise_type == "storeroom":
            normalized_number = normalize_storeroom_number(number)
        elif premise_type == "parking":
            normalized_number = normalize_parking_number(number)
        else:
            normalized_number = normalize_number_cell(number)
        plain_number = normalize_number_cell(number) or number
        values = {
            str(apartment.apartment_number or "").strip(),
            str(apartment.construction_number or "").strip(),
            str(apartment.contract_number or "").strip(),
        }
        return normalized_number in values or plain_number in values
    return premise_matches_number(apartment, value)


def premise_matches_number(apartment: Apartment | None, number: str | None) -> bool:
    number = str(number or "").strip()
    if not apartment or not number:
        return False
    values = [
        str(apartment.apartment_number or "").strip(),
    ]
    for value in values:
        if not value:
            continue
        if value == number:
            return True
    return False


def text_search_variants(search_value: str) -> list[str]:
    value = str(search_value or "").strip()
    variants = {
        value,
        value.lower(),
        value.upper(),
        value.capitalize(),
    }
    return [variant for variant in variants if variant]


def text_field_search_clause(field, search_value: str):
    return or_(*(field.ilike(f"%{variant}%") for variant in text_search_variants(search_value)))


def task_row_text_search_clause(search_value: str):
    empty_description = or_(Task.description.is_(None), Task.description == "")
    return or_(
        text_field_search_clause(Task.description, search_value),
        text_field_search_clause(Task.title, search_value),
        and_(empty_description, text_field_search_clause(Task.source_cell_value, search_value)),
        text_field_search_clause(WorkPoint.point_number, search_value),
        text_field_search_clause(WorkPoint.short_name, search_value),
        text_field_search_clause(WorkPoint.original_column_name, search_value),
        text_field_search_clause(User.full_name, search_value),
        text_field_search_clause(User.username, search_value),
    )


@dataclass
class SyncResult:
    created_count: int = 0
    updated_count: int = 0
    missing_count: int = 0
    seen_uids: set[str] | None = None

    def as_dict(self):
        return {
            "created_count": self.created_count,
            "updated_count": self.updated_count,
            "missing_count": self.missing_count,
        }


def get_setting(key: str, default: str | None = None) -> str | None:
    setting = AppSetting.query.filter_by(key=key).first()
    return setting.value if setting else default


def set_setting(key: str, value: str | None) -> None:
    setting = AppSetting.query.filter_by(key=key).first()
    if setting is None:
        setting = AppSetting(key=key, value=value)
        db.session.add(setting)
    else:
        setting.value = value


def get_or_create_project(name: str = "100 Квартал 7 очередь") -> Project:
    project = Project.query.filter_by(name=name).first()
    if project is None:
        project = Project(name=name, description="Создано автоматически при первой синхронизации")
        db.session.add(project)
        db.session.flush()
    return project


def normalize_header_row(row: list[Any]) -> list[str]:
    return [str(cell or "").strip() for cell in row]


def merge_header_rows(upper: list[Any], lower: list[Any]) -> list[str]:
    upper_norm = normalize_header_row(upper)
    lower_norm = normalize_header_row(lower)
    size = max(len(upper_norm), len(lower_norm))
    merged: list[str] = []
    for idx in range(size):
        up = upper_norm[idx] if idx < len(upper_norm) else ""
        lo = lower_norm[idx] if idx < len(lower_norm) else ""
        merged.append(lo if lo else up)
    return merged


def is_index_number_row(row: list[Any]) -> bool:
    non_empty = [str(c).strip() for c in row if str(c or "").strip()]
    if len(non_empty) < 6:
        return False
    numeric = 0
    for v in non_empty:
        s = v.replace(".", "").replace(",", "")
        if s.isdigit():
            numeric += 1
    return numeric / max(len(non_empty), 1) >= 0.7


def find_header_row(rows: list[list[Any]]) -> int:
    best_index = 0
    best_score = -1
    for idx, row in enumerate(rows[:30]):
        normalized = [normalize_text(c) for c in row]
        score = 0
        if is_index_number_row(row):
            score -= 5
        for aliases in APARTMENT_HEADERS_RU.values():
            if any(any(alias in cell for alias in aliases) for cell in normalized):
                score += 1
        if any("пункт" in cell or "пункт" in cell or cell.strip().isdigit() for cell in normalized):
            score += 2
        work_point_hits = 0
        for col_idx, cell in enumerate(row):
            if is_work_point_header(str(cell or ""), col_idx):
                work_point_hits += 1
        score += min(work_point_hits, 12)
        if idx + 1 < len(rows) and is_index_number_row(rows[idx + 1]):
            score += 10
        if idx + 1 < len(rows):
            indexed_hits = sum(
                1
                for col_idx, raw in enumerate(rows[idx + 1])
                if _indexed_visible_point_number(
                    raw,
                    str(row[col_idx] or "") if col_idx < len(row) else "",
                )
            )
            if indexed_hits:
                score += min(indexed_hits, 15) * 2
                if indexed_hits >= 5:
                    score += 8
        if score > best_score:
            best_score = score
            best_index = idx
    return best_index


def _header_matches_base_field(field: str, header: str) -> bool:
    if not header:
        return False
    if field == "remark_deadline_date":
        return header == "срок устранения замечаний по апп"
    if field == "app_signed_date":
        return header == "апп" or "дата подписания апп" in header
    return any(alias in header for alias in APARTMENT_HEADERS_RU.get(field, ()))


def map_base_columns(headers: list[str], anchor_before_col: int | None = None) -> dict[str, int]:
    mapping: dict[str, int] = {}
    normalized_headers = [normalize_text(h) for h in headers]
    indexes = range(len(normalized_headers))
    if anchor_before_col is not None:
        indexes = range(max(anchor_before_col, 0))
    # Когда слева от основной таблицы добавили вспомогательный блок с похожими
    # заголовками, нужны колонки именно того блока, который стоит перед пунктами.
    # Поэтому при привязке к первому пункту идём справа налево.
    search_indexes = list(indexes)
    if anchor_before_col is not None:
        search_indexes.reverse()

    for field, aliases in APARTMENT_HEADERS_RU.items():
        for idx in search_indexes:
            header = normalized_headers[idx]
            if _header_matches_base_field(field, header):
                mapping[field] = idx
                break
    return mapping


def _indexed_visible_point_number(raw: Any, header: str | None = None) -> str | None:
    point_number = None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        point_number = str(int(raw)) if float(raw).is_integer() else str(raw)
    else:
        value = str(raw or "").strip()
        if value.replace(",", ".").replace(" ", "").endswith(".0"):
            value = value.replace(",", ".").replace(" ", "")
        value_norm = value.replace(".", "").replace(",", "")
        if value_norm.isdigit():
            point_number = value.split(".", 1)[0]
    if point_number:
        from app.services.remark_catalog import point_keys
        named = point_keys(header)
        if len(named) == 1:
            return named[0]
    if point_number and point_number.isdigit() and (
        is_visible_work_point_number(point_number) or is_dop_agreement_header(header)
    ):
        return point_number
    return None


def is_work_point_header(header: str, index: int) -> bool:
    from app.work_points import is_retired_point_label
    if is_retired_point_label(header):
        return False
    h = normalize_text(header)
    if not h:
        return False
    if is_dop_agreement_header(h):
        return True
    if any(part in h for part in (IGNORED_POINT_HEADER_PARTS_RU + IGNORED_POINT_HEADER_PARTS)):
        return False
    from app.services.remark_catalog import point_keys
    if point_keys(header):
        return True
    point = extract_point_number(h, None)
    if point.isdigit() and int(point) >= 1:
        return True
    # В таблицах пункт может быть назван просто "10" или "10. Стены".
    if h.split(" ", 1)[0].replace(".", "").isdigit():
        return True
    return False


def map_work_point_columns(headers: list[str], base_mapping: dict[str, int]) -> dict[int, str]:
    base_indexes = set(base_mapping.values())
    points: dict[int, str] = {}
    for idx, header in enumerate(headers):
        if idx in base_indexes:
            continue
        if is_work_point_header(header, idx):
            point_number = extract_point_number(header, idx + 1)
            if is_visible_work_point_number(point_number) or is_dop_agreement_header(header):
                points[idx] = header
    return points


def _point_column_groups(point_columns: dict[int, str]) -> list[dict[int, str]]:
    if not point_columns:
        return []
    groups: list[dict[int, str]] = []
    current: dict[int, str] = {}
    previous_idx: int | None = None
    previous_point_number: int | None = None
    for idx in sorted(point_columns):
        raw_point_number = extract_point_number(point_columns[idx], idx + 1)
        point_number = int(raw_point_number) if str(raw_point_number).isdigit() else None
        should_split = False
        if previous_idx is not None and idx - previous_idx > 2:
            should_split = True
        elif previous_point_number is not None and point_number is not None and point_number <= previous_point_number:
            # When two remark tables stand close to each other, the visible point
            # numbering usually starts over from 10 in the second table. Treat
            # that reset as a boundary even if there is no wide empty gap.
            should_split = True
        if should_split:
            if current:
                groups.append(current)
            current = {}
        current[idx] = point_columns[idx]
        previous_idx = idx
        previous_point_number = point_number
    if current:
        groups.append(current)
    return groups


def _point_group_score(headers: list[str], group: dict[int, str]) -> tuple[int, int, int, int]:
    if not group:
        return (-10_000, 0, 0, 0)
    first_col = min(group)
    anchored_mapping = map_base_columns(headers, anchor_before_col=first_col)
    identity_hits = int(anchored_mapping.get("apartment_number") is not None) + int(anchored_mapping.get("construction_number") is not None)
    base_hits = sum(1 for value in anchored_mapping.values() if value is not None)
    point_numbers = {
        extract_point_number(header, idx + 1)
        for idx, header in group.items()
        if is_visible_work_point_number(extract_point_number(header, idx + 1))
    }
    main_hits = len(point_numbers & MAIN_WORK_POINT_NUMBERS)
    dop_hits = len(point_numbers & DOP_AGREEMENT_POINT_NUMBERS) + sum(
        1 for header in group.values() if is_dop_agreement_header(header)
    )
    # The real remarks table has the apartment identity columns immediately before
    # a long run of visible work points. A small auxiliary table on the left may
    # have similar labels, so prefer the richest run with a valid identity anchor.
    score = main_hits * 12 + dop_hits * 5 + len(group) * 2 + identity_hits * 30 + base_hits
    if identity_hits == 0:
        score -= 40
    return (score, main_hits, identity_hits, -first_col)


def select_primary_work_point_columns(headers: list[str], point_columns: dict[int, str]) -> dict[int, str]:
    groups = _point_column_groups(point_columns)
    if len(groups) <= 1:
        return point_columns
    primary = dict(max(groups, key=lambda group: _point_group_score(headers, group)))
    for idx, header in point_columns.items():
        if is_dop_agreement_header(header):
            primary[idx] = header
    return dict(sorted(primary.items()))


def parse_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ["%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%y"]:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


INSPECTION_SCHEDULE_PREFIX = "__inspection_schedule__:"


def _parse_inspection_schedule_value(value) -> date | datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0)
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d.%m.%y",
        "%d/%m/%Y",
    ):
        try:
            parsed = datetime.strptime(text, fmt)
            if "%H" in fmt:
                return parsed.replace(microsecond=0)
            return parsed.date()
        except ValueError:
            continue
    return parse_date(text)


def _parse_import_inspection_dates(value) -> list[date | datetime]:
    parsed = _parse_inspection_schedule_value(value)
    if parsed is not None:
        return [parsed]
    if not isinstance(value, str):
        return []
    # The combined inspection column may contain several dates and times.
    pattern = r"(?<!\d)(\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))(?!\d)(?:[ \t]+(?:в[ \t]+)?(\d{1,2}[:.]\d{2})(?![.\d]))?"
    dates = {}
    for match in re.finditer(pattern, value, re.IGNORECASE):
        day, time = match.groups()
        parsed = _parse_inspection_schedule_value(f"{day} {time.replace('.', ':')}" if time else day)
        if parsed is not None:
            dates.setdefault(parsed.date() if isinstance(parsed, datetime) else parsed, parsed)
    return [dates[day] for day in sorted(dates)]


def _inspection_schedule_marker(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return f"{INSPECTION_SCHEDULE_PREFIX}{value.replace(microsecond=0).isoformat(timespec='seconds')}"
    return None


def _is_inspection_schedule_marker(value: str | None) -> bool:
    return str(value or "").strip().startswith(INSPECTION_SCHEDULE_PREFIX)


def _discard_pending_inspection_schedule_conflicts(apartment: Apartment) -> None:
    """Remove obsolete conflicts that tried to replace a human comment with a schedule marker."""
    conflicts = SyncConflict.query.filter(
        SyncConflict.status == "pending",
        SyncConflict.target_type == "apartment",
        SyncConflict.apartment_id == apartment.id,
        SyncConflict.field_name == "inspection_note",
        SyncConflict.new_value.like(f"{INSPECTION_SCHEDULE_PREFIX}%"),
    ).all()
    for conflict in conflicts:
        db.session.delete(conflict)


def is_visible_work_point_number(point_number: str | int | None) -> bool:
    if point_number is None:
        return False
    return str(point_number).strip() in VISIBLE_WORK_POINT_NUMBERS


def dop_agreement_work_point_clause():
    """SQL filter for addendum-material points, including shifted named columns."""
    def field_has_all(field, *parts):
        # Nullable metadata is normal for imported work points. SQL ``LIKE``
        # against NULL produces UNKNOWN, which also made the negated
        # non-addendum filter UNKNOWN and silently removed ordinary tasks.
        text_field = func.coalesce(field, "")
        return and_(*(text_field.like(f"%{part}%") for part in parts))

    return or_(
        WorkPoint.point_number.in_(DOP_AGREEMENT_POINT_NUMBERS),
        field_has_all(WorkPoint.original_column_name, "Отступ", "ТМЦ"),
        field_has_all(WorkPoint.original_column_name, "отступ", "тмц"),
        field_has_all(WorkPoint.short_name, "Отступ", "ТМЦ"),
        field_has_all(WorkPoint.short_name, "отступ", "тмц"),
        field_has_all(WorkPoint.description, "Отступ", "ТМЦ"),
        field_has_all(WorkPoint.description, "отступ", "тмц"),
        field_has_all(WorkPoint.original_column_name, "Доп", "Соглаш"),
        field_has_all(WorkPoint.original_column_name, "доп", "соглаш"),
        field_has_all(WorkPoint.short_name, "Доп", "Соглаш"),
        field_has_all(WorkPoint.short_name, "доп", "соглаш"),
        field_has_all(WorkPoint.description, "Доп", "Соглаш"),
        field_has_all(WorkPoint.description, "доп", "соглаш"),
    )


def non_dop_agreement_work_point_clause():
    return ~dop_agreement_work_point_clause()


def normalize_finishing_type(value: Any) -> str | None:
    """Return only a real finishing type, not dates/numbers from shifted rows."""
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, date)):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None

    text = str(value).strip()
    if not text:
        return None
    if parse_date(text):
        return None
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
        return None
    except ValueError:
        pass
    return text


def fallback_finishing_type(project: Project, apartment_number: str | None, exclude_apartment_id: int | None = None) -> str | None:
    """Use an already known finishing type for duplicate apartment numbers when the row has no type."""
    if not apartment_number:
        return None
    query = Apartment.query.filter(
        Apartment.project_id == project.id,
        Apartment.apartment_number == apartment_number,
        Apartment.finishing_type.isnot(None),
        Apartment.finishing_type != "",
    )
    if exclude_apartment_id:
        query = query.filter(Apartment.id != exclude_apartment_id)
    existing = query.order_by(Apartment.id.asc()).first()
    return existing.finishing_type if existing else None


def value_at(row: list[Any], index: int | None) -> Any:
    if index is None or index >= len(row):
        return None
    return row[index]


def normalize_number_cell(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value).strip()
    text = str(value).strip()
    decimal_integer = re.fullmatch(r"(\d+)\.0+", text)
    if decimal_integer:
        return decimal_integer.group(1)
    return text or None


def normalize_apartment_number_cell(value: Any) -> str | None:
    """Normalize an apartment number while discarding a parenthesized alias.

    Some source tables contain values such as ``10 (11)`` where the first
    number is the apartment number and the value in parentheses is an old or
    secondary number. Construction numbers are intentionally not processed by
    this helper.
    """
    text = normalize_number_cell(value)
    if not text:
        return None
    match = re.fullmatch(r"\s*(\d+)\s*\([^)]*\)\s*", text)
    return match.group(1) if match else text


def is_service_premise_text(value: str | None) -> bool:
    text = normalize_text(value or "").replace("ё", "е")
    return bool(text) and any(word in text for word in SERVICE_PREMISE_WORDS)


def looks_like_apartment_identifier(value: str | None) -> bool:
    text = normalize_number_cell(value)
    if not text:
        return False
    if len(text) > 24:
        return False
    if sum(1 for part in text.split() if part) > 2:
        return False
    if any(ch in text for ch in ".,:;!?"):
        return False
    if not any(ch.isdigit() for ch in text):
        return False
    if sum(1 for ch in text if ch.isalpha()) > 4:
        return False
    if not all(ch.isalnum() or ch in {" ", "-", "/", "\\", "(", ")"} for ch in text):
        return False
    normalized = normalize_text(text).replace("С‘", "Рµ")
    return not any(word in normalized for word in SERVICE_PREMISE_WORDS)


def normalize_commercial_number(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = normalize_text(text).replace("ё", "е")
    normalized = re.sub(r"^коммерци[яи]\s*", "", normalized).strip()
    return normalized or text


def normalize_storeroom_number(value: str | None) -> str | None:
    text = normalize_number_cell(value)
    if not text:
        return None
    if re.match(r"^кл\s*\d+", text, flags=re.IGNORECASE):
        number = re.sub(r"^кл\s*", "", text, flags=re.IGNORECASE).strip()
        number = normalize_number_cell(number) or number
        return f"КЛ{number}" if number else text
    return f"КЛ{text}"


def normalize_parking_number(value: str | None) -> str | None:
    text = normalize_number_cell(value)
    if not text:
        return None
    if re.match(r"^п\s*\d+", text, flags=re.IGNORECASE):
        number = re.sub(r"^п\s*", "", text, flags=re.IGNORECASE).strip()
        number = normalize_number_cell(number) or number
        return f"П{number}" if number else text
    return f"П{text}"


def contract_number_from_premise_identity(*values: str | None) -> str | None:
    fallback_number: str | None = None
    for value in values:
        text = normalize_number_cell(value)
        if not text:
            continue
        match = re.search(r"\(([^()]+)\)", text)
        if match:
            number = match.group(1).strip()
            if number:
                return number
        if text.count("/") == 1:
            right_part = text.rsplit("/", 1)[1].strip()
            if right_part:
                return right_part
        if fallback_number is None:
            fallback_number = text
    return fallback_number


def apartment_number_from_construction(construction_number: str | None) -> str | None:
    if not construction_number:
        return None
    text = str(construction_number).strip()
    # Typical format: "1-2-6" where the last segment is the apartment number.
    last = text.split("-")[-1].strip()
    return last if last.isdigit() else None


def is_auto_done_remark(remark_text: str) -> bool:
    text = (remark_text or "").strip()
    if not text:
        return False
    if text.startswith("-"):
        return True
    lowered = text.lower()
    return ("автлп" in lowered) and ("(лб" in lowered or " лб)" in lowered)


def detect_status_marker(remark_text: str) -> str | None:
    lowered = (remark_text or "").lower()
    if "(чистовики)" in lowered:
        return STATUS_FINISHERS
    if "(подрядчик)" in lowered or "(подрядчики)" in lowered:
        return STATUS_CONTRACTOR
    if "(лб)" in lowered or is_auto_done_remark(remark_text):
        return STATUS_DONE
    return None


def has_completed_source_marker(task: Task) -> bool:
    """Return True when legacy source text visually marks a task as completed."""
    values = (
        task.description,
        task.source_cell_value,
    )
    return any(
        detect_status_marker(str(value or "")) == STATUS_DONE
        or is_fully_quoted_remark_text(value)
        for value in values
        if str(value or "").strip()
    )


def repair_completed_source_marker_statuses(
    *,
    project_id: int | None = None,
    task_ids: Iterable[int] | None = None,
) -> int:
    """Normalize old rows where completed source text was saved as not done."""
    query = Task.query.filter(
        Task.status.notin_(DONE_STATUSES),
        Task.is_done.is_(False),
        Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False),
    )
    if project_id is not None:
        query = query.filter(Task.project_id == project_id)
    if task_ids is not None:
        ids = [int(task_id) for task_id in task_ids if task_id]
        if not ids:
            return 0
        query = query.filter(Task.id.in_(ids))

    changed = 0
    for task in query.yield_per(200):
        if not has_completed_source_marker(task):
            continue
        change_task_status(task, STATUS_DONE, commit=False)
        changed += 1
    if changed:
        db.session.commit()
    return changed


def _pending_text_sync_conflict(task_id: int) -> SyncConflict | None:
    return (
        SyncConflict.query.filter(
            SyncConflict.task_id == task_id,
            SyncConflict.status == "pending",
            SyncConflict.target_type == "task",
            or_(
                SyncConflict.field_name.is_(None),
                SyncConflict.field_name.in_(("source_cell_value", "description")),
            ),
        )
        .order_by(SyncConflict.id.desc())
        .first()
    )


def _source_cell_tasks_query(project_id: int, sheet_name: str, row_index: int, column_index: int):
    return (
        Task.query.filter_by(
            project_id=project_id,
            source_sheet_name=sheet_name,
            source_row_index=row_index,
            source_column_index=column_index,
        )
        .filter(Task.is_archived.is_(False))
        .order_by(Task.id.asc())
    )


def _source_cell_tasks_match_fragments(tasks: list[Task], remarks: list[str]) -> bool:
    if len(tasks) != len(remarks):
        return False
    return all(
        normalize_text(task.description or task.source_cell_value) == normalize_text(remark)
        for task, remark in zip(tasks, remarks)
    )


def _compact_source_cell_compare_text(value: str) -> str:
    return re.sub(r"\s+", "", normalize_text(value))


def _source_cell_tasks_join_to_cell(tasks: list[Task], source_cell_value: str) -> bool:
    joined = " ".join(
        str(task.description or "").strip()
        for task in tasks
        if str(task.description or "").strip()
    )
    return bool(joined) and (
        normalize_text(joined) == normalize_text(source_cell_value)
        or _compact_source_cell_compare_text(joined) == _compact_source_cell_compare_text(source_cell_value)
    )


def _task_has_merge_protected_state(task: Task) -> bool:
    material_writeoffs = getattr(task, "material_writeoffs", None)
    has_material_writeoffs = bool(material_writeoffs.count()) if material_writeoffs is not None else False
    return bool(
        task.manually_edited
        or task.responsible_id
        or task.comment
        or task.comments
        or task.glass_measurement
        or has_material_writeoffs
    )


def _clear_obsolete_source_cell_conflicts(
    project_id: int,
    sheet_name: str,
    row_index: int,
    column_index: int,
    source_cell_value: str,
    source_hash: str,
    *,
    delete_all: bool = False,
) -> None:
    conflicts = (
        SyncConflict.query.join(Task, SyncConflict.task_id == Task.id)
        .filter(
            Task.project_id == project_id,
            SyncConflict.status == "pending",
            SyncConflict.target_type == "task",
            SyncConflict.source_type == "excel",
            SyncConflict.sheet_name == sheet_name,
            SyncConflict.row_index == row_index,
            SyncConflict.column_index == column_index,
            or_(
                SyncConflict.field_name.is_(None),
                SyncConflict.field_name.in_(("source_cell_value", "description")),
            ),
        )
        .all()
    )
    for conflict in conflicts:
        conflict_new_hash = conflict.new_hash or cell_hash(conflict.new_value or "")
        if (
            delete_all
            or conflict_new_hash == source_hash
            or normalize_text(conflict.new_value) == normalize_text(source_cell_value)
        ):
            db.session.delete(conflict)


def _adopt_excel_source_cell_for_split_tasks(
    tasks: list[Task],
    source_cell_value: str,
    source_hash: str,
) -> None:
    for task in tasks:
        task.source_cell_value = source_cell_value
        task.source_hash = source_hash


def _consolidate_source_cell_tasks(
    tasks: list[Task],
    remarks: list[str],
    source_cell_value: str,
    source_hash: str,
    sync_time: datetime,
) -> bool:
    """Merge rows that were only created by an older, too-aggressive split rule."""
    if not tasks or not remarks or len(tasks) <= len(remarks):
        return False
    extras = tasks[len(remarks):]
    if any(_task_has_merge_protected_state(task) for task in extras):
        return False

    for task, remark in zip(tasks, remarks):
        task.description = remark
        task.source_cell_value = source_cell_value
        task.source_hash = source_hash
        task.is_archived = False
        task.is_missing_in_latest_sync = False
        task.last_seen_at = sync_time

    for task in extras:
        task.is_archived = True
        task.is_missing_in_latest_sync = False
        task.source_cell_value = source_cell_value
        task.source_hash = source_hash
        task.last_seen_at = sync_time
    return True


def is_non_white_finishing(finishing_type: str | None) -> bool:
    text = normalize_text(finishing_type or "").replace("ё", "е")
    return bool(text) and text != "белая"


def should_auto_finishers(apartment: Apartment, work_point: WorkPoint) -> bool:
    # Auto-marking finishers for clean-finish apartments is disabled by product rules.
    return False



def is_unsold_owner_name(owner_name: str | None) -> bool:
    text = normalize_text(owner_name or "").replace("ё", "е")
    return bool(text) and any(marker in text for marker in UNSOLD_OWNER_MARKERS)


def is_apartment_unsold(apartment: Apartment | Any) -> bool:
    owner_name = str(getattr(apartment, "owner_name", None) or "").strip()
    if is_unsold_owner_name(owner_name):
        return True
    # Если у квартиры указан реальный собственник, она не должна попадать в
    # «не продано» даже при старой/случайной оранжевой отметке из импорта.
    return bool(getattr(apartment, "is_unsold", False)) and not owner_name


def normalize_building_marker(value: Any) -> str | None:
    text = normalize_text(value or "").replace("ё", "е")
    if not text or "корпус" not in text:
        return None
    import re
    match = re.search(r"(\d+)", text)
    return match.group(1) if match else text


def _has_app_marker(value: Any) -> bool:
    text = normalize_text(value or "").replace("ё", "е")
    return "апп" in text


def is_premise_section_marker(row: list[Any]) -> str | None:
    values = [normalize_text(value) for value in row if str(value or "").strip()]
    if not values:
        return None
    first = values[0]
    if first == "коммерция" and len(values) <= 2:
        return "commercial"
    if first in {"квартиры", "квартира"} and len(values) <= 2:
        return "apartment"
    if first in {"кладовки", "кладовка", "кладовые", "кладовая"} and len(values) <= 2:
        return "storeroom"
    if normalize_premise_heading(first) in {"паркинг", "парковки", "парковка", "машиноместа", "машиноместо"} and len(values) <= 2:
        return "parking"
    return None


def apply_app_deadline_logic(apartment: Apartment, raw_value: Any) -> None:
    """Единый импорт срока из колонки «Срок устранения замечаний  по АПП».

    Работает и для квартир, и для коммерций: если в колонке дата — это срок,
    если «без замечаний»/пусто — на сайте показываем «Нет срока».
    """
    text = str(raw_value or "").strip()
    lowered = normalize_text(text).replace("ё", "е")
    parsed_date = parse_date(raw_value)

    apartment.app_deadline_raw = text or None

    if "без замечаний" in lowered:
        apartment.is_app_mode = True
        apartment.app_deadline_date = None
        apartment.remark_deadline_date = None
        apartment.app_deadline_status = APP_DEADLINE_NO_REMARKS
        apartment.avr_status = AVR_STATUS_SIGNED
        apartment.avr_signed_date = apartment.avr_signed_date or apartment.deadline_date or date.today()
        return

    if parsed_date:
        apartment.is_app_mode = True
        apartment.app_deadline_date = parsed_date
        apartment.remark_deadline_date = parsed_date
        apartment.app_deadline_status = APP_DEADLINE_NORMAL
        if apartment.avr_status != AVR_STATUS_SIGNED:
            apartment.avr_status = AVR_STATUS_NEEDED
        return

    apartment.app_deadline_date = None
    apartment.remark_deadline_date = None
    apartment.app_deadline_status = APP_DEADLINE_NORMAL

    if not text:
        if apartment.is_app_mode and apartment.avr_status not in {AVR_STATUS_NEEDED, AVR_STATUS_SIGNED}:
            apartment.avr_status = AVR_STATUS_NEEDED
        return

    # Любой другой текст сохраняем как raw-значение, но не считаем датой.
    if apartment.is_app_mode and apartment.avr_status != AVR_STATUS_SIGNED:
        apartment.avr_status = AVR_STATUS_NEEDED


def _format_import_conflict_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value).strip()


def _import_values_equal(old_value: Any, new_value: Any) -> bool:
    return _format_import_conflict_value(old_value) == _format_import_conflict_value(new_value)


def _has_meaningful_import_value(value: Any) -> bool:
    return _format_import_conflict_value(value) != ""


def _queue_apartment_import_conflict(
    apartment: Apartment,
    field_name: str,
    old_value: Any,
    new_value: Any,
    sheet_name: str | None,
    row_index: int,
    column_index: int | None,
) -> bool:
    """Create a pending conflict for apartment-level Excel data.

    Старые SQLite-базы могли создать sync_conflicts.task_id как NOT NULL. Поэтому
    квартирную несостыковку привязываем к первой задаче помещения, если она есть.
    Для новых баз дополнительно пишем apartment_id/field_name, чтобы кнопка
    «Принять новое» могла обновить именно поле помещения.
    """
    if _import_values_equal(old_value, new_value):
        return False
    representative_task = (
        Task.query.filter(Task.apartment_id == apartment.id, Task.project_id == apartment.project_id)
        .order_by(Task.id.asc())
        .first()
    )
    if representative_task is None:
        return False
    old_text = _format_import_conflict_value(old_value)
    new_text = _format_import_conflict_value(new_value)
    old_hash = cell_hash(old_text)
    new_hash = cell_hash(new_text)
    existing = SyncConflict.query.filter_by(
        status="pending",
        target_type="apartment",
        apartment_id=apartment.id,
        field_name=field_name,
    ).first()
    if existing:
        existing.task_id = representative_task.id
        existing.old_value = old_text
        existing.new_value = new_text
        existing.old_hash = old_hash
        existing.new_hash = new_hash
        existing.sheet_name = sheet_name
        existing.row_index = row_index
        existing.column_index = column_index
        existing.cell_address = f"{column_letter(column_index)}{row_index}" if column_index else None
        existing.field_label = APARTMENT_IMPORT_CONFLICT_LABELS.get(field_name, field_name)
        return True
    db.session.add(
        SyncConflict(
            task_id=representative_task.id,
            apartment_id=apartment.id,
            target_type="apartment",
            field_name=field_name,
            field_label=APARTMENT_IMPORT_CONFLICT_LABELS.get(field_name, field_name),
            source_type="excel",
            sheet_name=sheet_name,
            row_index=row_index,
            column_index=column_index,
            cell_address=f"{column_letter(column_index)}{row_index}" if column_index else None,
            old_value=old_text,
            new_value=new_text,
            old_hash=old_hash,
            new_hash=new_hash,
        )
    )
    return True


def _set_apartment_import_field(
    apartment: Apartment,
    field_name: str,
    new_value: Any,
    *,
    sheet_name: str | None,
    row_index: int,
    column_index: int | None = None,
    conflict_on_change: bool = True,
) -> None:
    old_value = getattr(apartment, field_name, None)
    if _import_values_equal(old_value, new_value):
        return
    # Если поле уже было заполнено на сайте/прошлой загрузке — не затираем молча,
    # а отправляем в «Несостыковки». Пустые старые значения можно заполнить сразу.
    if conflict_on_change and _has_meaningful_import_value(old_value):
        queued = _queue_apartment_import_conflict(
            apartment,
            field_name,
            old_value,
            new_value,
            sheet_name,
            row_index,
            column_index,
        )
        if queued:
            return
    setattr(apartment, field_name, new_value)


def get_or_update_apartment(
    project: Project,
    row: list[Any],
    row_index: int,
    base_mapping: dict[str, int],
    fallback_apartment_number: str | None = None,
    premise_type: str = "apartment",
    sheet_name: str | None = None,
    building: str | None = None,
    is_unsold_by_color: bool = False,
) -> Apartment:
    construction_number = normalize_number_cell(value_at(row, base_mapping.get("construction_number")))
    raw_apartment_number = normalize_number_cell(value_at(row, base_mapping.get("apartment_number")))
    apartment_number = normalize_apartment_number_cell(raw_apartment_number)
    if apartment_number and apartment_number.startswith("="):
        apartment_number = None
    if premise_type == "commercial":
        apartment_number = normalize_commercial_number(apartment_number)
    if premise_type == "storeroom":
        apartment_number = normalize_storeroom_number(apartment_number or construction_number or fallback_apartment_number)
        construction_number = apartment_number
    if premise_type == "parking":
        apartment_number = normalize_parking_number(apartment_number or construction_number or fallback_apartment_number)
        construction_number = apartment_number
    apartment_number = apartment_number or apartment_number_from_construction(construction_number) or fallback_apartment_number
    sheet_part = normalize_text(sheet_name or "")
    building_part = normalize_text(building or "")
    if premise_type == "commercial":
        # Коммерции в разных корпусах имеют одинаковые номера, поэтому корпус входит в стабильный ключ.
        source_row_id = normalize_text(f"{project.id}|commercial|building-{building_part or 'unknown'}|{apartment_number or construction_number or f'row-{row_index}'}")
    elif construction_number:
        source_row_id = normalize_text(f"{project.id}|{construction_number}|{apartment_number or ''}")
    else:
        source_row_id = normalize_text(f"{project.id}|{premise_type}|{sheet_part}|row-{row_index}|{apartment_number or ''}")

    # Priority 1: exact source row identity from the latest sheet snapshot.
    apartment = Apartment.query.filter(
        Apartment.project_id == project.id,
        Apartment.source_row_id == source_row_id,
    ).first()
    # Priority 2: legacy matching by construction/apartment numbers.
    # Без строительного номера не матчим только по номеру квартиры: в Excel есть
    # повторяющиеся коммерческие помещения 1,2,3... и они начинают перетирать друг друга.
    if apartment is None and construction_number and premise_type != "commercial":
        query = Apartment.query.filter(Apartment.project_id == project.id)
        query = query.filter(Apartment.construction_number == construction_number)
        if apartment_number is None:
            query = query.filter(or_(Apartment.apartment_number.is_(None), Apartment.apartment_number == ""))
        else:
            query = query.filter(Apartment.apartment_number == apartment_number)
        apartment = query.first()
    # A previous import may have created the apartment before its construction
    # number was supplied. Reuse only an unambiguous apartment identity; never
    # match commercial/storeroom/parking numbers or overwrite another number.
    if apartment is None and construction_number and apartment_number and premise_type == "apartment":
        candidates = Apartment.query.filter(
            Apartment.project_id == project.id,
            Apartment.apartment_number == apartment_number,
            or_(Apartment.premise_type == "apartment", Apartment.premise_type.is_(None)),
            or_(Apartment.construction_number.is_(None), func.trim(Apartment.construction_number) == ""),
        )
        if building:
            candidates = candidates.filter(Apartment.building == building)
        matches = candidates.limit(2).all()
        if len(matches) == 1:
            apartment = matches[0]
    created_apartment = apartment is None
    if apartment is None:
        apartment = Apartment(
            project_id=project.id,
            apartment_number=apartment_number,
            construction_number=construction_number,
            source_row_id=source_row_id,
        )
        db.session.add(apartment)
        db.session.flush()

    def col_for(field: str) -> int | None:
        idx = base_mapping.get(field)
        return idx + 1 if idx is not None else None

    if construction_number:
        _set_apartment_import_field(
            apartment, "construction_number", construction_number,
            sheet_name=sheet_name, row_index=row_index,
            column_index=col_for("construction_number"),
            conflict_on_change=not created_apartment,
        )
    apartment.premise_type = premise_type or "apartment"
    apartment.building = building or apartment.building
    contract_number = normalize_number_cell(apartment.contract_number)
    contract_alias = re.fullmatch(r"\d+\s*\(\s*(\d+)\s*\)", raw_apartment_number or "")
    if premise_type == "apartment" and contract_alias and contract_number in {None, apartment_number}:
        apartment.contract_number = contract_alias.group(1)
    elif not contract_number:
        apartment.contract_number = normalize_number_cell(apartment_number) if apartment.premise_type == "commercial" else contract_number_from_premise_identity(apartment_number, construction_number)

    owner_name = str(value_at(row, base_mapping.get("owner_name")) or "").strip() or None
    owner_has_real_name = bool(owner_name and not is_unsold_owner_name(owner_name))
    owner_is_unsold = bool(is_unsold_owner_name(owner_name) or (is_unsold_by_color and not owner_has_real_name))
    # Непроданные квартиры в основной таблице статистики отмечаются оранжевой
    # заливкой в колонке «№ кв. проект». Это должен быть авторитетный признак,
    # иначе счётчик на дашборде может не обновиться из-за старых конфликтов импорта.
    _set_apartment_import_field(
        apartment,
        "is_unsold",
        owner_is_unsold,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("apartment_number") if is_unsold_by_color else col_for("owner_name"),
        conflict_on_change=False,
    )
    _set_apartment_import_field(
        apartment,
        "owner_name",
        "не продано" if owner_is_unsold else owner_name,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("owner_name"),
        conflict_on_change=False if owner_is_unsold else not created_apartment,
    )
    _set_apartment_import_field(
        apartment,
        "phone",
        str(value_at(row, base_mapping.get("phone")) or "").strip() or None,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("phone"),
        conflict_on_change=not created_apartment,
    )
    finishing_type = normalize_finishing_type(value_at(row, base_mapping.get("finishing_type")))
    next_finishing_type = finishing_type if premise_type == "commercial" else (finishing_type or fallback_finishing_type(project, apartment_number, apartment.id))
    _set_apartment_import_field(
        apartment,
        "finishing_type",
        next_finishing_type,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("finishing_type"),
        conflict_on_change=not created_apartment,
    )
    _set_apartment_import_field(
        apartment,
        "entrance",
        str(value_at(row, base_mapping.get("entrance")) or "").strip() or None,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("entrance"),
        conflict_on_change=not created_apartment,
    )
    _set_apartment_import_field(
        apartment,
        "floor",
        str(value_at(row, base_mapping.get("floor")) or "").strip() or None,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("floor"),
        conflict_on_change=not created_apartment,
    )
    raw_inspection_value = value_at(row, base_mapping.get("inspection_date"))
    inspection_dates = _parse_import_inspection_dates(raw_inspection_value)
    inspection_schedule = next(iter(inspection_dates), None)
    repeat_column = base_mapping.get("reinspection_date")
    if repeat_column == base_mapping.get("inspection_date"):
        repeat_column = None
    repeat_dates = _parse_import_inspection_dates(value_at(row, repeat_column))
    remaining_dates = dict.fromkeys(
        value.date() if isinstance(value, datetime) else value
        for value in [*inspection_dates[1:], *repeat_dates]
    )
    inspection_date = inspection_schedule.date() if isinstance(inspection_schedule, datetime) else inspection_schedule
    _set_apartment_import_field(
        apartment,
        "inspection_date",
        inspection_date,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("inspection_date"),
        conflict_on_change=not created_apartment,
    )
    remaining_dates.pop(inspection_date, None)
    reinspection_date = min(remaining_dates, default=None)
    _set_apartment_import_field(
        apartment,
        "reinspection_date",
        reinspection_date,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=repeat_column + 1 if repeat_column is not None else col_for("inspection_date"),
        conflict_on_change=not created_apartment,
    )

    if apartment.inspection_date == inspection_date and apartment.reinspection_date == reinspection_date:
        note_lines = (apartment.inspection_note or "").splitlines()
        if note_lines and _is_inspection_schedule_marker(note_lines[0]):
            if str(raw_inspection_value or "").strip():
                note_lines.pop(0)
        elif note_lines:
            _discard_pending_inspection_schedule_conflicts(apartment)
        schedule_marker = _inspection_schedule_marker(inspection_schedule)
        if schedule_marker:
            note_lines.insert(0, schedule_marker)
        for extra_date in sorted(remaining_dates)[1:]:
            line = f"Дополнительный осмотр: {extra_date:%d.%m.%Y}"
            if line not in note_lines:
                note_lines.append(line)
        apartment.inspection_note = "\n".join(note_lines) or None

    transfer_deadline = parse_date(value_at(row, base_mapping.get("deadline_date")))
    if transfer_deadline:
        _set_apartment_import_field(
            apartment,
            "deadline_date",
            transfer_deadline,
            sheet_name=sheet_name,
            row_index=row_index,
            column_index=col_for("deadline_date"),
            conflict_on_change=not created_apartment,
        )

    app_value = value_at(row, base_mapping.get("app_signed_date"))
    app_col = col_for("app_signed_date")
    if app_value is None:
        app_value = value_at(row, base_mapping.get("deadline_date"))
        app_col = col_for("deadline_date")
    if parse_date(app_value) or _has_app_marker(app_value):
        _set_apartment_import_field(
            apartment,
            "is_app_mode",
            True,
            sheet_name=sheet_name,
            row_index=row_index,
            column_index=app_col,
            conflict_on_change=not created_apartment,
        )
        signed_date = parse_date(app_value)
        if signed_date:
            _set_apartment_import_field(
                apartment,
                "deadline_date",
                signed_date,
                sheet_name=sheet_name,
                row_index=row_index,
                column_index=app_col,
                conflict_on_change=not created_apartment,
            )

    if base_mapping.get("remark_deadline_date") is not None:
        remark_deadline_raw = value_at(row, base_mapping.get("remark_deadline_date"))
        snapshot_fields = ["is_app_mode", "app_deadline_date", "remark_deadline_date", "app_deadline_raw", "app_deadline_status", "avr_status", "avr_signed_date"]
        old_snapshot = {field: getattr(apartment, field, None) for field in snapshot_fields}
        apply_app_deadline_logic(apartment, remark_deadline_raw)
        if not created_apartment:
            for field in snapshot_fields:
                next_value = getattr(apartment, field, None)
                old_value = old_snapshot[field]
                if _has_meaningful_import_value(old_value) and not _import_values_equal(old_value, next_value):
                    queued = _queue_apartment_import_conflict(
                        apartment,
                        field,
                        old_value,
                        next_value,
                        sheet_name,
                        row_index,
                        col_for("remark_deadline_date"),
                    )
                    if queued:
                        setattr(apartment, field, old_value)

    _set_apartment_import_field(
        apartment,
        "comment",
        str(value_at(row, base_mapping.get("comment")) or "").strip() or None,
        sheet_name=sheet_name,
        row_index=row_index,
        column_index=col_for("comment"),
        conflict_on_change=not created_apartment,
    )
    apartment.source_row_id = source_row_id
    db.session.flush()
    return apartment


def get_or_update_work_point(point_number: str, header: str, sheet_name: str, column_index: int) -> WorkPoint:
    from app.services.remark_catalog import point_keys
    from app.work_points import WORK_POINT_LABELS
    named_points = point_keys(header)
    if len(named_points) == 1:
        point_number = named_points[0]
        header = WORK_POINT_LABELS[point_number]
    if is_dop_agreement_header(header) or str(point_number or "").strip() in DOP_AGREEMENT_POINT_NUMBERS:
        point_number = DOP_AGREEMENT_POINT_NUMBER
        header = DOP_AGREEMENT_LABEL
        point = WorkPoint.query.filter_by(point_number=point_number).order_by(WorkPoint.id.asc()).first()
    else:
        point = WorkPoint.query.filter_by(point_number=point_number, source_sheet_name=sheet_name).first()
        # Older imports used physical column numbers. Never rename a shared
        # legacy record whose actual work type differs from this column.
        if named_points and point is not None and point_keys(point.short_name or point.original_column_name) != named_points:
            sheet_name = f"canonical:{sheet_name}"
            point = WorkPoint.query.filter_by(point_number=point_number, source_sheet_name=sheet_name).first()
    if point is None:
        # A mapping may already be configured using a catalogue/manual point
        # before this import sheet creates its own source-specific record.
        categories = {
            category.id: category
            for sibling in WorkPoint.query.filter_by(point_number=point_number, is_active=True).all()
            for category in sibling.categories
        }
        point = WorkPoint(point_number=point_number, source_sheet_name=sheet_name)
        point.categories = list(categories.values())
        db.session.add(point)
    point.original_column_name = header
    point.short_name = header
    point.source_column_index = column_index
    point.is_active = True
    db.session.flush()
    return point


def mark_task_done(task: Task, user_id: int | None = None):
    old = task.status
    task.status = STATUS_DONE
    task.is_done = True
    task.completed_date = task.completed_date or utc_now()
    log_change(task, "status_change", "status", old, STATUS_DONE, user_id=user_id)
    db.session.commit()
    return task


def change_task_status(task: Task, new_status: str, user_id: int | None = None, *, commit: bool = True):
    from app.services.reopened_remarks import restore_reopened_remark
    restored = restore_reopened_remark(task, new_status, user_id)
    old_status = task.status
    if old_status == new_status:
        if restored:
            task.manually_edited = True
            if commit:
                db.session.commit()
        return task
    task.status = new_status
    task.is_done = new_status in DONE_STATUSES
    if task.is_done:
        task.completed_date = task.completed_date or utc_now()
    elif old_status in DONE_STATUSES:
        task.completed_date = None
    task.manually_edited = True
    log_change(task, "status_change", "status", old_status, new_status, user_id=user_id)
    if commit:
        db.session.commit()
    return task


def _session_task_by_source_uid(source_uid: str, *, exclude: Task | None = None) -> Task | None:
    """Return a task that already owns source_uid in the current SQLAlchemy session.

    Imports update many rows in one transaction.  A regular query can trigger
    autoflush and fail before we get a chance to notice that another in-memory
    Task has just claimed the same source_uid.  Checking the identity map first
    keeps the import idempotent even after old split/merged remark states.
    """

    if not source_uid:
        return None
    for collection in (db.session.identity_map.values(), db.session.new):
        for candidate in list(collection):
            if not isinstance(candidate, Task) or candidate is exclude:
                continue
            if candidate.source_uid == source_uid:
                return candidate
    return None


def _find_task_by_source_uid(source_uid: str) -> Task | None:
    task = _session_task_by_source_uid(source_uid)
    if task is not None:
        return task
    with db.session.no_autoflush:
        return Task.query.filter_by(source_uid=source_uid).first()


def _all_source_cell_tasks(project_id: int, sheet_name: str, row_index: int, column_index: int) -> list[Task]:
    with db.session.no_autoflush:
        return _source_cell_tasks_query(project_id, sheet_name, row_index, column_index).all()


def _try_assign_source_uid(task: Task, source_uid: str) -> bool:
    source_uid = (source_uid or "").strip()
    if not source_uid:
        return False
    if task.source_uid == source_uid:
        return True
    if _session_task_by_source_uid(source_uid, exclude=task) is not None:
        return False
    with db.session.no_autoflush:
        query = Task.query.filter(Task.source_uid == source_uid)
        if task.id is not None:
            query = query.filter(Task.id != task.id)
        if query.first() is not None:
            return False
    task.source_uid = source_uid
    return True


def _claim_or_reuse_source_uid(task: Task, source_uid: str) -> Task:
    if task.source_uid == source_uid:
        return task
    if _try_assign_source_uid(task, source_uid):
        return task
    existing_owner = _find_task_by_source_uid(source_uid)
    return existing_owner or task


def upsert_task_from_cell(
    project: Project,
    apartment: Apartment,
    legacy_construction_number: str,
    legacy_apartment_number: str,
    work_point: WorkPoint,
    remark_text: str,
    source_cell_value: str,
    sheet_name: str,
    row_index: int,
    column_index: int,
    source_cell_address: str,
    sync_time: datetime,
    source_cell_is_struck: bool = False,
    remark_index: int = 0,
) -> tuple[Task, bool]:
    new_hash = cell_hash(source_cell_value)

    source_uid = build_source_fragment_uid(
        project.name,
        sheet_name,
        row_index,
        column_index,
        remark_index,
    )
    task = _find_task_by_source_uid(source_uid)
    if task is None and sheet_name and row_index and column_index:
        source_tasks = _all_source_cell_tasks(project.id, sheet_name, row_index, column_index)
        exact_text_task = next(
            (
                candidate
                for candidate in source_tasks
                if normalize_text(candidate.description or candidate.source_cell_value)
                == normalize_text(remark_text)
            ),
            None,
        )
        if exact_text_task is not None:
            task = exact_text_task
        elif remark_index < len(source_tasks):
            task = source_tasks[remark_index]

    uid_construction = apartment.construction_number or ""
    uid_apartment = apartment.apartment_number or ""
    if (apartment.premise_type or "apartment") == "commercial":
        uid_construction = apartment.source_row_id or apartment.construction_number or ""
        uid_apartment = apartment.apartment_number or ""
    legacy_source_uid = build_task_uid(
        project.name,
        uid_construction,
        uid_apartment,
        work_point.point_number,
        work_point.display_name,
        remark_text,
    )
    if task is None:
        task = _find_task_by_source_uid(legacy_source_uid)
    if task is not None and task.source_uid != source_uid:
        task = _claim_or_reuse_source_uid(task, source_uid)
    if task is None and (legacy_construction_number or legacy_apartment_number):
        legacy_uid = build_task_uid(
            project.name,
            legacy_construction_number or "",
            legacy_apartment_number or "",
            work_point.point_number,
            work_point.display_name,
            remark_text,
        )
        task = _find_task_by_source_uid(legacy_uid)
        if task is not None:
            task = _claim_or_reuse_source_uid(task, source_uid)
    if task is None and legacy_construction_number:
        derived_apartment = apartment_number_from_construction(legacy_construction_number)
        if derived_apartment:
            legacy_uid2 = build_task_uid(
                project.name,
                legacy_construction_number or "",
                derived_apartment or "",
                work_point.point_number,
                work_point.display_name,
                remark_text,
            )
            task = _find_task_by_source_uid(legacy_uid2)
            if task is not None:
                task = _claim_or_reuse_source_uid(task, source_uid)
    created = task is None
    if created:
        existing_task = _find_task_by_source_uid(source_uid)
        if existing_task is not None:
            task = existing_task
            created = False
    if created:
        task = Task(
            source_uid=source_uid,
            project_id=project.id,
            apartment_id=apartment.id,
            work_point_id=work_point.id,
            status=STATUS_NOT_STARTED,
            is_done=False,
            title=f"Пункт {work_point.display_number}: {work_point.display_name}",
        )
        db.session.add(task)
        # Status markers from Excel can create a change-log entry below during
        # the same import pass. Persist the new task first so that history never
        # receives a NULL task_id.
        db.session.flush()
    if not created:
        # Serialize an import of an existing task with developer point review.
        Task.query.filter_by(id=task.id).with_for_update().one()
        db.session.expire(task, ['remark_point_review'])
    task.apartment_id = apartment.id
    # Keep a developer-confirmed assignment when the same source cell is
    # imported again. Source identity/coordinates remain intact for sync.
    from app.models import RemarkPointReview
    review = (RemarkPointReview.query.filter_by(task_id=task.id).populate_existing().with_for_update().first()
              if not created else None)
    if review and review.corrected_point_id:
        corrected = db.session.get(WorkPoint, review.corrected_point_id)
        if corrected is not None:
            work_point = corrected
    task.work_point_id = work_point.id
    task.work_point = work_point
    task.is_archived = False
    task.title = f"Пункт {work_point.display_number}: {work_point.display_name}"
    # Любое изменение уже известной ячейки Excel теперь попадает в «Несостыковки».
    # Раньше конфликт создавался только после ручной правки на сайте, из-за этого
    # изменения дат/действий/текста из новой таблицы могли молча перетираться.
    if task.source_hash and task.source_hash != new_hash and sheet_name and row_index and column_index:
        source_tasks = _all_source_cell_tasks(project.id, sheet_name, row_index, column_index)
        if source_tasks and _source_cell_tasks_join_to_cell(source_tasks, source_cell_value):
            _adopt_excel_source_cell_for_split_tasks(source_tasks, source_cell_value, new_hash)
            _clear_obsolete_source_cell_conflicts(
                project.id,
                sheet_name,
                row_index,
                column_index,
                source_cell_value,
                new_hash,
                delete_all=True,
            )
    if task.source_hash and task.source_hash != new_hash:
        existing = _pending_text_sync_conflict(task.id)
        if existing is None:
            db.session.add(
                SyncConflict(
                    task_id=task.id,
                    target_type="task",
                    field_name="source_cell_value",
                    field_label="Ячейка замечания",
                    source_type="excel",
                    sheet_name=sheet_name,
                    row_index=row_index,
                    column_index=column_index,
                    cell_address=source_cell_address,
                    old_value=task.source_cell_value,
                    new_value=source_cell_value,
                    old_hash=task.source_hash,
                    new_hash=new_hash,
                )
            )
        else:
            existing.new_value = source_cell_value
            existing.new_hash = new_hash
            existing.sheet_name = sheet_name
            existing.row_index = row_index
            existing.column_index = column_index
            existing.cell_address = source_cell_address
    else:
        if not task.manually_edited or not task.description:
            task.description = remark_text
        task.source_cell_value = source_cell_value
        task.source_hash = new_hash
    task.source_sheet_name = sheet_name
    task.source_row_index = row_index
    task.source_column_index = column_index
    task.source_cell_address = source_cell_address
    task.source_hash = task.source_hash or new_hash
    task.is_missing_in_latest_sync = False
    task.last_seen_at = sync_time
    # Новая таблица может автоматически назначить статус только замечанию,
    # которое в CRM всё ещё находится в статусе «Не выполнено». Уже выставленные
    # статусы являются приоритетными и импортом не перезаписываются.
    auto_status = detect_status_marker(remark_text)
    if (source_cell_is_struck or is_fully_quoted_remark_text(remark_text)) and auto_status is None:
        auto_status = STATUS_DONE
    if should_auto_finishers(apartment, work_point):
        auto_status = STATUS_FINISHERS
    if auto_status and task.status == STATUS_NOT_STARTED:
        old_status = task.status
        task.status = auto_status
        task.is_done = auto_status in DONE_STATUSES
        task.completed_date = task.completed_date or sync_time if task.is_done else None
        if old_status != auto_status:
            log_change(task, "status_change", "status", old_status, auto_status, user_id=None)
    db.session.flush()
    return task, created


def sync_rows(
    rows: list[list[Any]],
    sheet_name: str,
    project_name: str = "100 Квартал 7 очередь",
    source_name: str | None = None,
    struck_cells: set[tuple[int, int]] | None = None,
    unsold_color_cells: set[tuple[int, int]] | None = None,
    mark_missing: bool = True,
) -> dict[str, int | set[str]]:
    ensure_default_categories()
    project = get_or_create_project(project_name)
    result = SyncResult(seen_uids=set())
    if not rows:
        return result.as_dict() | {"seen_uids": set()}

    header_index = find_header_row(rows)
    if header_index > 0 and is_index_number_row(rows[header_index]):
        header_index -= 1
    headers = normalize_header_row(rows[header_index])
    if header_index > 0:
        headers = merge_header_rows(rows[header_index - 1], rows[header_index])
    base_mapping = map_base_columns(headers)
    point_columns = map_work_point_columns(headers, base_mapping)

    sync_time = utc_now()

    normalized_sheet_name = normalize_premise_heading(sheet_name)
    if "коммер" in normalized_sheet_name:
        default_premise_type = "commercial"
    elif "клад" in normalized_sheet_name:
        default_premise_type = "storeroom"
    elif "паркинг" in normalized_sheet_name or "парков" in normalized_sheet_name or "машиномест" in normalized_sheet_name:
        default_premise_type = "parking"
    else:
        default_premise_type = "apartment"
    premise_type = default_premise_type
    current_building: str | None = None
    commercial_numbers_in_building: set[str] = set()
    if premise_type == "commercial" and not getattr(project, "has_commercial", True):
        return result.as_dict() | {"seen_uids": set()}
    if premise_type == "apartment" and not getattr(project, "has_apartments", True):
        return result.as_dict() | {"seen_uids": set()}
    if premise_type == "storeroom" and not getattr(project, "has_storerooms", False):
        return result.as_dict() | {"seen_uids": set()}
    if premise_type == "parking" and not getattr(project, "has_parking", False):
        return result.as_dict() | {"seen_uids": set()}

    data_start = header_index + 1
    if data_start < len(rows) and is_index_number_row(rows[data_start]):
        index_row = rows[data_start]
        base_indexes = set(base_mapping.values())
        indexed_points: dict[int, str] = {}
        for col_idx, raw in enumerate(index_row):
            if col_idx in base_indexes:
                continue
            header = headers[col_idx] if col_idx < len(headers) else ""
            point_number = _indexed_visible_point_number(raw, header)
            if any(part in normalize_text(header) for part in IGNORED_POINT_HEADER_PARTS_RU):
                continue
            if point_number:
                if header:
                    indexed_points[col_idx] = f"{point_number}. {header}"
        if indexed_points:
            point_columns = indexed_points
        data_start += 1

    from app.work_points import is_retired_point_label
    point_columns = {
        column: label for column, label in select_primary_work_point_columns(headers, point_columns).items()
        if not is_retired_point_label(label)
    }
    if point_columns:
        anchored_mapping = map_base_columns(headers, anchor_before_col=min(point_columns))
        if anchored_mapping.get("apartment_number") is not None or anchored_mapping.get("construction_number") is not None:
            base_mapping = anchored_mapping
            base_indexes = set(base_mapping.values())
            point_columns = {idx: header for idx, header in point_columns.items() if idx not in base_indexes}
    if base_mapping.get("apartment_number") is None and base_mapping.get("construction_number") is None:
        return result.as_dict() | {"seen_uids": set()}

    # Some storeroom sheets keep their project numbers after the remarks,
    # while the numbered column before the remarks is left empty.
    storeroom_project_number_col = next(
        (idx for idx, header in enumerate(headers)
         if normalize_text(header).rstrip(".") == "№ кв. проект"
         and idx > max(point_columns, default=-1)),
        None,
    )

    for row_zero_idx, row in enumerate(rows[data_start:], start=data_start + 1):
        if not any(str(c or "").strip() for c in row):
            continue
        if is_index_number_row(row):
            continue

        section_marker = is_premise_section_marker(row)
        if section_marker:
            premise_type = section_marker
            if premise_type == "commercial":
                current_building = current_building or "1"
                commercial_numbers_in_building = set()
            continue

        building_marker = normalize_building_marker(value_at(row, 0))
        if building_marker:
            current_building = building_marker
            commercial_numbers_in_building = set()
            continue

        current_premise_type = premise_type
        if current_premise_type == "commercial" and not getattr(project, "has_commercial", True):
            continue
        if current_premise_type == "apartment" and not getattr(project, "has_apartments", True):
            continue
        if current_premise_type == "storeroom" and not getattr(project, "has_storerooms", False):
            continue
        if current_premise_type == "parking" and not getattr(project, "has_parking", False):
            continue

        row_mapping = base_mapping
        raw_apartment_number = normalize_apartment_number_cell(value_at(row, row_mapping.get("apartment_number")))
        raw_construction_number = normalize_number_cell(value_at(row, row_mapping.get("construction_number")))
        if (
            current_premise_type == "storeroom"
            and not (raw_apartment_number or raw_construction_number)
            and storeroom_project_number_col is not None
        ):
            row_mapping = {**base_mapping, "apartment_number": storeroom_project_number_col}
            raw_apartment_number = normalize_apartment_number_cell(value_at(row, storeroom_project_number_col))
        if current_premise_type == "apartment":
            apartment_number_looks_valid = looks_like_apartment_identifier(raw_apartment_number)
            construction_number_looks_valid = looks_like_apartment_identifier(raw_construction_number)
            if (
                is_service_premise_text(raw_apartment_number)
                or (not construction_number_looks_valid and not apartment_number_looks_valid)
            ):
                continue
        if current_premise_type == "storeroom":
            if not looks_like_apartment_identifier(raw_apartment_number or raw_construction_number):
                continue
        if current_premise_type == "parking":
            if not looks_like_apartment_identifier(raw_apartment_number or raw_construction_number):
                continue
        if current_premise_type == "commercial":
            raw_apartment_number = normalize_commercial_number(raw_apartment_number)
            if current_building is None:
                current_building = "1"
            # В основной вкладке коммерции идут двумя блоками 1..9 и 1..8 без строки "2 корпус".
            # Когда номер повторяется, начинаем следующий корпус.
            if raw_apartment_number and raw_apartment_number in commercial_numbers_in_building:
                try:
                    current_building = str(int(current_building or "1") + 1)
                except ValueError:
                    current_building = "2"
                commercial_numbers_in_building = set()
            if raw_apartment_number:
                commercial_numbers_in_building.add(raw_apartment_number)

        unsold_marker_columns = [
            row_mapping.get("apartment_number"),
            row_mapping.get("construction_number"),
            row_mapping.get("owner_name"),
            row_mapping.get("phone"),
            row_mapping.get("finishing_type"),
        ]
        unsold_by_number_color = bool(
            unsold_color_cells
            and any(
                col_zero_idx is not None and (row_zero_idx, col_zero_idx + 1) in unsold_color_cells
                for col_zero_idx in unsold_marker_columns
            )
        )
        apartment = get_or_update_apartment(
            project,
            row,
            row_zero_idx,
            row_mapping,
            fallback_apartment_number=str(row_zero_idx),
            premise_type=current_premise_type,
            sheet_name=sheet_name,
            building=current_building if current_premise_type == "commercial" else None,
            is_unsold_by_color=unsold_by_number_color,
        )
        if not (apartment.apartment_number or apartment.construction_number):
            continue
        legacy_apartment_number = str(value_at(row, row_mapping.get("apartment_number")) or "").strip()
        legacy_construction_number = str(value_at(row, row_mapping.get("construction_number")) or "").strip()
        for col_zero_idx, header in point_columns.items():
            cell_value = value_at(row, col_zero_idx)
            point_number = extract_point_number(header, col_zero_idx + 1)
            work_point = get_or_update_work_point(point_number, header, sheet_name, col_zero_idx + 1)
            cell_text = str(cell_value or "").strip()
            if not cell_text:
                # If a previously existing remark disappeared from the source cell,
                # register a conflict so user can decide what to do.
                existing_tasks_query = Task.query.filter_by(
                    project_id=project.id,
                    source_sheet_name=sheet_name,
                    source_row_index=row_zero_idx,
                    source_column_index=col_zero_idx + 1,
                )
                with db.session.no_autoflush:
                    existing_tasks = existing_tasks_query.all()
                for existing_task in existing_tasks:
                    if (
                        not existing_task.source_hash
                        or not existing_task.source_cell_value
                        or existing_task.manually_edited
                    ):
                        continue
                    new_hash = cell_hash("")
                    if existing_task.source_hash != new_hash:
                        existing_conflict = _pending_text_sync_conflict(existing_task.id)
                        if existing_conflict is None:
                            db.session.add(
                                SyncConflict(
                                    task_id=existing_task.id,
                                    target_type="task",
                                    field_name="source_cell_value",
                                    field_label="Ячейка замечания",
                                    source_type="excel",
                                    sheet_name=sheet_name,
                                    row_index=row_zero_idx,
                                    column_index=col_zero_idx + 1,
                                    cell_address=f"{column_letter(col_zero_idx + 1)}{row_zero_idx}",
                                    old_value=existing_task.source_cell_value,
                                    new_value="",
                                    old_hash=existing_task.source_hash,
                                    new_hash=new_hash,
                                )
                            )
                continue

            is_dop_agreement_cell = (
                str(work_point.point_number or "").strip() in DOP_AGREEMENT_POINT_NUMBERS
                or is_dop_agreement_header(header)
            )
            remarks = [cell_text] if is_dop_agreement_cell else split_cell_remarks(cell_value)
            if not remarks:
                continue
            source_hash = cell_hash(cell_text)
            source_tasks = _all_source_cell_tasks(project.id, sheet_name, row_zero_idx, col_zero_idx + 1)
            if source_tasks and _source_cell_tasks_match_fragments(source_tasks, remarks):
                _adopt_excel_source_cell_for_split_tasks(source_tasks, cell_text, source_hash)
                _clear_obsolete_source_cell_conflicts(
                    project.id,
                    sheet_name,
                    row_zero_idx,
                    col_zero_idx + 1,
                    cell_text,
                    source_hash,
                    delete_all=True,
                )
            elif source_tasks and _source_cell_tasks_join_to_cell(source_tasks, cell_text):
                if _consolidate_source_cell_tasks(source_tasks, remarks, cell_text, source_hash, sync_time):
                    _clear_obsolete_source_cell_conflicts(
                        project.id,
                        sheet_name,
                        row_zero_idx,
                        col_zero_idx + 1,
                        cell_text,
                        source_hash,
                        delete_all=True,
                    )
            for remark_index, remark in enumerate(remarks):
                cell_address = f"{column_letter(col_zero_idx + 1)}{row_zero_idx}"
                cell_is_struck = bool(struck_cells and (row_zero_idx, col_zero_idx + 1) in struck_cells)
                task, created = upsert_task_from_cell(
                    project=project,
                    apartment=apartment,
                    legacy_construction_number=legacy_construction_number,
                    legacy_apartment_number=legacy_apartment_number,
                    work_point=work_point,
                    remark_text=remark,
                    source_cell_value=cell_text,
                    sheet_name=sheet_name,
                    row_index=row_zero_idx,
                    column_index=col_zero_idx + 1,
                    source_cell_address=cell_address,
                    sync_time=sync_time,
                    source_cell_is_struck=cell_is_struck,
                    remark_index=remark_index,
                )
                result.seen_uids.add(task.source_uid)
                if created:
                    result.created_count += 1
                    log_change(task, "created_from_sync", None, None, source_name or sheet_name)
                else:
                    result.updated_count += 1
    if mark_missing:
        from app.services.reopened_remarks import preserved_reopened_task_clause
        missing_query = Task.query.filter(Task.project_id == project.id).filter(~preserved_reopened_task_clause())
        missing_query = missing_query.filter(or_(Task.source_sheet_name.is_(None), Task.source_sheet_name != "manual_retired_point"))
        missing_query = missing_query.filter(Task.work_point.has(WorkPoint.point_number.in_(VISIBLE_WORK_POINT_NUMBERS)))
        if result.seen_uids:
            missing_query = missing_query.filter(~Task.source_uid.in_(result.seen_uids))
            missing_tasks = missing_query.all()
            for task in missing_tasks:
                if not task.is_missing_in_latest_sync:
                    task.is_missing_in_latest_sync = True
                    log_change(task, "missing_in_latest_sync", "is_missing_in_latest_sync", False, True)
                result.missing_count += 1
    set_setting("last_sync_at", sync_time.isoformat())
    set_setting("last_sync_source", source_name or sheet_name)
    apply_default_point_mapping(commit=False)
    db.session.commit()
    return result.as_dict() | {"seen_uids": result.seen_uids}


def column_letter(n: int) -> str:
    result = ""
    while n:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def construction_entrance(value: str | None) -> str | None:
    """Entrance is the first component of an apartment construction number."""
    match = re.match(r"^\s*(\d+)\s*[-–—/]", str(value or ""))
    return str(int(match.group(1))) if match and int(match.group(1)) > 0 else None


def build_task_query(params, category_id: int | None = None, project_id: int | None = None, *, include_assignment_manual: bool = False):
    query = Task.query.outerjoin(Apartment) if include_assignment_manual else Task.query.join(Apartment)
    query = query.join(WorkPoint).outerjoin(User, Task.responsible_id == User.id)
    if project_id:
        query = query.filter(Task.project_id == project_id)

    category = db.session.get(WorkCategory, category_id) if category_id else None
    category_name = (category.name or "").strip().lower() if category else ""

    if category and category_name != "все":
        point_ids = [p.id for p in category.work_points]
        if category_name == "доп.соглашение":
            query = query.filter(or_(Task.work_point_id.in_(point_ids or [-1]), dop_agreement_work_point_clause()))
        else:
            query = query.filter(Task.work_point_id.in_(point_ids or [-1]))
    else:
        # Вкладка "Все" должна показывать только рабочие пункты.
        visible_points = WorkPoint.point_number.in_(MAIN_WORK_POINT_NUMBERS)
        if include_assignment_manual:
            visible_points = or_(visible_points, Task.source_sheet_name == "assignment_manual")
        query = query.filter(visible_points)

    apartment_number = (params.get("apartment_number") or "").strip()
    if apartment_number:
        if "-" in apartment_number:
            query = query.filter(Apartment.construction_number == apartment_number)
        else:
            query = query.filter(Apartment.apartment_number == apartment_number)

    q = (params.get("q") or "").strip()
    premise_selectors: list[tuple[str, str]] = []
    if q:
        premise_selectors, tail_query = parse_multi_premise_search(q)
        if premise_selectors:
            selector_clauses = [premise_selector_clause(selector) for selector in premise_selectors]
            selector_clauses = [clause for clause in selector_clauses if clause is not None]
            if selector_clauses:
                query = query.filter(or_(*selector_clauses))
            if tail_query:
                query = query.filter(task_row_text_search_clause(tail_query))
        else:
            search_mode, search_value = detect_search_mode(q)
            if search_mode == "commercial_pair":
                number, _, building = search_value.partition("|")
                query = query.filter(
                    Apartment.premise_type == "commercial",
                    Apartment.apartment_number == number,
                    Apartment.building == building,
                )
            elif search_mode == "construction_number":
                query = query.filter(Apartment.construction_number == search_value)
            elif search_mode == "premise_number_or_building":
                query = query.filter(
                    or_(
                        Apartment.apartment_number == search_value,
                        (Apartment.premise_type == "commercial") & (Apartment.building == search_value),
                    )
                )
            elif search_mode == "premise_number":
                query = query.filter(Apartment.apartment_number == search_value)
            elif search_mode in {"premise_type", "typed_premise_number"}:
                clause = premise_selector_clause((search_mode, search_value))
                if clause is not None:
                    query = query.filter(clause)
            else:
                query = query.filter(task_row_text_search_clause(search_value))

    status = params.get("status")
    if status != "missing":
        query = query.filter(Task.is_missing_in_latest_sync.is_(False))
    if status != "archived":
        query = query.filter(Task.is_archived.is_(False))

    today_value = date.today()
    expiring_until = today_value + timedelta(days=15)

    if status:
        if status == "not_done":
            query = query.filter(Task.is_done.is_(False))
        elif status == "missing":
            query = query.filter(Task.is_missing_in_latest_sync.is_(True))
        elif status == "archived":
            query = query.filter(Task.is_archived.is_(True))
        elif status == "manual":
            query = query.filter(Task.manually_edited.is_(True))
        elif status == "deadline_expired":
            query = query.filter(Apartment.app_deadline_date.isnot(None), Apartment.app_deadline_date < today_value)
        elif status == "deadline_expiring":
            query = query.filter(Apartment.app_deadline_date.isnot(None), Apartment.app_deadline_date >= today_value, Apartment.app_deadline_date <= expiring_until)
        elif status == "not_started":
            query = query.filter(Task.is_done.is_(False))
        elif status == "done":
            query = query.filter(Task.status == STATUS_DONE)
        else:
            query = query.filter(Task.status == status)

    acceptance_status = (params.get("acceptance_status") or "").strip()
    if acceptance_status == "accepted":
        query = query.filter(Apartment.is_app_mode.is_(True))
    elif acceptance_status == "waiting":
        query = query.filter(Apartment.is_app_mode.is_(False))

    responsible = params.get("responsible_id")
    if responsible:
        query = query.filter(Task.responsible_id == int(responsible))

    point = params.get("point")
    if point:
        query = query.filter(WorkPoint.point_number == point)

    finishing_type = params.get("finishing_type")
    if finishing_type:
        query = query.filter(Apartment.finishing_type == finishing_type)
    finishing_groups = set(get_multi_param_values(params, "finishing_group"))
    if finishing_groups:
        white_clause = or_(Apartment.finishing_type.like("%Бел%"), Apartment.finishing_type.like("%бел%"))
        none_clause = or_(Apartment.finishing_type.is_(None), func.trim(func.coalesce(Apartment.finishing_type, "")) == "")
        clean_clause = and_(~white_clause, ~none_clause)
        finishing_clauses = []
        if "white" in finishing_groups:
            finishing_clauses.append(white_clause)
        if "clean" in finishing_groups:
            finishing_clauses.append(clean_clause)
        if "none" in finishing_groups:
            finishing_clauses.append(none_clause)
        if finishing_clauses:
            query = query.filter(or_(*finishing_clauses))

    sort = params.get("sort") or "apartment"
    if status in {"deadline_expired", "deadline_expiring"} and sort == "apartment":
        sort = "status"
    if category_name == "доп.соглашение" and sort not in {"apartment", "status"}:
        sort = "apartment"

    done_last = Task.is_done.asc()
    premise_order_rank = None
    if premise_selectors:
        rank_clauses = []
        for index, selector in enumerate(premise_selectors):
            clause = premise_selector_clause(selector)
            if clause is not None:
                rank_clauses.append((clause, index))
        if rank_clauses:
            premise_order_rank = case(*rank_clauses, else_=len(rank_clauses))
    deadline_rank = case(
        (Apartment.app_deadline_date.is_(None), 3),
        (Apartment.app_deadline_date < today_value, 0),
        (Apartment.app_deadline_date <= expiring_until, 1),
        else_=2,
    )
    premise_type_rank = case(
        (Apartment.premise_type.is_(None), 0),
        (Apartment.premise_type == "apartment", 0),
        (Apartment.premise_type == "commercial", 1),
        (Apartment.premise_type == "storeroom", 2),
        (Apartment.premise_type == "parking", 3),
        else_=4,
    )

    def ordered(*parts):
        if premise_order_rank is None:
            return (premise_type_rank.asc(), *parts)
        return (premise_type_rank.asc(), premise_order_rank.asc(), *parts[1:]) if parts and parts[0] is done_last else (premise_type_rank.asc(), premise_order_rank.asc(), *parts)

    if sort == "apartment":
        query = query.order_by(*ordered(done_last, cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc(), WorkPoint.point_number.asc()))
    elif sort == "construction_number":
        query = query.order_by(*ordered(done_last, Apartment.construction_number.asc(), WorkPoint.point_number.asc()))
    elif sort == "owner":
        query = query.order_by(*ordered(done_last, Apartment.owner_name.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()))
    elif sort == "finishing_type":
        query = query.order_by(*ordered(done_last, *_asc_nulls_last(Apartment.finishing_type), Apartment.apartment_number.asc()))
    elif sort == "point":
        query = query.order_by(*ordered(done_last, WorkPoint.point_number.asc(), Apartment.apartment_number.asc()))
    elif sort == "status":
        query = query.order_by(*ordered(done_last, deadline_rank.asc(), *_asc_nulls_last(Apartment.app_deadline_date), Task.status.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()))
    elif sort == "mode":
        query = query.order_by(*ordered(done_last, Apartment.is_app_mode.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()))
    elif sort == "priority":
        query = query.order_by(*ordered(done_last, Task.priority.desc(), Task.updated_at.desc()))
    elif sort == "planned_old":
        query = query.order_by(*ordered(done_last, *_asc_nulls_last(Task.planned_date), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()))
    elif sort == "planned_new":
        query = query.order_by(*ordered(done_last, *_desc_nulls_last(Task.planned_date), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()))
    elif sort == "done_first":
        query = query.order_by(*ordered(done_last, Task.updated_at.desc()))
    else:
        query = query.order_by(*ordered(done_last, Task.updated_at.desc()))
    return query


def _base_dashboard_task_query(
    project_id: int | None = None,
    *,
    include_all_completed_statuses: bool = False,
):
    query = Task.query.join(WorkPoint).filter(
        WorkPoint.point_number.in_(MAIN_WORK_POINT_NUMBERS),
        Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False),
    )
    if not include_all_completed_statuses:
        query = query.filter(Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]))
    if project_id:
        query = query.filter(Task.project_id == project_id)
    return query


def _premise_group_key(apartment: Apartment) -> str:
    premise_type = apartment.premise_type or "apartment"
    identity = apartment.apartment_number or apartment.construction_number or apartment.source_row_id or str(apartment.id)
    identity = str(identity).strip() or str(apartment.id)
    if premise_type == "commercial":
        identity = normalize_commercial_number(identity) or identity
        building = str(getattr(apartment, "building", "") or "").strip()
        if building and identity:
            return f"{premise_type}:building:{building}:num:{identity}"
        source = str(getattr(apartment, "source_row_id", "") or "").strip() or str(apartment.id)
        return f"{premise_type}:building:{building}:num:{identity}:src:{source}"
    return f"{premise_type}:{identity}"


def _premise_rows_from_query(query):
    return query.with_entities(
        Apartment.id,
        Apartment.premise_type,
        Apartment.apartment_number,
        Apartment.construction_number,
        Apartment.source_row_id,
        Apartment.building,
        Apartment.owner_name,
        Apartment.is_unsold,
        Apartment.phone,
        Apartment.finishing_type,
        Apartment.is_app_mode,
        Apartment.inspection_date,
        Apartment.first_inspection_present,
        Apartment.first_inspection_date,
        Apartment.reinspection_date,
        Apartment.inspection_note,
        Apartment.app_deadline_status,
    ).all()


def _row_to_premise(row):
    class Obj:
        pass
    apartment = Obj()
    apartment.id = row.id
    apartment.premise_type = row.premise_type
    apartment.apartment_number = row.apartment_number
    apartment.construction_number = row.construction_number
    apartment.source_row_id = row.source_row_id
    apartment.building = getattr(row, "building", None)
    apartment.owner_name = getattr(row, "owner_name", None)
    apartment.is_unsold = bool(getattr(row, "is_unsold", False))
    apartment.finishing_type = getattr(row, "finishing_type", None)
    apartment.is_app_mode = bool(getattr(row, "is_app_mode", False))
    apartment.inspection_date = getattr(row, "inspection_date", None)
    apartment.first_inspection_date = getattr(row, "first_inspection_date", None)
    apartment.reinspection_date = getattr(row, "reinspection_date", None)
    apartment.first_inspection_present = bool(getattr(row, "first_inspection_present", False))
    return apartment


def _distinct_apartment_count(query):
    return len({_premise_group_key(_row_to_premise(row)) for row in _premise_rows_from_query(query)})


def _grouped_premise_rows(query) -> dict[str, list]:
    groups: dict[str, list] = {}
    for row in _premise_rows_from_query(query):
        if _row_premise_type(row) == "apartment" and is_service_premise_text(getattr(row, "apartment_number", None) or getattr(row, "construction_number", None)):
            continue
        groups.setdefault(_premise_group_key(row), []).append(row)
    return groups


def object_card_stats(project_ids):
    """Read the fields displayed on object cards in a single query."""
    stats = {
        project_id: dict(premises=0, apartments=0, commercial_count=0,
                         storeroom_count=0, parking_count=0, transferred=0, not_transferred=0)
        for project_id in project_ids
    }
    if not stats:
        return stats
    rows = db.session.query(
        Apartment.project_id, Apartment.id, Apartment.premise_type,
        Apartment.apartment_number, Apartment.construction_number,
        Apartment.source_row_id, Apartment.building, Apartment.owner_name,
        Apartment.is_unsold, Apartment.is_app_mode,
    ).filter(Apartment.project_id.in_(stats), Apartment.apartment_number.isnot(None),
             Apartment.apartment_number != "").all()
    groups = {}
    for row in rows:
        if _row_premise_type(row) == "apartment" and is_service_premise_text(row.apartment_number):
            continue
        key = (row.project_id, _premise_group_key(row))
        groups.setdefault(key, []).append(row)
    count_keys = {"apartment": "apartments", "commercial": "commercial_count",
                  "storeroom": "storeroom_count", "parking": "parking_count"}
    for (project_id, _), group in groups.items():
        card = stats[project_id]
        card["premises"] += 1
        premise_type = _row_premise_type(group[0])
        if premise_type in count_keys:
            card[count_keys[premise_type]] += 1
        if premise_type == "apartment":
            status = _group_handover_status(group)
            if status == "accepted":
                card["transferred"] += 1
            elif status == "not_accepted":
                card["not_transferred"] += 1
    return stats


def _row_has_contact(row) -> bool:
    owner = str(getattr(row, "owner_name", None) or "").strip()
    phone = str(getattr(row, "phone", None) or "").strip()
    return bool(owner or phone)


def _group_is_unsold(rows: list) -> bool:
    # Непроданное помещение считается только по явному признаку.
    # Если в ФИО указан реальный собственник, помещение не считаем непроданным
    # даже при старой/случайной оранжевой отметке.
    return bool(rows) and any(is_apartment_unsold(row) for row in rows)


def _group_is_accepted(rows: list) -> bool:
    return any(bool(getattr(row, "is_app_mode", False)) for row in rows)


def _group_handover_status(rows: list) -> str:
    if _group_is_unsold(rows):
        return "unsold"
    return "accepted" if _group_is_accepted(rows) else "not_accepted"


def _row_premise_type(row) -> str:
    return (getattr(row, "premise_type", None) or "apartment").strip() or "apartment"


def _has_first_inspection(rows: list) -> bool:
    # Read persisted CRM fields only. Imports populate these fields, but the
    # dashboard does not read source workbooks; current acceptance and inspection
    # edits in CRM are reflected on the next stats query. Acceptance implies a
    # completed inspection, and duplicate source rows represent one premise.
    date_fields = ("inspection_date", "first_inspection_date", "reinspection_date")
    return any(
        bool(getattr(row, "first_inspection_present", False))
        or bool(getattr(row, "is_app_mode", False))
        or any(getattr(row, field, None) is not None for field in date_fields)
        for row in rows
    )


def _finishing_bucket(value: str | None) -> str:
    finishing = " ".join(str(value or "").strip().lower().replace("ё", "е").split())
    if not finishing:
        return "unknown"
    if "бел" in finishing:
        return "white"
    return "clean"


def dashboard_stats(
    project_id: int | None = None,
    *,
    include_all_completed_statuses: bool = False,
):
    task_query = _base_dashboard_task_query(
        project_id,
        include_all_completed_statuses=include_all_completed_statuses,
    )
    apartment_query = Apartment.query.filter(Apartment.apartment_number.isnot(None), Apartment.apartment_number != "")
    if project_id:
        apartment_query = apartment_query.filter(Apartment.project_id == project_id)

    status_counts = dict(task_query.with_entities(
        Task.status, func.count(Task.id),
    ).group_by(Task.status).all())
    total_tasks = sum(status_counts.values())
    completed_statuses = DONE_STATUSES if include_all_completed_statuses else {STATUS_DONE}
    done = sum(status_counts.get(status, 0) for status in completed_statuses)

    grouped_rows = _grouped_premise_rows(apartment_query)
    total_apartments = len(grouped_rows)
    apartment_count = sum(1 for rows in grouped_rows.values() if rows and _row_premise_type(rows[0]) == "apartment")
    commercial_count = sum(1 for rows in grouped_rows.values() if rows and _row_premise_type(rows[0]) == "commercial")
    storeroom_count = sum(1 for rows in grouped_rows.values() if rows and _row_premise_type(rows[0]) == "storeroom")
    parking_count = sum(1 for rows in grouped_rows.values() if rows and _row_premise_type(rows[0]) == "parking")
    app_like_premise_types = {"apartment", "storeroom", "parking"}

    accepted = sum(
        1
        for rows in grouped_rows.values()
        if rows and _row_premise_type(rows[0]) in app_like_premise_types and _group_is_accepted(rows)
    )
    accepted_with_remarks_by_type = {
        premise_type: sum(
            1
            for rows in grouped_rows.values()
            if rows
            and _row_premise_type(rows[0]) == premise_type
            and _group_is_accepted(rows)
            and not all(getattr(row, "app_deadline_status", None) == APP_DEADLINE_NO_REMARKS for row in rows)
        )
        for premise_type in ("apartment", "commercial", "storeroom", "parking")
    }
    accepted_no_remarks_by_type = {
        premise_type: sum(
            1
            for rows in grouped_rows.values()
            if rows
            and _row_premise_type(rows[0]) == premise_type
            and _group_is_accepted(rows)
            and all(getattr(row, "app_deadline_status", None) == APP_DEADLINE_NO_REMARKS for row in rows)
        )
        for premise_type in ("apartment", "commercial", "storeroom", "parking")
    }
    accepted_with_remarks = accepted_with_remarks_by_type["apartment"]
    accepted_no_remarks = accepted_no_remarks_by_type["apartment"]
    unsold_apartment_count = sum(
        1
        for rows in grouped_rows.values()
        if rows and _row_premise_type(rows[0]) == "apartment" and _group_is_unsold(rows)
    )
    unsold_commercial_count = sum(
        1
        for rows in grouped_rows.values()
        if rows and _row_premise_type(rows[0]) == "commercial" and _group_is_unsold(rows)
    )
    unsold_storeroom_count = sum(
        1
        for rows in grouped_rows.values()
        if rows and _row_premise_type(rows[0]) == "storeroom" and _group_is_unsold(rows)
    )
    unsold_parking_count = sum(
        1
        for rows in grouped_rows.values()
        if rows and _row_premise_type(rows[0]) == "parking" and _group_is_unsold(rows)
    )
    not_accepted_storeroom_count = sum(
        1
        for rows in grouped_rows.values()
        if rows
        and _row_premise_type(rows[0]) == "storeroom"
        and not _group_is_accepted(rows)
        and not _group_is_unsold(rows)
    )
    unsold = unsold_apartment_count + unsold_commercial_count + unsold_storeroom_count + unsold_parking_count
    not_accepted = max(total_apartments - accepted - unsold, 0)

    sold_groups = [
        (rows, status) for rows in grouped_rows.values()
        if (status := _group_handover_status(rows)) != "unsold"
    ]
    inspection_rows = [rows for rows, _ in sold_groups]
    inspected = sum(1 for rows in inspection_rows if _has_first_inspection(rows))
    not_inspected = max(len(inspection_rows) - inspected, 0)
    inspection_by_type = {}
    acceptance_by_type = {}
    for premise_type in ("apartment", "storeroom", "parking", "commercial"):
        type_rows = [
            (rows, status)
            for rows, status in sold_groups
            if _row_premise_type(rows[0]) == premise_type
        ]
        type_inspected = sum(1 for rows, _ in type_rows if _has_first_inspection(rows))
        type_accepted = sum(1 for _, status in type_rows if status == "accepted")
        acceptance_by_type[premise_type] = {
            "accepted": type_accepted,
            "not_accepted": len(type_rows) - type_accepted,
        }
        inspection_by_type[premise_type] = {
            "inspected": type_inspected,
            "not_inspected": max(len(type_rows) - type_inspected, 0),
        }
    white = 0
    clean = 0
    unknown_finishing = 0
    for rows in grouped_rows.values():
        if not rows or _row_premise_type(rows[0]) != "apartment":
            continue
        buckets = {_finishing_bucket(getattr(row, "finishing_type", None)) for row in rows}
        if "white" in buckets:
            white += 1
        elif "clean" in buckets:
            clean += 1
        else:
            unknown_finishing += 1

    return {
        "apartments": total_apartments,
        "apartment_count": apartment_count,
        "commercial_count": commercial_count,
        "storeroom_count": storeroom_count,
        "parking_count": parking_count,
        "tasks": total_tasks,
        "done": done,
        "not_done": total_tasks - done,
        "in_progress": status_counts.get("in_progress", 0),
        "problem": status_counts.get("problem", 0),
        "missing": Task.query.filter(Task.project_id == project_id, Task.is_missing_in_latest_sync.is_(True)).count() if project_id else Task.query.filter(Task.is_missing_in_latest_sync.is_(True)).count(),
        "percent": round((done / total_tasks * 100), 1) if total_tasks else 0,
        "accepted": accepted,
        "accepted_apartment_count": accepted_with_remarks_by_type["apartment"] + accepted_no_remarks_by_type["apartment"],
        "accepted_with_remarks": accepted_with_remarks,
        "accepted_no_remarks": accepted_no_remarks,
        "accepted_with_remarks_apartment": accepted_with_remarks_by_type["apartment"],
        "accepted_no_remarks_apartment": accepted_no_remarks_by_type["apartment"],
        "accepted_with_remarks_commercial": accepted_with_remarks_by_type["commercial"],
        "accepted_no_remarks_commercial": accepted_no_remarks_by_type["commercial"],
        "accepted_with_remarks_storeroom": accepted_with_remarks_by_type["storeroom"],
        "accepted_no_remarks_storeroom": accepted_no_remarks_by_type["storeroom"],
        "accepted_with_remarks_parking": accepted_with_remarks_by_type["parking"],
        "accepted_no_remarks_parking": accepted_no_remarks_by_type["parking"],
        "unsold": unsold,
        "unsold_apartment_count": unsold_apartment_count,
        "unsold_commercial_count": unsold_commercial_count,
        "unsold_storeroom_count": unsold_storeroom_count,
        "unsold_parking_count": unsold_parking_count,
        "not_accepted_storeroom_count": not_accepted_storeroom_count,
        "not_accepted": not_accepted,
        "inspected": inspected,
        "not_inspected": not_inspected,
        "inspection_by_type": inspection_by_type,
        "acceptance_by_type": acceptance_by_type,
        "clean_apartments": clean,
        "white_apartments": white,
        "unknown_finishing_apartments": unknown_finishing,
        "last_sync_at": get_setting("last_sync_at", "—"),
        "last_sync_source": get_setting("last_sync_source", "—"),
    }


def category_stats(
    project_id: int | None = None,
    *,
    include_all_completed_statuses: bool = False,
):
    from sqlalchemy.orm import selectinload
    categories = WorkCategory.query.options(selectinload(WorkCategory.work_points)).filter_by(
        is_active=True,
    ).order_by(WorkCategory.sort_order.asc()).all()
    query = db.session.query(Task.work_point_id, Task.status, func.count(Task.id)).filter(
        Task.is_archived.is_(False), Task.is_missing_in_latest_sync.is_(False),
    )
    if not include_all_completed_statuses:
        query = query.filter(Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]))
    if project_id:
        query = query.filter(Task.project_id == project_id)
    completed_statuses = DONE_STATUSES if include_all_completed_statuses else {STATUS_DONE}
    counts = {}
    for point_id, status, count in query.group_by(Task.work_point_id, Task.status).all():
        total, done = counts.get(point_id, (0, 0))
        counts[point_id] = (total + count, done + (count if status in completed_statuses else 0))
    rows = []
    for category in categories:
        if (category.name or "").strip().lower() in {"все", "доп.соглашение"}:
            continue
        ids = {p.id for p in category.work_points if p.point_number in MAIN_WORK_POINT_NUMBERS}
        total = sum(counts.get(point_id, (0, 0))[0] for point_id in ids)
        done = sum(counts.get(point_id, (0, 0))[1] for point_id in ids)
        rows.append({"category": category, "total": total, "done": done, "left": total - done})
    return rows
