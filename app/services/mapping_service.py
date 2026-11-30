import re
from sqlalchemy.orm import selectinload

from app import db
from app.models import AppSetting, Task, WorkCategory, WorkPoint
from app.work_points import WORK_POINT_LABELS, display_point_number

DEFAULT_CATEGORIES = [
    ("Все", "#212529", 0),
    ("Маляры", "#79bf25", 10),
    ("Разнорабочие", "#79bf25", 20),
    ("Витражники", "#79bf25", 30),
    ("Доп.Соглашение", "#6c757d", 80),
]

DEFAULT_POINT_MAPPING = {
    "Маляры": ["10", "11", "12"],
    "Разнорабочие": ["13", "14", "15"],
    "Витражники": ["17", "18", "20"],
    "Доп.Соглашение": ["26"],
}

MAIN_POINT_NUMBERS = {str(number) for number in range(10, 26)} - {"16"}
DOP_AGREEMENT_POINT_NUMBER = "26"
DOP_AGREEMENT_LABEL = "Отступное (ТМЦ)"
DOP_AGREEMENT_POINT_NUMBERS = {DOP_AGREEMENT_POINT_NUMBER}
VISIBLE_POINT_NUMBERS = MAIN_POINT_NUMBERS | DOP_AGREEMENT_POINT_NUMBERS
HIDDEN_POINT_NUMBERS = {str(number) for number in range(1, 101)} - VISIBLE_POINT_NUMBERS

DOP_AGREEMENT_NAME_PARTS = (
    ("отступ", "тмц"),
    ("доп", "соглаш"),
)

REMOVED_CATEGORIES = {
    "Электрики", "Сантехники", "Двери", "Окна ПВХ", "Другое",
}


def _mapping_custom_key(category_id: int) -> str:
    return f"category_mapping_customized:{int(category_id)}"


def _mapping_is_customized(category_id: int) -> bool:
    setting = AppSetting.query.filter_by(key=_mapping_custom_key(category_id)).first()
    return str(setting.value or "").strip() == "1" if setting else False


def _mark_mapping_customized(category_id: int, customized: bool = True) -> None:
    key = _mapping_custom_key(category_id)
    setting = AppSetting.query.filter_by(key=key).first()
    value = "1" if customized else "0"
    if setting is None:
        setting = AppSetting(key=key, value=value)
        db.session.add(setting)
    else:
        setting.value = value


def _searchable_point_text(value: str | None) -> str:
    text = str(value or "").casefold().replace("ё", "е")
    text = re.sub(r"[^0-9a-zа-я]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_dop_agreement_header(header: str | None) -> bool:
    text = _searchable_point_text(header)
    if not text:
        return False
    return any(all(part in text for part in parts) for parts in DOP_AGREEMENT_NAME_PARTS)


def is_dop_agreement_point(point: WorkPoint | None) -> bool:
    if point is None:
        return False
    if str(point.point_number or "").strip() in DOP_AGREEMENT_POINT_NUMBERS:
        return True
    return is_dop_agreement_header(
        " ".join(
            str(part or "")
            for part in (
                point.original_column_name,
                point.short_name,
                point.description,
            )
        )
    )


def ensure_dop_agreement_work_point() -> WorkPoint:
    point = (
        WorkPoint.query.filter_by(point_number=DOP_AGREEMENT_POINT_NUMBER)
        .order_by(WorkPoint.id.asc())
        .first()
    )
    if point is None:
        point = WorkPoint(
            point_number=DOP_AGREEMENT_POINT_NUMBER,
            short_name=DOP_AGREEMENT_LABEL,
            original_column_name=DOP_AGREEMENT_LABEL,
            source_sheet_name="manual",
            is_active=True,
        )
        db.session.add(point)
        db.session.flush()
    else:
        point.short_name = DOP_AGREEMENT_LABEL
        point.original_column_name = DOP_AGREEMENT_LABEL
        point.is_active = True
    return point


def canonicalize_dop_agreement_work_points() -> WorkPoint:
    canonical = ensure_dop_agreement_work_point()
    legacy_points = [
        point
        for point in WorkPoint.query.filter(WorkPoint.id != canonical.id).all()
        if is_dop_agreement_point(point)
    ]
    for point in legacy_points:
        Task.query.filter_by(work_point_id=point.id).update(
            {"work_point_id": canonical.id},
            synchronize_session=False,
        )
        for category in list(point.categories):
            if canonical not in category.work_points:
                category.work_points.append(canonical)
            if point in category.work_points:
                category.work_points.remove(point)
        point.is_active = False
    return canonical


def ensure_default_categories():
    default_names = {name for name, _, _ in DEFAULT_CATEGORIES}
    categories = WorkCategory.query.options(selectinload(WorkCategory.work_points)).all()
    by_name = {category.name: category for category in categories}
    for name, color, sort_order in DEFAULT_CATEGORIES:
        category = by_name.get(name)
        if category is None:
            category = WorkCategory(name=name, color=color, sort_order=sort_order, is_active=True)
            db.session.add(category)
            categories.append(category)
        else:
            category.color = color
            category.sort_order = sort_order
            category.is_active = True

    for category in categories:
        if category.name in default_names:
            continue
        if category.name in REMOVED_CATEGORIES or category.name not in default_names:
            category.is_active = False

    db.session.flush()
    canonicalize_dop_agreement_work_points()
    db.session.flush()
    for category in categories:
        category.work_points = [
            point
            for point in category.work_points
            if point.point_number not in HIDDEN_POINT_NUMBERS or str(point.point_number or "").strip() in DOP_AGREEMENT_POINT_NUMBERS
        ]
    apply_default_point_mapping(commit=False)


def apply_default_point_mapping(commit: bool = True):
    categories = {category.name: category for category in WorkCategory.query.options(
        selectinload(WorkCategory.work_points),
    ).filter(WorkCategory.name.in_(DEFAULT_POINT_MAPPING)).all()}
    keys = [_mapping_custom_key(category.id) for category in categories.values()]
    customized = {setting.key for setting in AppSetting.query.filter(AppSetting.key.in_(keys)).all()
                  if str(setting.value or "").strip() == "1"}
    points = WorkPoint.query.filter(WorkPoint.point_number.in_(
        {number for numbers in DEFAULT_POINT_MAPPING.values() for number in numbers if number not in HIDDEN_POINT_NUMBERS},
    )).all()
    for category_name, point_numbers in DEFAULT_POINT_MAPPING.items():
        category = categories.get(category_name)
        if category is None or _mapping_custom_key(category.id) in customized:
            continue
        for point in points:
            if point.point_number in point_numbers and point not in category.work_points:
                category.work_points.append(point)
    if commit:
        db.session.commit()


def update_category_points(category_id: int, point_ids: list[int], *, commit: bool = True):
    category = db.session.get(WorkCategory, category_id)
    if not category:
        raise ValueError("Category not found")
    points = WorkPoint.query.filter(WorkPoint.id.in_(point_ids)).all() if point_ids else []
    category.work_points = points
    _mark_mapping_customized(category.id, True)
    if commit:
        db.session.commit()
    return category


def group_mapping_points(points: list[WorkPoint]) -> list[dict]:
    """One assignment control per logical number, retaining every import ID."""
    groups = {}
    for point in points:
        number = str(point.point_number or "").strip()
        number = str(int(number)) if number.isascii() and number.isdigit() else number
        if number not in groups:
            groups[number] = {
                "id": point.id, "point_number": number, "display_number": display_point_number(number),
                "display_name": WORK_POINT_LABELS.get(number, point.display_name),
                "member_ids": set(),
            }
        groups[number]["member_ids"].add(point.id)
    return sorted(groups.values(), key=lambda item: (
        (0, int(item["point_number"])) if item["point_number"].isascii() and item["point_number"].isdigit()
        else (1, item["point_number"])
    ))


def ensure_mapping_catalog_points() -> list[WorkPoint]:
    """Allow assignment setup before a work point has any imported tasks."""
    existing = WorkPoint.query.filter(WorkPoint.point_number.in_(MAIN_POINT_NUMBERS)).order_by(WorkPoint.id.asc()).all()
    active_numbers = {point.point_number for point in existing if point.is_active}
    for number in sorted(MAIN_POINT_NUMBERS, key=int):
        if number in active_numbers:
            continue
        point = next((item for item in existing if item.point_number == number and item.source_sheet_name == "manual"), None)
        if point is None:
            point = WorkPoint(point_number=number, short_name=WORK_POINT_LABELS[number],
                              original_column_name=WORK_POINT_LABELS[number], source_sheet_name="manual", is_active=True)
            db.session.add(point)
            existing.append(point)
        else:
            point.is_active = True
    db.session.flush()
    return [point for point in existing if point.is_active]
