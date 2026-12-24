from __future__ import annotations

from collections import Counter
from copy import copy
from datetime import date, datetime, time, timedelta, timezone
import json
import random
import re
import traceback
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4
from sqlalchemy import or_, and_, exists
from werkzeug.exceptions import HTTPException

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, session, url_for, jsonify
from flask_login import current_user, login_required, login_user
from sqlalchemy import Integer, case, cast, distinct, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import defer, load_only, selectinload
from openpyxl import Workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Border, Font, PatternFill, Alignment, Side
from openpyxl.utils import get_column_letter

EXCEL_HEADER_FILL_COLOR = "FFE2F0D9"
MAX_APARTMENT_INSPECTIONS = 5
INSPECTION_DATES_BACKUP_PREFIX = "__inspection_dates_backup__:"
EXCEL_DOWNLOAD_BORDER = Border(
    left=Side(style="thin", color="000000"),
    right=Side(style="thin", color="000000"),
    top=Side(style="thin", color="000000"),
    bottom=Side(style="thin", color="000000"),
)
MEASUREMENT_REQUEST_COMMENT = "Заявка создана из раздела «Замеры»"
MEASUREMENT_REQUEST_TITLE_PATTERN = re.compile(r"^Заявка из замеров №(\d+)$")
MEASUREMENT_WRITEOFF_COMMENT_PREFIX = "Автоматическое списание из замеров"
from app import csrf, db
from app.forms import PremiseCreateForm, CommentForm, ProjectForm, TaskEditForm, UploadExcelForm, UserForm, UserPasswordForm
from app.models import (
    Apartment,
    Appeal,
    ChatMessage,
    InspectionCallNote,
    Contractor,
    MaterialRequest,
    MaterialRequestItem,
    MaterialWriteOff,
    MaterialWriteOffItem,
    material_writeoff_tasks,
    GlassMeasurement,
    GlassMeasurementItem,
    InspectionBooking,
    InspectionSlot,
    Project,
    ProjectGroup,
    SyncConflict,
    SyncLog,
    SiteErrorReport,
    SiteVisit,
    DeletionActionLog,
    SecurityEvent,
    ChangeLog,
    Task,
    TaskComment,
    TASK_STATUSES,
    STATUS_IN_PROGRESS,
    User,
    WorkCategory,
    WorkPoint,
    ROLE_ADMIN,
    ROLE_MANAGER,
    ROLE_SUPERVISOR,
    ROLE_OFFICE,
    ROLE_OFFICE_MANAGER,
    OFFICE_ROLES,
    ROLE_EXECUTOR,
    ROLE_PAINTER,
    ROLE_HANDYMAN,
    ROLE_GLAZIER,
    ROLE_VIEWER,
    ROLE_LABELS,
    USER_ROLE_CHOICES,
    WORKER_ROLES,
    STATUS_DONE,
    STATUS_NOT_STARTED,
    STATUS_FINISHERS,
    STATUS_CONTRACTOR,
    STATUS_GUARANTEE,
    STATUS_CONCESSION,
    DONE_STATUSES,
    task_guarantee_contractor_setting_key,
)
from app.permissions import OFFICE_MANAGER_ROLES, can_change_task, can_view_task_comments, history_access, can_use_project_workflows, can_create_appeal, can_export, can_manage_mapping, can_manage_sync, role_required
from app.security import (
    client_ip,
    hit_rate_limit,
    is_protected_developer_user,
    resolve_site_visit_project_id,
    security_event,
    site_error_daily_ip_limit_reached,
    site_error_daily_user_limit_reached,
    validate_upload,
)
from app.services.changelog_service import log_change
from app.services.avr_document import (
    build_avr_docx,
    completion_phrase_with_inspection_date,
    default_avr_phrase,
    format_doc_date,
    format_avr_person_name,
    format_input_date,
    safe_avr_filename,
)
from app.services.contractor_claim_docx import build_contractor_claim_docx
from app.services.excel_export import _excel_premise_label, _safe_filename_part, auto_adjust_row_heights, build_export_path, export_glass_measurements_excel, export_remark_tasks_excel, export_report_tasks_excel, export_simple_tasks_excel, export_source_excel_reconstructed, export_source_excel_with_strikes, export_tasks_to_excel, resolve_source_excel_with_strikes_path
from app.services.pdf_export import export_assignment_worker_pdf, export_table_pdf, export_tasks_pdf
from app.services.excel_import import SYNC_INTERRUPTED_MESSAGE, inspect_remarks_workbook, mark_stale_running_sync_logs, preview_excel, save_upload, sync_excel_file
from app.services.mapping_service import ensure_mapping_catalog_points, group_mapping_points, ensure_default_categories, is_dop_agreement_point, update_category_points
from app.services.pdf_recognition import is_no_remark_text, recognize_pdf_act
from app.services.xml_text import strip_invalid_xml_chars
from app.services.transfer_import import _is_app_mode, _parse_app_date, inspect_transfer_workbook, sync_transfer_statistics
from app.services.task_service import (
    MAIN_WORK_POINT_NUMBERS,
    VISIBLE_WORK_POINT_NUMBERS,
    build_task_query,
    construction_entrance,
    category_stats,
    change_task_status,
    dashboard_stats,
    object_card_stats,
    detect_search_mode,
    text_field_search_clause,
    get_multi_param_values,
    get_setting,
    is_apartment_unsold,
    is_unsold_owner_name,
    looks_like_apartment_identifier,
    normalize_number_cell,
    parse_multi_premise_search,
    parse_date,
    premise_matches_search,
    premise_matches_selector,
    repair_completed_source_marker_statuses,
    set_setting,
    AVR_STATUS_NEEDED,
    AVR_STATUS_SIGNED,
    APP_DEADLINE_NORMAL,
    APP_DEADLINE_EXPIRING,
    APP_DEADLINE_EXPIRED,
    APP_DEADLINE_NO_REMARKS,
    dop_agreement_work_point_clause,
    non_dop_agreement_work_point_clause,
)
from app.services.status_rules import is_problem_details_required
from app.services.sync_rollback import apply_sync_rollback, build_project_rollback_data, try_prune_sync_history, sync_history_cutoff
from app.time_utils import to_moscow_datetime, utc_now
from app.work_points import CONTRACTOR_POINT_LABELS
from app.services.user_agent import (
    is_mobile_phone_user_agent,
    visit_browser_label,
    visit_device_label,
    visit_os_label,
)
from app.services.uid_service import build_task_uid, cell_hash, normalize_text, split_cell_remarks, stable_hash
from app.services.remark_entities import split_task_into_entities
from app.services.remark_format import remark_plain_text_html, remark_sentence_lines_html
from app.two_factor import generate_totp_secret, provisioning_uri, qr_svg_data_uri, verify_totp

bp = Blueprint("main", __name__)

ADDENDUM_STATUS_NONE = "none"
ADDENDUM_STATUS_NEEDED = "needed"
ADDENDUM_STATUS_SIGNED = "signed"
ADDENDUM_STATUS_LABELS = {
    ADDENDUM_STATUS_NONE: "Нет",
    ADDENDUM_STATUS_NEEDED: "Не подписано",
    ADDENDUM_STATUS_SIGNED: "Подписано",
}
MESSENGER_ENDPOINTS = {
    "main.messenger_thread",
    "main.messenger_send",
    "main.messenger_read",
    "main.messenger_error_replies_read",
}


def _asc_nulls_last(column):
    return column.is_(None).asc(), column.asc()


@bp.route("/service-worker.js")
def service_worker():
    response = current_app.send_static_file("service-worker.js")
    response.headers["Content-Type"] = "application/javascript; charset=utf-8"
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@bp.route("/service-worker-reset")
def service_worker_reset():
    html = """<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Обновление CRM</title></head><body><p>Обновляем приложение...</p><script>
    (() => {
      let finished = false;
      const openCrm = () => {
        if (finished) return;
        finished = true;
        window.location.replace('/?worker=v40');
      };
      navigator.serviceWorker?.addEventListener('controllerchange', openCrm, { once: true });
      navigator.serviceWorker?.register('/service-worker.js?v=v41-filter-and-favicon', { scope: '/', updateViaCache: 'none' })
        .then(registration => registration.update())
        .catch(() => {})
        .finally(() => window.setTimeout(openCrm, 1200));
    })();
    </script></body></html>"""
    response = current_app.response_class(html, content_type="text/html; charset=utf-8")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


MANUAL_WRITEOFF_COMMENT_PREFIX = "__manual_writeoff__:"
TRUE_SETTING_VALUES = {"1", "true", "yes", "on", "да", "checked"}


def _setting_bool(key: str, default: bool = False) -> bool:
    value = get_setting(key, "1" if default else "0")
    return str(value or "").strip().lower() in TRUE_SETTING_VALUES


def _set_setting_bool(key: str, enabled: bool) -> None:
    set_setting(key, "1" if enabled else "0")


def _setting_csv(key: str) -> set[str]:
    value = get_setting(key, "") or ""
    return {item.strip() for item in str(value).split(",") if item.strip()}


def _set_setting_csv(key: str, values) -> None:
    cleaned = sorted({str(value).strip() for value in values if str(value).strip()})
    set_setting(key, ",".join(cleaned))


def _objects_support_roles() -> set[str]:
    if get_setting("objects_support_roles") is not None:
        return _setting_csv("objects_support_roles")
    return set(ROLE_LABELS) - WORKER_ROLES


def _role_shows_support(role: str) -> bool:
    from app.role_settings import definitions

    policy = definitions().get(role, {})
    return policy.get("show_support", role in _objects_support_roles())


PROJECT_RECORD_ENDPOINTS = {
    "main.inspections",
    "main.records", "main.records_availability", "main.records_availability_page",
    "main.record_slot_toggle", "main.record_slots_close_interval", "main.record_new",
    "main.record_detail", "main.record_status", "main.records_download", "main.record_apartment_new",
    "main.records_call_list", "main.records_call_list_comment", "main.records_call_list_comment_delete",
    "main.records_call_list_visibility",
}

PROJECT_WORKFLOW_ENDPOINTS = PROJECT_RECORD_ENDPOINTS | {
    "main.appeals", "main.appeal_new", "main.appeal_detail", "main.appeal_status", "main.appeal_attachment", "main.appeal_delete",
}


SECTION_LOCK_CHOICES = [
    {
        "key": "objects",
        "label": "Объекты",
        "icon": "bi-buildings",
        "endpoints": {
            "main.objects", "main.object_new", "main.object_edit", "main.object_delete",
            "main.object_delete_confirm", "main.object_open", "main.object_order",
        },
    },
    {"key": "dashboard", "label": "Главная", "icon": "bi-grid-1x2", "endpoints": {"main.dashboard", "main.dashboard_legacy"}},
    {
        "key": "remarks",
        "label": "Замечания",
        "icon": "bi-card-checklist",
        "endpoints": {
            "main.task_list", "main.task_detail", "main.task_new", "main.task_delete", "main.remark_suggestions",
            "main.task_recognition", "main.update_task", "main.add_task_comment", "main.delete_task_comment", "main.quick_status",
            "main.inline_update_text", "main.split_task_remark", "main.update_task_point",
            "main.remarks_excel_selection", "main.export_tasks", "main.export_category_tasks",
            "main.export_category_tasks_pdf", "main.export_source_with_strikes",
        },
    },
    {
        "key": "contractors",
        "label": "Подрядчики",
        "icon": "bi-person-gear",
        "endpoints": {
            "main.contractors_list", "main.contractor_directory_excel", "main.contractors_export", "main.contractors_excel_selection",
            "main.contractor_directory", "main.contractor_points", "main.contractor_response_statuses", "main.contractor_new", "main.contractor_edit", "main.contractor_delete",
        },
    },
    {
        "key": "apartments",
        "label": "Помещения",
        "icon": "bi-building",
        "endpoints": {
            "main.premise_new", "main.apartments", "main.apartments_export", "main.apartment_remarks_export", "main.apartments_remarks_export", "main.apartment_source_export", "main.apartment_detail", "main.update_apartment_po_status",
            "main.update_apartment_inspection_status", "main.update_apartment_inspection_date", "main.update_apartment_inspection_note",
            "main.delete_apartment_inspection_date", "main.update_apartment_comment", "main.update_apartment_office_manager_comment",
            "main.update_apartment_avr_status", "main.update_apartment_app_status", "main.update_apartment_addendum_status", "main.update_apartment_details",
        },
    },
    {"key": "avr", "label": "АВР", "icon": "bi-file-earmark-check", "endpoints": {"main.avr"}},
    {
        "key": "assignments",
        "label": "Выдача задач",
        "icon": "bi-person-check",
        "endpoints": {
            "main.assignments", "main.assignment_unassign", "main.assignment_delete_from_employee", "main.assignment_task_priority", "main.assignment_comment_delete", "main.assignment_worker_instruction",
            "main.assignment_issued_employee_export", "main.assignment_manual_task_new",
        },
    },
    {
        "key": "report",
        "label": "Отчет",
        "icon": "bi-file-earmark-bar-graph",
        "endpoints": {
            "main.work_report", "main.work_report_export", "main.assignments_report",
            "main.assignments_report_worker_pdf",
        },
    },
    {
        "key": "materials",
        "label": "Расход материалов",
        "icon": "bi-box-seam",
        "endpoints": {
            "main.materials", "main.material_balance_delete", "main.material_request_detail",
            "main.material_request_rename", "main.material_request_update", "main.material_request_delete",
            "main.material_requests_bulk_delete", "main.material_request_export", "main.material_writeoff_edit",
            "main.material_writeoff_delete", "main.material_writeoffs_bulk_delete", "main.material_expense_export",
            "main.material_request_new", "main.material_writeoff_new", "main.material_writeoff_submit", "main.material_manual_task_new",
        },
    },
    {
        "key": "glass",
        "label": "Замеры",
        "icon": "bi-window",
        "endpoints": {
            "main.glass_measurements", "main.glass_need_measure", "main.glass_measurement_save",
            "main.glass_measurement_add",
            "main.glass_measurement_return_to_all", "main.glass_status_update", "main.glass_order_export", "main.glass_create_material_request",
            "main.glass_measurements_delete", "main.glass_order", "main.glass_manual_task_new",
        },
    },
    {
        "key": "users",
        "label": "Пользователи",
        "icon": "bi-people",
        "endpoints": {
            "main.users", "main.user_new", "main.user_update_projects", "main.user_update_city", "main.project_groups_save", "main.project_group_delete", "main.project_group_order",
            "main.user_set_password", "main.user_set_password_page",
            "main.user_delete_confirm", "main.user_delete",
        },
    },
    {
        "key": "service",
        "label": "Импорт, синхронизация и распределение",
        "icon": "bi-sliders",
        "endpoints": {
            "main.upload_excel", "main.sync_logs", "main.sync_log_details", "main.delete_sync_log",
            "main.rollback_sync_log",
            "main.sync_conflicts", "main.resolve_conflict",
            "main.resolve_conflicts_bulk", "main.mapping_settings",
        },
    },
    {
        "key": "site_errors",
        "label": "Для разработчика",
        "icon": "bi-bug",
        "endpoints": {
            "main.site_errors",
            "main.site_error_close",
            "main.site_error_delete",
            "main.developer_delete_logs",
            "main.developer_delete_log_undo",
            "main.developer_statistics",
            "main.developer_statistics_visits",
            "main.developer_statistics_sources",
            "main.developer_updates", "main.developer_update_edit", "main.developer_update_withdraw",
            "main.developer_message_send", "main.developer_message_revoke", "main.developer_update_delete", "main.developer_message_delete",
        },
    },
    {"key": "appeals", "label": "Обращения", "icon": "bi-chat-square-text",
     "endpoints": {"main.appeals", "main.appeal_new", "main.appeal_detail", "main.appeal_edit", "main.appeal_status", "main.appeal_attachment", "main.appeal_delete"}},
    {"key": "records", "label": "Записи", "icon": "bi-calendar2-week",
     "endpoints": PROJECT_RECORD_ENDPOINTS},
    {
        "key": "worker_tasks",
        "label": "Мои задачи сотрудников",
        "icon": "bi-check2-square",
        "endpoints": {"main.my_tasks", "main.worker_offline_snapshot", "main.worker_offline_operation", "main.my_task_done", "main.my_task_return", "main.my_task_status", "main.my_task_comment", "main.my_task_comment_delete", "main.my_task_measurement", "main.my_task_measurement_delete"},
    },
]


# Existing saved sub-section locks are retained and shown on their parent control.
SECTION_LOCK_GROUPS = [
    ("dashboard", "Главная", {"dashboard"}),
    ("remarks", "Замечания", {"remarks"}),
    ("contractors", "Подрядчики", {"contractors"}),
    ("apartments", "Помещения", {"apartments"}),
    ("avr", "АВР", {"avr"}),
    ("materials", "Расход материалов", {"materials"}),
    ("glass", "Замеры", {"glass"}),
    ("assignments", "Выдача задач", {"assignments", "worker_tasks"}),
    ("appeals", "Обращения", {"appeals"}),
    ("records", "Записи", {"records"}),
    ("report", "Отчет", {"report"}),
    ("site_errors", "Для разработчика", {"site_errors"}),
]


def _blocked_section_keys():
    saved = _setting_csv("blocked_site_sections")
    # The former Objects + Home control now closes Home alone.
    if "objects" in saved:
        saved.add("dashboard")
    return set().union(*(members for key, _, members in SECTION_LOCK_GROUPS if key in saved or members & saved))


def _section_lock_controls():
    icons = {choice["key"]: choice["icon"] for choice in SECTION_LOCK_CHOICES}
    return [{"key": key, "label": label, "icon": icons.get(key, "bi-gear")}
            for key, label, _ in SECTION_LOCK_GROUPS]


def _section_lock_choice_for_endpoint(endpoint: str | None):
    if not endpoint or endpoint == "main.site_settings":
        return None
    for choice in SECTION_LOCK_CHOICES:
        if endpoint in choice["endpoints"]:
            return choice
    return None


def _maintenance_response(
    *,
    title: str = "Технические работы",
    message: str = "На сайте ведутся технические работы",
    subtitle: str = "Мы уже обновляем систему и скоро вернём доступ. Пожалуйста, попробуйте зайти немного позже.",
    hint: str = "Доступ для инженера остаётся открытым, чтобы завершить настройку сайта.",
):
    return render_template(
        "maintenance.html",
        title=title,
        message=message,
        subtitle=subtitle,
        hint=hint,
    ), 503


def _blocked_section_response(section_label: str):
    return _maintenance_response(
        title=f"{section_label} временно закрыт",
        message=f"Раздел «{section_label}» временно закрыт",
        subtitle="Мы готовим обновление этого раздела. Как только работы будут завершены, доступ снова появится автоматически.",
    )


def _refresh_sync_dashboard_settings(project_id: int) -> None:
    latest_log = (
        SyncLog.query.filter(
            SyncLog.project_id == project_id,
            SyncLog.status == "success",
            SyncLog.rolled_back_at.is_(None),
        )
        .order_by(SyncLog.started_at.desc())
        .first()
    )
    if latest_log:
        set_setting("last_sync_at", latest_log.started_at.isoformat())
        set_setting("last_sync_source", latest_log.source_name or latest_log.source_type)
    else:
        set_setting("last_sync_at", "—")
        set_setting("last_sync_source", "—")


def _active_running_sync_log(project_id: int) -> SyncLog | None:
    return (
        SyncLog.query.filter(
            SyncLog.project_id == project_id,
            SyncLog.status == "running",
        )
        .order_by(SyncLog.started_at.desc(), SyncLog.id.desc())
        .first()
    )


RU_WEEKDAYS = {
    0: "понедельник",
    1: "вторник",
    2: "среда",
    3: "четверг",
    4: "пятница",
    5: "суббота",
    6: "воскресенье",
}
RU_MONTHS_GENITIVE = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}


def _display_date(value: date | datetime | None = None) -> date:
    value = value or date.today()
    if isinstance(value, datetime):
        return value.date()
    return value


def format_ru_date(value: date | datetime | None = None) -> str:
    value = _display_date(value)
    return f"{value.day} {RU_MONTHS_GENITIVE.get(value.month, '')} {value.year}".strip()


def format_ru_day_month(value: date | datetime | None = None) -> str:
    value = _display_date(value)
    return f"{value.day} {RU_MONTHS_GENITIVE.get(value.month, '')}".strip()


def format_ru_datetime(value: datetime | None = None) -> str:
    value = to_moscow_datetime(value or utc_now())
    return f"{format_ru_date(value)} {value.strftime('%H:%M')}"


def format_ru_weekday(value: date | datetime | None = None) -> str:
    value = _display_date(value)
    return RU_WEEKDAYS.get(value.weekday(), "")


def _parse_history_date_value(value: object) -> date | datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (date, datetime)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if len(text) <= 10:
            return date.fromisoformat(text[:10])
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _history_actor_label(change: ChangeLog) -> str:
    if change.user:
        label = (change.user.full_name or change.user.username or "").strip()
        normalized_label = re.sub(r"[\s_-]+", " ", label).strip().casefold()
        if normalized_label == ("co" + "dex mobile"):
            return "Моб.Устройство"
        return label
    return "Синхронизация"


def _history_responsible_label(value: object, users_cache: dict[int, str]) -> str:
    text = str(value or "").strip()
    if not text:
        return "не назначен"
    if not text.isdigit():
        return text
    user_id = int(text)
    cached = users_cache.get(user_id)
    if cached is not None:
        return cached
    user = db.session.get(User, user_id)
    label = (user.full_name or user.username) if user else f"пользователь #{user_id}"
    users_cache[user_id] = label
    return label


def _history_field_value(field_name: str | None, value: object, users_cache: dict[int, str]) -> str:
    text = str(value or "").strip()
    if field_name == "status":
        return TASK_STATUSES.get(text, {}).get("label", text or "не задан")
    if field_name == "avr_status":
        return "Подписан" if text == AVR_STATUS_SIGNED else ("Нужен" if text == AVR_STATUS_NEEDED else (text or "не задан"))
    if field_name == "addendum_status":
        return ADDENDUM_STATUS_LABELS.get(text, text or "не задано")
    if field_name == "app_deadline_status":
        return _app_status_label(text) if text else "не задано"
    if field_name in {"apartment_mode", "mode"}:
        return {"app": "АПП", "accepted": "АПП", "not_accepted": "не принята", "unsold": "не продана"}.get(text, text or "не задано")
    if field_name in {"avr_signed_date", "addendum_signed_date", "deadline_date", "app_deadline_date", "remark_deadline_date", "apartment_inspection_date"}:
        parsed = _parse_history_date_value(value)
        return format_ru_date(parsed) if parsed else (text or "не задана")
    if field_name == "responsible_id":
        return _history_responsible_label(value, users_cache)
    if field_name in {"planned_date", "completed_date"}:
        parsed = _parse_history_date_value(value)
        return format_ru_date(parsed) if parsed else "не задана"
    if field_name == "comment":
        return text or "пусто"
    if field_name in {"apartment_comment", "apartment_inspection_note", "apartment_office_manager_comment"}:
        return text or "пусто"
    if field_name == "po_status":
        return PO_STATUS_LABELS.get(text, text or "не задан")
    if field_name == "description":
        return text or "пусто"
    if field_name == "is_missing_in_latest_sync":
        return "да" if text.lower() in {"1", "true", "yes"} else "нет"
    return text or "не задано"


def _split_glass_size_comment(value: str | None) -> tuple[str, str]:
    text = str(value or "").strip()
    if not text:
        return "", ""
    if " — " in text:
        size_text, comment = text.split(" — ", 1)
        return size_text.strip(), comment.strip()
    return text, ""


def _compact_history_text(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _manual_split_history_text(change: ChangeLog, task_text: str) -> str:
    first_part = ""
    second_part = ""
    try:
        payload = json.loads(str(change.new_value or ""))
        if isinstance(payload, dict):
            first_part = _compact_history_text(payload.get("first"))
            second_part = _compact_history_text(payload.get("second"))
    except (TypeError, ValueError, json.JSONDecodeError):
        pass

    if not first_part and change.action == "manual_split":
        first_part = _compact_history_text(change.old_value)
    if not second_part:
        second_part = _compact_history_text(change.new_value if change.action == "manual_split_created" else task_text)
    if not second_part and task_text:
        second_part = _compact_history_text(task_text)

    if first_part and second_part:
        return f"Замечание разделено на две части. 1 часть — «{first_part}». 2 часть — «{second_part}»."
    if second_part:
        return f"Замечание разделено на две части. 2 часть — «{second_part}»."
    return "Замечание разделено на две части."


def _build_change_history_entry(change: ChangeLog, task: Task | None = None, users_cache: dict[int, str] | None = None) -> dict[str, str]:
    users_cache = users_cache or {}
    field_name = change.field_name or ""
    old_value = _history_field_value(field_name, change.old_value, users_cache)
    new_value = _history_field_value(field_name, change.new_value, users_cache)
    actor = _history_actor_label(change)
    point_label = ""
    if task and task.work_point:
        point_label = task.work_point.display_name
    task_text = str(task.description or task.source_cell_value or "").strip() if task else ""
    summary_class = ""

    if change.action == "status_change":
        if task_text:
            point_label = task_text
        if (change.new_value or "") == "problem":
            problem_text = str(task.comment or "").strip() if task else ""
            summary = f"Проблема: «{problem_text}»." if problem_text else "Проблема."
            summary_class = "timeline-summary-danger"
        elif not change.user and (change.old_value or "") not in DONE_STATUSES and (change.new_value or "") in DONE_STATUSES:
            summary = f"Синхронизация отметила замечание выполненным и зачеркнула его: было «{old_value}», стало «{new_value}»."
        elif not change.user:
            summary = f"Синхронизация изменила статус замечания: было «{old_value}», стало «{new_value}»."
        elif field_name == "avr_status":
            summary = (
                f"Статус АВР помещения изменён: было «{old_value}», стало «{new_value}»."
                if change.user
                else f"Синхронизация изменила статус АВР помещения: было «{old_value}», стало «{new_value}»."
            )
        elif field_name == "avr_signed_date":
            summary = (
                f"Дата подписания АВР изменена: была «{old_value}», стала «{new_value}»."
                if change.user
                else f"Синхронизация изменила дату подписания АВР: была «{old_value}», стала «{new_value}»."
            )
        else:
            summary = f"Статус замечания изменён: было «{old_value}», стало «{new_value}»."
    elif change.action == "field_update":
        if field_name == "status":
            if task_text:
                point_label = task_text
            summary = (
                f"Синхронизация изменила статус замечания: было «{old_value}», стало «{new_value}»."
                if not change.user
                else f"Статус замечания изменён: было «{old_value}», стало «{new_value}»."
            )
        elif field_name == "responsible_id":
            summary = (
                f"Синхронизация изменила исполнителя: был «{old_value}», стал «{new_value}»."
                if not change.user
                else f"Исполнитель изменён: был «{old_value}», стал «{new_value}»."
            )
        elif field_name == "planned_date":
            summary = (
                f"Синхронизация изменила плановую дату: была «{old_value}», стала «{new_value}»."
                if not change.user
                else f"Плановая дата изменена: была «{old_value}», стала «{new_value}»."
            )
        elif field_name == "comment":
            summary = (
                f"Синхронизация изменила комментарий к замечанию: было «{old_value}», стало «{new_value}»."
                if not change.user
                else f"Комментарий к замечанию изменён: было «{old_value}», стало «{new_value}»."
            )
        elif field_name == "description":
            summary = (
                f"Синхронизация изменила текст замечания: было «{old_value}», стало «{new_value}»."
                if not change.user
                else f"Замечание отредактировано. Было — «{old_value}». Стало — «{new_value}»."
            )
        else:
            field_label = {
                "status": "Статус",
                "responsible_id": "Исполнитель",
                "planned_date": "Плановая дата",
                "comment": "Комментарий",
                "description": "Текст замечания",
            }.get(field_name, field_name or "Поле")
            summary = (
                f"Синхронизация изменила поле «{field_label}»: было «{old_value}», стало «{new_value}»."
                if not change.user
                else f"{field_label} изменён: было «{old_value}», стало «{new_value}»."
            )
    elif change.action == "apartment_field_update":
        apartment_field_summaries = {
            "construction_number": (
                "Синхронизация изменила строительный номер",
                "Строительный номер изменён",
                "был",
                "стал",
            ),
            "owner_name": (
                "Синхронизация изменила ФИО собственника",
                "ФИО собственника изменено",
                "было",
                "стало",
            ),
            "phone": (
                "Синхронизация изменила номер телефона",
                "Номер телефона изменён",
                "был",
                "стал",
            ),
            "finishing_type": (
                "Синхронизация изменила отделку",
                "Отделка изменена",
                "была",
                "стала",
            ),
            "apartment_mode": (
                "Синхронизация изменила режим помещения",
                "Режим помещения изменён",
                "был",
                "стал",
            ),
            "apartment_inspection_status": (
                "Синхронизация изменила статус осмотра помещения",
                "Статус осмотра помещения изменён",
                "был",
                "стал",
            ),
            "apartment_inspection_date": (
                "Синхронизация изменила дату осмотра помещения",
                "Дата осмотра помещения изменена",
                "была",
                "стала",
            ),
            "apartment_inspection_note": (
                "Синхронизация изменила комментарий инженеров",
                "Комментарий инженеров изменён",
                "было",
                "стало",
            ),
            "apartment_comment": (
                "Синхронизация изменила комментарий офиса",
                "Комментарий офиса изменён",
                "было",
                "стало",
            ),
            "apartment_office_manager_comment": (
                "Синхронизация изменила комментарий Офис-менеджера",
                "Комментарий Офис-менеджера изменён",
                "было",
                "стало",
            ),
            "po_status": (
                "Синхронизация изменила внутренний статус помещения",
                "Внутренний статус помещения изменён",
                "было",
                "стало",
            ),
            "avr_status": (
                "Синхронизация изменила статус АВР помещения",
                "Статус АВР помещения изменён",
                "было",
                "стало",
            ),
            "avr_signed_date": (
                "Синхронизация изменила дату подписания АВР",
                "Дата подписания АВР изменена",
                "была",
                "стала",
            ),
            "deadline_date": (
                "Синхронизация изменила дату подписания АПП",
                "Дата подписания АПП изменена",
                "была",
                "стала",
            ),
            "app_deadline_date": (
                "Синхронизация изменила срок устранения замечаний",
                "Срок устранения замечаний изменён",
                "был",
                "стал",
            ),
            "remark_deadline_date": (
                "Синхронизация изменила срок устранения замечаний",
                "Срок устранения замечаний изменён",
                "был",
                "стал",
            ),
            "app_deadline_status": (
                "Синхронизация изменила статус АПП",
                "Статус АПП изменён",
                "был",
                "стал",
            ),
            "addendum_status": (
                "Синхронизация изменила статус доп. соглашения",
                "Статус доп. соглашения изменён",
                "был",
                "стал",
            ),
            "addendum_signed_date": (
                "Синхронизация изменила дату подписания доп. соглашения",
                "Дата подписания доп. соглашения изменена",
                "была",
                "стала",
            ),
        }
        sync_prefix, user_prefix, old_word, new_word = apartment_field_summaries.get(
            field_name,
            (
                f"Синхронизация изменила поле помещения «{field_name or 'Поле'}»",
                f"Поле помещения «{field_name or 'Поле'}» изменено",
                "было",
                "стало",
            ),
        )
        prefix = sync_prefix if not change.user else user_prefix
        summary = f"{prefix}: {old_word} «{old_value}», {new_word} «{new_value}»."
        point_label = "Помещение"
    elif change.action == "manual_created":
        summary = f"Замечание добавлено вручную: «{str(change.new_value or '').strip() or 'без текста'}»."
    elif change.action in {"manual_split", "manual_split_created"}:
        summary = _manual_split_history_text(change, task_text)
    elif change.action == "manual_assignment_created":
        summary = f"Задача выдана вручную: «{str(change.new_value or '').strip() or 'без текста'}»."
    elif change.action == "manual_act_created":
        summary = f"Замечание добавлено вручную из акта: «{str(change.new_value or '').strip() or 'без текста'}»."
    elif change.action == "pdf_recognition_created":
        summary = f"Замечание добавлено после распознавания PDF: «{str(change.new_value or '').strip() or 'без текста'}»."
    elif change.action == "comment_added":
        summary = f"Добавлен новый комментарий: «{str(change.new_value or '').strip() or 'без текста'}»."
    elif change.action == "comment_deleted":
        summary = "Комментарий удалён."
    elif change.action == "created_from_sync":
        summary = f"Замечание добавлено из синхронизации: «{str(change.new_value or '').strip() or 'без названия источника'}»."
    elif change.action == "restored_after_manual_reopen":
        summary = "Замечание возвращено в актуальные после ручного возврата в работу. Оно снова учитывается в поиске и готовности помещения."
    elif change.action == "missing_in_latest_sync":
        summary = "После синхронизации замечание пропало из последней загруженной таблицы."
    elif change.action in {"source_header_point_repaired", "legacy_named_point_repaired", "retired_source_column_excluded"}:
        reason = {
            "source_header_point_repaired": "Пункт исправлен по заголовку исходной таблицы",
            "legacy_named_point_repaired": "Пункт исправлен по прежнему названию",
            "retired_source_column_excluded": "Замечание архивировано: столбец исключён из исходной таблицы",
        }[change.action]
        summary = f"{reason}. Пункт: было № {old_value}, стало № {new_value} (ID в CRM)."
    elif change.action == "retired_point_duplicate_merged":
        summary = f"Дубликат замечания № {old_value} объединён с замечанием № {new_value}."
    elif change.action == "retired_point_unmatched_archived":
        summary = f"Замечание архивировано: для прежнего пункта (ID {old_value}) не найдено соответствие."
    elif change.action == "retired_point_completion_preserved":
        summary = f"Отметка о выполнении перенесена из замечания № {new_value}."
    elif change.action == "retired_point_state_preserved":
        summary = "Сохранено прежнее состояние дубликата перед объединением."
    elif change.action == "retired_point_review_preserved":
        summary = "Сохранено решение по классификации пункта дубликата перед объединением."
    else:
        summary = f"Системная операция «{change.action}»."
        if field_name:
            summary += f" Поле «{field_name}»."
        if change.old_value is not None or change.new_value is not None:
            summary += f" Было «{old_value}», стало «{new_value}»."

    return {
        "timestamp": format_ru_datetime(change.created_at),
        "actor": actor,
        "point_label": point_label,
        "summary": summary,
        "summary_class": summary_class,
    }


def _is_legacy_problem_comment_change(change: ChangeLog, task: Task | None) -> bool:
    """Hide the old extra comment event that was written with Problem status."""
    if not task or change.action != "field_update" or change.field_name != "comment":
        return False
    if not change.created_at:
        return False
    for related in task.changes:
        if related.action != "status_change" or related.field_name != "status" or related.new_value != "problem":
            continue
        if related.user_id != change.user_id or not related.created_at:
            continue
        if abs((related.created_at - change.created_at).total_seconds()) <= 5:
            return True
    return False


def _save_site_error(message: str, kind: str = "user", traceback_text: str | None = None, page_url: str | None = None) -> SiteErrorReport | None:
    message = (message or "").strip()
    if not message:
        return None
    try:
        project = selected_project()
    except Exception:
        project = None
    try:
        user_id = current_user.id if current_user.is_authenticated else None
    except Exception:
        user_id = None
    report = SiteErrorReport(
        project_id=project.id if project else None,
        user_id=user_id,
        kind=kind,
        message=message[:5000],
        page_url=(page_url or request.form.get("page_url") or request.referrer or request.url or "")[:500],
        user_agent=(request.headers.get("User-Agent") or "")[:500],
        ip_address=client_ip()[:80],
        traceback_text=(traceback_text or None),
        status="new",
    )
    db.session.add(report)
    db.session.commit()
    return report


def _record_deletion_action(
    action_key: str,
    entity_type: str,
    entity_id: int | None,
    entity_title: str,
    description: str,
    snapshot: dict | None,
    project_id: int | None = None,
) -> DeletionActionLog | None:
    """Write a restorable deletion/unassignment action into developer logs."""
    try:
        log = DeletionActionLog(
            project_id=project_id,
            user_id=current_user.id if current_user.is_authenticated else None,
            action_key=(action_key or "")[:80],
            entity_type=(entity_type or "")[:80],
            entity_id=entity_id,
            entity_title=(entity_title or "")[:255],
            description=(description or "")[:2000],
            snapshot_json=json.dumps(snapshot or {}, ensure_ascii=False, default=str),
            is_undone=False,
        )
        db.session.add(log)
        return log
    except Exception:
        current_app.logger.exception("Failed to record deletion action")
        return None


def _snapshot_model(obj, extra: dict | None = None) -> dict:
    snapshot = {}
    for column in getattr(getattr(obj, "__table__", None), "columns", []):
        value = getattr(obj, column.name, None)
        if isinstance(value, (datetime, date)):
            value = value.isoformat()
        snapshot[column.name] = value
    if extra:
        snapshot.update(extra)
    return snapshot


def _record_simple_deletion(
    action_key: str,
    entity_type: str,
    obj,
    entity_title: str,
    description: str,
    project_id: int | None = None,
    extra: dict | None = None,
) -> DeletionActionLog | None:
    return _record_deletion_action(
        action_key,
        entity_type,
        getattr(obj, "id", None),
        entity_title,
        description,
        _snapshot_model(obj, extra),
        project_id=project_id,
    )


def _snapshot_children(items) -> list[dict]:
    return [_snapshot_model(item) for item in list(items or [])]


def _coerce_snapshot_value(model_cls, field_name: str, value):
    if value is None:
        return None
    column = getattr(getattr(model_cls, "__table__", None), "columns", {}).get(field_name)
    if column is None:
        return value
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        return value
    except Exception:
        return value
    if python_type is datetime:
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if python_type is date:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            return None
    if python_type is bool:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on", "да"}
    if python_type is int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if python_type is float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if python_type is str:
        return str(value)
    return value


def _restore_model_from_snapshot(model_cls, snapshot: dict, *, force: dict | None = None, skip: set[str] | None = None):
    if not isinstance(snapshot, dict) or not snapshot:
        return None
    force = force or {}
    skip = set(skip or set())
    columns = getattr(getattr(model_cls, "__table__", None), "columns", [])
    entity_id = snapshot.get("id")
    if entity_id:
        try:
            existing_id = int(entity_id)
        except (TypeError, ValueError):
            existing_id = None
        if existing_id and db.session.get(model_cls, existing_id):
            raise ValueError("Запись уже существует")
    obj = model_cls()
    for column in columns:
        name = column.name
        if name in skip or name in force or name not in snapshot:
            continue
        setattr(obj, name, _coerce_snapshot_value(model_cls, name, snapshot.get(name)))
    for name, value in force.items():
        setattr(obj, name, _coerce_snapshot_value(model_cls, name, value))
    db.session.add(obj)
    db.session.flush()
    return obj


def _restore_children_from_snapshots(model_cls, rows: list[dict], *, force: dict) -> int:
    restored = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            _restore_model_from_snapshot(model_cls, row, force=force)
            restored += 1
        except ValueError:
            continue
    return restored


def _mark_deletion_log_undone(log: DeletionActionLog) -> None:
    log.is_undone = True
    log.undone_at = utc_now()
    log.undone_by_user_id = current_user.id


PO_STATUS_NOT_READY = "not_ready"
PO_STATUS_DO_NOT_INVITE = "do_not_invite"
PO_STATUS_TO_THROW = "to_throw"
PO_STATUS_THROWN = "thrown"
PO_STATUS_PO = "po"
PO_STATUS_LABELS = {
    PO_STATUS_NOT_READY: "Не готова",
    PO_STATUS_DO_NOT_INVITE: "Не приглашать",
    PO_STATUS_TO_THROW: "Сверить(ПО)",
    PO_STATUS_THROWN: "Приглашаем",
    PO_STATUS_PO: "По",
}
PO_STATUS_CLASSES = {
    PO_STATUS_NOT_READY: "status-pill-danger",
    PO_STATUS_DO_NOT_INVITE: "status-pill-muted",
    PO_STATUS_TO_THROW: "status-pill-warning",
    PO_STATUS_THROWN: "status-pill-info",
    PO_STATUS_PO: "status-pill-success",
}
WALL_POINT_NUMBERS = {"11"}


def _object_creation_day_bounds() -> tuple[datetime, datetime]:
    day_start = datetime.combine(date.today(), time.min)
    return day_start, day_start + timedelta(days=1)


def _objects_created_today_by_user(user_id: int | None) -> int:
    if not user_id:
        return 0
    day_start, next_day = _object_creation_day_bounds()
    return Project.query.filter(
        Project.created_by_id == user_id,
        Project.created_at >= day_start,
        Project.created_at < next_day,
    ).count()


def can_open_object_creation(user: User | None = None) -> bool:
    user = user or current_user
    from app.role_settings import definitions, allowed
    if getattr(user, "is_authenticated", False) and user.role in definitions():
        return allowed(user, 'main.object_new')
    return bool(
        getattr(user, "is_authenticated", False)
        and (user.role == ROLE_ADMIN or user.role in OFFICE_MANAGER_ROLES)
    )


def object_creation_daily_limit(user: User | None = None) -> int | None:
    user = user or current_user
    if not can_open_object_creation(user):
        return 0
    if user.role == ROLE_ADMIN:
        return None
    if user.role in OFFICE_ROLES:
        return 3
    return 1


def can_create_object_today(user: User | None = None) -> bool:
    user = user or current_user
    limit = object_creation_daily_limit(user)
    if limit is None:
        return True
    if not limit:
        return False
    return _objects_created_today_by_user(user.id) < limit


def object_creation_limit_message(user: User | None = None) -> str:
    limit = object_creation_daily_limit(user)
    if limit == 3:
        return "Можно добавить только 3 объекта в сутки."
    return "Можно добавить только 1 объект в сутки."


def _messenger_is_available(user: User | None = None) -> bool:
    return False


def _developer_user() -> User | None:
    candidates = User.query.filter(User.role == ROLE_ADMIN).order_by(User.id.asc()).all()
    if not candidates:
        return None
    for user in candidates:
        identity = f"{user.full_name or ''} {user.username or ''}".lower()
        if "владимир" in identity and "худовердиев" in identity:
            return user
    return candidates[0]


def _messenger_unread_count(user: User | None = None) -> int:
    user = user or current_user
    if not _messenger_is_available(user):
        return 0
    unread_messages = ChatMessage.query.filter(
        ChatMessage.recipient_id == user.id,
        ChatMessage.read_at.is_(None),
    ).count()
    if user.role == ROLE_ADMIN:
        return unread_messages
    unread_replies = SiteErrorReport.query.filter(
        SiteErrorReport.user_id == user.id,
        SiteErrorReport.developer_reply.isnot(None),
        SiteErrorReport.user_reply_read_at.is_(None),
    ).count()
    return unread_messages + unread_replies

def role_section_access(endpoint):
    if not current_user.is_authenticated:
        return False
    from app.role_settings import allowed
    return allowed(current_user, endpoint)


@bp.app_context_processor
def role_permission_context():
    from app.role_settings import definitions
    return {'role_section_access': role_section_access, 'role_action_access': role_section_access, 'role_access_configured': current_user.is_authenticated and current_user.role in definitions()}


@bp.app_context_processor
def inject_globals():
    try:
        current_project = selected_project()
    except HTTPException:
        current_project = None
    mobile_switch_projects = []
    if current_user.is_authenticated:
        projects_query = Project.query.order_by(Project.name.asc(), Project.id.asc())
        mobile_switch_projects = [project for project in projects_query.all() if current_user.can_access_project(project)]
    new_site_errors_count = 0
    if current_user.is_authenticated and current_user.role == ROLE_ADMIN:
        error_query = SiteErrorReport.query.filter(SiteErrorReport.status == "new")
        # Developer inbox is global on every page, independent of the selected object.
        new_site_errors_count = error_query.count()
    new_appeals_count = 0
    if can_use_project_workflows(current_user):
        appeals_query = Appeal.query.filter(Appeal.status == "required")
        if current_project:
            appeals_query = appeals_query.filter(Appeal.project_id == current_project.id)
        elif not current_user.can_access_all_projects:
            appeals_query = appeals_query.filter(Appeal.project_id.in_(current_user.project_access_ids))
        new_appeals_count = appeals_query.count()
    return {
        "new_appeals_count": new_appeals_count,
        "can_use_project_workflows": can_use_project_workflows(current_user),
        "can_create_appeal": can_create_appeal(current_user),
        "can_export_data": current_user.is_authenticated and can_export(current_user),
        "TASK_STATUSES": TASK_STATUSES,
        "STATUS_DONE": STATUS_DONE,
        "DONE_STATUSES": DONE_STATUSES,
        "ROLE_LABELS": ROLE_LABELS,
        "ROLE_ADMIN": ROLE_ADMIN,
        "current_project": current_project,
        "mobile_switch_projects": mobile_switch_projects,
        "new_site_errors_count": new_site_errors_count,
        "can_view_task_comments": can_view_task_comments(current_user),
        "messenger_available": _messenger_is_available(),
        "messenger_unread_count": _messenger_unread_count(),
        "mobile_version_under_development": _setting_bool("mobile_version_under_development"),
        "site_maintenance_mode": _setting_bool("site_maintenance_mode"),
        "blocked_site_sections": _setting_csv("blocked_site_sections"),
        "section_lock_choices": SECTION_LOCK_CHOICES,
        "is_mobile_phone_request": _is_mobile_phone_request(),
        "inspection_hub_endpoints": PROJECT_RECORD_ENDPOINTS,
        "fmt_quantity": fmt_quantity,
        "display_material_name": display_material_name,
        "ru_plural": ru_plural,
        "task_word": task_word,
        "task_count_label": task_count_label,
        "format_ru_date": format_ru_date,
        "format_ru_weekday": format_ru_weekday,
        "remark_text": remark_sentence_lines_html,
        "remark_plain_text": remark_plain_text_html,
        "glass_measurement_action_label": glass_measurement_action_label,
        "short_user_display_name": short_user_display_name,
        "can_create_object_today": can_create_object_today,
        "can_open_object_creation": can_open_object_creation,
    }


def short_user_display_name(user: User | None) -> str:
    if not user:
        return ""
    full_name = str(user.full_name or "").strip()
    if full_name:
        parts = full_name.split()
        if len(parts) >= 3:
            return f"{parts[0]} {parts[1][0]}.{parts[2][0]}."
        if len(parts) >= 2:
            return f"{parts[0]} {parts[1][0]}."
        return parts[0]
    return str(user.username or "").strip()


def selected_project() -> Project | None:
    current_request = request._get_current_object()
    if getattr(g, '_selected_project_request', None) is current_request:
        return g._selected_project_value
    project = _resolve_selected_project()
    g._selected_project_request = current_request
    g._selected_project_value = project
    return project


def _resolve_selected_project() -> Project | None:
    # Если пользователь привязан к конкретному объекту, нельзя подменить объект
    # через session/current_project_id или прямую ссылку.
    from app.project_context import requested_project_id
    explicit_project_id = requested_project_id()
    if explicit_project_id is not None:
        project = db.session.get(Project, explicit_project_id)
        if project is None or not current_user.is_authenticated or not current_user.can_access_project(project):
            abort(404)
        return project
    project_id = session.get("current_project_id")
    if project_id:
        project = db.session.get(Project, project_id)
        if project and (not current_user.is_authenticated or current_user.can_access_project(project)):
            return project
        session.pop("current_project_id", None)
    if current_user.is_authenticated and not current_user.can_access_all_projects:
        project_ids = current_user.project_access_ids
        if len(project_ids) == 1:
            project = db.session.get(Project, next(iter(project_ids)))
            if project:
                session["current_project_id"] = project.id
                return project
    return None


def _is_local_redirect(target: str | None) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def _safe_redirect(target: str | None, fallback_endpoint: str = "main.dashboard"):
    return redirect(target if _is_local_redirect(target) else url_for(fallback_endpoint))


def _project_access_allowed(project: Project | None) -> bool:
    if project is None:
        return False
    return current_user.can_access_project(project)


def _abort_if_project_forbidden(project: Project | None) -> Project:
    if not _project_access_allowed(project):
        abort(404)
    return project


def _user_can_work_in_project(user: User | None, project: Project | None) -> bool:
    if not user or not project or not user.is_active:
        return False
    return user.role in WORKER_ROLES and user.can_access_project(project)


def _abort_if_user_outside_current_project(user: User | None, project: Project | None = None) -> User:
    project = project or selected_project()
    if user is None:
        abort(404)
    if current_user.role == ROLE_ADMIN:
        return user
    if project and not user.can_access_project(project):
        abort(404)
    return user


def _reject_protected_developer_user(user: User, action_label: str):
    if not is_protected_developer_user(user):
        return None
    flash(f"Этот аккаунт разработчика нельзя {action_label}.", "danger")
    return redirect(url_for("main.users"))


def _protected_user_ids(users: list[User]) -> set[int]:
    return {user.id for user in users if is_protected_developer_user(user)}


def _task_for_current_project(task_id: int, project: Project | None = None) -> Task:
    project = project or selected_project()
    if project is None:
        abort(404)
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    return task


def _role_home_endpoint() -> str:
    if current_user.role in WORKER_ROLES:
        return "main.my_tasks"
    if current_user.role == ROLE_VIEWER:
        return "main.dashboard"
    return "main.dashboard"


def _deny_or_redirect():
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return redirect(url_for(_role_home_endpoint()))
    abort(403)


WORKER_ALLOWED_ENDPOINTS = {
    "main.worker_offline_snapshot", "main.worker_offline_operation",
    "main.dashboard_legacy",
    "main.my_tasks",
    "main.my_inspections",
    "main.my_task_done",
    "main.my_task_return",
    "main.my_task_status",
    "main.my_task_comment",
    "main.my_task_comment_delete", "main.my_task_measurement", "main.my_task_measurement_delete",
    "main.account",
    "main.account_password",
    "main.report_error",
} | MESSENGER_ENDPOINTS

VIEWER_ALLOWED_GET_ENDPOINTS = {
    "main.updates_archive", "main.updates_card",
    "main.objects",
    "main.object_open",
    "main.dashboard",
    "main.dashboard_legacy",
    "main.task_list",
    "main.task_detail",
    "main.contractors_list",
    "main.apartments",
    "main.apartment_detail",
    "main.avr",
    "main.glass_measurements",
    "main.materials",
    "main.material_request_detail",
    "main.work_report",
    "main.account",
    "main.account_password",
}

OFFICE_FORBIDDEN_ENDPOINTS = {
    "main.assignments",
    "main.assignment_unassign",
    "main.assignment_delete_from_employee", "main.assignment_task_priority", "main.assignment_comment_delete", "main.assignment_worker_instruction",
    "main.assignment_manual_task_new",
    "main.assignment_issued_employee_export",
    "main.add_task_comment", "main.delete_task_comment",
    "main.update_apartment_po_status",
    "main.update_apartment_comment",
    "main.update_apartment_inspection_note",
    "main.glass_measurements",
    "main.glass_need_measure",
    "main.glass_measurement_add",
    "main.glass_measurement_save",
    "main.glass_measurement_return_to_all",
    "main.glass_status_update",
    "main.glass_order_export",
    "main.glass_create_material_request",
    "main.glass_measurements_delete",
    "main.glass_order",
    "main.glass_manual_task_new",
    "main.materials",
    "main.material_balance_delete",
    "main.material_request_detail",
    "main.material_request_rename",
    "main.material_request_update",
    "main.material_request_delete",
    "main.material_requests_bulk_delete",
    "main.material_request_export",
    "main.material_writeoff_edit",
    "main.material_writeoff_delete",
    "main.material_writeoffs_bulk_delete",
    "main.material_expense_export",
    "main.material_request_new",
    "main.material_writeoff_new",
    "main.material_writeoff_submit",
    "main.material_manual_task_new",
}

SUPERVISOR_FORBIDDEN_SECTION_KEYS = {"users", "service", "site_errors"}
SUPERVISOR_FORBIDDEN_ENDPOINTS = {
    "main.site_settings",
    "main.export_source_with_strikes",
}

OFFICE_MANAGER_FORBIDDEN_SECTION_KEYS = {"remarks", "contractors", "assignments", "materials", "glass"}
OFFICE_MANAGER_INSPECTION_ENDPOINTS = {
    "main.update_apartment_inspection_status",
    "main.update_apartment_inspection_date",
    "main.delete_apartment_inspection_date",
    "main.update_apartment_inspection_note",
}


@bp.before_request
def enforce_role_access():
    # Единая защита всех main-маршрутов: сначала аутентификация, затем доступ по роли.
    endpoint = request.endpoint or ""
    # Репорт ошибки доступен и со стартового экрана. Он всё равно защищён CSRF и rate limit.
    if endpoint in {"main.report_error", "main.service_worker", "main.service_worker_reset"}:
        return None

    if not current_user.is_authenticated:
        wants_json = (
            request.is_json
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.accept_mimetypes.best == "application/json"
        )
        if not wants_json and request.method in {"GET", "HEAD"} and endpoint in {"main.dashboard", "main.dashboard_legacy"}:
            from app.auth import login as login_view

            return login_view()
        return current_app.login_manager.unauthorized()

    from app.role_settings import definitions, refresh_custom_roles, allowed
    refresh_custom_roles()
    configured_role = definitions().get(current_user.role)
    g.role_access_granted = False
    if current_user.role != ROLE_ADMIN and configured_role:
        section = _section_lock_choice_for_endpoint(endpoint)
        common = {"main.objects", "main.object_open", "main.account", "main.account_password", "main.updates_archive", "main.updates_card"} | MESSENGER_ENDPOINTS
        if endpoint not in common:
            if endpoint in {'main.dashboard','main.dashboard_legacy'} and not allowed(current_user, endpoint):
                return redirect(url_for('main.objects'))
            if not allowed(current_user, endpoint, request.method not in {'GET','HEAD','OPTIONS'}):
                abort(403)
            g.role_access_granted = bool(section and section['key'] not in {'users','service','site_errors','worker_tasks'})
    locked_section = _section_lock_choice_for_endpoint(endpoint)
    if current_user.role != ROLE_ADMIN and locked_section and locked_section["key"] in _blocked_section_keys():
        return _blocked_section_response(locked_section["label"])

    if not g.role_access_granted and current_user.role == ROLE_SUPERVISOR and (
        endpoint in SUPERVISOR_FORBIDDEN_ENDPOINTS
        or (locked_section and locked_section["key"] in SUPERVISOR_FORBIDDEN_SECTION_KEYS)
    ):
        return _deny_or_redirect()

    if not g.role_access_granted and current_user.role == ROLE_OFFICE_MANAGER and (
        endpoint in OFFICE_MANAGER_INSPECTION_ENDPOINTS
        or (locked_section and locked_section["key"] in OFFICE_MANAGER_FORBIDDEN_SECTION_KEYS)
    ):
        return _deny_or_redirect()

    if (
        current_user.role in OFFICE_MANAGER_ROLES
        and locked_section
        and locked_section["key"] == "service"
    ):
        g.http_error_reason = "administrative_section_required"
        abort(403)

    if _setting_bool("site_maintenance_mode") and current_user.role != ROLE_ADMIN:
        return _maintenance_response()

    if not g.role_access_granted and current_user.role in OFFICE_ROLES and endpoint in OFFICE_FORBIDDEN_ENDPOINTS and not (
        (current_user.role == ROLE_OFFICE_MANAGER and endpoint == "main.update_apartment_po_status")
        or (current_user.role == ROLE_OFFICE and endpoint in {"main.assignments", "main.assignment_unassign", "main.assignment_delete_from_employee", "main.assignment_task_priority", "main.assignment_comment_delete", "main.assignment_worker_instruction", "main.assignment_manual_task_new", "main.assignment_issued_employee_export"})
    ):
        return _deny_or_redirect()

    is_mobile_phone = _is_mobile_phone_request()
    if (
        is_mobile_phone
        and _setting_bool("mobile_version_under_development")
        and current_user.role != ROLE_ADMIN
    ):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return _maintenance_response(
                title="Мобильная версия в разработке",
                message="Мобильная версия временно в разработке",
                subtitle="Мы обновляем мобильный интерфейс. Пожалуйста, откройте сайт с компьютера или попробуйте позже.",
                hint="Доступ для разработчика остаётся открытым.",
            )
        abort(403)

    if is_mobile_phone and not g.role_access_granted:
        if endpoint not in _mobile_phone_allowed_endpoints():
            if request.method in {"GET", "HEAD", "OPTIONS"}:
                return redirect(url_for(_mobile_phone_home_endpoint()))
            abort(403)

    if g.role_access_granted:
        return None

    if endpoint in PROJECT_WORKFLOW_ENDPOINTS:
        if can_use_project_workflows(current_user):
            return None
        return _deny_or_redirect()

    if current_user.role == ROLE_ADMIN or current_user.role in OFFICE_MANAGER_ROLES:
        return None

    if current_user.role in WORKER_ROLES:
        if endpoint in WORKER_ALLOWED_ENDPOINTS or (current_user.role == ROLE_EXECUTOR and request.method in {"GET", "HEAD"} and endpoint in {"main.objects", "main.object_open"}):
            return None
        return _deny_or_redirect()

    if current_user.role == ROLE_VIEWER:
        if endpoint == "main.account":
            return None
        if request.method in {"GET", "HEAD", "OPTIONS"} and endpoint in VIEWER_ALLOWED_GET_ENDPOINTS:
            return None
        if endpoint == "main.report_error":
            return None
        return _deny_or_redirect()

    abort(403)


def fmt_quantity(value) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    if number.is_integer():
        return str(int(number))
    return (f"{number:.3f}".rstrip("0").rstrip(".")) or "0"


def display_material_name(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "стеклопакет" not in text.lower():
        return text
    return re.sub(r"\s+кв\.?\s*\d+[^\s,;—-]*(?=\s*$)", "", text, flags=re.IGNORECASE).strip()


def ru_plural(value, one: str, few: str, many: str) -> str:
    try:
        number = abs(int(value or 0))
    except (TypeError, ValueError):
        number = 0
    mod10 = number % 10
    mod100 = number % 100
    if mod10 == 1 and mod100 != 11:
        return one
    if 2 <= mod10 <= 4 and not (12 <= mod100 <= 14):
        return few
    return many


def task_word(value) -> str:
    return ru_plural(value, "задача", "задачи", "задач")


def task_count_label(value) -> str:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        number = 0
    return f"{number} {task_word(number)}"


def _can_edit_materials() -> bool:
    return current_user.is_authenticated and current_user.role != "viewer"


def _parse_quantity(value: str | None) -> float | None:
    text_value = str(value or "").strip().replace(",", ".")
    if not text_value:
        return None
    try:
        quantity = float(text_value)
    except ValueError:
        return None
    if quantity <= 0:
        return None
    return quantity


MATERIAL_KEY_SEP = "|||"


def _read_material_rows_from_form(limit: int | None = 10) -> list[dict[str, object]]:
    names = request.form.getlist("name[]")
    quantities = request.form.getlist("quantity[]")
    units = request.form.getlist("unit[]")
    source_item_ids = request.form.getlist("item_id[]")
    rows = []
    row_count = max(len(names), len(quantities), len(units), len(source_item_ids))
    if limit is not None:
        row_count = min(limit, row_count)
    for idx in range(row_count):
        name = (names[idx] if idx < len(names) else "").strip()
        unit = (units[idx] if idx < len(units) else "").strip()
        quantity = _parse_quantity(quantities[idx] if idx < len(quantities) else "")
        if not name and quantity is None and not unit:
            continue
        if not name or quantity is None or not unit:
            raise ValueError("Заполните наименование, количество и единицу измерения у каждой позиции")
        source_item_id = None
        if idx < len(source_item_ids):
            try:
                source_item_id = int(source_item_ids[idx])
            except (TypeError, ValueError):
                pass
        rows.append({"name": name, "quantity": quantity, "unit": unit, "source_item_id": source_item_id})
    return rows


def _material_request_edit_draft_from_form() -> list[dict[str, object]]:
    names = request.form.getlist("name[]")
    quantities = request.form.getlist("quantity[]")
    units = request.form.getlist("unit[]")
    source_item_ids = request.form.getlist("item_id[]")
    row_count = max(len(names), len(quantities), len(units), len(source_item_ids), 1)
    rows: list[dict[str, object]] = []
    has_active_row = False
    for idx in range(row_count):
        name = names[idx] if idx < len(names) else ""
        quantity = quantities[idx] if idx < len(quantities) else ""
        unit = units[idx] if idx < len(units) else ""
        source_item_id = source_item_ids[idx] if idx < len(source_item_ids) else ""
        is_active = any(str(value or "").strip() for value in (name, quantity, unit))
        has_active_row = has_active_row or is_active
        rows.append(
            {
                "item_id": source_item_id,
                "name": name,
                "quantity": quantity,
                "unit": unit,
                "name_invalid": is_active and not str(name or "").strip(),
                "quantity_invalid": is_active and _parse_quantity(quantity) is None,
                "unit_invalid": is_active and not str(unit or "").strip(),
            }
        )
    if not has_active_row:
        rows[0].update(name_invalid=True, quantity_invalid=True, unit_invalid=True)
    return rows


def _material_key(name: str, unit: str) -> str:
    return f"{name}{MATERIAL_KEY_SEP}{unit}"


def _split_material_key(value: str | None) -> tuple[str, str] | None:
    text = str(value or "")
    if MATERIAL_KEY_SEP not in text:
        return None
    name, unit = text.split(MATERIAL_KEY_SEP, 1)
    name = name.strip()
    unit = unit.strip()
    if not name or not unit:
        return None
    return name, unit


def _normalize_material_identity(name: str, unit: str) -> tuple[str, str]:
    return (" ".join(str(name or "").strip().lower().split()), " ".join(str(unit or "").strip().lower().split()))


def _balance_options(project_id: int) -> list[dict[str, object]]:
    options = []
    for row in _material_balance_rows(project_id):
        balance = float(row.get("balance") or 0)
        if balance <= 0:
            continue
        name = str(row.get("name") or "").strip()
        unit = str(row.get("unit") or "").strip()
        options.append({**row, "key": _material_key(name, unit), "label": f"{name} — остаток {fmt_quantity(balance)} {unit}"})
    return options


def _read_balance_writeoff_row(project_id: int) -> dict[str, object]:
    parsed = _split_material_key(request.form.get("material_key"))
    quantity = _parse_quantity(request.form.get("quantity"))
    if parsed is None:
        raise ValueError("Выберите материал с баланса")
    if quantity is None:
        raise ValueError("Введите корректное количество")
    name, unit = parsed
    balance_rows = _material_balance_rows(project_id)
    row = next((item for item in balance_rows if str(item.get("name")) == name and str(item.get("unit")) == unit), None)
    if row is None or float(row.get("balance") or 0) <= 0:
        raise ValueError("Этого материала нет на балансе")
    balance = float(row.get("balance") or 0)
    if quantity > balance + 0.000001:
        raise ValueError(
            f"Для материала «{name}» введено {fmt_quantity(quantity)} {unit}, "
            f"доступно только {fmt_quantity(balance)} {unit}. Уменьшите количество."
        )
    return {"name": name, "unit": unit, "quantity": quantity, "balance": balance}


def _read_balance_writeoff_rows(project_id: int) -> list[dict[str, object]]:
    material_keys = request.form.getlist("material_key")
    quantities = request.form.getlist("quantity")
    balance_rows = _material_balance_rows(project_id)
    balance_by_identity = {
        _normalize_material_identity(str(item.get("name") or ""), str(item.get("unit") or "")): item
        for item in balance_rows
        if float(item.get("balance") or 0) > 0
    }

    requested_rows: list[tuple[int, str, str, float]] = []
    max_len = max(len(material_keys), len(quantities))
    for index in range(max_len):
        material_key = material_keys[index].strip() if index < len(material_keys) and isinstance(material_keys[index], str) else ""
        quantity_raw = quantities[index].strip() if index < len(quantities) and isinstance(quantities[index], str) else ""
        if not material_key and not quantity_raw:
            continue
        parsed = _split_material_key(material_key)
        if parsed is None:
            raise ValueError(f"Выберите материал в строке {index + 1}")
        quantity = _parse_quantity(quantity_raw)
        if quantity is None:
            raise ValueError(f"Введите корректное количество в строке {index + 1}")
        name, unit = parsed
        requested_rows.append((index, name, unit, float(quantity)))

    if not requested_rows:
        raise ValueError("Выберите хотя бы один материал с баланса")

    consolidated: dict[tuple[str, str], dict[str, object]] = {}
    for index, name, unit, quantity in requested_rows:
        identity = _normalize_material_identity(name, unit)
        row = balance_by_identity.get(identity)
        if row is None:
            raise ValueError(f"Материал из строки {index + 1} уже отсутствует на балансе")
        existing = consolidated.get(identity)
        if existing is None:
            consolidated[identity] = {
                "name": str(row.get("name") or "").strip(),
                "unit": str(row.get("unit") or "").strip(),
                "quantity": float(quantity),
                "balance": float(row.get("balance") or 0),
            }
        else:
            existing["quantity"] = float(existing["quantity"]) + float(quantity)

    result = list(consolidated.values())
    for row in result:
        if float(row["quantity"]) > float(row["balance"]) + 0.000001:
            raise ValueError(
                f"Для материала «{row['name']}» введено {fmt_quantity(float(row['quantity']))} {row['unit']}, "
                f"доступно только {fmt_quantity(float(row['balance']))} {row['unit']}. Уменьшите количество."
            )
    return result


def _task_material_weight(task: Task) -> float:
    text = f"{task.description or ''} {task.source_cell_value or ''}".strip()
    length = max(len(text), 20)
    return float(length) * random.uniform(0.75, 1.35)


def _distribute_material_quantity(tasks: list[Task], quantity: float) -> dict[int, float]:
    if not tasks:
        return {}
    total_int = int(round(float(quantity or 0)))
    if total_int <= 0:
        return {}

    weights = [_task_material_weight(task) for task in tasks]
    if total_int < len(tasks):
        winners = sorted(range(len(tasks)), key=lambda idx: weights[idx], reverse=True)[:total_int]
        return {tasks[idx].id: 1.0 for idx in winners}

    weight_sum = sum(weights) or float(len(tasks))
    raw = [max(1, int(round(total_int * weight / weight_sum))) for weight in weights]
    diff = total_int - sum(raw)
    order = sorted(range(len(tasks)), key=lambda idx: weights[idx], reverse=(diff > 0))
    while diff != 0 and order:
        for idx in order:
            if diff == 0:
                break
            if diff > 0:
                raw[idx] += 1
                diff -= 1
            elif raw[idx] > 1:
                raw[idx] -= 1
                diff += 1
    return {task.id: float(value) for task, value in zip(tasks, raw)}


def _material_balance_rows(project_id: int) -> list[dict[str, object]]:
    balances: dict[tuple[str, str], dict[str, object]] = {}

    def row_for(name: str, unit: str) -> dict[str, object]:
        key = _normalize_material_identity(name, unit)
        if key not in balances:
            balances[key] = {"name": name.strip(), "unit": unit.strip(), "key": _material_key(name.strip(), unit.strip()), "received": 0.0, "spent": 0.0, "balance": 0.0}
        return balances[key]

    request_items = (
        MaterialRequestItem.query.join(MaterialRequest)
        .filter(MaterialRequest.project_id == project_id)
        .all()
    )
    for item in request_items:
        row = row_for(item.name, item.unit)
        row["received"] = float(row["received"]) + float(item.quantity or 0)

    writeoff_items = (
        MaterialWriteOffItem.query.join(MaterialWriteOff)
        .filter(MaterialWriteOff.project_id == project_id)
        .all()
    )
    for item in writeoff_items:
        row = row_for(item.name, item.unit)
        row["spent"] = float(row["spent"]) + float(item.quantity or 0)

    for row in balances.values():
        row["balance"] = float(row["received"]) - float(row["spent"])

    active_balances = [row for row in balances.values() if abs(float(row["balance"])) > 0.000001]
    return sorted(active_balances, key=lambda row: (str(row["name"]).lower(), str(row["unit"]).lower()))


def _next_measurement_request_number(project_id: int) -> int:
    requests = (
        MaterialRequest.query
        .filter(
            MaterialRequest.project_id == project_id,
            MaterialRequest.comment == MEASUREMENT_REQUEST_COMMENT,
        )
        .order_by(MaterialRequest.id)
        .all()
    )
    used_numbers: set[int] = set()
    legacy_requests = []
    for material_request in requests:
        match = MEASUREMENT_REQUEST_TITLE_PATTERN.fullmatch((material_request.title or "").strip())
        if match:
            number = int(match.group(1))
            if number not in used_numbers:
                used_numbers.add(number)
            else:
                legacy_requests.append(material_request)
        else:
            legacy_requests.append(material_request)
    next_available = 1
    for material_request in legacy_requests:
        while next_available in used_numbers:
            next_available += 1
        material_request.title = f"Заявка из замеров №{next_available}"
        used_numbers.add(next_available)
        next_available += 1
    return max(used_numbers, default=0) + 1


def _measurement_ids_for_writeoff(writeoff_id: int) -> list[int]:
    return [
        row.id
        for row in (
            GlassMeasurement.query
            .with_entities(GlassMeasurement.id)
            .filter(GlassMeasurement.material_writeoff_id == writeoff_id)
            .all()
        )
    ]


def _unlink_measurements_from_writeoff(writeoff_id: int) -> list[int]:
    measurement_ids = _measurement_ids_for_writeoff(writeoff_id)
    if measurement_ids:
        GlassMeasurement.query.filter(GlassMeasurement.id.in_(measurement_ids)).update(
            {"material_writeoff_id": None},
            synchronize_session=False,
        )
    return measurement_ids


def _is_measurement_material_request(material_request: MaterialRequest | None) -> bool:
    if material_request is None:
        return False
    title = (material_request.title or "").strip()
    return material_request.comment == MEASUREMENT_REQUEST_COMMENT or bool(MEASUREMENT_REQUEST_TITLE_PATTERN.fullmatch(title))


def _measurement_writeoffs_for_request(material_request: MaterialRequest | None) -> list[MaterialWriteOff]:
    if material_request is None:
        return []
    item_ids = [item.id for item in material_request.items if item.id]
    if not item_ids:
        return []
    measurements = (
        GlassMeasurement.query.options(selectinload(GlassMeasurement.material_writeoff))
        .filter(GlassMeasurement.material_request_item_id.in_(item_ids))
        .all()
    )
    writeoffs = []
    seen_ids: set[int] = set()
    for measurement in measurements:
        writeoff = measurement.material_writeoff
        if writeoff is None or writeoff.id in seen_ids:
            continue
        seen_ids.add(writeoff.id)
        writeoffs.append(writeoff)
    return writeoffs


def _delete_measurement_request_writeoffs(material_request: MaterialRequest, *, record: bool = True) -> list[int]:
    writeoffs = _measurement_writeoffs_for_request(material_request)
    deleted_ids: list[int] = []
    for writeoff in writeoffs:
        measurement_ids = _measurement_ids_for_writeoff(writeoff.id)
        if record:
            _record_simple_deletion(
                "material_writeoff_delete",
                "material_writeoff",
                writeoff,
                f"Списание #{writeoff.id}",
                f"Удалено автосписание по заявке из замеров: {material_request.title or material_request.id}.",
                project_id=material_request.project_id,
                extra={
                    "items": [_snapshot_model(item) for item in writeoff.items],
                    "task_ids": [task.id for task in writeoff.tasks],
                    "measurement_ids": measurement_ids,
                },
            )
        _unlink_measurements_from_writeoff(writeoff.id)
        writeoff.tasks.clear()
        deleted_ids.append(writeoff.id)
        db.session.delete(writeoff)
    return deleted_ids


def _measurement_request_groups(old_items: list[MaterialRequestItem]) -> list[dict[str, object]]:
    old_item_ids = [item.id for item in old_items if item.id]
    if not old_item_ids:
        return []
    linked_measurements = (
        GlassMeasurement.query.options(
            selectinload(GlassMeasurement.material_writeoff),
            selectinload(GlassMeasurement.apartment),
            selectinload(GlassMeasurement.task).selectinload(Task.apartment),
        )
        .filter(GlassMeasurement.material_request_item_id.in_(old_item_ids))
        .all()
    )
    linked_by_old_item_id = {measurement.material_request_item_id: measurement for measurement in linked_measurements}
    groups: list[dict[str, object]] = []
    current_group: dict[str, object] | None = None
    for index, old_item in enumerate(old_items):
        measurement = linked_by_old_item_id.get(old_item.id)
        if measurement is not None:
            current_group = {"measurement": measurement, "start": index, "end": index + 1}
            groups.append(current_group)
        elif current_group is not None:
            current_group["end"] = index + 1
    for group in groups:
        start = int(group.get("start") or 0)
        end = int(group.get("end") or start + 1)
        group["item_ids"] = [item.id for item in old_items[start:end] if item.id]
    return groups


def _material_request_display_rows(material_request: MaterialRequest) -> list[dict[str, object]]:
    items = list(material_request.items)
    apartment_by_item_id: dict[int, tuple[str, str]] = {}
    if _is_measurement_material_request(material_request):
        for group in _measurement_request_groups(items):
            measurement = group.get("measurement")
            if measurement is None:
                continue
            apartment = getattr(measurement, "apartment", None)
            if apartment is None:
                apartment = getattr(getattr(measurement, "task", None), "apartment", None)
            apartment_number = apartment.display_number(fallback_to_id=False) if apartment is not None else ""
            apartment_label = apartment.label() if apartment is not None else ""
            for item_id in group.get("item_ids") or []:
                apartment_by_item_id[int(item_id)] = (apartment_number, apartment_label)

    rows: list[dict[str, object]] = []
    for item in items:
        apartment_number, apartment_label = apartment_by_item_id.get(item.id, ("", ""))
        display_name = str(item.name or "").strip()
        suffix = f" {apartment_label}" if apartment_label else ""
        if suffix and display_name.casefold().endswith(suffix.casefold()):
            display_name = display_name[:-len(suffix)].rstrip()
        rows.append(
            {
                "item": item,
                "apartment_number": apartment_number,
                "display_name": display_name,
            }
        )
    return rows


def _render_material_request_detail(
    project: Project,
    material_request: MaterialRequest,
    *,
    edit_mode: bool = False,
    edit_rows: list[dict[str, object]] | None = None,
    edit_title: str | None = None,
    edit_request_date: str | None = None,
    edit_title_invalid: bool = False,
    edit_request_date_invalid: bool = False,
    edit_error: str | None = None,
    status: int = 200,
):
    material_request_rows = _material_request_display_rows(material_request)
    max_rows = max(len(material_request.items) + 1, len(edit_rows or []))
    response = render_template(
        "material_request_detail.html",
        project=project,
        material_request=material_request,
        material_request_rows=material_request_rows,
        can_edit_materials=_can_edit_materials(),
        can_export_material_request=can_export(current_user),
        max_rows=max_rows,
        today=date.today(),
        edit_mode=edit_mode,
        edit_rows=edit_rows,
        edit_title=edit_title,
        edit_request_date=edit_request_date,
        edit_title_invalid=edit_title_invalid,
        edit_request_date_invalid=edit_request_date_invalid,
        edit_error=edit_error,
    )
    return response, status


def _sync_measurement_writeoffs_from_request_groups(
    material_request: MaterialRequest,
    groups: list[dict[str, object]],
    new_items_by_old_id: dict[int, MaterialRequestItem],
) -> None:
    if not groups:
        return
    for group in groups:
        measurement = group.get("measurement")
        if measurement is None:
            continue
        group_item_ids = [int(item_id) for item_id in group.get("item_ids") or []]
        posted_group_items = group.get("new_items")
        group_items = (
            list(posted_group_items)
            if isinstance(posted_group_items, list)
            else [new_items_by_old_id[item_id] for item_id in group_item_ids if item_id in new_items_by_old_id]
        )
        if group_items:
            measurement.material_request_item = group_items[0]
        else:
            measurement.material_request_item = None
        writeoff = getattr(measurement, "material_writeoff", None)
        if writeoff is None:
            continue
        if not group_items:
            _unlink_measurements_from_writeoff(writeoff.id)
            measurement.material_writeoff = None
            writeoff.tasks.clear()
            db.session.delete(writeoff)
            continue
        writeoff.writeoff_date = material_request.request_date
        writeoff.comment = f"{MEASUREMENT_WRITEOFF_COMMENT_PREFIX}: {material_request.title or material_request.id}"
        writeoff.items.clear()
        for item in group_items:
            writeoff.items.append(
                MaterialWriteOffItem(
                    name=item.name,
                    quantity=item.quantity,
                    unit=item.unit,
                )
            )


def _material_task_options(project_id: int, params=None) -> list[Task]:
    # Отдельно нормализуем параметры: раньше фильтр/сортировка в списании материала
    # мог работать нестабильно из-за ImmutableMultiDict и пустых значений.
    raw_params = dict(params or {})
    normalized = {key: (value.strip() if isinstance(value, str) else value) for key, value in raw_params.items()}
    normalized = {key: value for key, value in normalized.items() if value not in (None, "")}
    # В списании материалов сортировку/фильтр по статусу убрали: поиск должен работать
    # как в замечаниях и не прятать строки из-за старого выбранного статуса.
    dop_only = str(normalized.get("dop_only") or "").strip() == "1"
    normalized.pop("status", None)
    normalized.setdefault("sort", "apartment")

    category_id = None
    if dop_only:
        dop_category = next(
            (
                category
                for category in WorkCategory.query.filter_by(is_active=True).all()
                if re.sub(r"[\s.]+", "", category.name or "").casefold() == "допсоглашение"
            ),
            None,
        )
        category_id = dop_category.id if dop_category else None

    query = build_task_query(normalized, category_id=category_id, project_id=project_id)
    acceptance_status = normalized.get("acceptance_status")
    if acceptance_status == "accepted":
        query = query.filter(Apartment.is_app_mode.is_(True))
    elif acceptance_status == "waiting":
        query = query.filter(Apartment.is_app_mode.is_(False))
    if dop_only:
        query = query.filter(Task.work_point.has(dop_agreement_work_point_clause()))
    query = query.filter(
        ~exists().where(material_writeoff_tasks.c.task_id == Task.id)
    )
    if dop_only:
        query = query.order_by(None).order_by(
            Task.is_done.desc(),
            cast(Apartment.apartment_number, Integer).asc(),
            Apartment.apartment_number.asc(),
            WorkPoint.point_number.asc(),
            Task.id.asc(),
        )
    return (
        query.options(selectinload(Task.apartment), selectinload(Task.work_point))
        .limit(500)
        .all()
    )

def project_stats(project: Project) -> dict[str, int]:
    stats = dashboard_stats(project.id)
    return {
        "tasks": int(stats.get("tasks") or 0),
        "done": int(stats.get("done") or 0),
        "apartments": int(stats.get("apartment_count") or 0),
        "commercial_count": int(stats.get("commercial_count") or 0),
        "storeroom_count": int(stats.get("storeroom_count") or 0),
        "parking_count": int(stats.get("parking_count") or 0),
        "premises": int(stats.get("apartments") or 0),
        "transferred": int(stats.get("accepted_apartment_count") or 0),
        "not_transferred": max(
            int(stats.get("apartment_count") or 0)
            - int(stats.get("accepted_apartment_count") or 0)
            - int(stats.get("unsold_apartment_count") or 0),
            0,
        ),
        "unsold": int(stats.get("unsold") or 0),
    }


def _project_group_sort_key():
    order = (get_setting("project_group_order", "") or "").split(",")
    positions = {group_id: index for index, group_id in enumerate(order)}
    return lambda group: (positions.get(str(group.id), len(positions)), group.name.casefold(), group.id)


@bp.route("/objects")
@login_required
def objects():
    projects_query = Project.query.options(selectinload(Project.group)).order_by(Project.created_at.desc())
    projects = [project for project in projects_query.all() if current_user.can_access_project(project)]
    order = str(get_setting("object_card_order", "") or "").split(",")
    positions = {value: index for index, value in enumerate(order)}
    projects.sort(key=lambda project: positions.get(str(project.id), len(positions)))
    changed = False
    for project in projects:
        if project.name == "100 Квартал 7 очередь":
            if not project.address:
                project.address = "Архангельск, ул. Поморская, 34"
                changed = True
    if changed:
        db.session.commit()
    stats = object_card_stats(project.id for project in projects)
    project_cards = [{"project": project, "stats": stats[project.id]} for project in projects]
    groups = {}
    for card in project_cards:
        group = card["project"].group
        groups.setdefault(group, []).append(card)
    group_order = _project_group_sort_key()
    object_groups = sorted(groups.items(), key=lambda item: (item[0] is None, group_order(item[0]) if item[0] else ()))
    return render_template(
        "objects.html", project_cards=project_cards, object_groups=object_groups,
    )


@bp.post("/objects/order")
@login_required
def object_order():
    if current_user.role != ROLE_ADMIN and not getattr(g, "role_access_granted", False):
        abort(403)
    ids = (request.get_json(silent=True) or {}).get("ids")
    existing = {project.id for project in Project.query.all()}
    if not isinstance(ids, list) or any(type(value) is not int for value in ids) or len(ids) != len(set(ids)) or set(ids) != existing:
        abort(400)
    set_setting("object_card_order", ",".join(map(str, ids)))
    db.session.commit()
    return jsonify(ok=True)


@bp.route("/objects/<int:project_id>/premises/new", methods=["GET", "POST"])
@login_required
def premise_new(project_id):
    if current_user.role != ROLE_ADMIN and not getattr(g, "role_access_granted", False):
        abort(403)
    project = db.session.get(Project, project_id) or abort(404)
    form = PremiseCreateForm()
    if form.validate_on_submit():
        number = form.apartment_number.data.strip()
        construction = (form.construction_number.data or "").strip() or None
        duplicate = Apartment.query.filter_by(project_id=project.id, premise_type=form.premise_type.data, apartment_number=number).first()
        identity_duplicate = Apartment.query.filter_by(project_id=project.id, apartment_number=number, construction_number=construction).first()
        if not number:
            form.apartment_number.errors.append("Укажите номер помещения.")
        elif duplicate or identity_duplicate:
            form.apartment_number.errors.append("Помещение с таким номером уже существует.")
        else:
            apartment = Apartment(project=project, premise_type=form.premise_type.data, apartment_number=number, construction_number=construction,
                floor=(form.floor.data or "").strip() or None, finishing_type=(form.finishing_type.data or "").strip() or None,
                owner_name=(form.owner_name.data or "").strip() or None, phone=(form.phone.data or "").strip() or None)
            setattr(project, {"apartment":"has_apartments", "commercial":"has_commercial", "storeroom":"has_storerooms", "parking":"has_parking"}[form.premise_type.data], True)
            db.session.add(apartment)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                form.apartment_number.errors.append("Помещение с таким номером уже существует.")
            else:
                session["current_project_id"] = project.id
                flash("Помещение добавлено", "success")
                return redirect(url_for("main.apartment_detail", apartment_id=apartment.id))
    return render_template("premise_form.html", form=form, project=project)


@bp.route("/objects/new", methods=["GET", "POST"])
@login_required
def object_new():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    if not can_create_object_today(current_user):
        flash(object_creation_limit_message(current_user), "warning")
        return redirect(url_for("main.objects"))
    form = ProjectForm()
    if form.validate_on_submit():
        if not can_create_object_today(current_user):
            flash(object_creation_limit_message(current_user), "warning")
            return redirect(url_for("main.objects"))
        if not (form.has_apartments.data or form.has_commercial.data or form.has_storerooms.data or form.has_parking.data):
            flash("Выберите хотя бы один тип помещений: квартиры, коммерции, кладовки или парковки.", "warning")
            return render_template("object_form.html", form=form, form_title="Добавить объект", submit_label="Создать объект")
        project = Project(
            name=form.name.data.strip(),
            handover_date=None if form.handover_waiting.data else form.handover_date.data,
            handover_waiting=bool(form.handover_waiting.data),
            address=form.address.data.strip() if form.address.data else None,
            technical_customer=form.technical_customer.data.strip() if form.technical_customer.data else None,
            developer_name=form.developer_name.data.strip() if form.developer_name.data else None,
            inn_kpp=form.inn_kpp.data.strip() if form.inn_kpp.data else None,
            ogrn=form.ogrn.data.strip() if form.ogrn.data else None,
            legal_address=form.legal_address.data.strip() if form.legal_address.data else None,
            developer_director=form.developer_director.data.strip() if form.developer_director.data else None,
            developer_representative=form.developer_representative.data.strip() if form.developer_representative.data else None,
            developer_representative_phone=form.developer_representative_phone.data.strip() if form.developer_representative_phone.data else None,
            has_apartments=bool(form.has_apartments.data),
            has_commercial=bool(form.has_commercial.data),
            has_storerooms=bool(form.has_storerooms.data),
            has_parking=bool(form.has_parking.data),
            created_by_id=current_user.id,
            signature_image=getattr(form, "signature_image_data", None),
        )
        db.session.add(project)
        db.session.commit()
        session["current_project_id"] = project.id
        flash("Объект создан", "success")
        return redirect(url_for("main.dashboard"))
    return render_template("object_form.html", form=form, form_title="Добавить объект", submit_label="Создать объект")


@bp.route("/objects/<int:project_id>/edit", methods=["GET", "POST"])
@login_required
def object_edit(project_id: int):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = _abort_if_project_forbidden(db.session.get(Project, project_id) or abort(404))
    form = ProjectForm(obj=project)
    if form.validate_on_submit():
        if not (form.has_apartments.data or form.has_commercial.data or form.has_storerooms.data or form.has_parking.data):
            flash("Выберите хотя бы один тип помещений: квартиры, коммерции, кладовки или парковки.", "warning")
            return render_template("object_form.html", form=form, project=project, form_title="Редактировать объект", submit_label="Сохранить")
        if getattr(form, "signature_image_data", None):
            project.signature_image = form.signature_image_data
        elif form.remove_signature.data:
            project.signature_image = None
        project.name = form.name.data.strip()
        project.handover_waiting = bool(form.handover_waiting.data)
        project.handover_date = None if form.handover_waiting.data else form.handover_date.data
        project.address = form.address.data.strip() if form.address.data else None
        project.technical_customer = form.technical_customer.data.strip() if form.technical_customer.data else None
        project.developer_name = form.developer_name.data.strip() if form.developer_name.data else None
        project.inn_kpp = form.inn_kpp.data.strip() if form.inn_kpp.data else None
        project.ogrn = form.ogrn.data.strip() if form.ogrn.data else None
        project.legal_address = form.legal_address.data.strip() if form.legal_address.data else None
        project.developer_director = form.developer_director.data.strip() if form.developer_director.data else None
        project.developer_representative = form.developer_representative.data.strip() if form.developer_representative.data else None
        project.developer_representative_phone = form.developer_representative_phone.data.strip() if form.developer_representative_phone.data else None
        project.has_apartments = bool(form.has_apartments.data)
        project.has_commercial = bool(form.has_commercial.data)
        project.has_storerooms = bool(form.has_storerooms.data)
        project.has_parking = bool(form.has_parking.data)
        db.session.commit()
        flash("Объект обновлён", "success")
        return redirect(url_for("main.objects"))
    return render_template("object_form.html", form=form, project=project, form_title="Редактировать объект", submit_label="Сохранить")


@bp.route("/objects/<int:project_id>/delete", methods=["POST"])
@login_required
def object_delete(project_id: int):
    if current_user.role != ROLE_ADMIN and not getattr(g, "role_access_granted", False):
        abort(403)
    project = _abort_if_project_forbidden(db.session.get(Project, project_id) or abort(404))
    _record_simple_deletion(
        "object_delete",
        "project",
        project,
        project.name,
        f"Удалён объект «{project.name}».",
        project_id=None,
        extra={
            "apartments_count": Apartment.query.filter(Apartment.project_id == project.id).count(),
            "tasks_count": Task.query.filter(Task.project_id == project.id).count(),
        },
    )
    task_ids = [task_id for (task_id,) in db.session.query(Task.id).filter(Task.project_id == project.id).all()]
    if task_ids:
        SyncConflict.query.filter(SyncConflict.task_id.in_(task_ids)).delete(synchronize_session=False)
    # Historical records survive object deletion without a dangling foreign key.
    for model in (DeletionActionLog, SyncLog, SiteVisit, ChatMessage, User):
        model.query.filter(model.project_id == project.id).update(
            {"project_id": None}, synchronize_session="fetch",
        )
    InspectionCallNote.query.filter_by(project_id=project.id).delete(synchronize_session=False)
    db.session.delete(project)
    db.session.commit()
    if session.get("current_project_id") == project_id:
        session.pop("current_project_id", None)
    flash("Объект удалён", "success")
    return redirect(url_for("main.objects"))


@bp.route("/objects/<int:project_id>/delete/confirm", methods=["GET"])
@login_required
def object_delete_confirm(project_id: int):
    if current_user.role != ROLE_ADMIN and not getattr(g, "role_access_granted", False):
        abort(403)
    project = _abort_if_project_forbidden(db.session.get(Project, project_id) or abort(404))
    return render_template("object_delete_confirm.html", project=project)


@bp.route("/objects/<int:project_id>/open")
@login_required
def object_open(project_id: int):
    project = _abort_if_project_forbidden(db.session.get(Project, project_id) or abort(404))
    session["current_project_id"] = project.id
    response = redirect(url_for("main.dashboard", _project=project.id))
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response



@bp.route("/")
@login_required
def dashboard():
    if current_user.role in WORKER_ROLES:
        return redirect(url_for("main.my_tasks"))
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    ensure_default_categories()
    db.session.commit()
    include_all_completed_statuses = not _is_mobile_phone_request()
    stats = dashboard_stats(
        project.id,
        include_all_completed_statuses=include_all_completed_statuses,
    )
    categories = category_stats(
        project.id,
        include_all_completed_statuses=include_all_completed_statuses,
    )
    from app.services.developer_news import card_for_user
    news_card=card_for_user(current_user,start=request.method=='GET')
    return render_template("dashboard.html",stats=stats,categories=categories,project=project,news_card=news_card),200,{'Cache-Control':'private, no-store'}


@bp.route("/object")
@login_required
def dashboard_legacy():
    """Keep the legacy CRM entry URL usable for bookmarks and offline copies."""
    return dashboard()


@bp.route("/report-error", methods=["POST"])
def report_error():
    authenticated = current_user.is_authenticated
    subject = f"user:{current_user.id}" if authenticated else None
    if hit_rate_limit("report-error", 6, 300, subject=subject):
        security_event("report_error_rate_limited", "Слишком много сообщений об ошибке", severity="warning")
        if _wants_json_response():
            return jsonify(error="Слишком много сообщений. Повторите попытку позже."), 429
        abort(429)
    message = (request.form.get("message") or "").strip()
    error_message = None
    status_code = 200
    if not message:
        error_message, status_code = "Опишите ошибку текстом", 400
    elif authenticated and site_error_daily_user_limit_reached(current_user.id, 3):
        security_event("report_error_daily_user_limited", "Достигнут суточный лимит сообщений пользователя", severity="warning")
        error_message, status_code = "Вы уже отправили 3 сообщения об ошибке за сутки. Повторить можно позже.", 429
    elif not authenticated and site_error_daily_ip_limit_reached("user", 3, anonymous_only=True):
        security_event("report_error_daily_ip_limited", "Достигнут суточный лимит сообщений об ошибке с IP", severity="warning")
        error_message, status_code = "С этого IP адреса уже отправлено 3 сообщения об ошибке за сутки. Повторить можно позже.", 429
    if error_message is None:
        _save_site_error(message[:5000], kind="user")
    if _wants_json_response():
        payload = {"error": error_message} if error_message else {"message": "Сообщение отправлено разработчику. Спасибо!"}
        return jsonify(payload), status_code
    flash(error_message or "Ошибка отправлена. Спасибо, разберём.", "warning" if error_message else "success")
    return _safe_redirect(request.form.get("page_url") or request.referrer, "auth.login")


def _visit_browser_label(user_agent: str | None) -> str:
    return visit_browser_label(user_agent)


def _visit_os_label(user_agent: str | None) -> str:
    return visit_os_label(user_agent)


def _visit_device_label(user_agent: str | None) -> str:
    return visit_device_label(user_agent)


def _is_mobile_phone_request(user_agent: str | None = None) -> bool:
    if (user_agent is None and request.method == "GET" and request.args.get("_crm_design_preview") == "1"
            and request.args.get("_crm_design_device") == "phone"
            and current_user.is_authenticated and current_user.role == ROLE_ADMIN):
        return True
    return is_mobile_phone_user_agent(user_agent or request.headers.get("User-Agent"))


def _wants_json_response() -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accept_mimetypes.best == "application/json"


def _mobile_phone_home_endpoint() -> str:
    if current_user.role in WORKER_ROLES:
        return "main.my_tasks"
    return "main.dashboard" if selected_project() else "main.objects"


def _mobile_phone_allowed_endpoints() -> set[str]:
    if current_user.role in WORKER_ROLES:
        return set(WORKER_ALLOWED_ENDPOINTS) | ({"main.objects", "main.object_open"} if current_user.role == ROLE_EXECUTOR else set())

    allowed = {
            "main.object_order", "main.premise_new",
        "main.updates_archive", "main.updates_card",
        "main.report_error",
        "main.messenger_thread",
        "main.messenger_send",
        "main.messenger_read",
        "main.messenger_error_replies_read",
        "main.objects",
        "main.object_open",
        "main.dashboard",
        "main.dashboard_legacy",
        "main.account",
        "main.account_password",
        "main.task_list",
        "main.task_detail",
        "main.task_new",
        "main.task_delete",
        "main.task_recognition",
        "main.quick_status",
        "main.update_task",
        "main.add_task_comment", "main.delete_task_comment",
        "main.inline_update_text",
        "main.split_task_remark",
        "main.remarks_excel_selection",
        "main.export_category_tasks",
        "main.export_category_tasks_pdf",
        "main.glass_measurements",
        "main.glass_need_measure",
        "main.glass_measurement_save",
        "main.glass_measurement_return_to_all",
        "main.glass_status_update",
        "main.glass_order_export",
        "main.glass_create_material_request",
        "main.glass_measurements_delete",
        "main.glass_order",
        "main.glass_manual_task_new",
        "main.material_request_detail",
        "main.apartments",
        "main.apartments_export",
        "main.apartment_remarks_export",
        "main.apartments_remarks_export",
        "main.apartment_detail",
        "main.apartment_source_export",
        "main.update_apartment_po_status",
        "main.update_apartment_inspection_status",
        "main.update_apartment_inspection_date",
        "main.delete_apartment_inspection_date",
        "main.update_apartment_inspection_note",
        "main.update_apartment_comment",
        "main.update_apartment_avr_status",
        "main.update_apartment_app_status",
        "main.update_apartment_addendum_status",
        "main.update_apartment_details",
    }
    if current_user.role in {ROLE_ADMIN, ROLE_MANAGER, ROLE_SUPERVISOR, ROLE_OFFICE}:
        allowed.update({
            "main.assignments",
            "main.assignment_unassign",
            "main.assignment_delete_from_employee", "main.assignment_task_priority", "main.assignment_comment_delete", "main.assignment_worker_instruction",
            "main.assignment_manual_task_new",
            "main.assignment_issued_employee_export",
        })
    if current_user.role == ROLE_ADMIN:
        allowed.update({"main.site_settings", "main.crm_design_settings", "main.landing_settings", "main.site_branding_settings", "main.landing_preview", "main.landing_draft_asset", "main.demo_settings", "main.developer_updates","main.developer_update_edit",
                        "main.developer_update_withdraw","main.developer_message_send","main.developer_message_revoke","main.developer_update_delete","main.developer_message_delete"})
    if can_use_project_workflows(current_user):
        allowed.update(PROJECT_WORKFLOW_ENDPOINTS)
    return allowed


def _visit_status_tone(status_code: int | None) -> str:
    if not status_code:
        return "muted"
    if status_code >= 500:
        return "danger"
    if status_code >= 400:
        return "warning"
    if status_code >= 300:
        return "info"
    return "success"


def _visit_status_bucket_label(status_code: int | None) -> str:
    if not status_code:
        return "Без ответа"
    if status_code >= 500:
        return "5xx"
    if status_code >= 400:
        return "4xx"
    if status_code >= 300:
        return "3xx"
    if status_code >= 200:
        return "2xx"
    return "Прочее"


def _visit_user_label(user: User | None) -> str:
    if not user:
        return "Гость"
    return (user.full_name or user.username or f"ID {user.id}").strip()


def _visit_short_path(path: str | None, endpoint: str | None = None) -> str:
    parsed = urlparse(path or "")
    short = parsed.path or path or endpoint or "—"
    if len(short) > 44:
        return f"{short[:41]}..."
    return short


def _build_site_visit_daily_series(base_query, start_date: date, end_date: date) -> list[dict]:
    span = max(1, min((end_date - start_date).days + 1, 30))
    chart_start_date = end_date - timedelta(days=span - 1)
    use_compact_labels = span >= 21
    rows = (
        base_query
        .with_entities(func.date(SiteVisit.created_at).label("day"), func.count(distinct(SiteVisit.ip_address)).label("hits"))
        .filter(SiteVisit.created_at >= datetime.combine(chart_start_date, datetime.min.time()))
        .group_by(func.date(SiteVisit.created_at))
        .all()
    )
    day_map = {str(day): int(hits or 0) for day, hits in rows}
    peak = max(day_map.values(), default=0)
    series = []
    for offset in range(span):
        day = chart_start_date + timedelta(days=offset)
        hits = day_map.get(day.isoformat(), 0)
        if peak <= 0 or hits <= 0:
            bar = 0
            if False and duplicate_count:
                flash("Такие замечания уже есть в базе", "warning")
                return render_template(
                    "task_form.html",
                    project=project,
                    apartments=apartments,
                    points=points,
                    add_mode=add_mode,
                    manual_kind=manual_kind,
                )
        else:
            # Scale strictly against the current peak for the visible period.
            bar = max(1, min(100, int(round((hits / peak) * 100))))
        series.append({
            "date": day,
            "label": day.strftime("%d"),
            "full_label": day.strftime("%d.%m.%Y"),
            "compact_label": use_compact_labels,
            "hits": hits,
            "bar": bar,
        })
    return series


def _build_site_visit_chart_month_label(start_date: date, end_date: date) -> str:
    month_names = {
        1: "Январь",
        2: "Февраль",
        3: "Март",
        4: "Апрель",
        5: "Май",
        6: "Июнь",
        7: "Июль",
        8: "Август",
        9: "Сентябрь",
        10: "Октябрь",
        11: "Ноябрь",
        12: "Декабрь",
    }
    start_month = month_names.get(start_date.month, "")
    end_month = month_names.get(end_date.month, "")
    if start_date.year == end_date.year:
        if start_date.month == end_date.month:
            return f"{start_month} {start_date.year}"
        return f"{start_month} - {end_month} {start_date.year}"
    return f"{start_month} {start_date.year} - {end_month} {end_date.year}"


def _build_site_visit_future_notice(start_date: date, end_date: date, today: date, total_visits: int) -> str:
    if total_visits > 0 or start_date <= today:
        return ""
    if start_date == end_date:
        return "Информации за эту дату еще нет."
    return "Информации за этот период еще нет."


def _build_site_visit_period_label(start_date: date, end_date: date) -> str:
    if start_date == end_date:
        return format_ru_day_month(start_date)
    return f"с {format_ru_date(start_date)} по {format_ru_date(end_date)}"


def _build_site_visit_ip_summary(base_query, ip_address: str | None) -> dict | None:
    if not ip_address:
        return None

    path_counter: Counter[str] = Counter()
    users_seen: dict[int, User] = {}
    projects_seen: Counter[str] = Counter()
    browser_counter: Counter[str] = Counter()
    first_seen = None
    last_seen = None

    visits = (
        base_query
        .filter(SiteVisit.ip_address == ip_address)
        .options(selectinload(SiteVisit.user), selectinload(SiteVisit.project))
        .order_by(SiteVisit.created_at.asc(), SiteVisit.id.asc())
        .limit(500)
        .all()
    )
    if not visits:
        return None

    for visit in visits:
        path_counter[_visit_short_path(visit.path, visit.endpoint)] += 1
        browser_counter[_visit_browser_label(visit.user_agent)] += 1
        if visit.user:
            users_seen[visit.user.id] = visit.user
        if visit.project:
            projects_seen[visit.project.name] += 1
        elif not visit.project_id:
            projects_seen["Без объекта"] += 1
        if first_seen is None:
            first_seen = visit.created_at
        last_seen = visit.created_at

    return {
        "ip": ip_address,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "top_paths": path_counter.most_common(5),
        "users": list(users_seen.values())[:6],
        "projects": projects_seen.most_common(4),
        "browsers": browser_counter.most_common(4),
    }


ACTIVE_VISITOR_WINDOW = timedelta(minutes=15)


def _build_site_visit_visitor_groups(visits: list[SiteVisit], *, visits_per_group_limit: int = 30, now: datetime | None = None) -> list[dict]:
    groups: dict[tuple[str, str], dict] = {}
    ordered_groups: list[dict] = []
    now = now or utc_now()

    for visit in visits:
        guest_ip = (visit.ip_address or "").strip()
        is_account = visit.user_id is not None
        if not is_account and not guest_ip:
            continue
        key = ("user", str(visit.user_id)) if is_account else ("guest", guest_ip)
        label = _visit_user_label(visit.user) if is_account else f"Гость · {guest_ip}"
        kind_label = "Гость"
        kind_class = "is-guest"

        group = groups.get(key)
        if group is None:
            group = {
                "key": key,
                "label": label,
                "kind_label": kind_label,
                "kind_class": kind_class,
                "is_account": is_account,
                "hits": 0,
                "ip_set": set(),
                "last_seen": visit.created_at,
                "visits": [],
            }
            groups[key] = group
            ordered_groups.append(group)

        group["hits"] += 1
        if visit.created_at and (group["last_seen"] is None or visit.created_at > group["last_seen"]):
            group["last_seen"] = visit.created_at
        if visit.ip_address:
            group["ip_set"].add(visit.ip_address)
        if len(group["visits"]) < visits_per_group_limit:
            group["visits"].append(visit)

    for group in ordered_groups:
        if group.get("is_account"):
            is_current = bool(group["last_seen"] and group["last_seen"] >= now - ACTIVE_VISITOR_WINDOW)
            group["kind_label"] = "Авторизован" if is_current else "Не авторизован"
            group["kind_class"] = "is-auth" if is_current else "is-guest"
        group["ip_count"] = len(group["ip_set"])
        group.pop("ip_set", None)
        group.pop("is_account", None)

    return sorted(ordered_groups, key=lambda item: (item["last_seen"] or datetime.min, item["hits"]), reverse=True)


def _build_site_visit_agent_stats(base_query) -> tuple[list[dict], list[dict], list[dict]]:
    browser_counter: Counter[str] = Counter()
    os_counter: Counter[str] = Counter()
    device_counter: Counter[str] = Counter()
    rows = base_query.with_entities(SiteVisit.user_agent).order_by(SiteVisit.created_at.desc()).limit(1500).all()
    for (user_agent,) in rows:
        browser_counter[_visit_browser_label(user_agent)] += 1
        os_counter[_visit_os_label(user_agent)] += 1
        device_counter[_visit_device_label(user_agent)] += 1

    def build_items(counter: Counter[str]) -> list[dict]:
        peak = max(counter.values(), default=0)
        return [
            {
                "label": label,
                "count": count,
                "bar": 0 if peak <= 0 else max(12, int((count / peak) * 100)),
            }
            for label, count in counter.most_common(5)
        ]

    return build_items(browser_counter), build_items(os_counter), build_items(device_counter)


def _ru_plural(number: int, forms: tuple[str, str, str]) -> str:
    value = abs(int(number))
    if 11 <= value % 100 <= 14:
        return forms[2]
    if value % 10 == 1:
        return forms[0]
    if 2 <= value % 10 <= 4:
        return forms[1]
    return forms[2]


def _format_ru_milliseconds(value: float | int | None) -> str:
    milliseconds = max(int(round(value or 0)), 0)
    return f"{milliseconds} м/сек"


def _developer_statistics_filters() -> dict:
    allowed_days = [7, 14, 30]
    max_period_days = max(allowed_days)
    try:
        days = int(request.args.get("days") or 30)
    except (TypeError, ValueError):
        days = 30
    if days not in allowed_days:
        days = 30
    today = date.today()
    period_end_date = parse_date(request.args.get("end_date")) or parse_date(request.args.get("date")) or today
    period_start_date = parse_date(request.args.get("start_date"))
    if period_start_date and period_start_date > period_end_date:
        period_start_date, period_end_date = period_end_date, period_start_date
    if period_start_date:
        current_period_days = max(1, (period_end_date - period_start_date).days + 1)
        if current_period_days > max_period_days:
            period_start_date = period_end_date - timedelta(days=max_period_days - 1)
            current_period_days = max_period_days
        days = current_period_days
    else:
        period_start_date = period_end_date - timedelta(days=days - 1)
    scope = (request.args.get("scope") or "all").strip().lower()
    if scope not in {"all", "auth", "guest"}:
        scope = "all"
    ip_filter = (request.args.get("ip") or "").strip()
    path_filter = (request.args.get("path") or "").strip()
    user_filter_raw = (request.args.get("user_id") or "").strip()
    try:
        user_filter_id = int(user_filter_raw) if user_filter_raw else None
    except (TypeError, ValueError):
        user_filter_id = None
    return {
        "allowed_days": allowed_days,
        "days": days,
        "selected_date": period_end_date,
        "selected_date_iso": period_end_date.isoformat(),
        "period_start_date": period_start_date,
        "period_start_date_iso": period_start_date.isoformat(),
        "period_end_date": period_end_date,
        "period_end_date_iso": period_end_date.isoformat(),
        "max_period_days": max_period_days,
        "today": today,
        "scope": scope,
        "ip_filter": ip_filter,
        "path_filter": path_filter,
        "user_filter_id": user_filter_id,
    }


def _apply_site_visit_filters(query, *, project, range_start, range_end, scope, ip_filter, path_filter, user_filter_id, visit_kind: str | None = None):
    query = query.filter(SiteVisit.created_at >= range_start, SiteVisit.created_at < range_end)
    if project:
        query = query.filter(or_(SiteVisit.project_id == project.id, SiteVisit.project_id.is_(None)))
    if visit_kind == "request":
        query = query.filter(or_(SiteVisit.visit_kind == "request", SiteVisit.visit_kind.is_(None)))
    elif visit_kind:
        query = query.filter(SiteVisit.visit_kind == visit_kind)
    if scope == "auth":
        query = query.filter(SiteVisit.is_authenticated.is_(True))
    elif scope == "guest":
        query = query.filter(SiteVisit.is_authenticated.is_(False))
    if ip_filter:
        like_value = f"%{ip_filter[:80]}%"
        query = query.filter(or_(SiteVisit.ip_address.ilike(like_value), SiteVisit.forwarded_for.ilike(like_value)))
    if path_filter:
        like_value = f"%{path_filter[:200]}%"
        query = query.filter(or_(SiteVisit.path.ilike(like_value), SiteVisit.endpoint.ilike(like_value)))
    if user_filter_id:
        query = query.filter(SiteVisit.user_id == user_filter_id)
    return query


def _build_developer_statistics_context(active_page: str | None = None) -> dict:
    project = None
    filters = _developer_statistics_filters()
    period_start_date = filters["period_start_date"]
    period_end_date = filters["period_end_date"]
    scope = filters["scope"]
    ip_filter = filters["ip_filter"]
    path_filter = filters["path_filter"]
    user_filter_id = filters["user_filter_id"]
    range_start = datetime.combine(period_start_date, datetime.min.time())
    range_end = datetime.combine(period_end_date + timedelta(days=1), datetime.min.time())

    request_query = _apply_site_visit_filters(
        SiteVisit.query,
        project=project,
        range_start=range_start,
        range_end=range_end,
        scope=scope,
        ip_filter=ip_filter,
        path_filter=path_filter,
        user_filter_id=user_filter_id,
        visit_kind="request",
    )

    statistics_query = request_query
    total_visits, avg_duration, unique_ips, latest_visit_at = statistics_query.with_entities(
        func.count(SiteVisit.ip_address),
        func.avg(SiteVisit.duration_ms),
        func.count(distinct(func.nullif(SiteVisit.ip_address, ""))),
        func.max(SiteVisit.created_at),
    ).one()
    unique_visitors = int(unique_ips or 0)
    metric = "time" if request.args.get("metric") == "time" else "unique"

    top_ips = []
    if active_page in (None, "sources"):
        top_ip_rows = (
            statistics_query
            .with_entities(
                SiteVisit.ip_address,
                func.count(SiteVisit.id).label("hits"),
                func.count(distinct(SiteVisit.user_id)).label("users_count"),
                func.max(SiteVisit.created_at).label("last_seen"),
            )
            .filter(SiteVisit.ip_address.isnot(None))
            .group_by(SiteVisit.ip_address)
            .order_by(func.max(SiteVisit.created_at).desc(), func.count(SiteVisit.id).desc())
            .limit(10)
            .all()
        )
        top_ips = [
            {
                "ip_address": ip_address or "—",
                "hits": int(hits or 0),
                "users_count": int(users_count or 0),
                "last_seen": last_seen,
            }
            for ip_address, hits, users_count, last_seen in top_ip_rows
        ]

    top_users = []
    if active_page is None:
        top_user_rows = (
            statistics_query
            .with_entities(
                SiteVisit.user_id,
                func.count(SiteVisit.id).label("hits"),
                func.count(distinct(SiteVisit.ip_address)).label("ip_count"),
                func.max(SiteVisit.created_at).label("last_seen"),
            )
            .filter(SiteVisit.user_id.isnot(None))
            .group_by(SiteVisit.user_id)
            .order_by(func.count(SiteVisit.id).desc(), func.max(SiteVisit.created_at).desc())
            .limit(10)
            .all()
        )
        top_user_ids = [user_id for user_id, _, _, _ in top_user_rows if user_id]
        top_user_map = {user.id: user for user in User.query.filter(User.id.in_(top_user_ids)).all()} if top_user_ids else {}
        top_users = [
            {
                "user": top_user_map.get(user_id),
                "hits": int(hits or 0),
                "ip_count": int(ip_count or 0),
                "last_seen": last_seen,
            }
            for user_id, hits, ip_count, last_seen in top_user_rows
        ]

    recent_visits = []
    if active_page is None:
        recent_visits = (
            statistics_query
            .options(selectinload(SiteVisit.user), selectinload(SiteVisit.project))
            .order_by(SiteVisit.created_at.desc(), SiteVisit.id.desc())
            .limit(240)
            .all()
        )
    visitor_groups = []
    if active_page in (None, "visits") or (active_page == "overview" and metric == "time"):
        visitor_group_visits = (
            statistics_query
            .options(selectinload(SiteVisit.user), selectinload(SiteVisit.project))
            .order_by(SiteVisit.created_at.desc(), SiteVisit.id.desc())
            .all()
        )
        visitor_groups = _build_site_visit_visitor_groups(visitor_group_visits)

    focused_ip_summary = None
    if active_page in (None, "sources") and ip_filter and total_visits:
        path_counter: Counter[str] = Counter()
        users_seen: dict[int, User] = {}
        projects_seen: Counter[str] = Counter()
        browser_counter: Counter[str] = Counter()
        first_seen = None
        for visit in (
            statistics_query
            .options(selectinload(SiteVisit.user), selectinload(SiteVisit.project))
            .order_by(SiteVisit.created_at.asc(), SiteVisit.id.asc())
            .limit(500)
            .all()
        ):
            path_counter[_visit_short_path(visit.path, visit.endpoint)] += 1
            browser_counter[_visit_browser_label(visit.user_agent)] += 1
            if visit.user:
                users_seen[visit.user.id] = visit.user
            if visit.project:
                projects_seen[visit.project.name] += 1
            elif not visit.project_id:
                projects_seen["Без объекта"] += 1
            if first_seen is None:
                first_seen = visit.created_at
        focused_ip_summary = {
            "ip": ip_filter,
            "first_seen": first_seen,
            "last_seen": latest_visit_at,
            "top_paths": path_counter.most_common(5),
            "users": list(users_seen.values())[:6],
            "projects": projects_seen.most_common(4),
            "browsers": browser_counter.most_common(4),
        }

    ip_summaries = {
        item["ip_address"]: _build_site_visit_ip_summary(statistics_query, item["ip_address"])
        for item in top_ips
    }
    if ip_filter and not focused_ip_summary:
        focused_ip_summary = ip_summaries.get(ip_filter)

    browser_stats, os_stats, device_stats = [], [], []
    environment_summary = {}
    if active_page is None:
        browser_stats, os_stats, device_stats = _build_site_visit_agent_stats(statistics_query)
        environment_summary = {
            "browser": browser_stats[0] if browser_stats else None,
            "os": os_stats[0] if os_stats else None,
            "device": device_stats[0] if device_stats else None,
        }
    activity_rows = statistics_query.with_entities(
        SiteVisit.user_id, SiteVisit.ip_address, SiteVisit.created_at,
    ).order_by(SiteVisit.created_at).all()
    unique_by_day = {}
    active_by_user = {}
    active_by_day = {}
    previous = {}
    for user_id, ip, timestamp in activity_rows:
        day = to_moscow_datetime(timestamp).date()
        if ip:
            unique_by_day.setdefault(day, set()).add(ip)
        if user_id is None:
            continue
        key = (user_id, day)
        active_by_user.setdefault(user_id, 0)
        if key in previous:
            seconds = (timestamp - previous[key]).total_seconds()
            if 0 < seconds <= 300:
                active_by_user[user_id] += seconds
                active_by_day[day] = active_by_day.get(day, 0) + seconds
        previous[key] = timestamp
    for group in visitor_groups:
        seconds = active_by_user.get(int(group["key"][1]), 0) if group["key"][0] == "user" else None
        group["active_seconds"] = seconds
        group["active_label"] = f"{round(seconds / 60, 1):g} мин" if seconds is not None else None
    total_active_seconds = sum(active_by_user.values())
    daily_series = []
    if active_page in (None, "overview"):
        daily_series = _build_site_visit_daily_series(statistics_query, period_start_date, period_end_date)
        for point in daily_series:
            point["hits"] = round(active_by_day.get(point["date"], 0) / 60, 1) if metric == "time" else len(unique_by_day.get(point["date"], set()))
        peak = max((point["hits"] for point in daily_series), default=0)
        for point in daily_series:
            point["bar"] = round(point["hits"] / peak * 100) if peak else 0
    chart_month_label = _build_site_visit_chart_month_label(period_start_date, period_end_date)
    period_display_label = _build_site_visit_period_label(period_start_date, period_end_date)
    future_notice = _build_site_visit_future_notice(period_start_date, period_end_date, filters["today"], total_visits)
    return {
        "project": project,
        **filters,
        "total_visits": total_visits,
        "unique_visitors": unique_visitors,
        "unique_ips": unique_ips,
        "avg_duration": int(avg_duration or 0),
        "active_time_label": f"{round(total_active_seconds / 60, 1):g} мин",
        "metric": metric,
        "latest_visit_at": latest_visit_at,
        "top_ips": top_ips,
        "top_users": top_users,
        "ip_summaries": ip_summaries,
        "recent_visits": recent_visits,
        "visitor_groups": visitor_groups,
        "browser_stats": browser_stats,
        "os_stats": os_stats,
        "device_stats": device_stats,
        "environment_summary": environment_summary,
        "daily_series": daily_series,
        "chart_month_label": chart_month_label,
        "period_display_label": period_display_label,
        "future_notice": future_notice,
        "focused_ip_summary": focused_ip_summary,
        "visit_browser_label": _visit_browser_label,
        "visit_os_label": _visit_os_label,
        "visit_device_label": _visit_device_label,
        "visit_user_label": _visit_user_label,
        "visit_short_path": _visit_short_path,
    }


def _render_developer_statistics_page(template_name: str, active_page: str, subtitle: str):
    if current_user.role != ROLE_ADMIN:
        abort(403)
    context = _build_developer_statistics_context(active_page)
    context.update(
        active_statistics_page=active_page,
        statistics_subtitle=subtitle,
    )
    return render_template(template_name, **context)


@bp.route("/developer/statistics")
@login_required
def developer_statistics():
    return _render_developer_statistics_page(
        "developer_statistics.html",
        active_page="overview",
        subtitle="",
    )


@bp.route("/developer/statistics/visits")
@login_required
def developer_statistics_visits():
    return _render_developer_statistics_page(
        "developer_statistics_visits.html",
        active_page="visits",
        subtitle="",
    )


@bp.route("/developer/statistics/sources")
@login_required
def developer_statistics_sources():
    return _render_developer_statistics_page(
        "developer_statistics_sources.html",
        active_page="sources",
        subtitle="",
    )


@bp.route("/analytics/tab-open", methods=["POST"])
@csrf.exempt
def analytics_tab_open():
    if hit_rate_limit("site-tab-open", 180, 60):
        return ("", 204)
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        payload = {}
    tab_id = str(payload.get("tab_id") or "").strip()[:80]
    if not tab_id:
        return ("", 204)

    opened_path = str(payload.get("path") or "").strip()
    if not opened_path and request.referrer:
        parsed_referrer = urlparse(request.referrer)
        opened_path = parsed_referrer.path or "/"
        if parsed_referrer.query:
            opened_path = f"{opened_path}?{parsed_referrer.query}"
    referrer = str(payload.get("referrer") or "").strip()[:500] or None
    forwarded_for = (request.headers.get("X-Forwarded-For") or "")[:255] or None

    try:
        existing_visit = (
            SiteVisit.query
            .with_entities(SiteVisit.id)
            .filter(SiteVisit.visit_kind == "tab_open", SiteVisit.tab_id == tab_id)
            .first()
        )
        if existing_visit:
            return ("", 204)

        visit = SiteVisit(
            project_id=resolve_site_visit_project_id(),
            user_id=current_user.id if getattr(current_user, "is_authenticated", False) else None,
            ip_address=client_ip()[:80],
            forwarded_for=forwarded_for,
            endpoint="analytics_tab_open",
            method="TAB",
            path=(opened_path or "/")[:500],
            referrer=referrer,
            user_agent=(request.headers.get("User-Agent") or "")[:500] or None,
            status_code=204,
            duration_ms=None,
            is_authenticated=bool(getattr(current_user, "is_authenticated", False)),
            visit_kind="tab_open",
            tab_id=tab_id,
        )
        db.session.add(visit)
        db.session.commit()
    except Exception:
        db.session.rollback()
    return ("", 204)


@bp.route("/site-errors")
@login_required
def site_errors():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    project = None
    query = SiteErrorReport.query.options(
        selectinload(SiteErrorReport.user),
        selectinload(SiteErrorReport.project),
        selectinload(SiteErrorReport.developer_reply_user),
    )
    status = request.args.get("status") or ""
    kind = request.args.get("kind") or ""
    if status:
        query = query.filter(SiteErrorReport.status == status)
    if kind:
        query = query.filter(SiteErrorReport.kind == kind)
    reports = query.order_by(SiteErrorReport.created_at.desc(), SiteErrorReport.id.desc()).paginate(
        page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False,
    )
    return render_template("site_errors.html", reports=reports.items, pagination=reports, project=project, status=status, kind=kind)


@bp.route("/site-errors/<int:report_id>/close", methods=["POST"])
@login_required
def site_error_close(report_id: int):
    if current_user.role != ROLE_ADMIN:
        abort(403)
    report = db.session.query(SiteErrorReport).filter_by(id=report_id).with_for_update().populate_existing().one_or_none() or abort(404)
    target_status = request.form.get("status")
    if target_status and target_status not in {"new", "closed"}:
        abort(400)
    report.status = target_status or ("closed" if report.status != "closed" else "new")
    db.session.commit()
    if _wants_json_response():
        return jsonify(ok=True, status=report.status, message="Статус ошибки обновлен")
    flash("Статус ошибки обновлен", "success")
    return redirect(request.referrer or url_for("main.site_errors"))


@bp.route("/site-errors/<int:report_id>/delete", methods=["POST"])
@login_required
def site_error_delete(report_id: int):
    if current_user.role != ROLE_ADMIN:
        abort(403)
    report = db.session.get(SiteErrorReport, report_id) or abort(404)
    snapshot = {
        "kind": report.kind,
        "message": report.message,
        "page_url": report.page_url,
        "user_agent": report.user_agent,
        "traceback_text": report.traceback_text,
        "status": report.status,
        "project_id": report.project_id,
        "user_id": report.user_id,
    }
    _record_deletion_action(
        "site_error_delete",
        "site_error_report",
        report.id,
        "Заявка на регистрацию" if report.kind == "registration" else "Запись для разработчика",
        "Удалена запись из раздела «Для разработчика».",
        snapshot,
        project_id=report.project_id,
    )
    db.session.delete(report)
    db.session.commit()
    flash("Запись удалена. Действие можно отменить в логах удалений.", "success")
    return redirect(url_for("main.site_errors"))


@bp.route("/site-errors/<int:report_id>/reply", methods=["POST"])
@login_required
def site_error_reply(report_id: int):
    abort(404)


def _messenger_thread_partner() -> User | None:
    if current_user.role == ROLE_ADMIN:
        partner_id = request.args.get("user_id", type=int) or request.form.get("user_id", type=int)
        if partner_id:
            partner = db.session.get(User, partner_id)
            if partner and partner.role != ROLE_ADMIN and partner.id != current_user.id and bool(partner.is_active):
                return partner
        return None
    return _developer_user()


def _messenger_message_payload(message: ChatMessage) -> dict:
    return {
        "id": message.id,
        "body": message.body,
        "created_at": format_ru_datetime(message.created_at),
        "own": message.sender_id == current_user.id,
        "sender": short_user_display_name(message.sender),
        "read": bool(message.read_at),
    }


def _messenger_error_reply_payload(report: SiteErrorReport) -> dict:
    return {
        "id": report.id,
        "message": report.message,
        "reply": report.developer_reply,
        "created_at": format_ru_datetime(report.created_at),
        "replied_at": format_ru_datetime(report.developer_replied_at),
        "page_url": report.page_url or "",
        "read": bool(report.user_reply_read_at),
    }


@bp.route("/messenger/thread")
@login_required
def messenger_thread():
    if not _messenger_is_available():
        abort(403)
    partner = _messenger_thread_partner()
    project = selected_project()
    if current_user.role == ROLE_ADMIN:
        user_rows = (
            User.query.filter(
                User.id != current_user.id,
                User.role != ROLE_ADMIN,
                User.is_active.is_(True),
            )
            .order_by(User.full_name.asc(), User.username.asc())
            .all()
        )
        users = [
            {
                "id": user.id,
                "name": short_user_display_name(user),
                "role": ROLE_LABELS.get(user.role, user.role),
                "unread": ChatMessage.query.filter(
                    ChatMessage.sender_id == user.id,
                    ChatMessage.recipient_id == current_user.id,
                    ChatMessage.read_at.is_(None),
                ).count(),
            }
            for user in user_rows
        ]
    else:
        users = []

    messages = []
    if partner:
        ChatMessage.query.filter(
            ChatMessage.sender_id == partner.id,
            ChatMessage.recipient_id == current_user.id,
            ChatMessage.read_at.is_(None),
        ).update({"read_at": utc_now()}, synchronize_session=False)
        db.session.commit()
        messages = (
            ChatMessage.query.options(selectinload(ChatMessage.sender))
            .filter(
                or_(
                    and_(ChatMessage.sender_id == current_user.id, ChatMessage.recipient_id == partner.id),
                    and_(ChatMessage.sender_id == partner.id, ChatMessage.recipient_id == current_user.id),
                )
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            .limit(200)
            .all()
        )

    error_replies = []
    if current_user.role != ROLE_ADMIN:
        error_replies = (
            SiteErrorReport.query.filter(
                SiteErrorReport.user_id == current_user.id,
                SiteErrorReport.developer_reply.isnot(None),
            )
            .order_by(SiteErrorReport.developer_replied_at.desc(), SiteErrorReport.id.desc())
            .limit(50)
            .all()
        )

    return jsonify({
        "ok": True,
        "current_user": {"id": current_user.id, "role": current_user.role},
        "developer": {"id": partner.id, "name": short_user_display_name(partner)} if partner else None,
        "users": users,
        "messages": [_messenger_message_payload(message) for message in messages],
        "error_replies": [_messenger_error_reply_payload(report) for report in error_replies],
        "unread_count": _messenger_unread_count(),
        "project": project.name if project else "",
    })


@bp.route("/messenger/send", methods=["POST"])
@login_required
def messenger_send():
    if not _messenger_is_available():
        abort(403)
    partner = _messenger_thread_partner()
    if not partner:
        return jsonify(ok=False, message="Выберите пользователя для сообщения."), 400
    body = (request.form.get("body") or "").strip()
    if not body:
        return jsonify(ok=False, message="Напишите сообщение."), 400
    project = selected_project()
    message = ChatMessage(
        project_id=project.id if project else None,
        sender_id=current_user.id,
        recipient_id=partner.id,
        body=body[:5000],
    )
    db.session.add(message)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to send messenger message")
        return jsonify(ok=False, message="Не удалось отправить сообщение. Обновите страницу; если ошибка повторится, перезапустите приложение на сервере."), 500
    return jsonify(ok=True, message=_messenger_message_payload(message), unread_count=_messenger_unread_count())


@bp.route("/messenger/read", methods=["POST"])
@login_required
def messenger_read():
    if not _messenger_is_available():
        abort(403)
    partner = _messenger_thread_partner()
    if partner:
        ChatMessage.query.filter(
            ChatMessage.sender_id == partner.id,
            ChatMessage.recipient_id == current_user.id,
            ChatMessage.read_at.is_(None),
        ).update({"read_at": utc_now()}, synchronize_session=False)
        db.session.commit()
    return jsonify(ok=True, unread_count=_messenger_unread_count())


@bp.route("/messenger/error-replies/read", methods=["POST"])
@login_required
def messenger_error_replies_read():
    if not _messenger_is_available() or current_user.role == ROLE_ADMIN:
        abort(403)
    SiteErrorReport.query.filter(
        SiteErrorReport.user_id == current_user.id,
        SiteErrorReport.developer_reply.isnot(None),
        SiteErrorReport.user_reply_read_at.is_(None),
    ).update({"user_reply_read_at": utc_now()}, synchronize_session=False)
    db.session.commit()
    return jsonify(ok=True, unread_count=_messenger_unread_count())


@bp.route("/developer/delete-logs")
@login_required
def developer_delete_logs():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    if request.args.get("view") == "history":
        from app.models import CrmAuditLog

        events = db.union_all(
            db.select(CrmAuditLog.id.label("event_id"), CrmAuditLog.created_at, db.literal("audit").label("source")),
            db.select(ChangeLog.id, ChangeLog.created_at, db.literal("object")),
        ).subquery()
        history = db.session.query(events).order_by(
            events.c.created_at.desc(), events.c.source, events.c.event_id.desc(),
        ).paginate(page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False)
        rows = history.items
        audit_ids = [row.event_id for row in rows if row.source == "audit"]
        change_ids = [row.event_id for row in rows if row.source == "object"]
        audits = {entry.id: entry for entry in CrmAuditLog.query.filter(CrmAuditLog.id.in_(audit_ids))}
        changes = {entry.id: entry for entry in ChangeLog.query.filter(ChangeLog.id.in_(change_ids)).options(
            selectinload(ChangeLog.user), selectinload(ChangeLog.task).selectinload(Task.project),
            selectinload(ChangeLog.task).selectinload(Task.work_point),
            selectinload(ChangeLog.task).selectinload(Task.apartment),
        )}
        task_ids = {entry.entity_id for entry in audits.values() if entry.entity == "tasks"}
        comment_ids = {entry.entity_id for entry in audits.values() if entry.entity == "task_comments"}
        comments = TaskComment.query.filter(TaskComment.id.in_(comment_ids)).all()
        task_ids.update(comment.task_id for comment in comments)
        audit_tasks = {task.id: task for task in Task.query.filter(Task.id.in_(task_ids)).options(
            selectinload(Task.project), selectinload(Task.apartment), selectinload(Task.work_point),
        )}
        comment_tasks = {comment.id: audit_tasks.get(comment.task_id) for comment in comments}
        apartment_ids = {entry.entity_id for entry in audits.values() if entry.entity == "apartments"}
        audit_apartments = {item.id: item for item in Apartment.query.filter(Apartment.id.in_(apartment_ids)).options(
            selectinload(Apartment.project),
        )}
        project_ids = {entry.project_id for entry in audits.values() if entry.project_id}
        project_ids.update(entry.entity_id for entry in audits.values() if entry.entity == "projects")
        audit_projects = {item.id: item for item in Project.query.filter(Project.id.in_(project_ids))}
        audit_context = {}
        field_labels = {
            "status": "статус", "completed_date": "дата выполнения", "is_done": "отметка о выполнении",
            "manually_edited": "признак ручного изменения", "description": "текст замечания",
            "responsible_id": "исполнитель", "planned_date": "плановая дата", "comment": "комментарий",
            "body": "текст комментария", "owner_name": "ФИО собственника", "phone": "телефон",
            "apartment_number": "номер помещения", "construction_number": "строительный номер",
            "contract_number": "номер по договору", "finishing_type": "отделка", "name": "название",
        }
        for entry in audits.values():
            task = audit_tasks.get(entry.entity_id) if entry.entity == "tasks" else comment_tasks.get(entry.entity_id)
            apartment = task.apartment if task else audit_apartments.get(entry.entity_id) if entry.entity == "apartments" else None
            project = task.project if task else apartment.project if apartment else audit_projects.get(
                entry.entity_id if entry.entity == "projects" else entry.project_id
            )
            audit_context[entry.id] = {
                "project": project.name if project else None,
                "premise": apartment.detail_label() if apartment else None,
                "remark": (task.description or task.source_cell_value) if task else None,
                "point": task.work_point.display_name if task and task.work_point else None,
                "fields": ", ".join(field_labels.get(field.strip(), field.strip()) for field in (entry.fields or "").split(",") if field.strip()),
            }
        entries = []
        users_cache = {}
        for row in rows:
            if row.source == "audit":
                if row.event_id in audits:
                    entries.append((audits[row.event_id], None))
            elif (change := changes.get(row.event_id)) is not None:
                entries.append((change, _build_change_history_entry(change, change.task, users_cache)))
        return render_template("developer_delete_logs.html", history=history, entries=entries, audit_context=audit_context, view="history"), 200, {
            "Cache-Control": "private, no-store",
        }
    project = None
    query = DeletionActionLog.query.options(
        selectinload(DeletionActionLog.user),
        selectinload(DeletionActionLog.project),
        defer(DeletionActionLog.snapshot_json),
    )
    logs = query.order_by(DeletionActionLog.created_at.desc(), DeletionActionLog.id.desc()).paginate(
        page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False,
    )
    return render_template("developer_delete_logs.html", logs=logs.items, pagination=logs, project=project)


def _restore_glass_measurement_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    task_id = snapshot.get("task_id")
    if not task_id or not db.session.get(Task, int(task_id)):
        return False, "Не удалось восстановить замер: связанное замечание уже отсутствует."
    if GlassMeasurement.query.filter(GlassMeasurement.task_id == int(task_id)).first():
        return False, "Не удалось восстановить замер: у замечания уже есть замер."
    if snapshot.get("material_request_item_id") and not db.session.get(MaterialRequestItem, int(snapshot.get("material_request_item_id"))):
        snapshot = dict(snapshot)
        snapshot["material_request_item_id"] = None
    if snapshot.get("material_writeoff_id") and not db.session.get(MaterialWriteOff, int(snapshot.get("material_writeoff_id"))):
        snapshot = dict(snapshot)
        snapshot["material_writeoff_id"] = None
    measurement = _restore_model_from_snapshot(
        GlassMeasurement,
        snapshot,
        skip={"items"},
    )
    _restore_children_from_snapshots(
        GlassMeasurementItem,
        snapshot.get("items") or [],
        force={"measurement_id": measurement.id},
    )
    return True, "Замер восстановлен."


def _restore_task_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    project_id = snapshot.get("project_id")
    apartment_id = snapshot.get("apartment_id")
    work_point_id = snapshot.get("work_point_id")
    if not project_id or not db.session.get(Project, int(project_id)):
        return False, "Не удалось восстановить замечание: объект уже отсутствует."
    if not apartment_id or not db.session.get(Apartment, int(apartment_id)):
        return False, "Не удалось восстановить замечание: помещение уже отсутствует."
    if not work_point_id or not db.session.get(WorkPoint, int(work_point_id)):
        return False, "Не удалось восстановить замечание: пункт работ уже отсутствует."
    task_snapshot = dict(snapshot)
    source_uid = str(task_snapshot.get("source_uid") or "").strip()
    if source_uid and Task.query.filter(Task.source_uid == source_uid).first():
        task_snapshot["source_uid"] = stable_hash([source_uid, "restored", utc_now().isoformat()])
    task = _restore_model_from_snapshot(
        Task,
        task_snapshot,
        skip={"comments", "changes", "glass_measurement", "material_writeoff_ids", "comment_count", "change_count", "apartment_label", "work_point"},
    )
    comments = [
        row for row in (snapshot.get("comments") or [])
        if not row.get("user_id") or db.session.get(User, int(row.get("user_id")))
    ]
    changes = [
        row for row in (snapshot.get("changes") or [])
        if not row.get("user_id") or db.session.get(User, int(row.get("user_id")))
    ]
    _restore_children_from_snapshots(TaskComment, comments, force={"task_id": task.id})
    _restore_children_from_snapshots(ChangeLog, changes, force={"task_id": task.id})
    glass_snapshot = snapshot.get("glass_measurement")
    if isinstance(glass_snapshot, dict) and glass_snapshot:
        glass_snapshot = dict(glass_snapshot)
        glass_snapshot["task_id"] = task.id
        _restore_glass_measurement_from_snapshot(glass_snapshot)
    for writeoff_id in snapshot.get("material_writeoff_ids") or []:
        writeoff = db.session.get(MaterialWriteOff, int(writeoff_id)) if writeoff_id else None
        if writeoff and writeoff.project_id == task.project_id and task not in writeoff.tasks:
            writeoff.tasks.append(task)
    return True, "Замечание восстановлено."


def _restore_material_request_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    project_id = snapshot.get("project_id")
    if not project_id or not db.session.get(Project, int(project_id)):
        return False, "Не удалось восстановить заявку: объект уже отсутствует."
    if snapshot.get("author_id") and not db.session.get(User, int(snapshot.get("author_id"))):
        snapshot = dict(snapshot)
        snapshot["author_id"] = None
    material_request = _restore_model_from_snapshot(MaterialRequest, snapshot, skip={"items"})
    _restore_children_from_snapshots(
        MaterialRequestItem,
        snapshot.get("items") or [],
        force={"request_id": material_request.id},
    )
    return True, "Заявка на материалы восстановлена."


def _restore_material_writeoff_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    project_id = snapshot.get("project_id")
    if not project_id or not db.session.get(Project, int(project_id)):
        return False, "Не удалось восстановить списание: объект уже отсутствует."
    if snapshot.get("author_id") and not db.session.get(User, int(snapshot.get("author_id"))):
        snapshot = dict(snapshot)
        snapshot["author_id"] = None
    writeoff = _restore_model_from_snapshot(MaterialWriteOff, snapshot, skip={"items", "task_ids", "measurement_ids"})
    _restore_children_from_snapshots(
        MaterialWriteOffItem,
        snapshot.get("items") or [],
        force={"writeoff_id": writeoff.id},
    )
    for task_id in snapshot.get("task_ids") or []:
        task = db.session.get(Task, int(task_id)) if task_id else None
        if task and task.project_id == writeoff.project_id and task not in writeoff.tasks:
            writeoff.tasks.append(task)
    for measurement_id in snapshot.get("measurement_ids") or []:
        measurement = db.session.get(GlassMeasurement, int(measurement_id)) if measurement_id else None
        if measurement and measurement.project_id == writeoff.project_id:
            measurement.material_writeoff = writeoff
    return True, "Списание материалов восстановлено."


def _restore_material_balance_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    restored = 0
    skipped = 0
    for item_snapshot in snapshot.get("request_items") or []:
        request_id = item_snapshot.get("request_id")
        if request_id and db.session.get(MaterialRequest, int(request_id)):
            try:
                _restore_model_from_snapshot(MaterialRequestItem, item_snapshot)
                restored += 1
            except ValueError:
                skipped += 1
        else:
            skipped += 1
    for item_snapshot in snapshot.get("writeoff_items") or []:
        writeoff_id = item_snapshot.get("writeoff_id")
        if writeoff_id and db.session.get(MaterialWriteOff, int(writeoff_id)):
            try:
                _restore_model_from_snapshot(MaterialWriteOffItem, item_snapshot)
                restored += 1
            except ValueError:
                skipped += 1
        else:
            skipped += 1
    if restored:
        message = f"Строки баланса восстановлены: {restored}."
        if skipped:
            message += f" Не восстановлено: {skipped}."
        return True, message
    return False, "Не удалось восстановить баланс: в логе нет полного снимка строк или родительские заявки уже отсутствуют."


def _restore_user_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    username = str(snapshot.get("username") or "").strip()
    if username and User.query.filter(User.username == username).first():
        return False, "Не удалось восстановить пользователя: такой логин уже существует."
    if snapshot.get("project_id") and not db.session.get(Project, int(snapshot.get("project_id"))):
        snapshot = dict(snapshot)
        snapshot["project_id"] = None
    _restore_model_from_snapshot(User, snapshot, skip={"project_ids"})
    return True, "Пользователь восстановлен."


def _restore_site_error_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    if snapshot.get("user_id") and not db.session.get(User, int(snapshot.get("user_id"))):
        snapshot = dict(snapshot)
        snapshot["user_id"] = None
    if snapshot.get("project_id") and not db.session.get(Project, int(snapshot.get("project_id"))):
        snapshot = dict(snapshot)
        snapshot["project_id"] = None
    _restore_model_from_snapshot(SiteErrorReport, snapshot)
    return True, "Запись для разработчика восстановлена."


def _restore_sync_log_from_snapshot(snapshot: dict) -> tuple[bool, str]:
    if snapshot.get("project_id") and not db.session.get(Project, int(snapshot.get("project_id"))):
        snapshot = dict(snapshot)
        snapshot["project_id"] = None
    _restore_model_from_snapshot(SyncLog, snapshot)
    return True, "Запись синхронизации восстановлена."


@bp.route("/developer/delete-logs/<int:log_id>/undo", methods=["POST"])
@login_required
def developer_delete_log_undo(log_id: int):
    if current_user.role != ROLE_ADMIN:
        abort(403)
    log = db.session.get(DeletionActionLog, log_id) or abort(404)
    if log.is_undone:
        flash("Это действие уже отменено.", "info")
        return redirect(request.referrer or url_for("main.developer_delete_logs"))
    try:
        snapshot = json.loads(log.snapshot_json or "{}")
    except Exception:
        snapshot = {}

    try:
        ok = False
        message = "Для этого действия отмена пока недоступна."
        if log.action_key == "assignment_delete_from_employee":
            task_id = int(snapshot.get("task_id") or log.entity_id or 0)
            task = db.session.get(Task, task_id) or abort(404)
            if log.project_id and task.project_id != log.project_id:
                abort(404)
            responsible_id = snapshot.get("responsible_id")
            responsible = db.session.get(User, int(responsible_id)) if responsible_id else None
            if not responsible or not _user_can_work_in_project(responsible, task.project):
                flash("Не удалось вернуть исполнителя: пользователь больше недоступен для этого объекта.", "warning")
                return redirect(request.referrer or url_for("main.developer_delete_logs"))
            old_responsible = task.responsible_id
            old_date = task.planned_date
            restored_date = parse_date(snapshot.get("planned_date"))
            task.responsible_id = responsible.id
            task.planned_date = restored_date
            task.manually_edited = True
            log_change(task, "field_update", "responsible_id", old_responsible, responsible.id, user_id=current_user.id)
            if old_date != restored_date:
                log_change(task, "field_update", "planned_date", old_date, restored_date, user_id=current_user.id)
            ok, message = True, "Удаление задачи у исполнителя отменено. Исполнитель восстановлен."
        elif log.action_key == "site_error_delete":
            ok, message = _restore_site_error_from_snapshot(snapshot)
        elif log.action_key == "task_delete":
            ok, message = _restore_task_from_snapshot(snapshot)
        elif log.action_key == "glass_measurement_delete":
            ok, message = _restore_glass_measurement_from_snapshot(snapshot)
        elif log.action_key in {"material_request_delete", "material_request_delete_empty_after_balance"}:
            ok, message = _restore_material_request_from_snapshot(snapshot)
        elif log.action_key in {"material_writeoff_delete", "material_writeoff_delete_empty_after_balance"}:
            ok, message = _restore_material_writeoff_from_snapshot(snapshot)
        elif log.action_key == "material_balance_delete":
            ok, message = _restore_material_balance_from_snapshot(snapshot)
        elif log.action_key == "user_delete":
            ok, message = _restore_user_from_snapshot(snapshot)
        elif log.action_key == "sync_log_delete":
            ok, message = _restore_sync_log_from_snapshot(snapshot)
        elif log.action_key == "object_delete":
            ok, message = False, "Объект нельзя восстановить полностью: в старом логе нет полного снимка квартир и замечаний."

        if ok:
            _mark_deletion_log_undone(log)
            db.session.commit()
            flash(message, "success")
        else:
            db.session.rollback()
            if False:
                flash("Такие замечания уже есть в базе", "warning")
            flash(message, "warning")
    except ValueError as exc:
        db.session.rollback()
        flash(f"Не удалось отменить действие: {exc}", "warning")
    except HTTPException:
        db.session.rollback()
        raise
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to undo deletion action")
        flash("Не удалось отменить действие. Подробности записаны в ошибки сайта.", "danger")
    return redirect(request.referrer or url_for("main.developer_delete_logs"))


@bp.app_errorhandler(Exception)
def handle_unexpected_exception(exc):
    if isinstance(exc, HTTPException):
        if not getattr(g, "http_error_reason", None):
            g.http_error_reason = exc.description
        return exc
    current_app.logger.exception("Unhandled site error")
    try:
        db.session.rollback()
        _save_site_error(str(exc), kind="system", traceback_text=traceback.format_exc(), page_url=request.url)
    except Exception:
        current_app.logger.exception("Failed to save site error report")
        db.session.rollback()
    if request.endpoint == "main.assignments" and request.method == "POST" and _wants_json_response():
        return jsonify(ok=False, message="Сервер не смог подтвердить выдачу задач. Выбор сохранён."), 500
    return render_template("site_error_500.html"), 500


@bp.route("/tasks")
@login_required
def task_list():
    return _task_list_response(contractor_page=False)


@bp.route("/contractors")
@login_required
def contractors_list():
    if current_app.config.get("DEMO_MODE") and request.args.get("tour_contractor") == "1":
        from app.demo_workspace import DEMO_CONTRACTOR

        project = selected_project()
        if project:
            contractor = Contractor.query.filter_by(project_id=project.id, name=DEMO_CONTRACTOR).first()
            if contractor:
                return redirect(url_for(
                    "main.contractors_list", contractor_id=contractor.id,
                    tour=request.args.get("tour") if request.args.get("tour") in {"start", "continue"} else None,
                ))
    return _task_list_response(contractor_page=True)


def _project_contractor(project_id: int, contractor_id: int | None) -> Contractor | None:
    if not contractor_id:
        return None
    return Contractor.query.filter_by(id=contractor_id, project_id=project_id).first()


CONTRACTOR_RESPONSE_RESPONDS = "responds"
CONTRACTOR_RESPONSE_NOT_RESPONDING = "not_responding"
CONTRACTOR_RESPONSE_STATUSES = {
    CONTRACTOR_RESPONSE_RESPONDS,
    CONTRACTOR_RESPONSE_NOT_RESPONDING,
}


def _contractor_response_setting_key(project_id: int, contractor_id: int) -> str:
    return f"contractor_response_status:{project_id}:{contractor_id}"


def _contractor_response_status(project_id: int, contractor_id: int) -> str:
    value = get_setting(_contractor_response_setting_key(project_id, contractor_id), CONTRACTOR_RESPONSE_RESPONDS)
    return value if value in CONTRACTOR_RESPONSE_STATUSES else CONTRACTOR_RESPONSE_RESPONDS


def _filter_tasks_for_contractor(query, contractor: Contractor | None):
    if contractor is None:
        return query
    if contractor.point_apartments_json is not None:
        scopes = json.loads(contractor.point_apartments_json)
        clauses = [and_(Task.work_point_id == int(point_id), Task.apartment_id.in_(ids))
                   for point_id, ids in scopes.items() if ids]
        return query.filter(or_(*clauses)) if clauses else query.filter(False)
    work_point_ids = [point.id for point in contractor.work_points]
    apartment_ids = [apartment.id for apartment in contractor.apartments]
    if not work_point_ids or not apartment_ids:
        return query.filter(False)
    return query.filter(
        Task.work_point_id.in_(work_point_ids),
        Task.apartment_id.in_(apartment_ids),
    )


@bp.route("/contractors/directory.xlsx")
@login_required
def contractor_directory_excel():
    from app.services.excel_export import contractor_directory_workbook
    from app.services.filename import safe_filename_part

    if current_user.role != "admin" or not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        abort(400)
    contractors = (Contractor.query.filter_by(project_id=project.id)
                   .options(selectinload(Contractor.work_points), selectinload(Contractor.apartments))
                   .order_by(Contractor.name, Contractor.id).all())
    tasks = Task.query.with_entities(Task.project_id, Task.work_point_id, Task.apartment_id).filter_by(
        project_id=project.id, is_archived=False, is_missing_in_latest_sync=False).all()
    return send_file(contractor_directory_workbook(contractors, tasks, project.id),
                     download_name=f"Подрядчики_{safe_filename_part(project.name, fallback='object')}.xlsx",
                     as_attachment=True)


@bp.route("/contractors/directory")
@login_required
def contractor_directory():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    contractors = (
        Contractor.query
        .options(selectinload(Contractor.work_points), selectinload(Contractor.apartments))
        .filter_by(project_id=project.id)
        .order_by(func.lower(Contractor.name).asc(), Contractor.id.asc())
        .all()
    )
    contractor_rows = []
    for contractor in contractors:
        point_labels = sorted({
            CONTRACTOR_POINT_LABELS.get(str(point.point_number).strip(), point.display_name)
            for point in contractor.work_points
        })
        apartment_groups = {
            _apartment_group_key(apartment)
            for apartment in contractor.apartments
            if _is_visible_apartment_row(apartment)
        }
        contractor_rows.append({
            "contractor": contractor,
            "point_labels": point_labels,
            "apartment_count": len(apartment_groups),
            "response_status": _contractor_response_status(project.id, contractor.id),
        })
    return render_template(
        "contractor_directory.html",
        project=project,
        contractor_rows=contractor_rows,
    )


@bp.route("/contractors/points")
@login_required
def contractor_points():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))

    sort = str(request.args.get("sort") or "point_asc").strip()
    sort_desc = sort == "point_desc"
    point_options = _remark_point_options(min_number=10)
    point_filter = str(request.args.get("point") or "").strip()
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    per_page = 20

    tasks_query = (
        Task.query
        .join(Apartment)
        .join(WorkPoint)
        .options(selectinload(Task.apartment), selectinload(Task.work_point))
        .filter(Task.project_id == project.id, Task.is_archived.is_(False))
    )
    if point_filter:
        allowed_point_numbers = {option["number"] for option in point_options}
        if point_filter in allowed_point_numbers:
            tasks_query = tasks_query.filter(WorkPoint.point_number == point_filter)
        else:
            point_filter = ""

    point_order = cast(WorkPoint.point_number, Integer).desc() if sort_desc else cast(WorkPoint.point_number, Integer).asc()
    pagination = (
        tasks_query
        .order_by(
            Task.is_done.asc(),
            point_order,
            WorkPoint.point_number.desc() if sort_desc else WorkPoint.point_number.asc(),
            cast(Apartment.apartment_number, Integer).asc(),
            Apartment.apartment_number.asc(),
            Task.id.asc(),
        )
        .paginate(page=page, per_page=per_page, error_out=False)
    )
    page_args = request.args.to_dict(flat=True)
    page_args.pop("page", None)
    page_args.pop("q", None)
    prev_args = {**page_args, "page": pagination.prev_num} if pagination.has_prev else page_args
    next_args = {**page_args, "page": pagination.next_num} if pagination.has_next else page_args
    return render_template(
        "contractor_points.html",
        project=project,
        tasks=pagination.items,
        pagination=pagination,
        prev_args=prev_args,
        next_args=next_args,
        points=point_options,
        point_filter=point_filter,
        sort=sort,
        sort_desc=sort_desc,
    )


@bp.route("/contractors/statuses", methods=["GET", "POST"])
@login_required
def contractor_response_statuses():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    contractors = (
        Contractor.query
        .filter_by(project_id=project.id)
        .order_by(func.lower(Contractor.name).asc(), Contractor.id.asc())
        .all()
    )
    if request.method == "POST":
        contractor_id = request.form.get("contractor_id", type=int)
        status = str(request.form.get("status") or "").strip()
        if contractor_id is not None:
            contractor = next((item for item in contractors if item.id == contractor_id), None)
            if contractor is None:
                return jsonify({"ok": False, "message": "Подрядчик не найден."}), 404
            if status not in CONTRACTOR_RESPONSE_STATUSES:
                return jsonify({"ok": False, "message": "Выберите корректный статус подрядчика."}), 400
            set_setting(_contractor_response_setting_key(project.id, contractor.id), status)
            db.session.commit()
            return jsonify({
                "ok": True,
                "contractor_id": contractor.id,
                "status": status,
                "message": "Статус подрядчика сохранён.",
            })

        for contractor in contractors:
            status = str(request.form.get(f"contractor_status_{contractor.id}") or "").strip()
            if status in CONTRACTOR_RESPONSE_STATUSES:
                set_setting(_contractor_response_setting_key(project.id, contractor.id), status)
        db.session.commit()
        flash("Статусы подрядчиков сохранены.", "success")
        return redirect(url_for("main.contractor_response_statuses"))

    contractor_rows = [
        {
            "contractor": contractor,
            "response_status": _contractor_response_status(project.id, contractor.id),
        }
        for contractor in contractors
    ]
    return render_template(
        "contractor_response_statuses.html",
        project=project,
        contractor_rows=contractor_rows,
    )


@bp.route("/contractors/new", methods=["GET", "POST"])
@login_required
def contractor_new():
    return _contractor_form_response()


@bp.route("/contractors/<int:contractor_id>/edit", methods=["GET", "POST"])
@login_required
def contractor_edit(contractor_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    contractor = _project_contractor(project.id, contractor_id) or abort(404)
    return _contractor_form_response(contractor)


@bp.route("/contractors/<int:contractor_id>/delete", methods=["POST"])
@login_required
def contractor_delete(contractor_id: int):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    contractor = _project_contractor(project.id, contractor_id) or abort(404)
    contractor_name = contractor.name
    contractor.work_points = []
    contractor.apartments = []
    db.session.delete(contractor)
    db.session.commit()
    flash(f"Подрядчик «{contractor_name}» удалён.", "success")
    return redirect(url_for("main.contractor_directory"))


def _contractor_form_response(contractor: Contractor | None = None):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        flash("Сначала выберите объект.", "warning")
        return redirect(url_for("main.objects"))
    if contractor is not None and contractor.project_id != project.id:
        abort(404)

    point_options = _contractor_point_options()
    apartment_options = _contractor_apartment_options(project.id)
    if request.method == "POST":
        name = str(request.form.get("name") or "").strip()
        legal_address = str(request.form.get("legal_address") or "").strip()
        contract_number = str(request.form.get("contract_number") or "").strip()
        contract_date = str(request.form.get("contract_date") or "").strip()
        director_full_name = str(request.form.get("director_full_name") or "").strip()
        emails = list(dict.fromkeys(value.strip() for raw in request.form.getlist("email")
                                    for value in re.split(r'[,;\n]', raw) if value.strip()))
        email = emails[0] if emails else ""
        selected_point_numbers = {
            str(value).strip()
            for value in request.form.getlist("work_points")
            if str(value).strip()
        }
        selected_apartment_group_ids = {
            str(value).strip()
            for value in request.form.getlist("apartment_groups")
            if str(value).strip()
        }
    else:
        name = contractor.name if contractor else ""
        legal_address = contractor.legal_address if contractor and contractor.legal_address else ""
        contract_number = contractor.contract_number if contractor and contractor.contract_number else ""
        contract_date = contractor.contract_date if contractor and contractor.contract_date else ""
        director_full_name = contractor.director_full_name if contractor and contractor.director_full_name else ""
        email = contractor.email if contractor and contractor.email else ""
        selected_point_numbers = {
            str(point.point_number).strip()
            for point in (contractor.work_points if contractor else [])
        }
        contractor_apartment_ids = {
            apartment.id for apartment in (contractor.apartments if contractor else [])
        }
        selected_apartment_group_ids = {
            str(option["id"])
            for option in apartment_options
            if contractor_apartment_ids.intersection(option["apartment_ids"])
        }

    if request.method == "POST":
        try:
            point_groups = json.loads(request.form.get("point_apartment_groups") or "null")
            if point_groups is not None and (not isinstance(point_groups, dict) or
                    any(not isinstance(ids, list) for ids in point_groups.values())):
                raise ValueError()
        except (ValueError, TypeError):
            point_groups = {}
        if point_groups is None:
            point_groups = {number: list(selected_apartment_group_ids) for number in selected_point_numbers}
    else:
        emails = contractor.email_addresses if contractor else []
        stored_scopes = json.loads(contractor.point_apartments_json) if contractor and contractor.point_apartments_json else None
        point_groups = {}
        for point in (contractor.work_points if contractor else []):
            ids = set(stored_scopes.get(str(point.id), [])) if stored_scopes is not None else contractor_apartment_ids
            point_groups[str(point.point_number)] = [str(option['id']) for option in apartment_options
                                                   if ids.intersection(option['apartment_ids'])]

    if request.method == "POST":
        errors = []
        if len(emails) > 30 or any(len(value) > 254 or not re.fullmatch(r'[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+', value) for value in emails):
            errors.append("Укажите корректные электронные почты (не более 30 адресов).")
        available_point_numbers = {option["number"] for option in point_options}
        selected_point_numbers &= available_point_numbers
        apartment_group_map = {str(option["id"]): option for option in apartment_options}
        point_groups = {number: {str(value) for value in point_groups.get(number, [])} & set(apartment_group_map)
                        for number in selected_point_numbers}
        selected_apartment_group_ids = set().union(*point_groups.values()) if point_groups else set()
        if any(not ids for ids in point_groups.values()):
            errors.append("Выберите квартиры для каждого пункта ответственности.")
        selected_apartment_group_ids &= set(apartment_group_map)

        if len(name) < 2:
            errors.append("Укажите наименование подрядчика.")
        elif len(name) > 180:
            errors.append("Наименование подрядчика не должно превышать 180 символов.")
        contractor_detail_lengths = (
            ("Юридический адрес", legal_address),
            ("№ Договор подряда", contract_number),
            ("Дата договора", contract_date),
            ("ФИО директора", director_full_name),
            ("Эл.почта", email),
        )
        for label, value in contractor_detail_lengths:
            if len(value) > 255:
                errors.append(f"{label} не должно превышать 255 символов.")
        duplicate_query = Contractor.query.filter(
            Contractor.project_id == project.id,
            func.lower(Contractor.name) == name.lower(),
        )
        if contractor is not None:
            duplicate_query = duplicate_query.filter(Contractor.id != contractor.id)
        if len(name) >= 2 and duplicate_query.first():
            errors.append("Подрядчик с таким наименованием уже создан на этом объекте.")
        if not selected_point_numbers:
            errors.append("Выберите хотя бы один пункт ответственности.")
        if not selected_apartment_group_ids:
            errors.append("Выберите хотя бы одну квартиру.")

        if not errors:
            work_points = [
                _get_or_create_manual_work_point(number)
                for number in sorted(
                    selected_point_numbers,
                    key=lambda value: (0, int(value)) if str(value).isdigit() else (1, str(value)),
                )
            ]
            apartment_ids = {
                apartment_id
                for group_id in selected_apartment_group_ids
                for apartment_id in apartment_group_map[group_id]["apartment_ids"]
            }
            apartments = (
                Apartment.query.filter(
                    Apartment.project_id == project.id,
                    Apartment.id.in_(apartment_ids),
                )
                .order_by(Apartment.id.asc())
                .all()
            )
            if contractor is None:
                contractor = Contractor(project=project)
                db.session.add(contractor)
            contractor.name = name
            contractor.legal_address = legal_address or None
            contractor.contract_number = contract_number or None
            contractor.contract_date = contract_date or None
            contractor.director_full_name = director_full_name or None
            contractor.email = email or None
            contractor.emails_json = json.dumps(emails, ensure_ascii=False)
            contractor.point_apartments_json = json.dumps({str(point.id): sorted({
                apartment_id for group_id in point_groups[str(point.point_number)]
                for apartment_id in apartment_group_map[group_id]['apartment_ids']}) for point in work_points})
            contractor.work_points = work_points
            contractor.apartments = apartments
            db.session.commit()
            flash(
                f"Подрядчик «{contractor.name}» {'обновлён' if request.endpoint == 'main.contractor_edit' else 'создан'}.",
                "success",
            )
            return redirect(url_for("main.contractor_directory"))

        for error in errors:
            flash(error, "warning")

    return render_template(
        "contractor_form.html",
        project=project,
        point_options=point_options,
        apartment_options=apartment_options,
        contractor_name=name,
        contractor_legal_address=legal_address,
        contractor_contract_number=contract_number,
        contractor_contract_date=contract_date,
        contractor_director_full_name=director_full_name,
        contractor_email=email,
        contractor_emails=emails or [""],
        point_apartment_groups={number: list(ids) for number, ids in point_groups.items()},
        selected_point_numbers=selected_point_numbers,
        selected_apartment_group_ids=selected_apartment_group_ids,
        contractor=contractor,
        contractor_form_title="Редактировать подрядчика" if contractor else "Создать подрядчика",
        contractor_submit_label="Сохранить изменения" if contractor else "Создать подрядчика",
    )


def _premise_options_from_apartments(apartments: list[Apartment]) -> list[dict]:
    premise_options = []
    seen_premise_ids = set()
    for apartment in apartments:
        if not apartment or apartment.id in seen_premise_ids:
            continue
        seen_premise_ids.add(apartment.id)
        premise_options.append({
            "id": apartment.id,
            "label": apartment.label(),
            "finish": apartment.finishing_type or "",
            "_sort_key": (
                _premise_type_sort_rank(apartment),
                _apartment_number_sort_value(apartment.apartment_number or apartment.construction_number),
                str(apartment.building or "").strip().lower(),
                str(apartment.label() or "").strip().lower(),
            ),
        })
    premise_options.sort(key=lambda item: item.get("_sort_key") or ())
    for item in premise_options:
        item.pop("_sort_key", None)
    return premise_options


def _premise_options_from_tasks(tasks: list[Task]) -> list[dict]:
    return _premise_options_from_apartments([task.apartment for task in tasks if task.apartment])


def _excel_premise_storage_key(base_key: str, project_id: int, export_args: dict[str, object]) -> str:
    normalized_args = {}
    for key, value in sorted((export_args or {}).items()):
        if key in {"page", "task_ids", "premise_ids", "excel_selection"}:
            continue
        values = value if isinstance(value, (list, tuple, set)) else [value]
        cleaned_values = [str(item).strip() for item in values if item not in {None, ""} and str(item).strip()]
        if cleaned_values:
            normalized_args[str(key)] = cleaned_values
    signature = stable_hash([json.dumps(normalized_args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))])[:16]
    return f"{base_key}:project:{project_id}:{signature}"


@bp.route("/contractors/excel-selection")
@login_required
def contractors_excel_selection():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    ensure_default_categories()
    categories = WorkCategory.query.filter_by(is_active=True).order_by(WorkCategory.sort_order.asc()).all()
    all_cat = next((category for category in categories if (category.name or "").strip().lower() == "все"), None)
    query_args = request.args.copy()
    query_args.pop("page", None)
    query_args.pop("task_ids", None)
    query_args.pop("premise_ids", None)
    query_args.pop("excel_selection", None)
    query_args["sort"] = "apartment"
    query = build_task_query(query_args, category_id=all_cat.id if all_cat else None, project_id=project.id)
    selected_contractor = _project_contractor(project.id, request.args.get("contractor_id", type=int))
    query = _filter_tasks_for_contractor(query, selected_contractor)
    if current_user.role in WORKER_ROLES:
        query = query.filter(Task.responsible_id == current_user.id)
    tasks = (
        query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.glass_measurement))
        .all()
    )
    export_args = {
        key: values
        for key, values in request.args.lists()
        if key not in {"page", "task_ids", "premise_ids", "excel_selection"}
    }
    back_url = url_for("main.contractors_list", **export_args)
    storage_key = _excel_premise_storage_key("contractors-premises", project.id, export_args)
    return render_template(
        "contractors_excel_selection.html",
        page_title="Выбор для Excel",
        export_form_id="contractorExportForm",
        export_endpoint="main.contractors_export",
        storage_key=storage_key,
        reset_button_class="js-contractor-premise-reset",
        export_button_class="js-contractor-export-submit",
        args=request.args,
        export_args=export_args,
        back_url=back_url,
        premise_options=_premise_options_from_tasks(tasks),
        can_export_contractor_claim=selected_contractor is not None,
        today=date.today(),
    )


@bp.route("/tasks/<int:category_id>/excel-selection")
@login_required
def remarks_excel_selection(category_id: int):
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    ensure_default_categories()
    category = db.session.get(WorkCategory, category_id) or abort(404)
    query_args = request.args.copy()
    query_args.pop("page", None)
    query_args.pop("task_ids", None)
    query_args.pop("premise_ids", None)
    query_args.pop("excel_selection", None)
    query = build_task_query(query_args, category_id=category_id, project_id=project.id, include_assignment_manual=True)
    if current_user.role in WORKER_ROLES:
        query = query.filter(Task.responsible_id == current_user.id)
    tasks = (
        query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.glass_measurement))
        .all()
    )
    export_args = {
        key: values
        for key, values in request.args.lists()
        if key not in {"page", "task_ids", "premise_ids", "excel_selection"}
    }
    export_args["category_id"] = [str(category_id)]
    back_url = url_for("main.task_list", **export_args)
    storage_key = _excel_premise_storage_key(f"remarks-{category_id}-premises", project.id, export_args)
    return render_template(
        "contractors_excel_selection.html",
        page_title="Выбор для Excel",
        export_form_id="remarksExportForm",
        export_endpoint="main.export_category_tasks",
        export_endpoint_args={"category_id": category_id},
        storage_key=storage_key,
        reset_button_class="js-contractor-premise-reset",
        export_button_class="js-contractor-export-submit",
        args=request.args,
        export_args=export_args,
        back_url=back_url,
        premise_options=_premise_options_from_tasks(tasks),
        active_category=category,
        today=date.today(),
    )


@bp.route("/contractors/export")
@login_required
def contractors_export():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    query_args = request.args.copy()
    export_format = str(query_args.pop("format", "excel") or "excel").strip().lower()
    query_args["sort"] = "apartment"
    selected_contractor = _project_contractor(project.id, request.args.get("contractor_id", type=int))
    if export_format == "docx" and selected_contractor is None:
        flash("Прежде чем скачать, выберите подрядчика.", "warning")
        return redirect(url_for("main.contractors_list", **query_args))
    tasks = _filter_tasks_for_contractor(_export_tasks_from_request(query_args, project.id), selected_contractor).all()
    contractor_label = selected_contractor.name if selected_contractor else "Все подрядчики"
    filename_prefix = f"{project.name}_Подрядчики"
    if selected_contractor:
        filename_prefix = f"{filename_prefix}_{selected_contractor.name}"
    if export_format == "docx":
        path = build_contractor_claim_docx(
            tasks,
            project=project,
            contractor=selected_contractor,
            author=_contractor_claim_author(project),
        )
        return send_file(path, as_attachment=True, download_name=Path(path).name)
    title = f"Подрядчик: {contractor_label}" if selected_contractor else contractor_label
    path = export_remark_tasks_excel(tasks, filename_prefix, title=title)
    return send_file(path, as_attachment=True, download_name=Path(path).name)


def _contractor_claim_author(project: Project | None) -> User:
    if current_user.role in OFFICE_ROLES:
        return current_user
    office_users = (
        User.query
        .filter(User.role.in_(OFFICE_ROLES), User.is_active.is_(True))
        .order_by(User.full_name.is_(None), User.full_name.asc(), User.username.asc())
        .all()
    )
    if project:
        project_office_users = [user for user in office_users if user.can_access_project(project)]
        for user in project_office_users:
            if (user.email or "").strip() or (user.phone or "").strip():
                return user
        if project_office_users:
            return project_office_users[0]
    for user in office_users:
        if (user.email or "").strip() or (user.phone or "").strip():
            return user
    return office_users[0] if office_users else current_user


def _unique_int_list(values) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for raw_value in values or []:
        try:
            item_id = int(raw_value)
        except (TypeError, ValueError):
            continue
        if item_id in seen:
            continue
        seen.add(item_id)
        result.append(item_id)
    return result


def _selected_task_ids_from_request() -> list[int]:
    return _unique_int_list(request.args.getlist("task_ids"))


def _selected_task_ids_from_form() -> list[int]:
    return _unique_int_list(request.form.getlist("task_ids"))


def _selected_premise_ids_from_request() -> list[int]:
    return _unique_int_list(request.args.getlist("premise_ids"))


def _desktop_excel_selection_premise_ids(params, is_mobile_request: bool) -> list[int] | None:
    """Return the desktop Excel premise filter, including an explicit empty selection."""
    if is_mobile_request or str(params.get("excel_selection") or "") != "1":
        return None
    return _unique_int_list(params.getlist("premise_ids"))


def _prepare_task_list_pagination(query, params, is_mobile_request: bool):
    """Apply the Excel premise filter before slicing the task list into pages."""
    premise_ids = _desktop_excel_selection_premise_ids(params, is_mobile_request)
    if premise_ids is not None:
        query = query.filter(Task.apartment_id.in_(premise_ids or [-1]))
    per_page = 10 if is_mobile_request else 20
    return query, per_page


def _export_tasks_from_request(query_args: dict, project_id: int, category_id: int | None = None):
    export_options = (
        selectinload(Task.apartment).selectinload(Apartment.contractors),
        selectinload(Task.work_point).selectinload(WorkPoint.contractors),
        selectinload(Task.responsible),
    )
    task_ids = _selected_task_ids_from_request()
    if task_ids:
        return (
            Task.query.options(*export_options)
            .join(Apartment)
            .join(WorkPoint)
            .filter(Task.project_id == project_id, Task.id.in_(task_ids))
            .order_by(_premise_type_sort_expression(), Task.is_done.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc(), WorkPoint.point_number.asc(), Task.id.asc())
        )
    desktop_premise_ids = _desktop_excel_selection_premise_ids(
        request.args,
        _is_mobile_phone_request(),
    )
    if desktop_premise_ids is not None:
        return (
            build_task_query(query_args, category_id=category_id, project_id=project_id)
            .options(*export_options)
            .filter(Task.apartment_id.in_(desktop_premise_ids or [-1]))
        )
    premise_ids = _selected_premise_ids_from_request()
    if premise_ids:
        return build_task_query(query_args, category_id=category_id, project_id=project_id).options(*export_options).filter(Apartment.id.in_(premise_ids))
    return build_task_query(query_args, category_id=category_id, project_id=project_id).options(*export_options)


def _active_users_for_project(project_id: int | None = None, roles=None) -> list[User]:
    query = User.query.filter(User.is_active.is_(True))
    if roles:
        query = query.filter(User.role.in_(roles))
    users = query.order_by(*_asc_nulls_last(User.full_name), User.username.asc()).all()
    if project_id is None:
        return users
    return [user for user in users if user.can_access_project(project_id)]


def _executor_users(project_id: int | None = None) -> list[User]:
    return _active_users_for_project(project_id, WORKER_ROLES)


ASSIGNMENT_ROLE_CATEGORY_NAMES = {
    ROLE_EXECUTOR: ("Маляры",),
    ROLE_PAINTER: ("Маляры",),
    ROLE_HANDYMAN: ("Разнорабочие",),
    ROLE_GLAZIER: ("Витражники",),
}


def _assignment_allowed_point_ids_for_user(user: User | None) -> set[int]:
    if not user or user.role not in WORKER_ROLES:
        return set()
    category_names = ASSIGNMENT_ROLE_CATEGORY_NAMES.get(user.role, ())
    if not category_names:
        return set()
    categories = (
        WorkCategory.query.options(selectinload(WorkCategory.work_points))
        .filter(WorkCategory.is_active.is_(True), WorkCategory.name.in_(category_names))
        .all()
    )
    return {
        point.id
        for category in categories
        for point in category.work_points
        if point.is_active
    }


def _assignment_filter_by_user_mapping(query, user: User | None):
    point_ids = _assignment_allowed_point_ids_for_user(user)
    if not point_ids:
        return query.filter(Task.source_sheet_name == "assignment_manual")
    return query.filter(or_(Task.work_point_id.in_(point_ids), Task.source_sheet_name == "assignment_manual"))


def _parse_id_list(value: str | None) -> set[int]:
    result: set[int] = set()
    for raw_item in str(value or "").replace(",", " ").split():
        try:
            result.add(int(raw_item))
        except (TypeError, ValueError):
            continue
    return result


def _assignment_base_query(project_id: int, params=None):
    params = dict(params or {})
    params.setdefault("sort", "apartment")
    worker_filters = {'painters': 'Маляры', 'glaziers': 'Витражники', 'handymen': 'Разнорабочие'}
    worker_category = worker_filters.get(params.get('status'))
    if worker_category:
        params['status'] = ''
    query = build_task_query(params, project_id=project_id, include_assignment_manual=True).options(
        selectinload(Task.apartment),
        selectinload(Task.work_point),
        selectinload(Task.responsible),
    )
    if worker_category:
        query = query.filter(WorkPoint.categories.any(WorkCategory.name == worker_category))
    # Free-text assignment search is about the visible remark, not point labels,
    # employee names or an obsolete source value after the remark was edited.
    search_mode, search_value = detect_search_mode(params.get("q"))
    if search_mode == "text" and search_value:
        query = query.filter(or_(
            text_field_search_clause(Task.description, search_value),
            and_(or_(Task.description.is_(None), Task.description == ""),
                 text_field_search_clause(Task.source_cell_value, search_value)),
        ))
    query = query.filter(
        Task.status.notin_([STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR]),
        Task.is_done.is_(False),
        Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False),
    )
    return query


ASSIGNMENT_SMART_BATCH_LIMIT = 10
ASSIGNMENT_DAILY_MAX = None  # дневной лимит выдачи задач отключён


def _display_user_name(user: User | None) -> str:
    if user is None:
        return "Сотрудник"
    return user.full_name or user.username or f"ID {user.id}"


def _assignment_issue_date_map(tasks: list[Task]) -> dict[int, datetime]:
    task_ids = [task.id for task in tasks if task.id]
    if not task_ids:
        return {}
    rows = (
        ChangeLog.query.filter(
            ChangeLog.task_id.in_(task_ids),
            ChangeLog.field_name == "responsible_id",
            ChangeLog.new_value.isnot(None),
            ChangeLog.new_value != "",
        )
        .order_by(ChangeLog.created_at.asc())
        .all()
    )
    result: dict[int, datetime] = {}
    current_responsible = {task.id: str(task.responsible_id or "") for task in tasks}
    for row in rows:
        if current_responsible.get(row.task_id) and str(row.new_value or "") == current_responsible[row.task_id]:
            result[row.task_id] = row.created_at
    for task in tasks:
        result.setdefault(task.id, task.updated_at or task.created_at or utc_now())
    return result


def _issued_status_payload(task: Task) -> dict[str, str]:
    if task.status == STATUS_DONE or task.is_done:
        return {"label": "Выполнено", "class": "success"}
    if task.status == STATUS_IN_PROGRESS:
        return {"label": "В работе", "class": "primary"}
    return {"label": "Не выполнено", "class": "secondary"}


def _assignment_issued_day_filter(value: str | None) -> tuple[str, date | None]:
    normalized = (value or "today").strip().lower()
    today = to_moscow_datetime(utc_now()).date()
    if normalized == "tomorrow":
        return "tomorrow", today + timedelta(days=1)
    if normalized == "overdue":
        return "overdue", None
    if normalized == "all":
        return "all", None
    return "today", today


def _assigned_tasks_count_for_day(project_id: int, user_id: int, planned_day: date, exclude_task_ids: list[int] | None = None) -> int:
    query = Task.query.filter(
        Task.project_id == project_id,
        Task.responsible_id == user_id,
        Task.planned_date == planned_day,
        Task.status.notin_([STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR]),
        Task.is_done.is_(False),
        Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False),
    )
    if exclude_task_ids:
        query = query.filter(~Task.id.in_(exclude_task_ids))
    return query.count()


def _assignment_export_filename_part(value: str | None) -> str:
    bad_chars = '\\/:*?"<>|'
    cleaned = ''.join(' ' if char in bad_chars else char for char in str(value or '').strip())
    cleaned = ' '.join(cleaned.split())
    return cleaned or 'tasks'


def _assignment_issued_filter_label(issued_filter: str, issued_filter_date: date | None) -> str:
    if issued_filter == 'tomorrow':
        return f"Завтра, {issued_filter_date.strftime('%d.%m.%Y')}" if issued_filter_date else 'Завтра'
    if issued_filter == 'overdue':
        return 'Просроченные задачи'
    if issued_filter == 'all':
        return 'Все выданные задачи'
    return f"Сегодня, {issued_filter_date.strftime('%d.%m.%Y')}" if issued_filter_date else 'Сегодня'


def _assignment_comment_context(tasks):
    task_ids = [task.id for task in tasks]
    latest = {}
    if task_ids:
        for change in ChangeLog.query.filter(ChangeLog.task_id.in_(task_ids),
                ChangeLog.field_name == 'responsible_id', ChangeLog.new_value.isnot(None),
                ChangeLog.new_value != '').order_by(ChangeLog.created_at, ChangeLog.id):
            latest[change.task_id] = change.created_at
    result = {}
    for task in tasks:
        for comment in task.comments:
            is_worker = comment.user and comment.user.role in WORKER_ROLES
            result[comment.id] = {
                'previous': bool(is_worker and (comment.user_id != task.responsible_id or
                    (latest.get(task.id) and comment.created_at < latest[task.id]))),
                'instruction': bool(comment.user and not is_worker),
            }
    return result


@bp.post("/assignments/tasks/<int:task_id>/comment")
@login_required
def assignment_worker_instruction(task_id):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    task = db.session.get(Task, task_id) or abort(404)
    if not project or task.project_id != project.id:
        abort(404)
    form = CommentForm()
    if not form.validate_on_submit() or not (form.body.data or '').strip():
        abort(400)
    body = form.body.data.strip()
    db.session.add(TaskComment(task=task, user=current_user, body=body))
    log_change(task, 'comment_added', 'comment', '', body)
    db.session.commit()
    return redirect(url_for('main.assignments', view='issued', issued_day=request.form.get('issued_day', 'today')))


@bp.post("/assignments/tasks/<int:task_id>/priority")
@login_required
def assignment_task_priority(task_id):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    task = db.session.get(Task, task_id) or abort(404)
    if not project or task.project_id != project.id:
        abort(404)
    priority = request.form.get('priority')
    if priority not in {'normal', 'critical'}:
        abort(400)
    if priority == 'critical' and (task.is_done or task.status == STATUS_DONE):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, message='Срочность доступна только для невыполненных задач'), 400
        abort(400, description='Срочность доступна только для невыполненных задач')
    old = task.priority
    task.priority = priority
    task.manually_edited = True
    log_change(task, 'field_update', 'priority', old, priority)
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(ok=True, task_id=task.id, priority=task.priority,
                       message='Задача помечена срочной' if priority == 'critical' else 'Срочность снята')
    return redirect(url_for('main.assignments', view=request.form.get('view') or request.args.get('view', 'issued'),
                            issued_day=request.form.get('issued_day', 'today')))


@bp.post("/assignments/tasks/<int:task_id>/comments/<int:comment_id>/delete")
@login_required
def assignment_comment_delete(task_id, comment_id):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    task = db.session.get(Task, task_id) or abort(404)
    comment = db.session.get(TaskComment, comment_id) or abort(404)
    if not project or task.project_id != project.id or comment.task_id != task.id:
        abort(404)
    if not comment.user or not (comment.user_id == task.responsible_id or comment.user.role in WORKER_ROLES):
        abort(403)
    log_change(task, 'comment_deleted', 'comment', comment.body, '')
    db.session.delete(comment)
    db.session.commit()
    return redirect(url_for('main.assignments', view='issued', issued_day=request.form.get('issued_day', 'today')))


@bp.route("/assignments", methods=["GET", "POST"])
@login_required
def assignments():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    _rollover_worker_tasks(project)
    if project is None:
        if request.method == "POST" and _wants_json_response():
            return jsonify(ok=False, message="Сначала выберите объект."), 409
        return redirect(url_for("main.objects"))
    if not current_app.config.get("DEMO_MODE"):
        repair_completed_source_marker_statuses(project_id=project.id)
    users = _executor_users(project.id)
    wants_json = _wants_json_response()
    view_mode = (request.args.get("view") or "issue").strip()
    if view_mode not in {"issue", "issued"}:
        view_mode = "issue"

    def assignment_task_payload(task: Task):
        responsible = task.responsible
        is_overdue = bool(
            task.responsible_id
            and task.planned_date
            and task.planned_date < to_moscow_datetime(utc_now()).date()
            and task.status != STATUS_DONE
            and not task.is_done
        )
        return {
            "ok": True,
            "task_id": task.id,
            "responsible_id": task.responsible_id,
            "responsible_name": (responsible.full_name or responsible.username) if responsible else None,
            "planned_date": task.planned_date.strftime("%d.%m.%Y") if task.planned_date else "—",
            "planned_date_iso": task.planned_date.isoformat() if task.planned_date else "",
            "is_overdue": is_overdue,
        }

    def assignment_error(message: str, status_code: int = 400):
        if wants_json:
            return jsonify({"ok": False, "message": message}), status_code
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.assignments"))

    if request.method == "POST":
        update_date_task_id = request.form.get("update_date_task_id", type=int)
        toggle_employee_status_task_id = request.form.get("toggle_employee_status_task_id", type=int)
        postpone_task_id = request.form.get("postpone_task_id", type=int)
        remove_assignee_task_id = request.form.get("remove_assignee_task_id", type=int)
        change_assignee_task_id = request.form.get("change_assignee_task_id", type=int)

        if change_assignee_task_id:
            task = db.session.get(Task, change_assignee_task_id) or abort(404)
            if task.project_id != project.id:
                abort(404)
            new_responsible_id = request.form.get("new_responsible_id", type=int)
            new_responsible = db.session.get(User, new_responsible_id) if new_responsible_id else None
            if not _user_can_work_in_project(new_responsible, project):
                return assignment_error("Выберите нового исполнителя")
            if task.responsible_id == new_responsible.id:
                return assignment_error("Этот исполнитель уже назначен на задачу")
            old_responsible = task.responsible_id
            task.responsible_id = new_responsible.id
            task.manually_edited = True
            log_change(task, "field_update", "responsible_id", old_responsible, new_responsible.id, user_id=current_user.id)
            db.session.commit()
            responsible_name = new_responsible.full_name or new_responsible.username
            if wants_json:
                return jsonify(assignment_task_payload(task) | {"changed_assignee": True, "message": f"Исполнитель изменён: {responsible_name}"})
            flash(f"Исполнитель изменён: {responsible_name}", "success")
            return redirect(request.referrer or url_for("main.assignments", view="issued"))

        if remove_assignee_task_id:
            task = db.session.get(Task, remove_assignee_task_id) or abort(404)
            if task.project_id != project.id:
                abort(404)
            if not task.responsible_id:
                return assignment_error("У задачи уже нет исполнителя")
            old_responsible = task.responsible_id
            task.responsible_id = None
            task.manually_edited = True
            log_change(task, "field_update", "responsible_id", old_responsible, None, user_id=current_user.id)
            db.session.commit()
            if wants_json:
                return jsonify(assignment_task_payload(task) | {"removed": True, "message": "Исполнитель снят. Задача снова без исполнителя."})
            flash("Исполнитель снят. Задача снова без исполнителя.", "success")
            return redirect(request.referrer or url_for("main.assignments", view="issued"))

        if toggle_employee_status_task_id:
            task = db.session.get(Task, toggle_employee_status_task_id) or abort(404)
            if task.project_id != project.id:
                abort(404)
            if not task.responsible_id:
                return assignment_error("Сначала назначьте исполнителя")
            if task.is_done or task.status == STATUS_DONE:
                new_status = STATUS_IN_PROGRESS
            elif task.status == STATUS_IN_PROGRESS:
                new_status = STATUS_NOT_STARTED
            else:
                new_status = STATUS_DONE
            change_task_status(task, new_status, user_id=current_user.id)
            if wants_json:
                return jsonify(assignment_task_payload(task) | {"status_label": task.status_label(), "status_class": task.status_class(), "is_done": task.is_done, "message": f"Статус сотрудника изменён: {task.status_label()}"})
            flash(f"Статус сотрудника изменён: {task.status_label()}", "success")
            return redirect(request.referrer or url_for("main.assignments", view="issued"))

        if update_date_task_id:
            task = db.session.get(Task, update_date_task_id) or abort(404)
            if task.project_id != project.id:
                abort(404)
            if task.is_done or task.status == STATUS_DONE:
                return assignment_error("Выполненной задаче нельзя изменить дату")
            if not task.responsible_id:
                return assignment_error("Сначала назначьте исполнителя")
            planned_date = parse_date(request.form.get(f"planned_date_{update_date_task_id}") or request.form.get("planned_date"))
            if not planned_date:
                return assignment_error("Выберите дату выполнения задачи")
            old_date = task.planned_date
            task.planned_date = planned_date
            task.manually_edited = True
            if old_date != planned_date:
                log_change(task, "field_update", "planned_date", old_date, planned_date, user_id=current_user.id)
            db.session.commit()
            if wants_json:
                return jsonify(assignment_task_payload(task) | {"message": "Дата выполнения задачи изменена"})
            flash("Дата выполнения задачи изменена", "success")
            return redirect(request.referrer or url_for("main.assignments", view="issued"))

        if postpone_task_id:
            task = db.session.get(Task, postpone_task_id) or abort(404)
            if task.project_id != project.id:
                abort(404)
            if task.is_done or task.status == STATUS_DONE:
                return assignment_error("Выполненную задачу нельзя перенести")
            if not task.responsible_id:
                return assignment_error("Сначала назначьте исполнителя")
            old_date = task.planned_date
            base_date = task.planned_date or to_moscow_datetime(utc_now()).date()
            task.planned_date = base_date + timedelta(days=1)
            task.manually_edited = True
            log_change(task, "field_update", "planned_date", old_date, task.planned_date, user_id=current_user.id)
            db.session.commit()
            if wants_json:
                return jsonify(assignment_task_payload(task) | {"message": "Задача перенесена на следующий день"})
            flash("Задача перенесена на следующий день", "success")
            return redirect(request.referrer or url_for("main.assignments", view="issued"))

        task_ids = []
        seen_task_ids = set()
        for raw_id in request.form.getlist("task_ids"):
            try:
                task_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if task_id in seen_task_ids:
                continue
            seen_task_ids.add(task_id)
            task_ids.append(task_id)
        responsible_id = request.form.get("responsible_id", type=int)
        planned_date = parse_date(request.form.get("planned_date")) or to_moscow_datetime(utc_now()).date()
        responsible = db.session.get(User, responsible_id) if responsible_id else None
        if not task_ids:
            if wants_json:
                return assignment_error("Выберите хотя бы одну задачу")
            flash("Выберите хотя бы одну задачу", "warning")
        elif not _user_can_work_in_project(responsible, project):
            if wants_json:
                return assignment_error("Выберите исполнителя")
            flash("Выберите исполнителя", "warning")
        else:
            existing_tasks = (
                Task.query.filter(Task.project_id == project.id, Task.id.in_(task_ids))
                .filter(Task.status.notin_([STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR]), Task.is_done.is_(False))
                .all()
            )
            already_assigned = [task for task in existing_tasks if task.responsible_id]
            # Manual issuance is independent of the worker's point mapping.
            # The mapping continues to constrain smart selection below.
            tasks = [task for task in existing_tasks if not task.responsible_id]
            if not tasks:
                skipped = len(already_assigned)
                if skipped:
                    flash(f"Задача уже выдана сотруднику. Повторная выдача не выполнена. Пропущено: {task_count_label(skipped)}", "warning")
                else:
                    flash("Нет доступных задач для выдачи", "warning")
                if wants_json:
                    return assignment_error("Нет доступных задач для выдачи")
                return redirect(url_for("main.assignments"))
            for task in tasks:
                old_responsible = task.responsible_id
                old_date = task.planned_date
                task.responsible_id = responsible.id
                task.planned_date = planned_date
                task.manually_edited = True
                if old_responsible != responsible.id:
                    log_change(task, "field_update", "responsible_id", old_responsible, responsible.id, user_id=current_user.id)
                if old_date != planned_date:
                    log_change(task, "field_update", "planned_date", old_date, planned_date, user_id=current_user.id)
            db.session.commit()
            message = f"Выдано: {task_count_label(len(tasks))}"
            if already_assigned:
                message += f". Уже были выданы и пропущены: {task_count_label(len(already_assigned))}"
            if wants_json:
                return jsonify(ok=True, message=message, assigned_task_ids=[task.id for task in tasks])
            flash(message, "success" if not already_assigned else "warning")
            return redirect(url_for("main.assignments", **request.args.to_dict(flat=False)))

    query_args = {
        key: (request.args.get(key) or "").strip()
        for key in ("q", "acceptance_status", "status", "point")
    }
    if query_args["status"] not in {"deadline_expiring", "deadline_expired", "painters", "glaziers", "handymen"}:
        query_args["status"] = ""
    query_args["finishing_group"] = get_multi_param_values(request.args, "finishing_group")
    assignment_filter_args = {
        key: value if isinstance(value, list) else [value]
        for key, value in query_args.items() if value
    }
    smart_mode = request.args.get("smart") == "1"
    smart_user_id = request.args.get("smart_user_id", type=int)
    smart_date = parse_date(request.args.get("smart_date")) or to_moscow_datetime(utc_now()).date()
    smart_user = db.session.get(User, smart_user_id) if smart_user_id else None
    selected_task_ids = _parse_id_list(request.args.get("selected_task_ids"))
    issue_responsible_id = request.args.get("responsible_id", type=int)
    issue_planned_date = parse_date(request.args.get("planned_date"))
    if smart_user and not _user_can_work_in_project(smart_user, project):
        smart_user = None
    smart_limit = ASSIGNMENT_SMART_BATCH_LIMIT
    assigned_today_count = 0

    if smart_mode and smart_user:
        assigned_today_count = (
            Task.query.filter(
                Task.project_id == project.id,
                Task.responsible_id == smart_user.id,
                Task.planned_date == smart_date,
                Task.status.notin_([STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR]),
                Task.is_done.is_(False),
                Task.is_archived.is_(False),
                Task.is_missing_in_latest_sync.is_(False),
            ).count()
        )
        smart_limit = ASSIGNMENT_SMART_BATCH_LIMIT
        smart_args = {k: v for k, v in query_args.items() if k not in {"smart", "smart_user_id", "smart_date", "page"}}
        query = _assignment_base_query(project.id, smart_args).filter(Task.responsible_id.is_(None))
        query = _assignment_filter_by_user_mapping(query, smart_user)
        tasks = query.limit(smart_limit).all() if smart_limit > 0 else []
        pagination = None
        prev_args = {}
        next_args = {}
        assignment_total = len(tasks)
    else:
        query = _assignment_base_query(project.id, query_args).filter(Task.responsible_id.is_(None))
        page = request.args.get("page", 1, type=int)
        per_page = 10 if _is_mobile_phone_request() else 20
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        tasks = pagination.items
        prev_args = {k: v for k, v in query_args.items() if v}
        next_args = {k: v for k, v in query_args.items() if v}
        if pagination.has_prev:
            prev_args["page"] = pagination.prev_num
        if pagination.has_next:
            next_args["page"] = pagination.next_num
        assignment_total = pagination.total

    if selected_task_ids and view_mode != "issued":
        visible_task_ids = {task.id for task in tasks}
        missing_selected_ids = [task_id for task_id in selected_task_ids if task_id not in visible_task_ids]
        if missing_selected_ids:
            selected_order = {task_id: index for index, task_id in enumerate(missing_selected_ids)}
            missing_selected_tasks = (
                Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.responsible))
                .filter(
                    Task.project_id == project.id,
                    Task.id.in_(missing_selected_ids),
                    Task.status.notin_([STATUS_DONE, STATUS_FINISHERS, STATUS_CONTRACTOR]),
                    Task.is_done.is_(False),
                    Task.is_archived.is_(False),
                    Task.is_missing_in_latest_sync.is_(False),
                )
                .all()
            )
            missing_selected_tasks.sort(key=lambda task: selected_order.get(task.id, len(selected_order)))
            tasks = missing_selected_tasks + tasks

    today_value = to_moscow_datetime(utc_now()).date()
    issued_filter, issued_filter_date = _assignment_issued_day_filter(request.args.get("issued_day"))
    issued_query_builder = (
        Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.responsible),
                           selectinload(Task.comments).selectinload(TaskComment.user))
        .filter(
            Task.project_id == project.id,
            Task.responsible_id.isnot(None),
            Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]),
            Task.is_archived.is_(False),
            Task.is_missing_in_latest_sync.is_(False),
        )
    )
    overdue_filter = (
        Task.planned_date.isnot(None),
        Task.planned_date < today_value,
        Task.status != STATUS_DONE,
        Task.is_done.is_(False),
    )
    overdue_total = issued_query_builder.filter(*overdue_filter).count()
    if issued_filter == "overdue":
        issued_query_builder = issued_query_builder.filter(*overdue_filter)
        issued_order = (*_asc_nulls_last(Task.planned_date), Task.responsible_id.asc(), Task.id.asc())
    else:
        if issued_filter_date is not None:
            issued_query_builder = issued_query_builder.filter(Task.planned_date == issued_filter_date)
        issued_order = (Task.responsible_id.asc(), Task.is_done.asc(), *_asc_nulls_last(Task.planned_date), Task.id.asc())
    issued_query = (
        issued_query_builder
        .order_by(*issued_order)
        .limit(1000 if issued_filter == "overdue" else 800)
        .all()
    )
    issue_dates = _assignment_issue_date_map(issued_query)
    issued_comment_context = _assignment_comment_context(issued_query)
    issued_groups = []
    issued_overdue_day_groups = []
    issued_total = len(issued_query)

    def make_issued_row(task: Task) -> dict:
        overdue_days = (today_value - task.planned_date).days if task.planned_date else 0
        return {
            "task": task,
            "issued_at": issue_dates.get(task.id),
            "employee_status": _issued_status_payload(task),
            "employee_comments": sorted(
                [comment for comment in task.comments
                 if (current_user.role == ROLE_ADMIN or current_user.role in OFFICE_MANAGER_ROLES) and comment.user
                 and (comment.user_id == task.responsible_id or comment.user.role in WORKER_ROLES
                      or comment.user.role == ROLE_ADMIN or comment.user.role in OFFICE_MANAGER_ROLES)],
                key=lambda comment: (comment.created_at or datetime.min, comment.id), reverse=True,
            ),
            "overdue_days": max(overdue_days, 0),
        }

    if issued_filter == "overdue":
        rows_by_day: dict[date, list[dict]] = {}
        for task in issued_query:
            if task.planned_date is None:
                continue
            rows_by_day.setdefault(task.planned_date, []).append(make_issued_row(task))
        for planned_day in sorted(rows_by_day):
            day_rows = rows_by_day[planned_day]
            day_groups = []
            for user in users:
                user_rows = [row for row in day_rows if row["task"].responsible_id == user.id]
                if user_rows:
                    day_groups.append({"user": user, "rows": user_rows, "tasks": [row["task"] for row in user_rows]})
            if day_groups:
                issued_overdue_day_groups.append({
                    "date": planned_day,
                    "label": planned_day.strftime("%d.%m.%Y"),
                    "total": len(day_rows),
                    "groups": day_groups,
                })
    else:
        for user in users:
            user_rows = [
                make_issued_row(task)
                for task in issued_query
                if task.responsible_id == user.id
            ]
            if user_rows:
                issued_groups.append({"user": user, "rows": user_rows, "tasks": [row["task"] for row in user_rows]})

    finishing_types = [
        x[0]
        for x in db.session.query(distinct(Apartment.finishing_type))
        .filter(Apartment.project_id == project.id, Apartment.finishing_type.isnot(None))
        .all()
    ]
    return render_template(
        "assignments.html",
        assignment_filter_args=assignment_filter_args,
        issued_comment_context=issued_comment_context,
        project=project,
        tasks=tasks,
        pagination=pagination,
        users=users,
        points=_contractor_point_options(),
        finishing_types=finishing_types,
        args=request.args,
        prev_args=prev_args,
        next_args=next_args,
        smart_mode=smart_mode,
        smart_user=smart_user,
        smart_date=smart_date,
        issue_responsible_id=issue_responsible_id,
        issue_planned_date=issue_planned_date,
        selected_task_ids=selected_task_ids,
        smart_limit=smart_limit,
        assigned_today_count=assigned_today_count,
        assignment_total=assignment_total,
        view_mode=view_mode,
        issued_groups=issued_groups,
        issued_overdue_day_groups=issued_overdue_day_groups,
        issued_total=issued_total,
        overdue_total=overdue_total,
        issued_filter=issued_filter,
        issued_filter_date=issued_filter_date,
        today=today_value,
    )


@bp.route("/assignments/<int:task_id>/unassign", methods=["POST"])
@login_required
def assignment_unassign(task_id: int):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "message": "Выберите объект"}), 400
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    wants_json = _wants_json_response()
    if not task.responsible_id:
        if wants_json:
            return jsonify({"ok": False, "message": "У задачи уже нет исполнителя"}), 400
        flash("У задачи уже нет исполнителя", "warning")
        return redirect(request.referrer or url_for("main.assignments", view="issued"))

    old_responsible = task.responsible_id
    task.responsible_id = None
    task.manually_edited = True
    log_change(task, "field_update", "responsible_id", old_responsible, None, user_id=current_user.id)
    db.session.commit()

    payload = {
        "ok": True,
        "task_id": task.id,
        "responsible_id": None,
        "responsible_name": None,
        "planned_date": task.planned_date.strftime("%d.%m.%Y") if task.planned_date else "—",
        "planned_date_iso": task.planned_date.isoformat() if task.planned_date else "",
        "removed": True,
        "message": "Исполнитель снят. Задача снова без исполнителя.",
    }
    if wants_json:
        return jsonify(payload)
    flash(payload["message"], "success")
    return redirect(request.referrer or url_for("main.assignments", view="issued"))


@bp.route("/assignments/<int:task_id>/delete-from-employee", methods=["POST"])
@login_required
def assignment_delete_from_employee(task_id: int):
    wants_json = _wants_json_response()
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        if wants_json:
            return jsonify({"ok": False, "message": "Выберите объект"}), 400
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not task.responsible_id:
        if wants_json:
            return jsonify({"ok": False, "message": "У задачи уже нет исполнителя"}), 400
        flash("У задачи уже нет исполнителя", "warning")
        return redirect(request.referrer or url_for("main.assignments", view="issued"))

    old_responsible = task.responsible_id
    old_responsible_user = task.responsible
    old_date = task.planned_date
    _record_deletion_action(
        "assignment_delete_from_employee",
        "task_assignment",
        task.id,
        f"Задача #{task.id}",
        f"Задача удалена у исполнителя: {((old_responsible_user.full_name or old_responsible_user.username) if old_responsible_user else '—')}.",
        {
            "task_id": task.id,
            "responsible_id": old_responsible,
            "planned_date": old_date.isoformat() if old_date else None,
            "status": task.status,
            "is_done": bool(task.is_done),
        },
        project_id=task.project_id,
    )
    task.responsible_id = None
    task.planned_date = None
    task.manually_edited = True
    log_change(task, "field_update", "responsible_id", old_responsible, None, user_id=current_user.id)
    if old_date is not None:
        log_change(task, "field_update", "planned_date", old_date, None, user_id=current_user.id)
    db.session.commit()

    remaining_issued_query = Task.query.filter(
        Task.project_id == project.id,
        Task.responsible_id.isnot(None),
        Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]),
        Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False),
    )
    remaining_overdue_filter = (
        Task.planned_date.isnot(None),
        Task.planned_date < date.today(),
        Task.status != STATUS_DONE,
        Task.is_done.is_(False),
    )
    remaining_overdue_total = remaining_issued_query.filter(*remaining_overdue_filter).count()
    remaining_filter, remaining_filter_date = _assignment_issued_day_filter(request.form.get("issued_day"))
    if remaining_filter == "overdue":
        remaining_filtered_total = remaining_issued_query.filter(*remaining_overdue_filter).count()
    elif remaining_filter_date is not None:
        remaining_filtered_total = remaining_issued_query.filter(Task.planned_date == remaining_filter_date).count()
    else:
        remaining_filtered_total = remaining_issued_query.count()

    message = "Задача удалена у сотрудника и снова доступна без исполнителя. Действие можно отменить в логах удалений."
    if wants_json:
        return jsonify({
            "ok": True,
            "task_id": task.id,
            "responsible_id": None,
            "responsible_name": None,
            "planned_date": "—",
            "planned_date_iso": "",
            "removed": True,
            "issued_total": remaining_filtered_total,
            "overdue_total": remaining_overdue_total,
            "message": message,
        })
    flash(message, "success")
    return redirect(request.referrer or url_for("main.assignments", view="issued"))


@bp.route("/assignments/issued/<int:user_id>/export")
@login_required
def assignment_issued_employee_export(user_id: int):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    _rollover_worker_tasks(project)
    if project is None:
        return redirect(url_for("main.objects"))

    employee = db.session.get(User, user_id) or abort(404)
    if employee.role not in WORKER_ROLES or (employee.project_id is not None and employee.project_id != project.id):
        abort(404)

    today_value = to_moscow_datetime(utc_now()).date()
    issued_filter, issued_filter_date = _assignment_issued_day_filter(request.args.get("issued_day"))
    query = (
        Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.responsible))
        .filter(
            Task.project_id == project.id,
            Task.responsible_id == employee.id,
            Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]),
            Task.is_archived.is_(False),
            Task.is_missing_in_latest_sync.is_(False),
        )
    )
    if issued_filter == "overdue":
        query = query.filter(
            Task.planned_date.isnot(None),
            Task.planned_date < today_value,
            Task.status != STATUS_DONE,
            Task.is_done.is_(False),
        )
        order_by = (*_asc_nulls_last(Task.planned_date), Task.id.asc())
    else:
        if issued_filter_date is not None:
            query = query.filter(Task.planned_date == issued_filter_date)
        order_by = (Task.is_done.asc(), *_asc_nulls_last(Task.planned_date), Task.id.asc())

    tasks = (
        query.order_by(*order_by)
        .limit(1000)
        .all()
    )
    issue_dates = _assignment_issue_date_map(tasks)

    wb = Workbook()
    ws = wb.active
    ws.title = "Задачи"

    employee_name = _display_user_name(employee)
    role_label = ROLE_LABELS.get(employee.role, employee.role)
    filter_label = _assignment_issued_filter_label(issued_filter, issued_filter_date)

    ws.append(["Сотрудник", employee_name, "Роль", role_label])
    ws.append(["Объект", project.name, "Период", filter_label])
    ws.append(["Всего задач", len(tasks), "Дата выгрузки", datetime.now().strftime("%d.%m.%Y %H:%M")])
    ws.append([])
    ws.append(["Помещение", "Задача", "Дата выполнения", "Статус", "Отделка", "Дата выдачи"])

    for task in tasks:
        apartment = task.apartment
        issued_at = issue_dates.get(task.id)
        employee_status = _issued_status_payload(task)["label"]
        ws.append([
            _excel_premise_label(apartment) if apartment else "—",
            task.description or task.source_cell_value or "",
            task.planned_date.strftime("%d.%m.%Y") if task.planned_date else "—",
            employee_status,
            apartment.finishing_type if apartment else "",
            issued_at.strftime("%d.%m.%Y %H:%M") if issued_at else "",
        ])
        if task.is_done:
            for cell in ws[ws.max_row]:
                cell.font = Font(strike=True, color="667085")

    for cell in ws[1]:
        cell.font = Font(bold=True, color="111827")
    for cell in ws[2]:
        cell.font = Font(bold=True, color="111827")
    for cell in ws[3]:
        cell.font = Font(bold=True, color="111827")

    header_fill = PatternFill(fill_type="solid", start_color=EXCEL_HEADER_FILL_COLOR, end_color=EXCEL_HEADER_FILL_COLOR)
    for cell in ws[5]:
        cell.font = Font(bold=True, color="111827")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    widths = [16, 90, 18, 18, 22, 20]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width

    for row in ws.iter_rows(min_row=6):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    for row_idx in range(6, ws.max_row + 1):
        ws.row_dimensions[row_idx].height = 42

    ws.freeze_panes = "A6"
    if ws.max_row >= 5:
        ws.auto_filter.ref = f"A5:F{ws.max_row}"

    safe_project = _assignment_export_filename_part(project.name)
    safe_employee = _assignment_export_filename_part(employee_name)
    safe_period = _assignment_export_filename_part(filter_label.replace(',', ''))
    filename = f"{safe_project}_{safe_employee}_задачи_{safe_period}_{to_moscow_datetime(utc_now()).date().strftime('%Y-%m-%d')}.xlsx"
    return _make_excel_response(wb, filename)


def _manual_assignment_work_point() -> WorkPoint:
    point = WorkPoint.query.filter_by(point_number="ручная", source_sheet_name="assignment_manual").first()
    if point is None:
        point = WorkPoint(
            point_number="ручная",
            source_sheet_name="assignment_manual",
            original_column_name="Ручная задача",
            short_name="Ручная задача",
            is_active=True,
        )
        db.session.add(point)
        db.session.flush()
    return point


@bp.route("/assignments/manual/new", methods=["GET", "POST"])
@login_required
def assignment_manual_task_new():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    users = _executor_users(project.id)
    apartments = _project_apartment_options(project.id)

    if request.method == "POST":
        without_premise = request.form.get("without_premise") == "1"
        apartment_id = None if without_premise else request.form.get("apartment_id", type=int)
        responsible_id = request.form.get("responsible_id", type=int)
        planned_date = parse_date(request.form.get("planned_date"))
        text = (request.form.get("description") or "").strip()
        apartment = db.session.get(Apartment, apartment_id) if apartment_id else None
        work_point = _manual_assignment_work_point()
        responsible = db.session.get(User, responsible_id) if responsible_id else None

        if not without_premise and (not apartment or apartment.project_id != project.id):
            flash("Выберите квартиру", "warning")
        elif not text:
            flash("Введите ручную задачу", "warning")
        elif responsible_id and not _user_can_work_in_project(responsible, project):
            flash("Выберите корректного исполнителя", "warning")
        else:
            tasks = _create_manual_remark_tasks(
                project=project,
                apartment=apartment,
                point_number=work_point.point_number,
                text=text,
                source_sheet_name="assignment_manual",
                action="manual_assignment_created",
                work_point=work_point,
                responsible_id=responsible.id if responsible else None,
                planned_date=planned_date,
            )
            db.session.commit()
            flash(
                "Ручная задача добавлена"
                if len(tasks) == 1
                else f"Добавлено отдельных задач: {len(tasks)}",
                "success",
            )
            return redirect(url_for("main.assignments", view="issued", issued_day="all"))

    return render_template(
        "assignment_task_form.html",
        project=project,
        apartments=apartments,
        users=users,
    )


@bp.route("/assignments/report")
@login_required
def assignments_report():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    _rollover_worker_tasks(project)
    if project is None:
        return redirect(url_for("main.objects"))
    report_date = parse_date(request.args.get("date")) or to_moscow_datetime(utc_now()).date()
    users = _executor_users(project.id)
    user_id = request.args.get("user_id", type=int)
    if user_id and not any(user.id == user_id for user in users):
        abort(404)
    query = (
        Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.responsible))
        .join(User, Task.responsible_id == User.id)
        .outerjoin(Apartment)
        .filter(
            Task.project_id == project.id,
            Task.responsible_id.isnot(None),
            Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]),
        )
        .filter(
            or_(
                Task.planned_date == report_date,
                func.date(Task.completed_date) == report_date.isoformat(),
            )
        )
    )
    if user_id:
        query = query.filter(Task.responsible_id == user_id)
    tasks = query.order_by(User.full_name.asc(), _premise_type_sort_expression(), Task.is_done.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc()).all()
    grouped = []
    for user in users:
        user_tasks = [task for task in tasks if task.responsible_id == user.id]
        if user_tasks or not user_id or user.id == user_id:
            grouped.append({
                "user": user,
                "tasks": user_tasks,
                "done": sum(1 for task in user_tasks if task.status == STATUS_DONE),
                "left": sum(1 for task in user_tasks if task.status != STATUS_DONE),
            })
    report_totals = {
        "workers": len([group for group in grouped if group["tasks"]]),
        "tasks": sum(len(group["tasks"]) for group in grouped),
        "done": sum(group["done"] for group in grouped),
        "left": sum(group["left"] for group in grouped),
    }
    return render_template(
        "assignment_report.html",
        project=project,
        grouped=grouped,
        users=users,
        report_date=report_date,
        selected_user_id=user_id,
        report_totals=report_totals,
    )


@bp.route("/assignments/report/<int:user_id>/pdf")
@bp.route("/assignments/report/<int:user_id>/excel")
@login_required
def assignments_report_worker_pdf(user_id: int):
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    _rollover_worker_tasks(project)
    if project is None:
        return redirect(url_for("main.objects"))
    report_date = parse_date(request.args.get("date")) or to_moscow_datetime(utc_now()).date()
    user = db.session.get(User, user_id) or abort(404)
    if not _user_can_work_in_project(user, project):
        abort(404)
    tasks = (
        Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.responsible))
        .filter(
            Task.project_id == project.id,
            Task.responsible_id == user.id,
            Task.status.notin_([STATUS_FINISHERS, STATUS_CONTRACTOR]),
        )
        .filter(
            or_(
                Task.planned_date == report_date,
                func.date(Task.completed_date) == report_date.isoformat(),
            )
        )
        .outerjoin(Apartment)
        .order_by(_premise_type_sort_expression(), Task.is_done.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc(), Task.id.asc())
        .all()
    )
    worker_name = user.full_name or user.username or f"worker_{user.id}"
    title = f"Ежедневный отчет - {worker_name} - {report_date.strftime('%d.%m.%Y')}"
    filename_prefix = f"{project.name}_{worker_name}_{report_date.strftime('%d.%m.%Y')}"
    path = export_simple_tasks_excel(tasks, filename_prefix=filename_prefix, title=title, report_header=True, include_point_in_remarks=False)
    return send_file(path, as_attachment=True, download_name=Path(path).name)


def _rollover_worker_tasks(project):
    today_value = to_moscow_datetime(utc_now()).date()
    if current_app.config.get("DEMO_MODE"):
        return today_value
    if project is not None:
        changed = Task.query.filter(
            Task.project_id == project.id, Task.responsible_id.isnot(None),
            Task.responsible.has(User.role.in_(WORKER_ROLES)),
            Task.status.in_([STATUS_NOT_STARTED, STATUS_IN_PROGRESS]), Task.is_done.is_(False),
            Task.planned_date < today_value, Task.is_archived.is_(False),
            Task.is_missing_in_latest_sync.is_(False),
        ).update({Task.planned_date: today_value}, synchronize_session=False)
        if changed:
            db.session.commit()
    return today_value


def _assigned_worker_task(task_id):
    task = db.session.get(Task, task_id) or abort(404)
    if current_user.role not in WORKER_ROLES or task.responsible_id != current_user.id:
        abort(403)
    if not current_user.can_access_project(task.project):
        abort(404)
    if task.is_archived or task.is_missing_in_latest_sync:
        abort(404)
    return task


@bp.route("/my-tasks/<int:task_id>/status", methods=["POST"])
@login_required
def my_task_status(task_id):
    task = _assigned_worker_task(task_id)
    status = request.form.get("status")
    if status not in {STATUS_NOT_STARTED, STATUS_IN_PROGRESS, STATUS_DONE}:
        abort(400)
    change_task_status(task, status, user_id=current_user.id)
    if _wants_json_response():
        return jsonify(_worker_status_payload(task))
    return redirect(url_for("main.my_tasks"))


@bp.post('/my-tasks/<int:task_id>/measurement')
@login_required
def my_task_measurement(task_id):
    if current_user.role not in {'painter', 'glazier', 'handyman'}:
        abort(403)
    task = _assigned_worker_task(task_id)
    form = CommentForm()
    if not form.validate_on_submit() or not (form.body.data or '').strip():
        abort(400)
    measurement = _get_or_create_glass_measurement(task)
    if _measurement_status(measurement) in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}:
        flash('Этот замер уже заказан. Изменения согласуйте с выдающим задачи.', 'warning')
        return redirect(url_for('main.my_tasks'))
    old = measurement.comment or ''
    measurement.size = None
    measurement.width = None
    measurement.height = None
    measurement.items.clear()
    measurement.comment = form.body.data.strip()
    dimensions = re.findall(r'(?<![\d.,])(\d+(?:[.,]\d+)?)\s*[×xхXХ*]\s*(\d+(?:[.,]\d+)?)(?![\d.,])', measurement.comment)
    if len(dimensions) == 1:
        width, height = dimensions[0]
        measurement.size = f'{width} × {height}'
        measurement.width = float(width.replace(',', '.'))
        measurement.height = float(height.replace(',', '.'))
    measurement.measured_at = to_moscow_datetime(utc_now()).date()
    measurement.status = GLASS_STATUS_MEASURE_NEEDED
    log_change(task, 'worker_measurement_added', 'glass_measurement_comment', old, measurement.comment)
    db.session.commit()
    flash('Замер сохранён и передан в раздел «Заказать».', 'success')
    return redirect(url_for('main.my_tasks'))


@bp.post('/my-tasks/<int:task_id>/measurement/delete')
@login_required
def my_task_measurement_delete(task_id):
    if current_user.role not in {'painter', 'glazier', 'handyman'}:
        abort(403)
    task = _assigned_worker_task(task_id)
    measurement = task.glass_measurement
    if measurement is not None:
        if (_measurement_status(measurement) in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}
                or measurement.ordered_at or measurement.material_request_item_id or measurement.material_writeoff_id):
            abort(400, description='Замер уже передан в заказ')
        log_change(task, 'worker_measurement_deleted', 'glass_measurement_comment', measurement.comment or '', '')
        db.session.delete(measurement)
        db.session.commit()
    flash('Замер удалён. Можно внести новый.', 'success')
    return redirect(url_for('main.my_tasks'))


@bp.route("/my-tasks/<int:task_id>/comment", methods=["POST"])
@login_required
def my_task_comment(task_id):
    task = _assigned_worker_task(task_id)
    form = CommentForm()
    if not form.validate_on_submit() or not (form.body.data or '').strip():
        if _wants_json_response():
            return jsonify(ok=False, message="Введите комментарий длиной до 4000 символов."), 400
        flash("Введите комментарий длиной до 4000 символов.", "warning")
        return redirect(url_for("main.my_tasks"))
    if hit_rate_limit("worker-task-comment", 30, 300):
        if _wants_json_response():
            return jsonify(ok=False, message="Слишком много комментариев. Подождите несколько минут."), 429
        abort(429)
    body = form.body.data.strip()
    comment = TaskComment(task_id=task.id, user_id=current_user.id, body=body)
    db.session.add(comment)
    log_change(task, "comment_added", "comment", "", body, user_id=current_user.id)
    db.session.commit()
    if _wants_json_response():
        return jsonify(ok=True, message="Комментарий отправлен", comment={"body": comment.body, "timestamp": format_ru_datetime(comment.created_at),
                       "delete_url": url_for("main.my_task_comment_delete", task_id=task.id, comment_id=comment.id)})
    return redirect(url_for("main.my_tasks"))


@bp.route("/my-tasks/<int:task_id>/comments/<int:comment_id>/delete", methods=["POST"])
@login_required
def my_task_comment_delete(task_id, comment_id):
    task = _assigned_worker_task(task_id)
    comment = db.session.get(TaskComment, comment_id) or abort(404)
    if comment.task_id != task.id or comment.user_id != current_user.id:
        abort(404)
    log_change(task, "comment_deleted", "comment", comment.body, "", user_id=current_user.id)
    db.session.delete(comment)
    db.session.commit()
    if _wants_json_response():
        return jsonify(ok=True, message="Комментарий удалён")
    return redirect(url_for("main.my_tasks"))


@bp.get("/my-inspections")
@login_required
def my_inspections():
    if current_user.role not in WORKER_ROLES:
        abort(403)
    now_moscow = to_moscow_datetime(utc_now())
    today_value = now_moscow.date()
    allowed_projects = Project.query
    if not current_user.can_access_all_projects:
        allowed_projects = allowed_projects.filter(Project.id.in_(current_user.project_access_ids))
    projects = allowed_projects.order_by(Project.name, Project.id).all()
    bookings = InspectionBooking.query.join(
        InspectionSlot, InspectionBooking.slot_id == InspectionSlot.id,
    ).join(Apartment, InspectionBooking.apartment_id == Apartment.id).filter(
        InspectionSlot.project_id.in_([project.id for project in projects]),
        Apartment.project_id == InspectionSlot.project_id,
        InspectionSlot.day == today_value,
        InspectionBooking.active_slot_id.isnot(None),
        InspectionBooking.status.in_(['booked', 'completed']),
    ).options(selectinload(InspectionBooking.slot), selectinload(InspectionBooking.apartment)).all()
    bookings.sort(key=lambda booking: (booking.appointment_time or booking.slot.start_time,
                                      _apartment_sort_value(booking.apartment), booking.id))
    groups = [
        {"project": project, "bookings": [booking for booking in bookings if booking.slot.project_id == project.id]}
        for project in projects
    ]
    return render_template("my_inspections.html", groups=[group for group in groups if group['bookings']],
                           today=today_value, has_inspections=bool(bookings),
                           next_day=now_moscow.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))


@bp.route("/my-tasks")
@login_required
def my_tasks(full_offline=False):
    if current_user.role == ROLE_ADMIN or current_user.role in OFFICE_MANAGER_ROLES:
        return redirect(url_for("main.dashboard"))
    demo_mode = current_app.config.get("DEMO_MODE")
    projects = Project.query
    if not current_user.can_access_all_projects:
        projects = projects.filter(Project.id.in_(current_user.project_access_ids))
    accessible_projects = projects.order_by(Project.name.asc(), Project.id.asc()).all()
    today_value = to_moscow_datetime(utc_now()).date()
    if not demo_mode:
        for project in accessible_projects:
            _rollover_worker_tasks(project)
    midnight = to_moscow_datetime(utc_now()).replace(hour=0, minute=0, second=0, microsecond=0)
    utc_midnight = midnight.astimezone(timezone.utc).replace(tzinfo=None)
    query = Task.query.options(selectinload(Task.project), selectinload(Task.apartment), selectinload(Task.work_point), selectinload(Task.glass_measurement), selectinload(Task.comments).selectinload(TaskComment.user)).filter(Task.responsible_id == current_user.id)
    query = query.filter(Task.project_id.in_([project.id for project in accessible_projects]))
    query = query.filter(Task.is_archived.is_(False), Task.is_missing_in_latest_sync.is_(False))
    if not full_offline and not demo_mode:
        query = query.filter(
            or_(
                Task.planned_date == today_value,
                and_(Task.planned_date.is_(None), Task.status != STATUS_DONE),
                and_(Task.status == STATUS_DONE, Task.completed_date >= utc_midnight, Task.completed_date < utc_midnight + timedelta(days=1)),
            )
        )
    tasks = query.outerjoin(Apartment).order_by(case((and_(Task.priority == 'critical', Task.is_done.is_(False)), 0), else_=1), _premise_type_sort_expression(), Task.is_done.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc(), Task.updated_at.desc()).all()
    counters = {
        "done": sum(1 for task in tasks if task.status == STATUS_DONE),
        "left": sum(1 for task in tasks if task.status != STATUS_DONE),
        "all": len(tasks),
    }
    own_comments = {}
    for task in tasks:
        own_comments[task.id] = sorted(
            [comment for comment in task.comments if comment.user and
             (comment.user_id == current_user.id or comment.user.role in WORKER_ROLES
              or comment.user.role == ROLE_ADMIN or comment.user.role in OFFICE_MANAGER_ROLES)],
            key=lambda comment: (comment.created_at, comment.id), reverse=True)
    worker_comment_context = _assignment_comment_context(tasks)
    tasks_by_project = {}
    for task in tasks:
        tasks_by_project.setdefault(task.project_id, []).append(task)
    task_groups = [{"project": project, "tasks": tasks_by_project[project.id]}
                   for project in accessible_projects if project.id in tasks_by_project]
    task_groups.sort(key=lambda group: not any(task.priority == 'critical' and not task.is_done for task in group['tasks']))
    role_label = ROLE_LABELS.get(current_user.role, "Исполнитель")
    return render_template("my_tasks.html", offline_all=full_offline, task_groups=task_groups, own_comments=own_comments, worker_comment_context=worker_comment_context, tasks=tasks, counters=counters, today=today_value, role_label=role_label, next_day=midnight + timedelta(days=1))


@bp.get('/worker-offline/snapshot')
def worker_offline_snapshot():
    from flask_wtf.csrf import generate_csrf
    from app.services.worker_offline import ROLES, serialize, error
    if current_app.config.get("DEMO_MODE"):
        abort(404)
    if not current_user.is_authenticated:
        return error('auth_required', 'Войдите в тот же аккаунт.', 401)
    if current_user.role not in ROLES:
        return error('access_revoked', 'Офлайн-доступ для этого аккаунта недоступен.', 403)
    html = my_tasks(full_offline=True)
    tasks = Task.query.options(selectinload(Task.project), selectinload(Task.apartment)).filter(
        Task.responsible_id == current_user.id, Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False)).all()
    tasks = [task for task in tasks if current_user.can_access_project(task.project)]
    histories = dict(db.session.query(ChangeLog.task_id, func.max(ChangeLog.id)).filter(
        ChangeLog.task_id.in_([task.id for task in tasks])).group_by(ChangeLog.task_id).all()) if tasks else {}
    return jsonify(ok=True, account_id=current_user.id, account_name=current_user.full_name or current_user.username,
                   checked_at=utc_now().isoformat()+'Z', offline_hours=72, csrf_token=generate_csrf(),
                   tasks=[serialize(task, histories.get(task.id)) for task in tasks], html=html)


@bp.post('/worker-offline/operation')
def worker_offline_operation():
    from app.services.worker_offline import apply_operation
    return apply_operation()


def _worker_status_payload(task: Task):
    return {
        "ok": True,
        "task_id": task.id,
        "status": task.status,
        "status_label": task.status_label(),
        "status_class": task.status_class(),
        "is_done": task.status == STATUS_DONE,
    }


@bp.route("/my-tasks/<int:task_id>/done", methods=["POST"])
@login_required
def my_task_done(task_id: int):
    task = db.session.get(Task, task_id) or abort(404)
    project = selected_project()
    if current_user.role == ROLE_ADMIN or current_user.role in OFFICE_MANAGER_ROLES:
        if project is None or task.project_id != project.id:
            abort(404)
    elif task.responsible_id != current_user.id:
        abort(403)
    change_task_status(task, STATUS_DONE, user_id=current_user.id)
    if _wants_json_response():
        return jsonify(_worker_status_payload(task))
    flash("Задача отмечена выполненной", "success")
    return redirect(url_for("main.my_tasks"))


@bp.route("/my-tasks/<int:task_id>/return", methods=["POST"])
@login_required
def my_task_return(task_id: int):
    task = db.session.get(Task, task_id) or abort(404)
    project = selected_project()
    if current_user.role == ROLE_ADMIN or current_user.role in OFFICE_MANAGER_ROLES:
        if project is None or task.project_id != project.id:
            abort(404)
    elif task.responsible_id != current_user.id:
        abort(403)
    change_task_status(task, STATUS_NOT_STARTED, user_id=current_user.id)
    if _wants_json_response():
        return jsonify(_worker_status_payload(task))
    flash("Задача возвращена в работу", "success")
    return redirect(url_for("main.my_tasks"))



GLASS_STATUS_NONE = "none"
GLASS_STATUS_MEASURE_NEEDED = "measure_needed"
GLASS_STATUS_MEASURED = "measured"
GLASS_STATUS_ORDERED = "ordered"
GLASS_STATUS_REPLACED = "replaced"

GLASS_STATUS_LABELS = {
    GLASS_STATUS_NONE: "Без замера",
    "not_ordered": "Сделать замер",
    GLASS_STATUS_MEASURE_NEEDED: "Сделать замер",
    GLASS_STATUS_MEASURED: "Замер внесён",
    GLASS_STATUS_ORDERED: "Заказано",
    GLASS_STATUS_REPLACED: "Поменяно",
}

GLASS_ITEM_TYPES = ["Стеклопакет", "Стекло", "Фр.стекло", "Рама/Створка", "Подоконник", "Дверь"]

GLASS_ITEM_WORDS = {
    "стеклопакет": {"singular": "стеклопакет", "plural": "стеклопакеты", "gender": "m"},
    "стекло": {"singular": "стекло", "plural": "стекла", "gender": "n"},
    "фр.стекло": {"singular": "фр.стекло", "plural": "фр.стекла", "gender": "n"},
    "рама/створка": {"singular": "рама/створка", "plural": "рамы/створки", "gender": "f"},
    "подоконник": {"singular": "подоконник", "plural": "подоконники", "gender": "m"},
    "дверь": {"singular": "дверь", "plural": "двери", "gender": "f"},
}


def _glass_item_key(value: str | None) -> str:
    return " ".join(str(value or "").strip().lower().replace("ё", "е").split())


def _glass_item_quantity(value) -> int:
    try:
        quantity = int(float(value or 1))
    except (TypeError, ValueError):
        quantity = 1
    return max(quantity, 1)


def _glass_status_verb(status: str, gender: str, quantity: int) -> str:
    if status == GLASS_STATUS_REPLACED:
        if quantity != 1:
            return "Поменяны"
        return {"m": "Поменян", "f": "Поменяна", "n": "Поменяно"}.get(gender, "Поменяно")
    if quantity != 1:
        return "Заказаны"
    return {"m": "Заказан", "f": "Заказана", "n": "Заказано"}.get(gender, "Заказано")


def _glass_item_noun(item_type: str | None, quantity: int) -> tuple[str, str]:
    key = _glass_item_key(item_type)
    meta = GLASS_ITEM_WORDS.get(key)
    if meta:
        return (meta["singular"] if quantity == 1 else meta["plural"], meta["gender"])
    fallback = str(item_type or "позиция").strip().lower() or "позиция"
    return (fallback, "f")


def glass_measurement_action_labels(measurement: GlassMeasurement | None) -> list[str]:
    status = _measurement_status(measurement)
    if status not in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}:
        return [GLASS_STATUS_LABELS.get(status, status)]
    items = _glass_item_rows(measurement)
    type_quantities: dict[str, dict[str, object]] = {}
    for item in items:
        item_type = str(item.get("item_type") or "Стеклопакет").strip() or "Стеклопакет"
        key = _glass_item_key(item_type)
        entry = type_quantities.setdefault(key, {"type": item_type, "quantity": 0})
        entry["quantity"] = int(entry["quantity"]) + _glass_item_quantity(item.get("quantity"))
    if not type_quantities and measurement:
        item_type = measurement.glass_type or "Стеклопакет"
        type_quantities[_glass_item_key(item_type)] = {
            "type": item_type,
            "quantity": _glass_item_quantity(measurement.quantity),
        }
    if not type_quantities:
        return [GLASS_STATUS_LABELS.get(status, status)]
    labels = []
    for entry in type_quantities.values():
        quantity = _glass_item_quantity(entry.get("quantity"))
        noun, gender = _glass_item_noun(str(entry.get("type") or ""), quantity)
        labels.append(f"{_glass_status_verb(status, gender, quantity)} {noun}")
    return labels


def glass_measurement_action_label(measurement: GlassMeasurement | None) -> str:
    return ", ".join(glass_measurement_action_labels(measurement))


def _glass_item_rows(measurement: GlassMeasurement | None) -> list[dict[str, object]]:
    if measurement is None:
        return []
    rows = []
    for item in getattr(measurement, "items", []) or []:
        size_input, item_comment = _split_glass_size_comment(item.size_label())
        rows.append({
            "id": item.id,
            "item_type": item.item_type or "Стеклопакет",
            "width": item.width,
            "height": item.height,
            "quantity": item.quantity or 1,
            "size_label": item.size_label(),
            "size_input": size_input or item.size_label(),
            "item_comment": item_comment,
            "title_label": item.title_label(),
        })
    if rows:
        return rows
    if (measurement.width and measurement.height) or (measurement.size or "").strip():
        item_type = measurement.glass_type or "Стеклопакет"
        size_input, item_comment = _split_glass_size_comment(measurement.size_label())
        rows.append({
            "id": None,
            "item_type": item_type,
            "width": measurement.width,
            "height": measurement.height,
            "quantity": measurement.quantity or 1,
            "size_label": measurement.size_label(),
            "size_input": size_input or measurement.size_label(),
            "item_comment": item_comment,
            "title_label": f"{item_type} {measurement.size_label()}".strip(),
        })
    return rows


def _task_search_blob(task: Task) -> str:
    categories = []
    if task.work_point:
        categories = [category.name for category in task.work_point.categories]
    description = str(task.description or "").strip()
    parts = [
        description,
        (task.source_cell_value or "") if not description else "",
        task.title or "",
        task.comment or "",
        task.status_label(),
        task.work_point.point_number if task.work_point else "",
        task.work_point.display_name if task.work_point else "",
        " ".join(categories),
    ]
    return " ".join(str(part or "") for part in parts).lower().replace("ё", "е")


GLASS_WORK_POINT_NUMBERS = {"17", "18", "19", "20"}


def _all_project_tasks(
    project_id: int,
    point_numbers: set[str] | None = None,
    source_sheet_names: set[str] | None = None,
) -> list[Task]:
    query = (
        Task.query.options(
            selectinload(Task.apartment),
            selectinload(Task.work_point).selectinload(WorkPoint.categories),
            selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items),
            selectinload(Task.glass_measurement)
            .selectinload(GlassMeasurement.material_request_item)
            .selectinload(MaterialRequestItem.request),
        )
        .join(Apartment)
        .join(WorkPoint)
        .filter(Task.project_id == project_id)
    )
    filters = []
    if point_numbers:
        filters.append(WorkPoint.point_number.in_(sorted(point_numbers)))
    if source_sheet_names:
        filters.append(Task.source_sheet_name.in_(sorted(source_sheet_names)))
    if filters:
        query = query.filter(or_(*filters))
    return (
        query.order_by(_premise_type_sort_expression(), Apartment.building.asc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc(), WorkPoint.point_number.asc(), Task.id.asc())
        .limit(3000)
        .all()
    )


def _glass_tasks(project_id: int, *, include_all_points: bool = True) -> list[Task]:
    # Замер может относиться к замечанию любого пункта. Фильтрация по оконным
    # пунктам 16–20 скрывала остальные замечания и вторую часть ручной задачи
    # после разделения, потому что она сохраняется с источником manual_split.
    if include_all_points:
        return _all_project_tasks(project_id)
    # Мобильный раздел сохраняет прежний набор данных: пользователь просил
    # применять эту правку только к desktop-интерфейсу.
    return _all_project_tasks(
        project_id,
        point_numbers=GLASS_WORK_POINT_NUMBERS,
        source_sheet_names={"manual_glass"},
    )


GLASS_ORDERED_REQUEST_NONE = "none"
GLASS_ORDERED_SORT_DATE_DESC = "date_desc"
GLASS_ORDERED_SORT_APARTMENT_ASC = "apartment_asc"


def _ordered_glass_material_request(row: dict[str, object]) -> MaterialRequest | None:
    measurement = row.get("measurement")
    request_item = getattr(measurement, "material_request_item", None)
    return getattr(request_item, "request", None)


def _ordered_glass_request_options(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    requests_by_id: dict[int, MaterialRequest] = {}
    for row in rows:
        material_request = _ordered_glass_material_request(row)
        if material_request is not None and material_request.id is not None:
            requests_by_id[int(material_request.id)] = material_request

    material_requests = sorted(
        requests_by_id.values(),
        key=lambda item: (
            -(item.request_date.toordinal() if item.request_date else 0),
            -int(item.id or 0),
        ),
    )
    return [
        {
            "id": int(item.id),
            "label": item.title or item.comment or f"Заявка №{item.id}",
        }
        for item in material_requests
    ]


def _filter_sort_ordered_glass_rows(
    rows: list[dict[str, object]],
    *,
    request_filter: str = "",
    sort_order: str = GLASS_ORDERED_SORT_DATE_DESC,
) -> list[dict[str, object]]:
    filtered_rows = list(rows)
    if request_filter == GLASS_ORDERED_REQUEST_NONE:
        filtered_rows = [row for row in filtered_rows if _ordered_glass_material_request(row) is None]
    elif request_filter.isdigit():
        request_id = int(request_filter)
        filtered_rows = [
            row
            for row in filtered_rows
            if getattr(_ordered_glass_material_request(row), "id", None) == request_id
        ]

    if sort_order == GLASS_ORDERED_SORT_APARTMENT_ASC:
        filtered_rows.sort(key=lambda row: _task_apartment_sort_value_no_done(row["task"]))
        return filtered_rows

    def date_desc_key(row: dict[str, object]):
        measurement = row.get("measurement")
        ordered_at = getattr(measurement, "ordered_at", None)
        return (
            0 if ordered_at else 1,
            -(ordered_at.toordinal() if ordered_at else 0),
            *_task_apartment_sort_value_no_done(row["task"]),
        )

    filtered_rows.sort(key=date_desc_key)
    return filtered_rows


def _glass_tasks_available_for_order(tasks: list[Task]) -> list[Task]:
    # Статус одного замера не должен блокировать другие замечания той же
    # квартиры. В частности, после разделения уже заказанного замечания новая
    # часть обязана оставаться доступной для собственного замера.
    return [
        task for task in tasks
        if _measurement_status(task.glass_measurement)
        not in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}
    ]


def _glass_tasks_without_ordered_apartments(tasks: list[Task]) -> list[Task]:
    ordered_apartment_keys = {
        _apartment_group_key(task.apartment)
        for task in tasks
        if task.apartment is not None
        and _measurement_status(task.glass_measurement) in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}
    }
    if not ordered_apartment_keys:
        return tasks
    return [
        task for task in tasks
        if task.apartment is not None
        and (
            (
                task.source_sheet_name == "manual_glass"
                and _measurement_status(task.glass_measurement) not in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}
            )
            or _apartment_group_key(task.apartment) not in ordered_apartment_keys
        )
    ]


def _glass_point_options(project_id: int) -> list[dict[str, str]]:
    points = (
        WorkPoint.query.join(Task)
        .filter(Task.project_id == project_id, WorkPoint.point_number.in_(sorted(GLASS_WORK_POINT_NUMBERS)))
        .distinct()
        .order_by(WorkPoint.point_number.asc(), WorkPoint.original_column_name.asc())
        .all()
    )
    return [
        {"number": str(point.point_number or ""), "label": f"{point.display_number} — {point.display_name}"}
        for point in points
        if str(point.point_number or "").strip()
    ]


def _get_or_create_glass_measurement(task: Task, status: str = GLASS_STATUS_MEASURE_NEEDED) -> GlassMeasurement:
    measurement = task.glass_measurement
    if measurement is None:
        measurement = GlassMeasurement(
            project_id=task.project_id,
            apartment_id=task.apartment_id,
            task=task,
            status=status,
            quantity=1,
        )
        db.session.add(measurement)
        db.session.flush()
    elif status and (measurement.status in (None, "", GLASS_STATUS_NONE, "not_ordered")):
        measurement.status = status
    if not measurement.apartment_id:
        measurement.apartment_id = task.apartment_id
    return measurement


def _measurement_status(measurement: GlassMeasurement | None) -> str:
    if measurement is None:
        return GLASS_STATUS_NONE
    return GLASS_STATUS_MEASURE_NEEDED if measurement.status == "not_ordered" else (measurement.status or GLASS_STATUS_NONE)


def _filter_glass_rows(tasks: list[Task], q: str = "", status: str = "", point: str = "") -> list[dict[str, object]]:
    premise_selectors, tail_query = parse_multi_premise_search(q)
    search_mode, search_value = detect_search_mode(q)
    needle_source = tail_query if premise_selectors else search_value
    needle = needle_source.strip().lower().replace("ё", "е")
    selector_count = len(premise_selectors)
    rows = []
    for task in tasks:
        measurement = task.glass_measurement
        current_status = _measurement_status(measurement)
        if status and current_status != status:
            continue
        if point and (not task.work_point or str(task.work_point.point_number).strip() != point):
            continue
        if premise_selectors and not any(premise_matches_selector(task.apartment, selector) for selector in premise_selectors):
            continue
        if needle:
            if search_mode in {"premise_number", "premise_number_or_building", "commercial_pair", "construction_number", "premise_type", "typed_premise_number"}:
                if premise_selectors:
                    pass
                elif not premise_matches_search(task.apartment, search_mode, search_value):
                    continue
            elif needle not in _task_search_blob(task):
                continue
        rows.append({
            "task": task,
            "measurement": measurement,
            "items": _glass_item_rows(measurement),
            "status": current_status,
            "status_label": glass_measurement_action_label(measurement),
            "status_labels": glass_measurement_action_labels(measurement),
        })
    def _glass_row_sort_key(row: dict[str, object]):
        task = row["task"]
        apartment = task.apartment if isinstance(task, Task) else None
        requested_order = selector_count
        for index, selector in enumerate(premise_selectors):
            if premise_matches_selector(apartment, selector):
                requested_order = index
                break
        return (requested_order, *_task_apartment_sort_value_no_done(task))

    return sorted(rows, key=_glass_row_sort_key)


def _group_glass_all_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    grouped: dict[int, list[dict[str, object]]] = {}
    group_order: list[int] = []
    for row in rows:
        task = row.get("task")
        if not isinstance(task, Task):
            continue
        root_task_id = int(task.glass_parent_task_id or task.id)
        if root_task_id not in grouped:
            grouped[root_task_id] = []
            group_order.append(root_task_id)
        grouped[root_task_id].append(row)

    result: list[dict[str, object]] = []
    for root_task_id in group_order:
        related_rows = grouped[root_task_id]
        if not related_rows:
            continue
        primary_row = next(
            (
                row
                for row in related_rows
                if isinstance(row.get("task"), Task) and row["task"].id == root_task_id
            ),
            related_rows[0],
        )
        related_rows = sorted(
            related_rows,
            key=lambda row: (
                0
                if isinstance(row.get("task"), Task) and row["task"].id == root_task_id
                else 1,
                int(getattr(row.get("task"), "id", 0) or 0),
            ),
        )
        grouped_row = dict(primary_row)
        grouped_row["related_rows"] = related_rows
        grouped_row["can_add_measurement"] = any(
            row.get("status") in {GLASS_STATUS_MEASURE_NEEDED, GLASS_STATUS_ORDERED}
            for row in related_rows
        )
        result.append(grouped_row)
    return result


def _glass_all_row_sort_key(row: dict[str, object]):
    related_rows = row.get("related_rows") or [row]
    related_tasks = [
        related_row.get("task")
        for related_row in related_rows
        if isinstance(related_row.get("task"), Task)
    ]
    done_rank = 1 if related_tasks and all(getattr(task, "is_done", False) for task in related_tasks) else 0
    task = row.get("task")
    return (
        done_rank,
        *_task_apartment_sort_value_no_done(task if isinstance(task, Task) else None),
    )


@bp.route("/glass")
@bp.route("/glass-measurements")
@login_required
def glass_measurements():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    tab = (request.args.get("tab") or "all").strip()
    if tab not in {"all", "order", "ordered"}:
        tab = "all"
    is_mobile_phone = _is_mobile_phone_request()
    if is_mobile_phone:
        tab = "ordered"
    include_ordered = (
        not is_mobile_phone
        and tab == "all"
        and (request.args.get("include_ordered") or "").strip() == "1"
    )
    q = (request.args.get("q") or "").strip()
    point = (request.args.get("point") or "").strip()
    ordered_status = (request.args.get("ordered_status") or "").strip()
    if ordered_status not in {"", GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}:
        ordered_status = ""
    ordered_request = (request.args.get("ordered_request") or "").strip()
    ordered_sort = (request.args.get("ordered_sort") or GLASS_ORDERED_SORT_DATE_DESC).strip()
    if ordered_sort not in {GLASS_ORDERED_SORT_DATE_DESC, GLASS_ORDERED_SORT_APARTMENT_ASC}:
        ordered_sort = GLASS_ORDERED_SORT_DATE_DESC
    tasks = _glass_tasks(project.id, include_all_points=not is_mobile_phone)
    available_tasks = (
        _glass_tasks_without_ordered_apartments(tasks)
        if is_mobile_phone
        else _glass_tasks_available_for_order(tasks)
    )
    rows = []
    order_rows = []
    ordered_rows = []
    ordered_request_options = []
    if tab == "all":
        rows = _filter_glass_rows(
            tasks,
            q=q,
            point=point,
            status="" if include_ordered else GLASS_STATUS_NONE,
        )
        if not is_mobile_phone:
            rows = _group_glass_all_rows(rows)
        rows.sort(key=_glass_all_row_sort_key)
    elif tab == "order":
        order_rows = _filter_glass_rows(available_tasks, q=q, status=GLASS_STATUS_MEASURE_NEEDED)
        order_rows.sort(key=lambda row: _task_apartment_sort_value_no_done(row["task"]))
    elif tab == "ordered":
        ordered_rows = [
            row for row in _filter_glass_rows(tasks, q=q)
            if row["status"] in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}
        ]
        ordered_request_options = _ordered_glass_request_options(ordered_rows)
        if ordered_status:
            ordered_rows = [row for row in ordered_rows if row["status"] == ordered_status]
        valid_request_filters = {
            "",
            GLASS_ORDERED_REQUEST_NONE,
            *(str(option["id"]) for option in ordered_request_options),
        }
        if ordered_request not in valid_request_filters:
            ordered_request = ""
        ordered_rows = _filter_sort_ordered_glass_rows(
            ordered_rows,
            request_filter=ordered_request,
            sort_order=ordered_sort,
        )

    active_rows = rows if tab == "all" else order_rows if tab == "order" else ordered_rows
    active_total = len(active_rows)
    glass_pagination = None
    glass_prev_args = {}
    glass_next_args = {}
    per_page = 10 if is_mobile_phone else 20
    requested_page = max(request.args.get("page", 1, type=int), 1)
    page_count = max((active_total + per_page - 1) // per_page, 1)
    page = min(requested_page, page_count)
    page_start = (page - 1) * per_page
    page_rows = active_rows[page_start:page_start + per_page]
    if tab == "all":
        rows = page_rows
    elif tab == "order":
        order_rows = page_rows
    else:
        ordered_rows = page_rows
    glass_pagination = {
        "page": page,
        "pages": page_count,
        "has_prev": page > 1,
        "has_next": page < page_count,
    }
    glass_prev_args = request.args.to_dict(flat=False)
    glass_next_args = request.args.to_dict(flat=False)
    glass_prev_args["tab"] = tab
    glass_next_args["tab"] = tab
    if page > 1:
        glass_prev_args["page"] = page - 1
    if page < page_count:
        glass_next_args["page"] = page + 1
    return render_template(
        "glass_measurements.html",
        project=project,
        glass_apartments=_project_apartment_options(project.id),
        rows=rows,
        order_rows=order_rows,
        ordered_rows=ordered_rows,
        tab=tab,
        q=q,
        include_ordered=include_ordered,
        status_labels=GLASS_STATUS_LABELS,
        glass_item_types=GLASS_ITEM_TYPES,
        glass_point_options=_glass_point_options(project.id),
        selected_point=point,
        ordered_status=ordered_status,
        ordered_request=ordered_request,
        ordered_request_options=ordered_request_options,
        ordered_sort=ordered_sort,
        active_total=active_total,
        glass_pagination=glass_pagination,
        glass_prev_args=glass_prev_args,
        glass_next_args=glass_next_args,
        today=date.today(),
    )


@bp.route("/glass/<int:task_id>/need-measure", methods=["POST"])
@login_required
def glass_need_measure(task_id: int):
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    measurement = _get_or_create_glass_measurement(task, status=GLASS_STATUS_MEASURE_NEEDED)
    measurement.status = GLASS_STATUS_MEASURE_NEEDED
    if not measurement.apartment_id:
        measurement.apartment_id = task.apartment_id
    db.session.commit()
    return_tab = (request.form.get("return_tab") or request.args.get("tab") or "order").strip().lower()
    if return_tab not in {"all", "order"}:
        return_tab = "order"
    success_message = "Позиция переведена в статус «В заказе»"
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": success_message,
            "status": GLASS_STATUS_MEASURE_NEEDED,
            "task_id": task.id,
            "measurement_id": measurement.id,
        })
    flash(success_message, "success")
    return redirect(url_for("main.glass_measurements", tab=return_tab))


@bp.route("/glass/<int:task_id>/add-measurement", methods=["POST"])
@login_required
def glass_measurement_add(task_id: int):
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    if _is_mobile_phone_request():
        abort(404)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    selected_task = db.session.get(Task, task_id) or abort(404)
    if selected_task.project_id != project.id:
        abort(404)
    root_task_id = int(selected_task.glass_parent_task_id or selected_task.id)
    root_task = (
        Task.query.filter(Task.id == root_task_id, Task.project_id == project.id).first()
        or abort(404)
    )
    repeat_task = Task(
        source_uid=f"glass-repeat:{root_task.id}:{uuid4().hex}",
        project_id=root_task.project_id,
        apartment_id=root_task.apartment_id,
        work_point_id=root_task.work_point_id,
        title=root_task.title,
        description=root_task.description,
        source_cell_value=root_task.source_cell_value,
        status=root_task.status,
        priority=root_task.priority,
        planned_date=root_task.planned_date,
        comment=root_task.comment,
        source_sheet_name="manual_glass_repeat",
        manually_edited=True,
        is_done=root_task.is_done,
        is_archived=True,
        is_missing_in_latest_sync=True,
        glass_parent_task_id=root_task.id,
    )
    db.session.add(repeat_task)
    db.session.flush()
    repeat_measurement = GlassMeasurement(
        project_id=project.id,
        task_id=repeat_task.id,
        apartment_id=root_task.apartment_id,
        status=GLASS_STATUS_MEASURE_NEEDED,
        quantity=1,
    )
    db.session.add(repeat_measurement)
    db.session.commit()

    success_message = "Добавлен ещё один независимый замер к замечанию"
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": success_message,
            "task_id": repeat_task.id,
            "root_task_id": root_task.id,
            "measurement_id": repeat_measurement.id,
        })

    redirect_args: dict[str, object] = {"tab": "all", "include_ordered": "1"}
    for key in ("q", "point", "page"):
        value = (request.form.get(key) or "").strip()
        if value:
            redirect_args[key] = value
    flash(success_message, "success")
    return redirect(url_for("main.glass_measurements", **redirect_args))


@bp.route("/glass/<int:task_id>/save", methods=["POST"])
@login_required
def glass_measurement_save(task_id: int):
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    measurement = _get_or_create_glass_measurement(task, status=GLASS_STATUS_MEASURE_NEEDED)

    item_types = request.form.getlist("item_type[]") or request.form.getlist("item_type")
    sizes = request.form.getlist("size[]") or request.form.getlist("size")
    comments = request.form.getlist("item_comment[]") or request.form.getlist("item_comment")
    quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
    max_len = max(len(item_types), len(sizes), len(comments), len(quantities), 1)

    def _size_dimensions(size_text: str) -> tuple[float, float]:
        import re
        numbers = re.findall(r"\d+(?:[,.]\d+)?", size_text or "")
        if len(numbers) >= 2:
            return float(numbers[0].replace(",", ".")), float(numbers[1].replace(",", "."))
        return 0.0, 0.0

    parsed_items: list[dict[str, object]] = []
    for index in range(max_len):
        item_type = (item_types[index] if index < len(item_types) else "Стеклопакет").strip() or "Стеклопакет"
        if item_type not in GLASS_ITEM_TYPES:
            item_type = "Стеклопакет"
        size_text = (sizes[index] if index < len(sizes) else "").strip()
        item_comment = (comments[index] if index < len(comments) else "").strip()
        quantity = _parse_quantity(quantities[index] if index < len(quantities) else None) or 1
        if not size_text and not item_comment:
            continue
        if not size_text:
            if _wants_json_response():
                return jsonify({"ok": False, "message": "В каждой добавленной позиции укажите размер"}), 400
            flash("В каждой добавленной позиции укажите размер", "warning")
            return redirect(url_for("main.glass_measurements", tab="order"))
        width, height = _size_dimensions(size_text)
        display_size = size_text
        if item_comment:
            display_size = f"{size_text} — {item_comment}"
        parsed_items.append({
            "item_type": item_type,
            "width": width,
            "height": height,
            "quantity": int(quantity) if float(quantity).is_integer() else int(round(quantity)),
            "size": display_size,
        })

    if not parsed_items:
        if _wants_json_response():
            return jsonify({"ok": False, "message": "Добавьте хотя бы один размер"}), 400
        flash("Добавьте хотя бы один размер", "warning")
        return redirect(url_for("main.glass_measurements", tab="order"))

    measurement.items.clear()
    for item_data in parsed_items:
        measurement.items.append(GlassMeasurementItem(**item_data))

    first_item = parsed_items[0]
    measurement.width = first_item["width"]
    measurement.height = first_item["height"]
    measurement.quantity = first_item["quantity"]
    measurement.glass_type = first_item["item_type"]
    measurement.comment = (request.form.get("comment") or "").strip() or None
    measurement.measured_at = parse_date(request.form.get("measured_at")) or date.today()
    measurement.size = first_item["size"]
    measurement.status = GLASS_STATUS_ORDERED
    measurement.ordered_at = parse_date(request.form.get("ordered_at")) or date.today()
    if not measurement.apartment_id:
        measurement.apartment_id = task.apartment_id
    db.session.commit()
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": "Размеры перенесены в заказ",
            "measurement_id": measurement.id,
            "task_id": task.id,
            "status": measurement.status,
            "items": _glass_item_rows(measurement),
        })
    flash("Размеры внесены. Позиция перемещена во вкладку «Заказано»", "success")
    return redirect(url_for("main.glass_measurements", tab="ordered"))


@bp.route("/glass/<int:measurement_id>/return-to-all", methods=["POST"])
@login_required
def glass_measurement_return_to_all(measurement_id: int):
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    wants_json = _wants_json_response()
    measurement = (
        GlassMeasurement.query.options(selectinload(GlassMeasurement.task))
        .filter(GlassMeasurement.id == measurement_id, GlassMeasurement.project_id == project.id)
        .first()
        or abort(404)
    )
    measurement.status = GLASS_STATUS_NONE
    measurement.width = None
    measurement.height = None
    measurement.quantity = 1
    measurement.glass_type = None
    measurement.size = None
    measurement.comment = None
    measurement.measured_at = None
    measurement.ordered_at = None
    measurement.replaced_at = None
    measurement.material_request_item = None
    measurement.items.clear()
    db.session.commit()
    return_tab = (request.form.get("return_tab") or request.args.get("tab") or "all").strip().lower()
    if return_tab not in {"all", "order"}:
        return_tab = "all"
    if wants_json:
        return jsonify({
            "ok": True,
            "message": "Позиция снова доступна как «Сделать замер»",
            "status": GLASS_STATUS_NONE,
            "task_id": measurement.task_id,
        })
    flash("Позиция снова доступна как «Сделать замер»", "success")
    return redirect(url_for("main.glass_measurements", tab=return_tab))


@bp.route("/glass/<int:measurement_id>/status", methods=["POST"])
@login_required
def glass_status_update(measurement_id: int):
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    measurement = (
        GlassMeasurement.query.options(selectinload(GlassMeasurement.task))
        .filter(GlassMeasurement.id == measurement_id, GlassMeasurement.project_id == project.id)
        .first()
        or abort(404)
    )
    next_status = (request.form.get("status") or "").strip()
    status_date = parse_date(request.form.get("status_date")) or date.today()
    if next_status not in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}:
        if _wants_json_response():
            return jsonify({"ok": False, "message": "Некорректный статус стеклопакета"}), 400
        flash("Некорректный статус стеклопакета", "warning")
        return redirect(url_for("main.glass_measurements", tab="ordered"))
    measurement.status = next_status
    if next_status == GLASS_STATUS_ORDERED:
        if not measurement.ordered_at:
            measurement.ordered_at = status_date
        measurement.replaced_at = None
    else:
        measurement.replaced_at = status_date
    db.session.commit()
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": "Статус стеклопакета обновлён",
            "status": measurement.status,
            "status_label": glass_measurement_action_label(measurement),
            "ordered_at": format_ru_date(measurement.ordered_at) if measurement.ordered_at else "—",
            "replaced_at": format_ru_date(measurement.replaced_at) if measurement.replaced_at else "",
        })
    flash("Статус стеклопакета обновлён", "success")
    return redirect(url_for("main.glass_measurements", tab="ordered"))


@bp.route("/glass/order/export")
@login_required
def glass_order_export():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    scope = (request.args.get("scope") or "ordered").strip().lower()
    q = (request.args.get("q") or "").strip()
    is_mobile_phone = _is_mobile_phone_request()
    tasks = _glass_tasks(project.id, include_all_points=not is_mobile_phone)
    if scope == "order":
        available_tasks = (
            _glass_tasks_without_ordered_apartments(tasks)
            if is_mobile_phone
            else _glass_tasks_available_for_order(tasks)
        )
        all_rows = _filter_glass_rows(available_tasks, q=q)
        rows = [row for row in all_rows if row["status"] == GLASS_STATUS_MEASURE_NEEDED]
    else:
        all_rows = _filter_glass_rows(tasks, q=q)
        rows = [row for row in all_rows if row["status"] in {GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED}]
    rows.sort(key=lambda row: _task_apartment_sort_value_no_done(row["task"]))

    wb = Workbook()
    ws = wb.active
    if scope == "order":
        ws.title = "Заказать"
        ws.append(["Номер квартиры", "Замечание", "Тип", "Размеры"])
        for row in rows:
            task = row["task"]
            ws.append([
                _excel_premise_label(task.apartment) if task.apartment else "",
                task.description or task.source_cell_value or "",
                "",
                "",
            ])
    else:
        ws.title = "Заказано"
        ws.append([
            "Помещение",
            "Замечание",
            "Тип",
            "Размер / комментарий",
            "Количество",
        ])

        for row in rows:
            task = row["task"]
            measurement = row["measurement"]
            items = row.get("items") or []
            if not items:
                items = [{
                    "item_type": getattr(measurement, "glass_type", "") or "",
                    "size_label": measurement.size_label() if measurement else "",
                    "quantity": getattr(measurement, "quantity", "") or "",
                }]
            for item in items:
                ws.append([
                    _excel_premise_label(task.apartment) if task.apartment else "",
                    task.description or task.source_cell_value or "",
                    item.get("item_type") or "",
                    item.get("size_label") or item.get("title_label") or "",
                    item.get("quantity") or "",
                ])

    _style_excel_header(ws)
    if scope == "order":
        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 56
        ws.column_dimensions["C"].width = 24
        ws.column_dimensions["D"].width = 38
    else:
        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 56
        ws.column_dimensions["C"].width = 24
        ws.column_dimensions["D"].width = 42
        ws.column_dimensions["E"].width = 14
    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(
                horizontal="center" if cell.row == 1 else "left",
                vertical="center" if cell.row == 1 else "top",
                wrap_text=True,
            )
    last_column = "D" if scope == "order" else "E"
    ws.auto_filter.ref = f"A1:{last_column}{ws.max_row}"
    suffix = "замеры_заказать" if scope == "order" else "замеры_заказано"
    filename = f"{project.name}_{suffix}_{date.today().strftime('%Y-%m-%d')}.xlsx".replace("/", "-")
    return _make_excel_response(wb, filename)


@bp.route("/glass/ordered/create-material-request", methods=["POST"])
@login_required
def glass_create_material_request():
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    selected_ids = []
    for raw_id in request.form.getlist("measurement_ids"):
        try:
            selected_ids.append(int(raw_id))
        except (TypeError, ValueError):
            pass
    if not selected_ids:
        flash("Выберите хотя бы один стеклопакет", "warning")
        return redirect(url_for("main.glass_measurements", tab="ordered"))
    measurements = (
        GlassMeasurement.query.options(
            selectinload(GlassMeasurement.task).selectinload(Task.apartment),
            selectinload(GlassMeasurement.items),
            selectinload(GlassMeasurement.material_request_item).selectinload(MaterialRequestItem.request),
            selectinload(GlassMeasurement.material_writeoff),
        )
        .filter(GlassMeasurement.project_id == project.id, GlassMeasurement.id.in_(selected_ids))
        .all()
    )
    if len(measurements) != len(set(selected_ids)):
        flash("Часть выбранных стеклопакетов не найдена", "warning")
        return redirect(url_for("main.glass_measurements", tab="ordered"))
    if not _is_mobile_phone_request():
        measurements.sort(
            key=lambda measurement: (
                _task_apartment_sort_value_no_done(measurement.task),
                int(measurement.id or 0),
            )
        )
    already_requested = [
        measurement
        for measurement in measurements
        if measurement.material_request_item is not None
        and measurement.material_request_item.request is not None
    ]
    if already_requested:
        flash("Выбранные стеклопакеты уже внесены в заявку. Повторную заявку создать нельзя", "warning")
        return redirect(url_for("main.glass_measurements", tab="ordered"))
    without_size = [m for m in measurements if not _glass_item_rows(m)]
    if without_size:
        flash("У выбранных позиций должен быть указан хотя бы один размер", "warning")
        return redirect(url_for("main.glass_measurements", tab="ordered"))
    request_number = _next_measurement_request_number(project.id)
    material_request = MaterialRequest(
        project_id=project.id,
        author_id=current_user.id,
        request_date=date.today(),
        title=f"Заявка из замеров №{request_number}",
        comment=MEASUREMENT_REQUEST_COMMENT,
    )
    db.session.add(material_request)
    for measurement in measurements:
        task = measurement.task
        apt = task.apartment.label() if task and task.apartment else ""
        first_item_for_measurement = None
        writeoff = measurement.material_writeoff
        if writeoff is None:
            writeoff = MaterialWriteOff(project_id=project.id)
        else:
            writeoff.tasks.clear()
            writeoff.items.clear()
        writeoff.project_id = project.id
        writeoff.author_id = current_user.id
        writeoff.writeoff_date = date.today()
        writeoff.comment = f"{MEASUREMENT_WRITEOFF_COMMENT_PREFIX}: {material_request.title}"
        if task is not None:
            writeoff.tasks.append(task)
        for item_row in _glass_item_rows(measurement):
            title = str(item_row.get("title_label") or "").strip()
            item_name = f"{title} {apt}".strip()
            quantity = item_row.get("quantity") or 1
            request_item = MaterialRequestItem(
                name=item_name,
                quantity=quantity,
                unit="шт",
            )
            material_request.items.append(request_item)
            writeoff.items.append(MaterialWriteOffItem(
                name=item_name,
                quantity=quantity,
                unit="шт",
            ))
            if first_item_for_measurement is None:
                first_item_for_measurement = request_item
        if first_item_for_measurement is not None:
            measurement.material_request_item = first_item_for_measurement
            measurement.material_writeoff = writeoff
            db.session.add(writeoff)
    db.session.commit()
    flash("Заявка создана, материалы автоматически списаны по связанным замечаниям", "success")
    return redirect(url_for("main.material_request_detail", request_id=material_request.id))


@bp.route("/glass/delete", methods=["POST"])
@login_required
def glass_measurements_delete():
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    wants_json = _wants_json_response()
    project = selected_project()
    if project is None:
        if wants_json:
            return jsonify({"ok": False, "message": "Выберите объект"}), 400
        return redirect(url_for("main.objects"))
    scope = (request.form.get("scope") or "ordered").strip()
    if scope == "order":
        statuses = [GLASS_STATUS_MEASURE_NEEDED]
        redirect_tab = "order"
    else:
        statuses = [GLASS_STATUS_ORDERED, GLASS_STATUS_REPLACED]
        redirect_tab = "ordered"

    selected_ids = []
    for raw_id in request.form.getlist("measurement_ids"):
        try:
            selected_ids.append(int(raw_id))
        except (TypeError, ValueError):
            pass

    query = GlassMeasurement.query.filter(
        GlassMeasurement.project_id == project.id,
        GlassMeasurement.status.in_(statuses),
    )
    if request.form.get("delete_all") != "1":
        if not selected_ids:
            if wants_json:
                return jsonify({"ok": False, "message": "Выберите хотя бы одну позицию для удаления"}), 400
            flash("Выберите хотя бы одну позицию для удаления", "warning")
            return redirect(url_for("main.glass_measurements", tab=redirect_tab))
        query = query.filter(GlassMeasurement.id.in_(selected_ids))

    measurements = query.all()
    for measurement in measurements:
        _record_simple_deletion(
            "glass_measurement_delete",
            "glass_measurement",
            measurement,
            f"Стеклопакет #{measurement.id}",
            f"Удалена позиция стеклопакета: {measurement.size_label() or 'без размера'}.",
            project_id=project.id,
            extra={
                "task_id": measurement.task_id,
                "apartment_id": measurement.apartment_id,
                "items": [_snapshot_model(item) for item in measurement.items],
            },
        )
        db.session.delete(measurement)
    db.session.commit()
    message = f"Удалено позиций: {len(measurements)}"
    if wants_json:
        return jsonify({
            "ok": True,
            "message": message,
            "deleted_count": len(measurements),
            "scope": scope,
        })
    flash(message, "success")
    return redirect(url_for("main.glass_measurements", tab=redirect_tab))


# Старые ссылки на отдельную страницу заказа оставлены как безопасный редирект.
@bp.route("/glass/order", methods=["GET", "POST"])
@login_required
def glass_order():
    return redirect(url_for("main.glass_measurements", tab="ordered"))


@bp.route("/glass/task/new", methods=["POST"])
@login_required
def glass_manual_task_new():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)

    apartment_id = request.form.get("apartment_id", type=int)
    text = (request.form.get("description") or "").strip()
    apartment = db.session.get(Apartment, apartment_id) if apartment_id else None
    default_point = WorkPoint.query.filter_by(point_number="25").order_by(WorkPoint.id.asc()).first()
    if default_point is None:
        default_point = WorkPoint(point_number="25", short_name="Прочее", original_column_name="Прочее", source_sheet_name="manual", is_active=True)
        db.session.add(default_point)
        db.session.flush()

    if not apartment or apartment.project_id != project.id:
        return jsonify({"ok": False, "message": "Выберите квартиру / коммерцию"}), 400
    if not text:
        return jsonify({"ok": False, "message": "Введите описание работы"}), 400

    fragments = split_cell_remarks(text) or [text]
    seen_fragments: set[str] = set()
    for fragment in fragments:
        normalized_fragment = normalize_text(fragment)
        if not normalized_fragment:
            continue
        if normalized_fragment in seen_fragments:
            return jsonify({"ok": False, "message": "Такое замечание уже создано"}), 409
        seen_fragments.add(normalized_fragment)
        _, duplicate_task, _ = _find_existing_remark_duplicate_or_conflict(
            project=project,
            apartment=apartment,
            point_number=default_point.point_number,
            text=fragment,
        )
        if duplicate_task is not None:
            return jsonify({"ok": False, "message": "Такое замечание уже создано"}), 409

    try:
        tasks = _create_manual_remark_tasks(
            project=project,
            apartment=apartment,
            point_number=default_point.point_number,
            text=text,
            source_sheet_name="manual_glass",
            action="manual_glass_created",
            work_point=default_point,
        )
        for task in tasks:
            measurement = _get_or_create_glass_measurement(task, status=GLASS_STATUS_NONE)
            measurement.status = GLASS_STATUS_NONE
            if not measurement.apartment_id:
                measurement.apartment_id = apartment.id
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "message": "Такое замечание уже создано"}), 409
    task = tasks[0]
    return jsonify({
        "ok": True,
        "message": (
            "Замечание добавлено"
            if len(tasks) == 1
            else f"Добавлено отдельных замечаний: {len(tasks)}"
        ),
        "reload_required": len(tasks) > 1,
        "task_id": task.id,
        "apartment_label": apartment.label() if apartment else "—",
        "description": task.description or task.source_cell_value or "",
        "status_label": task.status_label(),
        "status_class": task.status_class(),
        "task_url": url_for("main.task_detail", task_id=task.id),
    })


@bp.route("/materials")
@login_required
def materials():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))

    active_tab = request.args.get("tab", "balance")
    allowed_tabs = {"balance", "requests", "writeoff", "history", "task"}
    if active_tab not in allowed_tabs:
        active_tab = "balance"

    material_requests = (
        MaterialRequest.query.options(selectinload(MaterialRequest.items), selectinload(MaterialRequest.author))
        .filter(MaterialRequest.project_id == project.id)
        .order_by(MaterialRequest.request_date.desc(), MaterialRequest.id.desc())
        .all()
    )
    balance_rows = _material_balance_rows(project.id)
    balance_options = _balance_options(project.id)
    writeoffs = (
        MaterialWriteOff.query.options(
            selectinload(MaterialWriteOff.items),
            selectinload(MaterialWriteOff.tasks).selectinload(Task.apartment),
            selectinload(MaterialWriteOff.tasks).selectinload(Task.work_point),
        )
        .filter(MaterialWriteOff.project_id == project.id)
        .order_by(MaterialWriteOff.writeoff_date.desc(), MaterialWriteOff.id.desc())
        .all()
    )
    writeoffs.sort(key=_writeoff_sort_value)
    writeoff_tasks = _material_task_options(project.id, request.args) if active_tab == "writeoff" else []
    low_stock_count = sum(1 for row in balance_rows if 0 < float(row.get("balance") or 0) <= 5)
    material_requests_total = len(material_requests)
    writeoffs_total = len(writeoffs)
    materials_pagination = None
    materials_page = max(request.args.get("page", 1, type=int) or 1, 1)
    materials_user_agent = (request.headers.get("User-Agent") or "").lower()
    is_desktop_materials_request = not any(marker in materials_user_agent for marker in ("ipad", "tablet", "android", "mobile"))

    def paginate_rows(rows):
        total = len(rows)
        per_page = 20
        pages = max((total + per_page - 1) // per_page, 1)
        page = min(materials_page, pages)
        start = (page - 1) * per_page
        return rows[start:start + per_page], SimpleNamespace(
            page=page,
            pages=pages,
            total=total,
            has_prev=page > 1,
            has_next=page < pages,
            prev_num=page - 1,
            next_num=page + 1,
        )

    if is_desktop_materials_request and active_tab == "balance":
        balance_rows, materials_pagination = paginate_rows(balance_rows)
    elif is_desktop_materials_request and active_tab == "requests":
        material_requests, materials_pagination = paginate_rows(material_requests)
    elif is_desktop_materials_request and active_tab == "writeoff":
        writeoff_tasks, materials_pagination = paginate_rows(writeoff_tasks)
    elif is_desktop_materials_request and active_tab == "history":
        writeoffs, materials_pagination = paginate_rows(writeoffs)
        writeoffs = [_material_writeoff_history_view(writeoff) for writeoff in writeoffs]
    elif active_tab == "history":
        writeoffs = [_material_writeoff_history_view(writeoff) for writeoff in writeoffs]

    materials_page_args = request.args.to_dict(flat=True)
    materials_page_args["tab"] = active_tab
    materials_page_args.pop("page", None)
    return render_template(
        "materials.html",
        project=project,
        active_tab=active_tab,
        material_requests=material_requests,
        material_requests_total=material_requests_total,
        balance_rows=balance_rows,
        balance_options=balance_options,
        writeoffs=writeoffs,
        writeoffs_total=writeoffs_total,
        writeoff_tasks=writeoff_tasks,
        material_writeoff_premise_text=_material_writeoff_premise_text,
        material_writeoff_remark_lines=_material_writeoff_remark_lines,
        low_stock_count=low_stock_count,
        materials_pagination=materials_pagination,
        materials_page_args=materials_page_args,
        can_edit_materials=_can_edit_materials(),
        args=request.args,
        today=date.today(),
    )


@bp.route("/materials/balance/delete", methods=["POST"])
@login_required
def material_balance_delete():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)

    selected_keys = []
    if request.form.get("delete_all") == "1":
        selected_keys = [str(row.get("key") or "") for row in _material_balance_rows(project.id)]
    else:
        selected_keys = [str(value or "").strip() for value in request.form.getlist("material_keys") if str(value or "").strip()]

    selected_pairs = {_normalize_material_identity(*parsed) for parsed in (_split_material_key(value) for value in selected_keys) if parsed}
    if not selected_pairs:
        flash("Выберите хотя бы одну позицию баланса", "warning")
        return redirect(url_for("main.materials", tab="balance"))

    request_items = (
        MaterialRequestItem.query.join(MaterialRequest)
        .filter(MaterialRequest.project_id == project.id)
        .all()
    )
    writeoff_items = (
        MaterialWriteOffItem.query.join(MaterialWriteOff)
        .filter(MaterialWriteOff.project_id == project.id)
        .all()
    )

    removed_items = 0
    touched_requests: set[MaterialRequest] = set()
    touched_writeoffs: set[MaterialWriteOff] = set()
    measurement_request_groups: dict[int, list[dict[str, object]]] = {}
    deleted_request_item_ids: set[int] = set()
    writeoff_ids_deleted_by_measurement_sync: set[int] = set()
    deleted_request_item_snapshots: list[dict] = []
    deleted_writeoff_item_snapshots: list[dict] = []

    for item in request_items:
        if _normalize_material_identity(item.name, item.unit) not in selected_pairs:
            continue
        material_request = item.request
        if (
            material_request is not None
            and material_request.id not in measurement_request_groups
            and _is_measurement_material_request(material_request)
        ):
            measurement_request_groups[material_request.id] = _measurement_request_groups(list(material_request.items))
        GlassMeasurement.query.filter(GlassMeasurement.material_request_item_id == item.id).update(
            {"material_request_item_id": None},
            synchronize_session=False,
        )
        touched_requests.add(material_request)
        if item.id:
            deleted_request_item_ids.add(item.id)
        deleted_request_item_snapshots.append(_snapshot_model(item))
        db.session.delete(item)
        removed_items += 1

    for item in writeoff_items:
        if _normalize_material_identity(item.name, item.unit) not in selected_pairs:
            continue
        touched_writeoffs.add(item.writeoff)
        deleted_writeoff_item_snapshots.append(_snapshot_model(item))
        db.session.delete(item)
        removed_items += 1

    for material_request in list(touched_requests):
        groups = measurement_request_groups.get(material_request.id)
        if not groups:
            continue
        surviving_items = {
            item.id: item
            for item in material_request.items
            if item.id and item.id not in deleted_request_item_ids
        }
        for group in groups:
            group_item_ids = {int(item_id) for item_id in group.get("item_ids") or []}
            if group_item_ids.intersection(surviving_items):
                continue
            measurement = group.get("measurement")
            writeoff = getattr(measurement, "material_writeoff", None)
            if writeoff is not None and writeoff.id:
                writeoff_ids_deleted_by_measurement_sync.add(writeoff.id)
        _sync_measurement_writeoffs_from_request_groups(material_request, groups, surviving_items)

    db.session.flush()
    for material_request in list(touched_requests):
        if material_request is None:
            continue
        db.session.expire(material_request, ["items"])
        if not material_request.items:
            _record_simple_deletion(
                "material_request_delete_empty_after_balance",
                "material_request",
                material_request,
                material_request.title or f"Заявка #{material_request.id}",
                "Заявка удалена автоматически после удаления всех строк баланса.",
                project_id=project.id,
                extra={"items": [_snapshot_model(item) for item in material_request.items]},
            )
            db.session.delete(material_request)
    for writeoff in list(touched_writeoffs):
        if writeoff is not None and writeoff.id in writeoff_ids_deleted_by_measurement_sync:
            continue
        if writeoff is not None and not writeoff.items:
            measurement_ids = _measurement_ids_for_writeoff(writeoff.id)
            _record_simple_deletion(
                "material_writeoff_delete_empty_after_balance",
                "material_writeoff",
                writeoff,
                f"Списание #{writeoff.id}",
                "Списание удалено автоматически после удаления всех строк баланса.",
                project_id=project.id,
                extra={
                    "items": [_snapshot_model(item) for item in writeoff.items],
                    "task_ids": [task.id for task in writeoff.tasks],
                    "measurement_ids": measurement_ids,
                },
            )
            _unlink_measurements_from_writeoff(writeoff.id)
            writeoff.tasks.clear()
            db.session.delete(writeoff)

    _record_deletion_action(
        "material_balance_delete",
        "material_balance",
        None,
        "Удаление материалов из баланса",
        f"Удалены материалы из баланса: {len(selected_pairs)} поз.; затронуто строк: {removed_items}.",
        {
            "selected_pairs": sorted([{"name": name, "unit": unit} for name, unit in selected_pairs], key=lambda row: (row["name"], row["unit"])),
            "removed_items": removed_items,
            "request_items": deleted_request_item_snapshots,
            "writeoff_items": deleted_writeoff_item_snapshots,
        },
        project_id=project.id,
    )
    db.session.commit()
    flash(f"Удалено позиций баланса: {len(selected_pairs)}. Затронуто строк материалов: {removed_items}", "success")
    return redirect(url_for("main.materials", tab="balance"))


@bp.route("/materials/request/<int:request_id>")
@login_required
def material_request_detail(request_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    material_request = (
        MaterialRequest.query.options(selectinload(MaterialRequest.items), selectinload(MaterialRequest.author))
        .filter(MaterialRequest.id == request_id, MaterialRequest.project_id == project.id)
        .first()
    ) or abort(404)
    return _render_material_request_detail(project, material_request)


@bp.route("/materials/request/<int:request_id>/rename", methods=["POST"])
@login_required
def material_request_rename(request_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    material_request = (
        MaterialRequest.query.filter(MaterialRequest.id == request_id, MaterialRequest.project_id == project.id).first()
        or abort(404)
    )
    title = (request.form.get("title") or "").strip()
    if not title:
        flash("Название заявки не может быть пустым", "warning")
        return redirect(request.referrer or url_for("main.materials", tab="requests"))
    material_request.title = title
    db.session.commit()
    flash("Название заявки обновлено", "success")
    return redirect(request.referrer or url_for("main.materials", tab="requests"))


@bp.route("/materials/request/<int:request_id>/update", methods=["POST"])
@login_required
def material_request_update(request_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    material_request = (
        MaterialRequest.query.options(selectinload(MaterialRequest.items), selectinload(MaterialRequest.author))
        .filter(MaterialRequest.id == request_id, MaterialRequest.project_id == project.id)
        .first()
        or abort(404)
    )
    title = (request.form.get("title") or "").strip()
    request_date_value = request.form.get("request_date") or ""
    request_date = parse_date(request_date_value)

    def render_edit_error(message: str):
        edit_rows = _material_request_edit_draft_from_form()
        flash(message, "danger")
        return _render_material_request_detail(
            project,
            material_request,
            edit_mode=True,
            edit_rows=edit_rows,
            edit_title=request.form.get("title") or "",
            edit_request_date=request_date_value,
            edit_title_invalid=not title,
            edit_request_date_invalid=request_date is None,
            edit_error=message,
            status=422,
        )

    if not title:
        return render_edit_error("Название заявки не может быть пустым")
    if request_date is None:
        return render_edit_error("Введите корректную дату заявки")
    try:
        rows = _read_material_rows_from_form(limit=None)
    except ValueError as exc:
        return render_edit_error(str(exc))
    if not rows:
        return render_edit_error("Добавьте хотя бы одну позицию материала")
    old_items = list(material_request.items)
    old_item_ids_set = {item.id for item in old_items if item.id}
    measurement_request_groups = _measurement_request_groups(old_items) if _is_measurement_material_request(material_request) else []
    measurement_group_by_old_item_id = {
        int(item_id): group
        for group in measurement_request_groups
        for item_id in group.get("item_ids") or []
    }
    old_item_ids = [item.id for item in old_items if item.id]
    linked_measurements = (
        GlassMeasurement.query.filter(GlassMeasurement.material_request_item_id.in_(old_item_ids)).all()
        if old_item_ids
        else []
    )
    linked_by_old_item_id = {measurement.material_request_item_id: measurement for measurement in linked_measurements}
    for measurement in linked_measurements:
        measurement.material_request_item = None
    material_request.title = title
    material_request.request_date = request_date
    material_request.comment = (request.form.get("comment") or material_request.comment or "").strip() or None
    material_request.items.clear()
    new_items_by_old_id: dict[int, MaterialRequestItem] = {}
    active_measurement_group: dict[str, object] | None = None
    for row in rows:
        new_item = MaterialRequestItem(name=str(row["name"]), quantity=float(row["quantity"]), unit=str(row["unit"]))
        material_request.items.append(new_item)
        source_item_id = row.get("source_item_id")
        if isinstance(source_item_id, int) and source_item_id in old_item_ids_set:
            active_measurement_group = measurement_group_by_old_item_id.get(source_item_id)
            new_items_by_old_id[source_item_id] = new_item
            linked_measurement = linked_by_old_item_id.get(source_item_id)
            if linked_measurement is not None:
                linked_measurement.material_request_item = new_item
        if active_measurement_group is not None:
            active_measurement_group.setdefault("new_items", []).append(new_item)
    if _is_measurement_material_request(material_request):
        _sync_measurement_writeoffs_from_request_groups(material_request, measurement_request_groups, new_items_by_old_id)
    db.session.commit()
    flash("Заявка обновлена", "success")
    return redirect(url_for("main.material_request_detail", request_id=request_id))


@bp.route("/materials/request/<int:request_id>/delete", methods=["POST"])
@login_required
def material_request_delete(request_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    material_request = (
        MaterialRequest.query.options(selectinload(MaterialRequest.items))
        .filter(MaterialRequest.id == request_id, MaterialRequest.project_id == project.id)
        .first()
        or abort(404)
    )
    deleted_writeoff_ids: list[int] = []
    if _is_measurement_material_request(material_request):
        deleted_writeoff_ids = _delete_measurement_request_writeoffs(material_request)
    item_ids = [item.id for item in material_request.items]
    if item_ids:
        GlassMeasurement.query.filter(GlassMeasurement.material_request_item_id.in_(item_ids)).update(
            {"material_request_item_id": None},
            synchronize_session=False,
        )
    _record_simple_deletion(
        "material_request_delete",
        "material_request",
        material_request,
        material_request.title or f"Заявка #{material_request.id}",
        f"Удалена заявка на материалы: {material_request.title or material_request.id}.",
        project_id=project.id,
        extra={
            "items": [_snapshot_model(item) for item in material_request.items],
            "deleted_writeoff_ids": deleted_writeoff_ids,
        },
    )
    db.session.delete(material_request)
    db.session.commit()
    flash("Заявка удалена", "success")
    return redirect(url_for("main.materials", tab="requests"))


@bp.route("/materials/requests/delete", methods=["POST"])
@login_required
def material_requests_bulk_delete():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)

    selected_ids = []
    for raw_id in request.form.getlist("request_ids"):
        try:
            selected_ids.append(int(raw_id))
        except (TypeError, ValueError):
            pass

    query = MaterialRequest.query.options(selectinload(MaterialRequest.items)).filter(MaterialRequest.project_id == project.id)
    if request.form.get("delete_all") != "1":
        if not selected_ids:
            flash("Выберите хотя бы одну заявку", "warning")
            return redirect(url_for("main.materials", tab="requests"))
        query = query.filter(MaterialRequest.id.in_(selected_ids))

    requests_to_delete = query.all()
    deleted_writeoffs_by_request: dict[int, list[int]] = {}
    for material_request in requests_to_delete:
        if _is_measurement_material_request(material_request):
            deleted_writeoffs_by_request[material_request.id] = _delete_measurement_request_writeoffs(material_request)
    item_ids = [item.id for material_request in requests_to_delete for item in material_request.items if item.id]
    if item_ids:
        GlassMeasurement.query.filter(GlassMeasurement.material_request_item_id.in_(item_ids)).update(
            {"material_request_item_id": None},
            synchronize_session=False,
        )
    for material_request in requests_to_delete:
        _record_simple_deletion(
            "material_request_delete",
            "material_request",
            material_request,
            material_request.title or f"Заявка #{material_request.id}",
            f"Удалена заявка на материалы: {material_request.title or material_request.id}.",
            project_id=project.id,
            extra={
                "items": [_snapshot_model(item) for item in material_request.items],
                "deleted_writeoff_ids": deleted_writeoffs_by_request.get(material_request.id, []),
            },
        )
        db.session.delete(material_request)
    db.session.commit()
    flash(f"Удалено заявок: {len(requests_to_delete)}", "success")
    return redirect(url_for("main.materials", tab="requests"))


@bp.route("/materials/request/<int:request_id>/export")
@login_required
def material_request_export(request_id: int):
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    material_request = (
        MaterialRequest.query.options(selectinload(MaterialRequest.items))
        .filter(MaterialRequest.id == request_id, MaterialRequest.project_id == project.id)
        .first()
        or abort(404)
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Заявка"
    ws.append(["Дата", "№ квартиры", "Наименование", "Количество", "Ед. измерения"])
    request_title = material_request.title or material_request.comment or f"Заявка №{material_request.id}"
    material_request_rows = _material_request_display_rows(material_request)
    for row in material_request_rows:
        item = row["item"]
        ws.append([
            material_request.request_date.strftime("%d.%m.%Y") if material_request.request_date else "",
            row["apartment_number"],
            row["display_name"],
            fmt_quantity(item.quantity),
            item.unit,
        ])
    if not material_request_rows:
        ws.append([material_request.request_date.strftime("%d.%m.%Y") if material_request.request_date else "", "", "", "", ""])
    _style_excel_header(ws)
    filename = f"{project.name}_{request_title}_{date.today().strftime('%Y-%m-%d')}.xlsx".replace("/", "-")
    return _make_excel_response(wb, filename)


@bp.route("/materials/write-off/<int:writeoff_id>/edit", methods=["GET", "POST"])
@login_required
def material_writeoff_edit(writeoff_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    writeoff = (
        MaterialWriteOff.query.options(selectinload(MaterialWriteOff.items), selectinload(MaterialWriteOff.tasks).selectinload(Task.apartment))
        .filter(MaterialWriteOff.id == writeoff_id, MaterialWriteOff.project_id == project.id)
        .first()
        or abort(404)
    )
    if request.method == "POST":
        writeoff_date = parse_date(request.form.get("writeoff_date"))
        if writeoff_date is None:
            flash("Введите корректную дату списания", "warning")
            return redirect(url_for("main.material_writeoff_edit", writeoff_id=writeoff.id))
        try:
            rows = _read_material_rows_from_form(limit=20)
        except ValueError as exc:
            flash(str(exc), "danger")
            rows = []
        if not rows:
            flash("Добавьте хотя бы одну позицию материала", "warning")
            return redirect(url_for("main.material_writeoff_edit", writeoff_id=writeoff.id))
        writeoff.writeoff_date = writeoff_date
        writeoff.items.clear()
        for row in rows:
            writeoff.items.append(MaterialWriteOffItem(name=str(row["name"]), quantity=float(row["quantity"]), unit=str(row["unit"])))
        db.session.commit()
        flash("Списание обновлено", "success")
        return redirect(url_for("main.materials", tab="history"))
    return render_template("material_writeoff_edit.html", project=project, writeoff=writeoff, max_rows=max(10, len(writeoff.items) + 3))


@bp.route("/materials/write-off/<int:writeoff_id>/delete", methods=["POST"])
@login_required
def material_writeoff_delete(writeoff_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    writeoff = MaterialWriteOff.query.filter(MaterialWriteOff.id == writeoff_id, MaterialWriteOff.project_id == project.id).first() or abort(404)
    measurement_ids = _measurement_ids_for_writeoff(writeoff.id)
    _record_simple_deletion(
        "material_writeoff_delete",
        "material_writeoff",
        writeoff,
        f"Списание #{writeoff.id}",
        f"Удалено списание материалов от {writeoff.writeoff_date.strftime('%d.%m.%Y') if writeoff.writeoff_date else 'без даты'}.",
        project_id=project.id,
        extra={
            "items": [_snapshot_model(item) for item in writeoff.items],
            "task_ids": [task.id for task in writeoff.tasks],
            "measurement_ids": measurement_ids,
        },
    )
    _unlink_measurements_from_writeoff(writeoff.id)
    writeoff.tasks.clear()
    db.session.delete(writeoff)
    db.session.commit()
    flash("Списание удалено", "success")
    return redirect(url_for("main.materials", tab="history"))


@bp.route("/materials/write-offs/delete", methods=["POST"])
@login_required
def material_writeoffs_bulk_delete():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)

    selected_ids = []
    for raw_id in request.form.getlist("writeoff_ids"):
        try:
            selected_ids.append(int(raw_id))
        except (TypeError, ValueError):
            pass

    query = MaterialWriteOff.query.filter(MaterialWriteOff.project_id == project.id)
    if request.form.get("delete_all") != "1":
        if not selected_ids:
            flash("Выберите хотя бы одно списание", "warning")
            return redirect(url_for("main.materials", tab="history"))
        query = query.filter(MaterialWriteOff.id.in_(selected_ids))

    writeoffs_to_delete = query.all()
    for writeoff in writeoffs_to_delete:
        measurement_ids = _measurement_ids_for_writeoff(writeoff.id)
        _record_simple_deletion(
            "material_writeoff_delete",
            "material_writeoff",
            writeoff,
            f"Списание #{writeoff.id}",
            f"Удалено списание материалов от {writeoff.writeoff_date.strftime('%d.%m.%Y') if writeoff.writeoff_date else 'без даты'}.",
            project_id=project.id,
            extra={
                "items": [_snapshot_model(item) for item in writeoff.items],
                "task_ids": [task.id for task in writeoff.tasks],
                "measurement_ids": measurement_ids,
            },
        )
        _unlink_measurements_from_writeoff(writeoff.id)
        writeoff.tasks.clear()
        db.session.delete(writeoff)
    db.session.commit()
    flash(f"Удалено списаний: {len(writeoffs_to_delete)}", "success")
    return redirect(url_for("main.materials", tab="history"))


def _make_excel_response(workbook: Workbook, download_name: str):
    _style_excel_workbook_for_download(workbook)
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name=download_name,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _style_excel_workbook_for_download(workbook: Workbook) -> None:
    for ws in workbook.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell, MergedCell):
                    continue
                alignment = copy(cell.alignment)
                alignment.wrap_text = True
                if not alignment.vertical:
                    alignment.vertical = "top"
                cell.alignment = alignment
                cell.border = EXCEL_DOWNLOAD_BORDER
        if ws.max_row >= 1 and ws.max_column >= 1:
            ws.auto_filter.ref = ws.dimensions
            auto_adjust_row_heights(ws, min_row=2)


def _style_excel_header(ws):
    fill = PatternFill(fill_type="solid", start_color=EXCEL_HEADER_FILL_COLOR, end_color=EXCEL_HEADER_FILL_COLOR)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="111827")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = EXCEL_DOWNLOAD_BORDER
    ws.freeze_panes = "A2"
    for column_cells in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in column_cells)
        ws.column_dimensions[get_column_letter(column_cells[0].column)].width = min(max(max_len + 3, 14), 60)


@bp.route("/materials/expense/export")
@login_required
def material_expense_export():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    writeoffs = (
        MaterialWriteOff.query.options(
            selectinload(MaterialWriteOff.items),
            selectinload(MaterialWriteOff.tasks).selectinload(Task.apartment),
            selectinload(MaterialWriteOff.tasks).selectinload(Task.work_point),
        )
        .filter(MaterialWriteOff.project_id == project.id)
        .order_by(MaterialWriteOff.writeoff_date.desc(), MaterialWriteOff.id.desc())
        .all()
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Расход материала"
    ws.append(["Дата", "№", "Перечень замечаний", "Потраченный материал"])
    for writeoff in writeoffs:
        material_lines = [f"{display_material_name(item.name)} — {fmt_quantity(item.quantity)} {item.unit}" for item in writeoff.items]
        tasks = list(writeoff.tasks)
        manual_lines = _material_writeoff_remark_lines(writeoff) if not tasks else []
        if not tasks:
            tasks = [None]
        start_row = ws.max_row + 1
        for index, task in enumerate(tasks):
            premise = _excel_premise_label(task.apartment) if task and task.apartment else ""
            if not premise and not task:
                premise = _material_writeoff_premise_text(writeoff)
            remark = (task.description or task.source_cell_value or "").strip() if task else ""
            if not remark and not task and manual_lines:
                remark = manual_lines[index] if index < len(manual_lines) else manual_lines[0]
            ws.append([
                writeoff.writeoff_date.strftime("%d.%m.%Y") if writeoff.writeoff_date else "",
                premise or "—",
                remark,
                "\n".join(material_lines),
            ])
        end_row = ws.max_row
        if end_row > start_row:
            ws.merge_cells(start_row=start_row, start_column=4, end_row=end_row, end_column=4)
    _style_excel_header(ws)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    filename = f"{project.name}_расход_материала_{date.today().strftime('%Y-%m-%d')}.xlsx"
    return _make_excel_response(wb, filename)


@bp.route("/materials/request/new", methods=["GET", "POST"])
@login_required
def material_request_new():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)

    form_state = {
        "title": "",
        "request_date": date.today().isoformat(),
        "rows": [{"name": "", "quantity": "", "unit": ""}],
    }
    invalid_fields: dict[int, set[str]] = {}

    if request.method == "POST":
        posted_names = request.form.getlist("name[]")[:10]
        posted_quantities = request.form.getlist("quantity[]")[:10]
        posted_units = request.form.getlist("unit[]")[:10]
        posted_row_count = max(1, len(posted_names), len(posted_quantities), len(posted_units))
        form_state = {
            "title": request.form.get("title", ""),
            "request_date": request.form.get("request_date", "") or date.today().isoformat(),
            "rows": [
                {
                    "name": posted_names[index] if index < len(posted_names) else "",
                    "quantity": posted_quantities[index] if index < len(posted_quantities) else "",
                    "unit": posted_units[index] if index < len(posted_units) else "",
                }
                for index in range(posted_row_count)
            ],
        }
        active_row_indexes = [
            index
            for index, row in enumerate(form_state["rows"])
            if any(str(row[key]).strip() for key in ("name", "quantity", "unit"))
        ]
        indexes_to_validate = active_row_indexes or [0]
        for index in indexes_to_validate:
            row = form_state["rows"][index]
            missing = set()
            if not str(row["name"]).strip():
                missing.add("name")
            if _parse_quantity(row["quantity"]) is None:
                missing.add("quantity")
            if not str(row["unit"]).strip():
                missing.add("unit")
            if missing:
                invalid_fields[index] = missing

        try:
            rows = _read_material_rows_from_form(limit=10)
        except ValueError as exc:
            flash(str(exc), "danger")
            rows = []
        if invalid_fields:
            rows = []
        elif not rows:
            invalid_fields[0] = {"name", "quantity", "unit"}
            flash("Добавьте хотя бы одну позицию материала", "warning")
        else:
            request_date = parse_date(request.form.get("request_date")) or date.today()
            material_request = MaterialRequest(project_id=project.id, author_id=current_user.id, request_date=request_date, title=(request.form.get("title") or "").strip() or None)
            for row in rows:
                material_request.items.append(
                    MaterialRequestItem(
                        name=str(row["name"]),
                        quantity=float(row["quantity"]),
                        unit=str(row["unit"]),
                    )
                )
            db.session.add(material_request)
            db.session.commit()
            flash("Заявка на материал добавлена", "success")
            return redirect(url_for("main.materials", tab="requests"))

    return render_template(
        "material_request_form.html",
        project=project,
        max_rows=10,
        today=date.today(),
        form_state=form_state,
        invalid_fields=invalid_fields,
    )


@bp.route("/materials/write-off", methods=["GET", "POST"])
@login_required
def material_writeoff_new():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)
    wants_json = _wants_json_response()
    if request.method == "GET":
        redirect_args = request.args.to_dict()
        redirect_args["tab"] = "writeoff"
        return redirect(url_for("main.materials", **redirect_args))

    if request.method == "POST":
        selected_task_ids = []
        for raw_id in request.form.getlist("task_ids"):
            try:
                selected_task_ids.append(int(raw_id))
            except (TypeError, ValueError):
                pass
        selected_tasks = (
            Task.query.options(selectinload(Task.apartment), selectinload(Task.work_point))
            .filter(Task.project_id == project.id, Task.id.in_(selected_task_ids or [-1]))
            .with_for_update()
            .all()
        )
        order_map = {task_id: index for index, task_id in enumerate(selected_task_ids)}
        selected_tasks.sort(key=lambda task: order_map.get(task.id, 10**9))
        already_written_off_ids = {
            task_id
            for (task_id,) in (
                db.session.query(material_writeoff_tasks.c.task_id)
                .filter(material_writeoff_tasks.c.task_id.in_([task.id for task in selected_tasks] or [-1]))
                .all()
            )
        }
        if already_written_off_ids:
            db.session.rollback()
            message = "Одно или несколько выбранных замечаний уже есть в истории списаний. Повторное списание отменено."
            if wants_json:
                return jsonify({"ok": False, "message": message}), 409
            flash(message, "warning")
            return redirect(url_for("main.materials", tab="writeoff"))
        try:
            rows = _read_balance_writeoff_rows(project.id)
        except ValueError as exc:
            db.session.rollback()
            if wants_json:
                return jsonify({"ok": False, "message": str(exc), "field": "quantity"}), 400
            flash(str(exc), "danger")
            return redirect(url_for("main.materials", tab="writeoff"))
        if not selected_tasks:
            db.session.rollback()
            message = "Выберите одно или несколько замечаний"
            if wants_json:
                return jsonify({"ok": False, "message": message, "field": "task_ids"}), 400
            flash(message, "warning")
            return redirect(url_for("main.materials", tab="writeoff"))
        else:
            writeoff_date = parse_date(request.form.get("writeoff_date")) or date.today()
            if request.form.get("action") == "distribute":
                for row in rows:
                    allocations = _distribute_material_quantity(selected_tasks, float(row["quantity"]))
                    for task in selected_tasks:
                        quantity = allocations.get(task.id)
                        if not quantity:
                            continue
                        writeoff = MaterialWriteOff(project_id=project.id, author_id=current_user.id, writeoff_date=writeoff_date, comment="auto_distributed")
                        writeoff.tasks = [task]
                        writeoff.items.append(
                            MaterialWriteOffItem(
                                name=str(row["name"]),
                                quantity=float(quantity),
                                unit=str(row["unit"]),
                            )
                        )
                        db.session.add(writeoff)
                db.session.commit()
                if False:
                    message = f"Отправлено в синхронизацию: {conflict_count}"
                    if created_count:
                        message += f". Добавлено новых замечаний: {created_count}"
                    if duplicate_count:
                        message += f". Уже были в базе: {duplicate_count}"
                    flash(message, "warning")
                    return _redirect_after_sync_conflict()
                message = f"Материал распределён между замечаниями: {len(selected_tasks)}"
                redirect_url = url_for("main.materials", tab="history")
                if wants_json:
                    return jsonify({"ok": True, "message": message, "redirect_url": redirect_url})
                flash(message, "success")
                return redirect(redirect_url)
            writeoff = MaterialWriteOff(project_id=project.id, author_id=current_user.id, writeoff_date=writeoff_date, comment=None)
            writeoff.tasks = selected_tasks
            for row in rows:
                writeoff.items.append(
                    MaterialWriteOffItem(
                        name=str(row["name"]),
                        quantity=float(row["quantity"]),
                        unit=str(row["unit"]),
                    )
                )
            db.session.add(writeoff)
            db.session.commit()
            message = "Материал списан на выбранные замечания"
            redirect_url = url_for("main.materials", tab="history")
            if wants_json:
                return jsonify({"ok": True, "message": message, "redirect_url": redirect_url})
            flash(message, "success")
            return redirect(redirect_url)

    return redirect(url_for("main.materials", tab="writeoff"))


@bp.route("/materials/writeoff/submit", methods=["POST"])
@login_required
def material_writeoff_submit():
    """Stable JSON target for the desktop write-off form.

    Keep the legacy URL for direct navigation and old clients, while the
    desktop AJAX form posts to a dedicated endpoint that cannot be confused
    with the GET redirect route by a proxy or an outdated partial document.
    """
    return material_writeoff_new()


def _project_apartment_options(project_id: int) -> list[Apartment]:
    grouped: dict[str, list[Apartment]] = {}
    for apartment in Apartment.query.filter(Apartment.project_id == project_id).all():
        if _is_visible_apartment_row(apartment):
            grouped.setdefault(_apartment_group_key(apartment), []).append(apartment)
    apartments = [_pick_apartment_representative(group) for group in grouped.values()]
    return sorted(apartments, key=_apartment_sort_value)


def _project_work_point_options() -> list[WorkPoint]:
    return (
        WorkPoint.query.filter(WorkPoint.point_number.in_(CONTRACTOR_POINT_LABELS.keys()))
        .order_by(WorkPoint.point_number.asc())
        .all()
    )


def _remark_point_options(min_number: int = 1) -> list[dict[str, str]]:
    options = []
    for number, label in CONTRACTOR_POINT_LABELS.items():
        if str(number).isdigit() and int(number) < min_number:
            continue
        from app.work_points import display_point_number
        options.append({"number": number, "display_number": display_point_number(number), "label": label})
    return options


def _resolve_remark_work_point(point_number: str) -> WorkPoint | None:
    if point_number in CONTRACTOR_POINT_LABELS:
        return _get_or_create_manual_work_point(point_number)
    return None


def _get_or_create_manual_work_point(point_number: str | None = None) -> WorkPoint:
    number = str(point_number or "25").strip() or "25"
    label = CONTRACTOR_POINT_LABELS.get(number, "Прочее")
    point = WorkPoint.query.filter_by(point_number=number).order_by(WorkPoint.id.asc()).first()
    if point is None:
        point = WorkPoint(
            point_number=number,
            short_name=label,
            original_column_name=label,
            source_sheet_name="manual",
            is_active=True,
        )
        db.session.add(point)
        db.session.flush()
    else:
        point.short_name = label
        point.original_column_name = label
    return point


def _apartment_group_for_project(apartment: Apartment, project_id: int) -> list[Apartment]:
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project_id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    return group or [apartment]


def _apply_inspection_date_to_group(apartments: list[Apartment], inspection_date: date | None) -> bool:
    if not inspection_date or not apartments:
        return False
    existing_dates = {
        value.date() if isinstance(value, datetime) else value
        for item in apartments
        for value in (
            _apartment_inspection_values(item)
            + ([] if item.first_inspection_present else _inspection_dates_from_backup(item.inspection_note))
        )
    }
    if inspection_date in existing_dates:
        for item in apartments:
            item.first_inspection_present = True
        return False
    if len(existing_dates) >= MAX_APARTMENT_INSPECTIONS:
        return False
    changed = False
    for item in apartments:
        changed = _add_apartment_inspection_date(item, inspection_date) or changed
    return changed


def _complete_previous_po_tasks_for_apartment_group(
    *,
    project: Project,
    apartment: Apartment,
    exclude_task_ids: set[int] | None = None,
) -> int:
    excluded_ids = {int(task_id) for task_id in (exclude_task_ids or set()) if task_id}
    apartment_ids = [item.id for item in _apartment_group_for_project(apartment, project.id) if item.id]
    if not apartment_ids:
        apartment_ids = [apartment.id]
    tasks_query = (
        Task.query.filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(apartment_ids),
            Task.is_archived.is_(False),
            Task.status.notin_(list(DONE_STATUSES)),
        )
    )
    if excluded_ids:
        tasks_query = tasks_query.filter(Task.id.notin_(excluded_ids))
    tasks = tasks_query.all()
    for task in tasks:
        change_task_status(task, STATUS_DONE, user_id=current_user.id, commit=False)
    return len(tasks)


def _open_remark_count_for_apartment_group(*, project: Project, apartment: Apartment) -> int:
    apartment_ids = [item.id for item in _apartment_group_for_project(apartment, project.id) if item.id]
    if not apartment_ids:
        apartment_ids = [apartment.id]
    return (
        Task.query.filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(apartment_ids),
            Task.is_archived.is_(False),
            Task.status.notin_(list(DONE_STATUSES)),
        )
        .count()
    )


def _open_concession_candidate_tasks(*, project: Project, apartment: Apartment) -> list[Task]:
    apartment_ids = [item.id for item in _apartment_group_for_project(apartment, project.id) if item.id]
    if not apartment_ids:
        apartment_ids = [apartment.id]
    return (
        Task.query.join(WorkPoint, Task.work_point_id == WorkPoint.id)
        .filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(apartment_ids),
            Task.is_archived.is_(False),
            WorkPoint.point_number != "26",
        )
        .order_by(
            cast(WorkPoint.point_number, Integer).asc(),
            Task.created_at.asc(),
            Task.id.asc(),
        )
        .all()
    )


def _project_concession_candidates(*, project: Project, apartments: list[Apartment]) -> dict[int, list[Task]]:
    """Load candidates once, preserving duplicate-premise grouping and project isolation."""
    representatives = {_apartment_group_key(item): item.id for item in apartments}
    result = {item.id: [] for item in apartments}
    if not representatives:
        return result
    representative_by_id = {
        item.id: representatives[_apartment_group_key(item)]
        for item in Apartment.query.filter_by(project_id=project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) in representatives
    }
    tasks = (
        Task.query.join(WorkPoint, Task.work_point_id == WorkPoint.id)
        .options(selectinload(Task.work_point))
        .filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(representative_by_id),
            Task.is_archived.is_(False),
            WorkPoint.point_number != "26",
        )
        .order_by(cast(WorkPoint.point_number, Integer).asc(), Task.created_at.asc(), Task.id.asc())
        .all()
    )
    for task in tasks:
        result[representative_by_id[task.apartment_id]].append(task)
    return result


def _apply_concession_to_tasks_by_ids(*, project: Project, apartment: Apartment, task_ids: set[int]) -> int:
    normalized_ids = {int(task_id) for task_id in (task_ids or set()) if task_id}
    if not normalized_ids:
        return 0
    allowed_ids = {task.id for task in _open_concession_candidate_tasks(project=project, apartment=apartment) if task.id}
    changed = 0
    for task in Task.query.filter(Task.id.in_(normalized_ids & allowed_ids)).all():
        if task.status != STATUS_CONCESSION:
            change_task_status(task, STATUS_CONCESSION, user_id=current_user.id, commit=False)
            changed += 1
    return changed


def _apply_concession_to_tasks_by_point_numbers(
    *,
    project: Project,
    apartment: Apartment,
    point_numbers: set[str],
) -> int:
    normalized_numbers = {str(number).strip() for number in (point_numbers or set()) if str(number).strip()}
    normalized_numbers.discard("26")
    if not normalized_numbers:
        return 0
    changed = 0
    for task in _open_concession_candidate_tasks(project=project, apartment=apartment):
        if task.work_point and task.work_point.point_number in normalized_numbers and task.status != STATUS_CONCESSION:
            change_task_status(task, STATUS_CONCESSION, user_id=current_user.id, commit=False)
            changed += 1
    return changed


def _remark_count_for_apartment_group(*, project: Project, apartment: Apartment) -> int:
    apartment_ids = [item.id for item in _apartment_group_for_project(apartment, project.id) if item.id]
    if not apartment_ids:
        apartment_ids = [apartment.id]
    return (
        Task.query.filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(apartment_ids),
            Task.is_archived.is_(False),
        )
        .count()
    )


def _create_manual_remark_tasks(
    *,
    project: Project,
    apartment: Apartment | None,
    point_number: str | None,
    text: str,
    source_sheet_name: str = "manual",
    action: str = "manual_created",
    work_point: WorkPoint | None = None,
    responsible_id: int | None = None,
    planned_date: date | None = None,
) -> list[Task]:
    work_point = work_point or _get_or_create_manual_work_point(point_number)
    fragments = split_cell_remarks(text) or [str(text or "").strip()]
    tasks: list[Task] = []
    for fragment_index, fragment in enumerate(fragments):
        source_uid = build_task_uid(
            project.name,
            (apartment.construction_number or "") if apartment else "",
            (apartment.apartment_number or "") if apartment else "",
            work_point.point_number,
            work_point.display_name,
            fragment,
        )
        if Task.query.filter_by(source_uid=source_uid).first():
            source_uid = stable_hash(
                [
                    source_uid,
                    source_sheet_name,
                    str(fragment_index),
                    utc_now().isoformat(),
                ]
            )
        task = Task(
            source_uid=source_uid,
            project_id=project.id,
            apartment_id=apartment.id if apartment else None,
            work_point_id=work_point.id,
            title=work_point.display_name,
            description=fragment,
            source_cell_value=fragment,
            source_sheet_name=source_sheet_name,
            status=STATUS_NOT_STARTED,
            is_done=False,
            completed_date=None,
            responsible_id=responsible_id,
            planned_date=planned_date,
            manually_edited=True,
            last_seen_at=utc_now(),
            source_hash=cell_hash(fragment),
        )
        db.session.add(task)
        db.session.flush()
        log_change(task, action, None, None, fragment, user_id=current_user.id)
        tasks.append(task)
    return tasks


def _create_manual_remark_task(
    *,
    project: Project,
    apartment: Apartment | None,
    point_number: str | None,
    text: str,
    source_sheet_name: str = "manual",
    action: str = "manual_created",
    work_point: WorkPoint | None = None,
) -> Task:
    return _create_manual_remark_tasks(
        project=project,
        apartment=apartment,
        point_number=point_number,
        text=text,
        source_sheet_name=source_sheet_name,
        action=action,
        work_point=work_point,
    )[0]


def _task_effective_remark_text(task: Task) -> str:
    return (task.description or task.source_cell_value or "").strip()


def _project_pending_conflicts_query(project_id: int):
    return (
        SyncConflict.query.outerjoin(Task, SyncConflict.task_id == Task.id)
        .outerjoin(Apartment, SyncConflict.apartment_id == Apartment.id)
        .filter(SyncConflict.status == "pending")
        .filter(
            ~and_(
                SyncConflict.field_name == "inspection_note",
                SyncConflict.new_value.like("__inspection_schedule__:%"),
            )
        )
        .filter(or_(Task.project_id == project_id, Apartment.project_id == project_id))
    )


def _pending_task_sync_conflict(task_id: int) -> SyncConflict | None:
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


def _remark_task_candidates(project_id: int, apartment_id: int, work_point_id: int) -> list[Task]:
    return (
        Task.query.filter(
            Task.project_id == project_id,
            Task.apartment_id == apartment_id,
            Task.work_point_id == work_point_id,
            Task.is_archived.is_(False),
        )
        .order_by(Task.is_done.asc(), Task.id.desc())
        .all()
    )


def _find_existing_remark_duplicate_or_conflict(
    *,
    project: Project,
    apartment: Apartment,
    point_number: str | None,
    text: str,
    act_created_task_ids: set[int] | None = None,
) -> tuple[WorkPoint, Task | None, Task | None]:
    work_point = _get_or_create_manual_work_point(point_number)
    target_text = normalize_text(text)
    duplicate_task = None
    conflict_task = None
    for task in _remark_task_candidates(project.id, apartment.id, work_point.id):
        task_text = normalize_text(_task_effective_remark_text(task))
        pending_conflict = _pending_task_sync_conflict(task.id)
        pending_text = normalize_text(pending_conflict.new_value or "") if pending_conflict else ""
        if target_text and (task_text == target_text or pending_text == target_text):
            duplicate_task = task
            break
        if (
            conflict_task is None
            and (act_created_task_ids is None or task.id not in act_created_task_ids)
            and (task_text or pending_conflict is not None)
        ):
            conflict_task = task
    return work_point, duplicate_task, conflict_task


def _queue_remark_sync_conflict(
    *,
    task: Task,
    new_text: str,
    source_type: str,
    source_name: str | None = None,
    sheet_name: str | None = None,
    field_label: str | None = None,
    cell_address: str | None = None,
) -> SyncConflict | None:
    old_text = _task_effective_remark_text(task)
    old_hash = task.source_hash or cell_hash(old_text)
    new_hash = cell_hash(new_text)
    if old_hash == new_hash and normalize_text(old_text) == normalize_text(new_text):
        return None
    existing = _pending_task_sync_conflict(task.id)
    if existing is None:
        existing = SyncConflict(
            task_id=task.id,
            target_type="task",
            field_name="description",
            field_label=field_label or "Замечание",
            source_type=source_type,
            source_name=source_name,
            sheet_name=sheet_name,
            cell_address=cell_address,
            old_value=old_text,
            new_value=new_text,
            old_hash=old_hash,
            new_hash=new_hash,
        )
        db.session.add(existing)
        return existing
    existing.field_name = "description"
    existing.field_label = field_label or existing.field_label or "Замечание"
    existing.source_type = source_type
    existing.source_name = source_name
    existing.sheet_name = sheet_name
    existing.cell_address = cell_address
    existing.old_value = old_text
    existing.new_value = new_text
    existing.old_hash = old_hash
    existing.new_hash = new_hash
    return existing


def _work_point_conflict_label(work_point: WorkPoint | None) -> str:
    if work_point is None:
        return "Замечание"
    point_number = str(work_point.display_number or "").strip()
    display_name = str(work_point.display_name or "").strip()
    if point_number and display_name:
        cleaned_name = re.sub(rf"^\s*{re.escape(point_number)}\s*[\.\-:)]?\s*", "", display_name).strip()
        if cleaned_name:
            return f"Пункт {point_number}: {cleaned_name}"
    if point_number:
        return f"Пункт {point_number}"
    return display_name or "Замечание"


def _history_change_visible_to_current_user(change: ChangeLog, scope: str | None) -> bool:
    if change.action in {"comment_added", "comment_deleted"} and not can_view_task_comments(current_user):
        return False
    return scope == "all" or (scope == "own" and change.user_id == current_user.id)


def _save_remark_with_sync_fallback(
    *,
    project: Project,
    apartment: Apartment,
    point_number: str | None,
    text: str,
    created_source_sheet_name: str,
    created_action: str,
    conflict_source_type: str,
    conflict_source_name: str | None = None,
    conflict_sheet_name: str | None = None,
    act_created_task_ids: set[int] | None = None,
) -> str:
    work_point, duplicate_task, conflict_task = _find_existing_remark_duplicate_or_conflict(
        project=project,
        apartment=apartment,
        point_number=point_number,
        text=text,
        act_created_task_ids=act_created_task_ids,
    )
    if duplicate_task is not None:
        return "duplicate"
    if conflict_task is not None:
        _queue_remark_sync_conflict(
            task=conflict_task,
            new_text=text,
            source_type=conflict_source_type,
            source_name=conflict_source_name,
            sheet_name=conflict_sheet_name or conflict_source_name or created_source_sheet_name,
            field_label=_work_point_conflict_label(work_point),
            cell_address=None,
        )
        return "conflict"
    created_tasks = _create_manual_remark_tasks(
        project=project,
        apartment=apartment,
        point_number=work_point.point_number,
        text=text,
        source_sheet_name=created_source_sheet_name,
        action=created_action,
    )
    if act_created_task_ids is not None:
        act_created_task_ids.update(task.id for task in created_tasks)
    return "created"


def _start_snapshot_sync_log(*, project: Project | None, source_type: str, source_name: str | None = None) -> SyncLog:
    sync_log = SyncLog(
        source_type=(source_type or "").strip() or "manual",
        source_name=((source_name or "").strip()[:255] or None),
        started_at=utc_now(),
        status="running",
        project_id=project.id if project else None,
    )
    sync_log.rollback_data = build_project_rollback_data(project.id if project else None)
    db.session.add(sync_log)
    db.session.commit()
    try_prune_sync_history()
    return sync_log


def _finish_snapshot_sync_log(
    sync_log: SyncLog,
    *,
    created_count: int = 0,
    updated_count: int = 0,
    missing_count: int = 0,
    status: str = "success",
    error_message: str | None = None,
) -> SyncLog:
    sync_log.created_count = int(created_count or 0)
    sync_log.updated_count = int(updated_count or 0)
    sync_log.missing_count = int(missing_count or 0)
    sync_log.status = (status or "success").strip() or "success"
    sync_log.error_message = ((error_message or "").strip() or None)
    sync_log.finished_at = utc_now()
    db.session.add(sync_log)
    db.session.commit()
    return sync_log


def _pdf_preview_to_dict(preview, project: Project) -> dict:
    apartment = None
    if preview.apartment_number:
        apartment = (
            Apartment.query.filter(
                Apartment.project_id == project.id,
                Apartment.apartment_number == str(preview.apartment_number).strip(),
            )
            .order_by(Apartment.id.asc())
            .first()
        )
    warnings = list(preview.warnings or [])
    if preview.apartment_number and apartment is None:
        warnings.append(f"Квартира {preview.apartment_number} не найдена в выбранном объекте.")
    return {
        "filename": preview.filename,
        "template_ok": bool(getattr(preview, "template_ok", False)),
        "project_ok": preview.project_ok,
        "project_name": (getattr(preview, "project_name", "") or "").strip(),
        "project_prefix": preview.project_prefix,
        "used_ocr": bool(getattr(preview, "used_ocr", False)),
        "apartment_number": preview.apartment_number or "",
        "apartment_id": apartment.id if apartment else None,
        "inspection_date": preview.inspection_date.isoformat() if preview.inspection_date else "",
        "remarks": [
            {"point_number": remark.point_number, "description": remark.description, "active": remark.active}
            for remark in preview.remarks
        ],
        "warnings": warnings,
    }


def _pdf_previews_from_form(form) -> list[dict]:
    previews: list[dict] = []
    act_count = form.get("act_count", type=int) or 0
    for act_idx in range(act_count):
        row_count = form.get(f"act_{act_idx}_row_count", type=int) or 0
        preview = {
            "filename": (form.get(f"act_{act_idx}_filename") or f"Акт {act_idx + 1}").strip(),
            "template_ok": form.get(f"act_{act_idx}_template_ok") == "1",
            "project_ok": form.get(f"act_{act_idx}_project_ok") == "1",
            "project_override": form.get(f"act_{act_idx}_project_override") == "1",
            "project_name": (form.get(f"act_{act_idx}_project_name") or "").strip(),
            "project_prefix": (form.get(f"act_{act_idx}_project_prefix") or "").strip(),
            "used_ocr": form.get(f"act_{act_idx}_used_ocr") == "1",
            "apartment_number": (form.get(f"act_{act_idx}_apartment_number") or "").strip(),
            "apartment_id": form.get(f"act_{act_idx}_apartment_id", type=int),
            "inspection_date": (form.get(f"act_{act_idx}_inspection_date") or "").strip(),
            "remarks": [],
            "warnings": [],
        }
        warning_text = (form.get(f"act_{act_idx}_warnings") or "").strip()
        if warning_text:
            preview["warnings"] = [item.strip() for item in warning_text.split("\n") if item.strip()]
        for row_idx in range(row_count):
            preview["remarks"].append(
                {
                    "point_number": (form.get(f"act_{act_idx}_row_{row_idx}_point") or "22").strip() or "22",
                    "description": strip_invalid_xml_chars(form.get(f"act_{act_idx}_row_{row_idx}_description") or "").strip(),
                    "active": form.get(f"act_{act_idx}_row_{row_idx}_active") == "1",
                }
            )
        previews.append(preview)
    return previews


@bp.route("/tasks/new", methods=["GET", "POST"])
@login_required
def task_new():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)

    add_mode = (request.form.get("add_mode") or request.args.get("mode") or "").strip()
    manual_kind = (request.form.get("manual_kind") or request.args.get("kind") or "").strip()
    needs_form_data = add_mode == "manual" and manual_kind in {"single", "act"}
    apartments = _project_apartment_options(project.id) if needs_form_data else []
    points = _remark_point_options(min_number=10)
    concession_candidates_by_apartment = (
        _project_concession_candidates(project=project, apartments=apartments)
        if add_mode == "manual" and manual_kind == "single" else {}
    )

    if request.method == "POST":
        if add_mode != "manual":
            return redirect(url_for("main.task_recognition"))

        apartment_id = request.form.get("apartment_id", type=int)
        apartment = db.session.get(Apartment, apartment_id) if apartment_id else None
        if not apartment or apartment.project_id != project.id:
            flash("Выберите квартиру / коммерцию", "warning")
        elif manual_kind == "act":
            po_mode = request.form.get("po_mode") == "1"
            inspection_date = parse_date(request.form.get("inspection_date"))
            created_count = 0
            conflict_count = 0
            duplicate_count = 0
            completed_previous_count = 0
            concession_updated_count = 0
            inspection_date_updated = False
            from app.services.manual_act import collect_manual_act_entries
            try:
                prepared_entries=[(number,text) for number,text in collect_manual_act_entries(request.form,points)
                                  if not is_no_remark_text(text)]
            except ValueError as error:
                db.session.rollback()
                flash(str(error),'warning')
                return render_template('task_form.html',project=project,apartments=apartments,points=points,
                    concession_candidates_by_apartment=concession_candidates_by_apartment,
                    add_mode=add_mode,manual_kind=manual_kind),400
            if not prepared_entries:
                if not po_mode:
                    db.session.rollback()
                    flash(
                        "Вероятнее всего вам нужно нажать кнопку ПО, чтобы добавить акт без замечаний.",
                        "warning",
                    )
                else:
                    apartment_label = apartment.full_label() if apartment.premise_type == "commercial" else apartment.label()
                    sync_log = _start_snapshot_sync_log(
                        project=project,
                        source_type="manual_act",
                        source_name=f"Ручной акт / {apartment_label}",
                    )
                    try:
                        target_group = _apartment_group_for_project(apartment, project.id)
                        inspection_date_updated = _apply_inspection_date_to_group(target_group, inspection_date)
                        completed_previous_count = _complete_previous_po_tasks_for_apartment_group(
                            project=project,
                            apartment=apartment,
                        )
                        for item in target_group:
                            item.is_app_mode = True
                            item.is_unsold = False
                            item.app_deadline_status = APP_DEADLINE_NO_REMARKS
                            item.app_deadline_date = None
                            item.remark_deadline_date = None
                            item.app_deadline_raw = "без замечаний"
                            item.avr_status = AVR_STATUS_NEEDED
                            item.avr_signed_date = None
                        db.session.commit()
                        _finish_snapshot_sync_log(sync_log, created_count=0, missing_count=0)
                        message = "Акт без замечаний обработан"
                        if completed_previous_count:
                            message += f". Переведено в выполнено: {completed_previous_count}"
                        flash(message, "success")
                        return redirect(url_for("main.apartment_detail", apartment_id=apartment.id))
                    except Exception as exc:
                        db.session.rollback()
                        _finish_snapshot_sync_log(
                            sync_log,
                            created_count=0,
                            missing_count=0,
                            status="error",
                            error_message=str(exc),
                        )
                        raise
            elif (
                not po_mode
                and len(prepared_entries) >= 3
                and _remark_count_for_apartment_group(project=project, apartment=apartment) > 0
            ):
                db.session.rollback()
                flash("Поставьте кнопку ПО. Вероятнее всего вы пытаетесь загрузить акт с повторного осмотра.", "warning")
            else:
                apartment_label = apartment.full_label() if apartment.premise_type == "commercial" else apartment.label()
                sync_log = _start_snapshot_sync_log(
                    project=project,
                    source_type="manual_act",
                    source_name=f"Ручной акт / {apartment_label}",
                )
                try:
                    all_entries_are_duplicates = True
                    for point_number, text in prepared_entries:
                        _, duplicate_task, _ = _find_existing_remark_duplicate_or_conflict(
                            project=project,
                            apartment=apartment,
                            point_number=point_number,
                            text=text,
                        )
                        if duplicate_task is None:
                            all_entries_are_duplicates = False
                            break
                    if all_entries_are_duplicates and not po_mode:
                        db.session.rollback()
                        _finish_snapshot_sync_log(sync_log)
                        flash("Точно такой же акт уже подгружен", "danger")
                        return render_template(
                            "task_form.html",
                            project=project,
                            apartments=apartments,
                            points=points,
                            concession_candidates_by_apartment=concession_candidates_by_apartment,
                            add_mode=add_mode,
                            manual_kind=manual_kind,
                        )

                    target_group = _apartment_group_for_project(apartment, project.id)
                    inspection_date_updated = _apply_inspection_date_to_group(target_group, inspection_date)
                    if po_mode:
                        duplicate_task_ids: set[int] = set()
                        entries_to_create: list[tuple[str, str]] = []
                        for point_number, text in prepared_entries:
                            _, duplicate_task, _ = _find_existing_remark_duplicate_or_conflict(
                                project=project,
                                apartment=apartment,
                                point_number=point_number,
                                text=text,
                            )
                            if duplicate_task is not None:
                                if duplicate_task.id:
                                    duplicate_task_ids.add(duplicate_task.id)
                                duplicate_count += 1
                                continue
                            entries_to_create.append((point_number, text))
                        completed_previous_count += _complete_previous_po_tasks_for_apartment_group(
                            project=project,
                            apartment=apartment,
                            exclude_task_ids=duplicate_task_ids,
                        )
                        for point_number, text in entries_to_create:
                            created_count += len(_create_manual_remark_tasks(
                                project=project,
                                apartment=apartment,
                                point_number=point_number,
                                text=text,
                                source_sheet_name="manual_act",
                                action="manual_act_created",
                            ))
                    else:
                        existing_before_act={task_id for (task_id,) in db.session.query(Task.id).filter_by(project_id=project.id,apartment_id=apartment.id).all()}
                        for point_number, text in prepared_entries:
                            if 'act_point' in request.form:
                                work_point,duplicate,conflict=_find_existing_remark_duplicate_or_conflict(project=project,apartment=apartment,point_number=point_number,text=text)
                                if duplicate is None and conflict is not None and conflict.id not in existing_before_act:
                                    created_count+=len(_create_manual_remark_tasks(project=project,apartment=apartment,point_number=point_number,text=text,source_sheet_name='manual_act',action='manual_act_created'))
                                    continue
                            outcome = _save_remark_with_sync_fallback(
                                project=project,
                                apartment=apartment,
                                point_number=point_number,
                                text=text,
                                created_source_sheet_name="manual_act",
                                created_action="manual_act_created",
                                conflict_source_type="manual_act",
                                conflict_source_name="Ручной акт",
                                conflict_sheet_name="Ручной акт",
                            )
                            if outcome == "created":
                                created_count += 1
                            elif outcome == "conflict":
                                conflict_count += 1
                            else:
                                duplicate_count += 1
                    if any(point_number == "26" for point_number, _ in prepared_entries):
                        selected_concession_points = {
                            value
                            for value in request.form.getlist("concession_point_numbers")
                            if str(value).strip()
                        }
                        concession_updated_count += _apply_concession_to_tasks_by_point_numbers(
                            project=project,
                            apartment=apartment,
                            point_numbers=selected_concession_points,
                        )

                    if created_count or conflict_count or completed_previous_count or concession_updated_count or inspection_date_updated:
                        db.session.commit()
                        _finish_snapshot_sync_log(
                            sync_log,
                            created_count=created_count,
                            missing_count=conflict_count,
                        )
                        if conflict_count:
                            message = f"Отправлено в синхронизацию: {conflict_count}"
                            if created_count:
                                message += f". Добавлено новых замечаний: {created_count}"
                            if duplicate_count:
                                message += f". Уже были в базе: {duplicate_count}"
                            flash(message, "warning")
                            return _redirect_after_sync_conflict()
                        message = f"Добавлено замечаний из акта: {created_count}" if created_count else "Акт ПО обработан"
                        if completed_previous_count:
                            message += f". Переведено в выполнено: {completed_previous_count}"
                        if concession_updated_count:
                            message += f". Переведено в отступные: {concession_updated_count}"
                        if duplicate_count:
                            message += f". Идентичные оставлены невыполненными: {duplicate_count}"
                        flash(message, "success")
                        return redirect(url_for("main.apartment_detail", apartment_id=apartment.id))

                    db.session.rollback()
                    _finish_snapshot_sync_log(sync_log)
                    flash("Ничего не сохранено: проверьте заполненные пункты акта", "warning")
                except Exception as exc:
                    db.session.rollback()
                    _finish_snapshot_sync_log(
                        sync_log,
                        created_count=created_count,
                        missing_count=conflict_count,
                        status="error",
                        error_message=str(exc),
                    )
                    raise
        else:
            manual_kind = "single"
            text = (request.form.get("description") or "").strip()
            point_number = (request.form.get("point_number") or "").strip()
            allowed_point_numbers = {point["number"] for point in points}
            if not text:
                flash("Введите описание работы", "warning")
            elif point_number not in allowed_point_numbers:
                flash("Выберите пункт", "warning")
            else:
                outcome = _save_remark_with_sync_fallback(
                    project=project,
                    apartment=apartment,
                    point_number=point_number,
                    text=text,
                    created_source_sheet_name="manual",
                    created_action="manual_created",
                    conflict_source_type="manual",
                    conflict_source_name="Ручное добавление",
                    conflict_sheet_name="Ручное добавление",
                )
                if outcome == "conflict":
                    db.session.commit()
                    if False and conflict_count:
                        message = f"Отправлено в синхронизацию: {conflict_count}"
                        if created_count:
                            message += f". Сохранено новых замечаний: {created_count}"
                        if blocked_count:
                            message += f". Актов пропущено: {blocked_count}"
                        if duplicate_act_names:
                            message += f". Уже подгружены: {', '.join(duplicate_act_names)}"
                        flash(message, "warning")
                        return _redirect_after_sync_conflict()
                    flash("Замечание отправлено в синхронизацию: выберите, что оставить, а что заменить" if can_manage_sync(current_user) else "Замечание отправлено администратору на проверку", "warning")
                    return _redirect_after_sync_conflict()
                if outcome == "duplicate":
                    db.session.rollback()
                    flash("Точно такое же замечание уже добавлено", "warning")
                    return render_template(
                        "task_form.html",
                        project=project,
                        apartments=apartments,
                        points=points,
                        concession_candidates_by_apartment=concession_candidates_by_apartment,
                        add_mode=add_mode,
                        manual_kind=manual_kind,
                    )
                concession_updated_count = 0
                if point_number == "26":
                    selected_concession_task_ids = {
                        int(value)
                        for value in request.form.getlist("concession_task_ids")
                        if str(value).isdigit()
                    }
                    concession_updated_count = _apply_concession_to_tasks_by_ids(
                        project=project,
                        apartment=apartment,
                        task_ids=selected_concession_task_ids,
                    )
                db.session.commit()
                message = "Замечание добавлено со статусом не выполнено"
                if concession_updated_count:
                    message += f". Переведено в отступные: {concession_updated_count}"
                flash(message, "success")
                return redirect(url_for("main.apartment_detail", apartment_id=apartment.id))

    return render_template(
        "task_form.html",
        project=project,
        apartments=apartments,
        points=points,
        concession_candidates_by_apartment=concession_candidates_by_apartment,
        add_mode=add_mode,
        manual_kind=manual_kind,
    )


@bp.route("/tasks/recognition", methods=["GET", "POST"])
@login_required
def task_recognition():
    if _is_mobile_phone_request():
        flash("Распознавание актов доступно только на компьютере. На телефоне добавьте замечания вручную.", "info")
        return redirect(url_for("main.task_new", mode="manual"))

    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)

    apartments = _project_apartment_options(project.id)
    points = _remark_point_options(min_number=10)
    allowed_point_numbers = {point["number"] for point in points}
    previews: list[dict] = []

    demo_sample = current_app.config.get("DEMO_MODE") and (
        (request.method == "GET" and request.args.get("tour") == "start")
        or (request.method == "POST" and request.form.get("action") == "preview"
            and request.form.get("demo_sample") == "1")
    )
    if demo_sample:
        from app.demo_workspace import DEMO_ACT_NAME, DEMO_ACT_PATH

        with DEMO_ACT_PATH.open("rb") as sample:
            preview = recognize_pdf_act(sample, DEMO_ACT_NAME, project.name)
        previews.append(_pdf_preview_to_dict(preview, project))
    elif request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "preview":
            files = [file for file in request.files.getlist("pdf_files") if file and file.filename]
            if not files:
                flash("Загрузите PDF акт", "warning")
            else:
                if len(files) > 3:
                    flash("Можно загрузить максимум 3 акта за раз. Взял первые 3 файла.", "warning")
                for file in files[:3]:
                    try:
                        validate_upload(file, {"pdf"})
                    except ValueError as exc:
                        previews.append({
                            "filename": file.filename or "PDF",
                            "template_ok": False,
                            "project_ok": False,
                            "project_name": "",
                            "project_prefix": "",
                            "apartment_number": "",
                            "apartment_id": None,
                            "inspection_date": "",
                            "remarks": [],
                            "warnings": [str(exc)],
                        })
                        continue
                    preview = recognize_pdf_act(file.stream, file.filename or "PDF", project.name)
                    previews.append(_pdf_preview_to_dict(preview, project))
        elif action == "save":
            previews = _pdf_previews_from_form(request.form)
            if request.form.get("confirm_import") != "1":
                flash("Перед занесением нужно подтвердить сохранение распознанных замечаний", "warning")
            else:
                act_count = request.form.get("act_count", type=int) or 0
                po_mode = request.form.get("po_mode") == "1"
                created_count = 0
                conflict_count = 0
                blocked_count = 0
                completed_previous_count = 0
                concession_updated_count = 0
                inspection_date_updated = False
                inspection_date_limit_count = 0
                target_apartment_id: int | None = None
                duplicate_act_names: list[str] = []
                sync_log_source_names: list[str] = []
                for act_idx in range(act_count):
                    act_filename = (request.form.get(f"act_{act_idx}_filename") or f"PDF-акт {act_idx + 1}").strip()
                    if act_filename and act_filename not in sync_log_source_names:
                        sync_log_source_names.append(act_filename)
                    row_count = request.form.get(f"act_{act_idx}_row_count", type=int) or 0
                    for row_idx in range(row_count):
                        if request.form.get(f"act_{act_idx}_row_{row_idx}_active") != "1":
                            continue
                        point_number = (request.form.get(f"act_{act_idx}_row_{row_idx}_point") or "22").strip()
                        text = (request.form.get(f"act_{act_idx}_row_{row_idx}_description") or "").strip()
                        if point_number == "26" and not text:
                            flash("Заполните поле Отступное (ТМЦ)", "warning")
                            return render_template(
                                "task_recognition.html",
                                project=project,
                                apartments=apartments,
                                points=points,
                                previews=previews,
                            )
                sync_log = _start_snapshot_sync_log(
                    project=project,
                    source_type="pdf_recognition",
                    source_name=", ".join(sync_log_source_names) or "PDF-акты",
                )
                try:
                    for act_idx in range(act_count):
                        if request.form.get(f"act_{act_idx}_template_ok") != "1":
                            blocked_count += 1
                            continue
                        project_verified = (
                            request.form.get(f"act_{act_idx}_project_ok") == "1"
                            or request.form.get(f"act_{act_idx}_project_override") == "1"
                        )
                        if not project_verified:
                            flash("Сверьте ЖК", "warning")
                            blocked_count += 1
                            continue
                        apartment_id = request.form.get(f"act_{act_idx}_apartment_id", type=int)
                        apartment = db.session.get(Apartment, apartment_id) if apartment_id else None
                        if not apartment or apartment.project_id != project.id:
                            blocked_count += 1
                            continue
                        act_filename = (request.form.get(f"act_{act_idx}_filename") or f"PDF-акт {act_idx + 1}").strip()
                        inspection_date = parse_date(request.form.get(f"act_{act_idx}_inspection_date"))
                        row_count = request.form.get(f"act_{act_idx}_row_count", type=int) or 0
                        prepared_rows: list[tuple[str, str]] = []
                        rows_to_create: list[tuple[str, str]] = []
                        duplicate_task_ids: set[int] = set()
                        duplicate_row_count = 0
                        for row_idx in range(row_count):
                            if request.form.get(f"act_{act_idx}_row_{row_idx}_active") != "1":
                                continue
                            text = (request.form.get(f"act_{act_idx}_row_{row_idx}_description") or "").strip()
                            point_number = (request.form.get(f"act_{act_idx}_row_{row_idx}_point") or "22").strip()
                            if not text or is_no_remark_text(text):
                                continue
                            if point_number not in allowed_point_numbers:
                                continue
                            prepared_rows.append((point_number, text))
                            _, duplicate_task, _ = _find_existing_remark_duplicate_or_conflict(
                                project=project,
                                apartment=apartment,
                                point_number=point_number,
                                text=text,
                            )
                            if duplicate_task is not None:
                                duplicate_row_count += 1
                                if duplicate_task.id:
                                    duplicate_task_ids.add(duplicate_task.id)
                                continue
                            rows_to_create.append((point_number, text))
                        if prepared_rows and duplicate_row_count == len(prepared_rows) and not po_mode:
                            duplicate_act_names.append(act_filename)
                            continue
                        if prepared_rows and not po_mode and _open_remark_count_for_apartment_group(project=project, apartment=apartment) > 4:
                            db.session.rollback()
                            _finish_snapshot_sync_log(sync_log)
                            flash("Поставьте кнопку ПО. Вероятнее всего вы пытаетесь загрузить акт с повторного осмотра.", "warning")
                            return render_template(
                                "task_recognition.html",
                                project=project,
                                apartments=apartments,
                                points=points,
                                previews=previews,
                            )
                        if inspection_date:
                            target_group = _apartment_group_for_project(apartment, project.id)
                            group_dates = {
                                value.date() if isinstance(value, datetime) else value
                                for item in target_group
                                for value in (
                                    _apartment_inspection_values(item)
                                    + ([] if item.first_inspection_present else _inspection_dates_from_backup(item.inspection_note))
                                )
                            }
                            date_already_present = inspection_date in group_dates
                            was_added = _apply_inspection_date_to_group(target_group, inspection_date)
                            inspection_date_updated = was_added or date_already_present or inspection_date_updated
                            if not was_added and not date_already_present and len(group_dates) >= MAX_APARTMENT_INSPECTIONS:
                                inspection_date_limit_count += 1
                            if was_added or date_already_present:
                                target_apartment_id = apartment.id
                        if prepared_rows:
                            target_apartment_id = apartment.id
                            if po_mode:
                                completed_previous_count += _complete_previous_po_tasks_for_apartment_group(
                                    project=project,
                                    apartment=apartment,
                                    exclude_task_ids=duplicate_task_ids,
                                )
                        # Rows from the same act can describe different defects at one point.
                        act_created_task_ids: set[int] = set()
                        for point_number, text in (rows_to_create if po_mode else prepared_rows):
                            if po_mode:
                                created_count += len(_create_manual_remark_tasks(
                                    project=project,
                                    apartment=apartment,
                                    point_number=point_number,
                                    text=text,
                                    source_sheet_name="pdf_recognition",
                                    action="pdf_recognition_created",
                                ))
                            else:
                                outcome = _save_remark_with_sync_fallback(
                                    project=project,
                                    apartment=apartment,
                                    point_number=point_number,
                                    text=text,
                                    created_source_sheet_name="pdf_recognition",
                                    created_action="pdf_recognition_created",
                                    conflict_source_type="pdf_recognition",
                                    conflict_source_name=act_filename,
                                    conflict_sheet_name=act_filename,
                                    act_created_task_ids=act_created_task_ids,
                                )
                                if outcome == "created":
                                    created_count += 1
                                elif outcome == "conflict":
                                    conflict_count += 1
                        if any(point_number == "26" for point_number, _ in prepared_rows):
                            selected_concession_points = {
                                value
                                for value in request.form.getlist(f"act_{act_idx}_concession_point_numbers")
                                if str(value).strip()
                            }
                            concession_updated_count += _apply_concession_to_tasks_by_point_numbers(
                                project=project,
                                apartment=apartment,
                                point_numbers=selected_concession_points,
                            )
                    if conflict_count:
                        db.session.commit()
                        _finish_snapshot_sync_log(
                            sync_log,
                            created_count=created_count,
                            missing_count=conflict_count,
                        )
                        if duplicate_act_names:
                            flash("Точно такой же акт уже подгружен", "danger")
                        message = f"Отправлено в синхронизацию: {conflict_count}"
                        if created_count:
                            message += f". Сохранено новых замечаний: {created_count}"
                        if blocked_count:
                            message += f". Актов пропущено: {blocked_count}"
                        flash(message, "warning")
                        return _redirect_after_sync_conflict()
                    if created_count or conflict_count or completed_previous_count or concession_updated_count or inspection_date_updated:
                        db.session.commit()
                        _finish_snapshot_sync_log(
                            sync_log,
                            created_count=created_count,
                            missing_count=conflict_count,
                        )
                        if duplicate_act_names:
                            flash("Точно такой же акт уже подгружен", "danger")
                        message = f"Сохранено замечаний: {created_count}"
                        if completed_previous_count:
                            message += f". Переведено в выполнено: {completed_previous_count}"
                        if concession_updated_count:
                            message += f". Переведено в отступные: {concession_updated_count}"
                        if blocked_count:
                            message += f". Актов пропущено: {blocked_count}"
                        if inspection_date_limit_count:
                            message += f". Не добавлена дата осмотра: достигнут лимит {MAX_APARTMENT_INSPECTIONS} дат"
                        flash(message, "success")
                        if target_apartment_id:
                            return redirect(url_for(
                                "main.apartment_detail", apartment_id=target_apartment_id,
                                tour_result="recognition" if current_app.config.get("DEMO_MODE") else None,
                            ))
                        return redirect(url_for("main.task_recognition"))
                    if inspection_date_limit_count:
                        db.session.commit()
                        _finish_snapshot_sync_log(sync_log, created_count=0, missing_count=0)
                        flash(f"Замечания не добавлены: достигнут лимит {MAX_APARTMENT_INSPECTIONS} дат осмотра", "warning")
                        return redirect(url_for("main.apartment_detail", apartment_id=apartment.id))
                    if duplicate_act_names:
                        db.session.rollback()
                        _finish_snapshot_sync_log(sync_log)
                        flash("Точно такой же акт уже подгружен", "danger")
                        return render_template(
                            "task_recognition.html",
                            project=project,
                            apartments=apartments,
                            points=points,
                            previews=previews,
                        )
                    db.session.rollback()
                    _finish_snapshot_sync_log(sync_log)
                    flash("Ничего не сохранено: проверьте ЖК, квартиру и выбранные строки", "warning")
                except Exception as exc:
                    db.session.rollback()
                    _finish_snapshot_sync_log(
                        sync_log,
                        created_count=created_count,
                        missing_count=conflict_count,
                        status="error",
                        error_message=str(exc),
                    )
                    raise

    return render_template(
        "task_recognition.html",
        project=project,
        apartments=apartments,
        points=points,
        previews=previews,
    )


@bp.route("/materials/task/new", methods=["GET", "POST"])
@login_required
def material_manual_task_new():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not _can_edit_materials():
        abort(403)

    balance_options = _balance_options(project.id)
    wants_json = _wants_json_response()

    def fail(message: str, status_code: int = 400):
        if wants_json:
            return jsonify({"ok": False, "message": message}), status_code
        flash(message, "danger")
        return None

    if request.method == "POST":
        task_name = (request.form.get("task_name") or "").strip()
        premise_text = (request.form.get("premise_text") or "").strip()
        try:
            rows = _read_balance_writeoff_rows(project.id)
        except ValueError as exc:
            failed_response = fail(str(exc))
            if failed_response is not None:
                return failed_response
            rows = None
        if not task_name:
            failed_response = fail("Введите наименование")
            if failed_response is not None:
                return failed_response
        elif rows is None:
            pass
        else:
            writeoff = MaterialWriteOff(
                project_id=project.id,
                author_id=current_user.id,
                writeoff_date=parse_date(request.form.get("writeoff_date")) or date.today(),
                comment=_build_manual_writeoff_comment(task_name, premise_text),
            )
            for row in rows:
                writeoff.items.append(MaterialWriteOffItem(name=str(row["name"]), quantity=float(row["quantity"]), unit=str(row["unit"])))
            db.session.add(writeoff)
            db.session.commit()
            message = "Ручное списание добавлено"
            if wants_json:
                return jsonify({"ok": True, "message": message, "writeoff_id": writeoff.id})
            flash(message, "success")
            return redirect(url_for("main.materials", tab="task"))

    return render_template("material_task_form.html", project=project, balance_options=balance_options, today=date.today())


def _task_list_response(contractor_page: bool = False):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if not current_app.config.get("DEMO_MODE"):
        repair_completed_source_marker_statuses(project_id=project.id)
    ensure_default_categories()
    category_id = request.args.get("category_id", type=int)
    categories = WorkCategory.query.filter_by(is_active=True).order_by(WorkCategory.sort_order.asc()).all()
    all_cat = next((category for category in categories if (category.name or "").strip().lower() == "все"), None)
    if contractor_page:
        category_id = all_cat.id if all_cat else None
    elif not category_id and categories:
        category_id = all_cat.id if all_cat else categories[0].id
    section_id = request.args.get("section_id", type=int)
    if section_id and not contractor_page:
        category_id = section_id

    query_args = request.args.copy()
    contractor_options = []
    selected_contractor = None
    if contractor_page:
        # В разделе "Подрядчики" показываем ту же таблицу замечаний, но группируем/фильтруем по рабочим пунктам.
        # Не принудительно фильтруем по статусу "Подрядчик", иначе вкладка пустая до ручной разметки задач.
        query_args["sort"] = "apartment"
        contractor_options = (
            Contractor.query
            .options(selectinload(Contractor.work_points), selectinload(Contractor.apartments))
            .filter_by(project_id=project.id)
            .order_by(func.lower(Contractor.name).asc(), Contractor.id.asc())
            .all()
        )
        selected_contractor = next(
            (contractor for contractor in contractor_options if contractor.id == request.args.get("contractor_id", type=int)),
            None,
        )
    query = build_task_query(query_args, category_id=category_id, project_id=project.id, include_assignment_manual=True)
    if contractor_page:
        query = _filter_tasks_for_contractor(query, selected_contractor)
    if current_user.role in WORKER_ROLES:
        query = query.filter(Task.responsible_id == current_user.id)
    is_mobile_request = _is_mobile_phone_request()
    query, per_page = _prepare_task_list_pagination(query, request.args, is_mobile_request)
    # Список помещений для выбора Excel строим по всему отфильтрованному набору,
    # а не только по текущей странице пагинации.
    if is_mobile_request:
        premise_options = []
    else:
        premise_ids = [
            apartment_id
            for (apartment_id,) in (
                query.order_by(None)
                .with_entities(Task.apartment_id)
                .filter(Task.apartment_id.isnot(None))
                .distinct()
                .all()
            )
        ]
        premise_apartments = (
            Apartment.query.filter(Apartment.id.in_(premise_ids)).all()
            if premise_ids
            else []
        )
        premise_options = _premise_options_from_apartments(premise_apartments)

    page = request.args.get("page", 1, type=int)
    pagination = query.options(selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items)).paginate(page=page, per_page=per_page, error_out=False)
    active_category = next((category for category in categories if category.id == category_id), None)

    prev_args = request.args.to_dict(flat=False)
    next_args = request.args.to_dict(flat=False)
    if pagination.has_prev:
        prev_args["page"] = pagination.prev_num
    if pagination.has_next:
        next_args["page"] = pagination.next_num
    users = _active_users_for_project(project.id)
    points = WorkPoint.query.filter_by(is_active=True).order_by(WorkPoint.point_number.asc()).all()
    finishing_types = [
        x[0]
        for x in db.session.query(distinct(Apartment.finishing_type))
        .filter(Apartment.project_id == project.id, Apartment.finishing_type.isnot(None))
        .all()
    ]
    excel_export_args = {
        key: value
        for key, value in request.args.to_dict(flat=False).items()
        if key not in {"page", "task_ids", "premise_ids", "excel_selection"}
    }
    if not contractor_page and category_id:
        excel_export_args["category_id"] = category_id
    premise_storage_key = _excel_premise_storage_key(
        "contractors-premises" if contractor_page else f"remarks-{category_id}-premises",
        project.id,
        excel_export_args,
    )
    return render_template(
        "task_list.html",
        tasks=pagination.items,
        pagination=pagination,
        categories=categories,
        active_category_id=category_id,
        users=users,
        points=points,
        finishing_types=finishing_types,
        args=request.args,
        active_category=active_category,
        contractor_page=contractor_page,
        list_endpoint="main.contractors_list" if contractor_page else "main.task_list",
        contractor_options=contractor_options,
        selected_contractor=selected_contractor,
        contractor_excel_selection_url=(url_for("main.contractors_excel_selection", **{key: value for key, value in request.args.to_dict(flat=False).items() if key not in {"page", "task_ids", "premise_ids", "excel_selection"}}) if contractor_page else ""),
        remarks_excel_selection_url=(url_for("main.remarks_excel_selection", category_id=category_id, **{key: value for key, value in request.args.to_dict(flat=False).items() if key not in {"category_id", "page", "task_ids", "premise_ids", "excel_selection"}}) if (not contractor_page and category_id) else ""),
        category_filter_args={key: value for key, value in request.args.to_dict(flat=False).items() if key not in {"category_id", "section_id", "page"}},
        premise_options=premise_options,
        premise_storage_key=premise_storage_key,
        page_title="Подрядчики" if contractor_page else "Замечания",
        page_subtitle="Раздел для работы с подрядчиками объекта" if contractor_page else "Работа с замечаниями по выбранному объекту.",
        today=date.today(),
        prev_args=prev_args,
        next_args=next_args,
    )


def _apartment_number_sort_value(value: str | None):
    text = str(value or "").strip()
    if not text:
        return (1, 0, "")
    if text.isdigit():
        return (0, int(text), text)
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        return (0, int(digits), text)
    return (1, 0, text.lower())


def _premise_type_sort_rank(apartment: Apartment | None) -> int:
    premise_type = (getattr(apartment, "premise_type", None) or "apartment").strip()
    return {
        "apartment": 0,
        "commercial": 1,
        "storeroom": 2,
        "parking": 3,
    }.get(premise_type, 4)


def _premise_type_sort_expression():
    return case(
        (Apartment.premise_type.is_(None), 0),
        (Apartment.premise_type == "apartment", 0),
        (Apartment.premise_type == "commercial", 1),
        (Apartment.premise_type == "storeroom", 2),
        (Apartment.premise_type == "parking", 3),
        else_=4,
    )


def _apartment_sort_value(apartment: Apartment | None):
    if apartment is None:
        return (9, (1, 0, ""), "", "")
    label = apartment.label() if hasattr(apartment, "label") else (apartment.apartment_number or apartment.construction_number or "")
    return (
        _premise_type_sort_rank(apartment),
        _apartment_number_sort_value(apartment.apartment_number or apartment.construction_number),
        str(apartment.building or "").strip().lower(),
        str(label or "").strip().lower(),
    )


def _task_apartment_sort_value(task: Task):
    apartment = getattr(task, "apartment", None)
    done_rank = 1 if getattr(task, "is_done", False) else 0
    if not apartment:
        return (done_rank, 1, 1, (1, 0, ""), "", "", 0)
    return (
        done_rank,
        0,
        *_apartment_sort_value(apartment),
        str(task.work_point.point_number if task.work_point else "").strip(),
        int(task.id or 0),
    )


def _task_apartment_sort_value_no_done(task: Task):
    apartment = getattr(task, "apartment", None)
    if not apartment:
        return (1, 1, (1, 0, ""), "", "", 0)
    return (
        0,
        *_apartment_sort_value(apartment),
        str(task.work_point.point_number if task.work_point else "").strip(),
        int(task.id or 0),
    )


def _writeoff_sort_value(writeoff: MaterialWriteOff):
    tasks = list(writeoff.tasks or [])
    if not tasks:
        return (1, (1, 0, ""), 0, 0)
    best_task = min(tasks, key=_task_apartment_sort_value)
    return (
        0,
        _task_apartment_sort_value(best_task),
        -int(writeoff.writeoff_date.toordinal() if writeoff.writeoff_date else 0),
        -int(writeoff.id or 0),
    )


def _material_writeoff_manual_comment(writeoff: MaterialWriteOff) -> str:
    comment = (writeoff.comment or "").strip()
    if not comment:
        return ""
    if comment == "auto_distributed":
        return ""
    if comment.startswith(f"{MEASUREMENT_WRITEOFF_COMMENT_PREFIX}:"):
        return ""
    payload = _manual_writeoff_comment_payload(comment)
    if payload:
        return str(payload.get("text") or "").strip()
    return comment


def _manual_writeoff_comment_payload(comment: str | None) -> dict[str, str] | None:
    text = (comment or "").strip()
    if not text.startswith(MANUAL_WRITEOFF_COMMENT_PREFIX):
        return None
    try:
        payload = json.loads(text[len(MANUAL_WRITEOFF_COMMENT_PREFIX):])
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return {str(key): str(value or "").strip() for key, value in payload.items()}


def _build_manual_writeoff_comment(task_name: str, premise: str) -> str:
    task_name = str(task_name or "").strip()
    premise = " ".join(str(premise or "").split())
    if not premise:
        return task_name
    return MANUAL_WRITEOFF_COMMENT_PREFIX + json.dumps(
        {"text": task_name, "premise": premise},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _material_writeoff_manual_premise(writeoff: MaterialWriteOff) -> str:
    payload = _manual_writeoff_comment_payload(writeoff.comment)
    return str(payload.get("premise") or "").strip() if payload else ""


def _material_writeoff_premise_text(writeoff: MaterialWriteOff) -> str:
    labels: list[str] = []
    for task in list(writeoff.tasks or []):
        if task.apartment:
            label = task.apartment.label()
            if label and label not in labels:
                labels.append(label)
    if labels:
        return ", ".join(labels)
    manual_premise = _material_writeoff_manual_premise(writeoff)
    if manual_premise:
        return manual_premise
    return "Ручное списание" if _material_writeoff_manual_comment(writeoff) else "—"


def _material_writeoff_remark_lines(writeoff: MaterialWriteOff) -> list[str]:
    lines = [
        (task.description or task.source_cell_value or "").strip()
        for task in list(writeoff.tasks or [])
        if (task.description or task.source_cell_value or "").strip()
    ]
    if lines:
        return lines
    manual_comment = _material_writeoff_manual_comment(writeoff)
    return [manual_comment] if manual_comment else []


def _material_writeoff_history_view(writeoff: MaterialWriteOff):
    manual_comment = _material_writeoff_manual_comment(writeoff)
    if list(writeoff.tasks or []) or not manual_comment:
        return writeoff
    premise = _material_writeoff_manual_premise(writeoff) or "Ручное списание"
    pseudo_apartment = SimpleNamespace(label=lambda: premise)
    pseudo_task = SimpleNamespace(
        apartment=pseudo_apartment,
        description=manual_comment,
        source_cell_value=manual_comment,
    )
    return SimpleNamespace(
        id=writeoff.id,
        writeoff_date=writeoff.writeoff_date,
        items=writeoff.items,
        tasks=[pseudo_task],
        comment=writeoff.comment,
    )


def _apartment_identity_text(apartment: Apartment) -> str:
    return apartment.display_number(fallback_to_id=False)


def _clean_apartment_key(text: str) -> str:
    return " ".join(str(text or "").strip().lower().replace("ё", "е").split())


def _is_service_apartment_row(apartment: Apartment) -> bool:
    """Отсекает строки Excel вроде '1 корпус' и '1 подъезд', чтобы они не выглядели как квартиры."""
    text = _clean_apartment_key(_apartment_identity_text(apartment))
    if not text:
        return False
    service_words = ("корпус", "подъезд", "очеред", "секц", "итог", "дом")
    return any(word in text for word in service_words)


def _is_orphan_bogus_apartment_row(apartment: Apartment) -> bool:
    if (apartment.premise_type or "apartment") != "apartment":
        return False
    apartment_number = str(apartment.apartment_number or "").strip()
    construction_number = str(apartment.construction_number or "").strip()
    if not apartment_number or apartment_number != construction_number:
        return False
    if len(apartment_number) <= 24:
        return False
    return not list(apartment.tasks or [])


def _is_visible_apartment_row(apartment: Apartment) -> bool:
    text = _apartment_identity_text(apartment)
    return bool(text) and not _is_service_apartment_row(apartment) and not _is_orphan_bogus_apartment_row(apartment)


def _apartment_group_key(apartment: Apartment) -> str:
    text = _clean_apartment_key(_apartment_identity_text(apartment))
    premise_type = apartment.premise_type or "apartment"
    if premise_type == "commercial":
        building = str(apartment.building or "").strip()
        source = str(apartment.source_row_id or "").strip()
        number = text or str(apartment.id)
        return f"{premise_type}:building:{building}:num:{number}:src:{source}"
    if not text:
        return f"{premise_type}:id:{apartment.id}"
    if text.isdigit():
        return f"{premise_type}:num:{int(text)}"
    return f"{premise_type}:num:{text}"


def _pick_apartment_representative(apartments: list[Apartment]) -> Apartment:
    def score(apartment: Apartment):
        return (
            1 if apartment.finishing_type else 0,
            1 if apartment.app_deadline_date else 0,
            1 if apartment.deadline_date else 0,
            len(apartment.tasks or []),
            -(apartment.id or 0),
        )

    return sorted(apartments, key=score, reverse=True)[0]


def _apartment_group_mode(apartments: list[Apartment]) -> str:
    if apartments and any(_is_unsold_apartment(apartment) for apartment in apartments):
        return "не продана"
    if any(apartment.is_app_mode for apartment in apartments):
        return "АПП"
    return "не принята"


APARTMENT_DETAIL_MODE_LABELS = {
    "not_accepted": "не принята",
    "app": "АПП",
    "unsold": "не продана",
}


def _is_unsold_apartment(apartment: Apartment) -> bool:
    return is_apartment_unsold(apartment)


def _apartment_mode(apartment: Apartment) -> str:
    if _is_unsold_apartment(apartment):
        return "не продана"
    return "АПП" if apartment.is_app_mode else "не принята"


def _task_point_number(task: Task) -> str:
    return str(task.work_point.point_number if task.work_point else "").strip()


def _task_point_name(task: Task) -> str:
    if not task.work_point:
        return ""
    return (task.work_point.display_name or "").lower()


def _is_wall_task(task: Task) -> bool:
    return _task_point_number(task) in WALL_POINT_NUMBERS or "стен" in _task_point_name(task)


def _auto_po_status(tasks: list[Task]) -> str:
    main_tasks = [
        task
        for task in tasks
        if not task.is_archived
        and not task.is_missing_in_latest_sync
        and _task_point_number(task) in MAIN_WORK_POINT_NUMBERS
    ]
    wall_tasks = [task for task in main_tasks if _is_wall_task(task)]
    walls_done = bool(wall_tasks) and all(task.is_done for task in wall_tasks)
    more_than_half_done = bool(main_tasks) and sum(1 for task in main_tasks if task.is_done) > len(main_tasks) / 2
    return PO_STATUS_TO_THROW if walls_done or more_than_half_done else PO_STATUS_NOT_READY


def _po_status_for_group(apartments: list[Apartment], tasks: list[Task]) -> str | None:
    if _apartment_group_mode(apartments) == "АПП":
        return None
    manual = next((apartment.po_status for apartment in apartments if apartment.po_status_manual and apartment.po_status in PO_STATUS_LABELS), None)
    return manual or _auto_po_status(tasks)


def _apartment_inspection_comment(apartments: list[Apartment]) -> str | None:
    for apartment in apartments:
        comment = str(apartment.correction_comment or "").strip()
        if comment:
            return comment
    return None


def _apartment_manual_comment(apartments: list[Apartment]) -> str | None:
    for apartment in apartments:
        if apartment.comment:
            return apartment.comment
    return None


def _apartment_office_manager_comment(apartments: list[Apartment]) -> str | None:
    for apartment in apartments:
        comment = str(apartment.office_manager_comment or "").strip()
        if comment:
            return comment
    return None


def _apartment_history_anchor_task(apartments: list[Apartment]) -> Task | None:
    tasks = [task for apartment in apartments for task in list(apartment.tasks or [])]
    apartment = _pick_apartment_representative(apartments) if apartments else None
    if apartment is not None:
        source_uid = stable_hash(["apartment-history", apartment.project_id, apartment.id])
        existing_anchor = Task.query.filter_by(source_uid=source_uid).first()
        if existing_anchor is not None and existing_anchor not in tasks:
            tasks.append(existing_anchor)
    if not tasks:
        if apartment is None:
            return None
        work_point = WorkPoint.query.filter_by(point_number="history", source_sheet_name="apartment_history").first()
        if work_point is None:
            work_point = WorkPoint(
                point_number="history",
                short_name="История помещения",
                original_column_name="История помещения",
                source_sheet_name="apartment_history",
                is_active=False,
            )
            db.session.add(work_point)
            db.session.flush()
        task = Task(
            source_uid=source_uid,
            project_id=apartment.project_id,
            apartment_id=apartment.id,
            work_point_id=work_point.id,
            title="История помещения",
            description="Служебная запись истории помещения",
            source_cell_value="Служебная запись истории помещения",
            source_sheet_name="apartment_history",
            status=STATUS_NOT_STARTED,
            is_done=False,
            is_archived=True,
            manually_edited=True,
            last_seen_at=utc_now(),
            source_hash=stable_hash(["apartment-history-anchor"]),
        )
        db.session.add(task)
        db.session.flush()
        return task
    return sorted(
        tasks,
        key=lambda task: (
            0 if (task.source_sheet_name or "") == "apartment_history" else 1,
            1 if task.is_archived or task.is_missing_in_latest_sync else 0,
            task.created_at or datetime.min,
            task.id or 0,
        ),
    )[0]


def _log_apartment_field_change(apartments: list[Apartment], field_name: str, old_value: object, new_value: object) -> tuple[ChangeLog, Task] | None:
    old_text = str(old_value or "").strip()
    new_text = str(new_value or "").strip()
    if old_text == new_text:
        return None
    anchor_task = _apartment_history_anchor_task(apartments)
    if anchor_task is None:
        return None
    entry = log_change(anchor_task, "apartment_field_update", field_name, old_text, new_text, user_id=current_user.id)
    return entry, anchor_task


def _apartment_comment_entries(changes: list[dict], field_name: str, current_text: str) -> list[dict[str, str]]:
    """Reconstruct individual comments from the existing cumulative field history."""
    entries: list[dict[str, str]] = []
    relevant = sorted(
        (item["change"] for item in changes if item["change"].field_name == field_name),
        key=lambda change: (change.created_at, change.id),
    )
    users = {
        user.id: user for user in User.query.filter(User.id.in_({change.user_id for change in relevant if change.user_id})).all()
    } if relevant else {}
    for change in relevant:
        old_text = (change.old_value or "").strip()
        new_text = (change.new_value or "").strip()
        if not new_text:
            entries = []
            continue
        if old_text and new_text.startswith(old_text + "\n\n"):
            body = new_text[len(old_text) + 2:].strip()
        else:
            entries = []
            body = new_text
        user = users.get(change.user_id)
        entries.append({
            "body": body,
            "author": (user.full_name or user.username) if user else "Пользователь",
            "date": format_ru_datetime(change.created_at),
        })
    if not current_text.strip():
        return []
    if not relevant or (relevant[-1].new_value or "").strip() != current_text.strip():
        return [{"body": current_text.strip(), "author": "Ранее добавлено", "date": ""}]
    return entries


def _parse_inspection_schedule_marker(note: str | None) -> date | datetime | None:
    text = str(note or "").strip()
    prefix = "__inspection_schedule__:"
    if not text.startswith(prefix):
        return None
    payload = text[len(prefix):].splitlines()[0].strip()
    if not payload:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(payload, fmt)
            if fmt == "%Y-%m-%d":
                return parsed.date()
            return parsed
        except ValueError:
            continue
    return None


def _apartment_inspection_value(apartment: Apartment) -> date | datetime | None:
    values = _apartment_inspection_values(apartment)
    return min(values, key=lambda value: _inspection_sort_datetime(value) or datetime.max) if values else None


def _apartment_inspection_values(apartment: Apartment) -> list[date | datetime]:
    scheduled = _parse_inspection_schedule_marker(apartment.inspection_note)
    values: list[date | datetime] = [scheduled] if scheduled is not None else []
    for value in (apartment.inspection_date, apartment.first_inspection_date, apartment.reinspection_date):
        if value is not None:
            values.append(value)
    for match in re.finditer(r"Дополнительный осмотр:\s*(\d{2}\.\d{2}\.\d{4})", str(apartment.inspection_note or "")):
        parsed = parse_date(match.group(1))
        if parsed is not None:
            values.append(parsed)
    if apartment.first_inspection_present:
        values.extend(_inspection_dates_from_backup(apartment.inspection_note))
    unique: dict[date, date | datetime] = {}
    for value in values:
        calendar_date = value.date() if isinstance(value, datetime) else value
        unique.setdefault(calendar_date, value)
    return sorted(unique.values(), key=lambda value: _inspection_sort_datetime(value) or datetime.max)


def _inspection_dates_from_backup(note: str | None) -> list[date | datetime]:
    prefix = INSPECTION_DATES_BACKUP_PREFIX
    for line in str(note or "").splitlines():
        payload = line.strip()
        if not payload.startswith(prefix):
            continue
        try:
            raw_values = json.loads(payload[len(prefix):])
        except (TypeError, ValueError):
            return []
        if not isinstance(raw_values, list):
            return []
        values: list[date | datetime] = []
        for raw_value in raw_values[:MAX_APARTMENT_INSPECTIONS]:
            if not isinstance(raw_value, str):
                continue
            try:
                parsed_datetime = datetime.fromisoformat(raw_value)
            except ValueError:
                parsed_date = parse_date(raw_value)
                if parsed_date is not None:
                    values.append(parsed_date)
            else:
                values.append(parsed_datetime if "T" in raw_value or " " in raw_value else parsed_datetime.date())
        return values
    return []


def _set_inspection_dates_backup(note: str | None, values: list[date | datetime]) -> str | None:
    retained = [
        line.strip()
        for line in str(note or "").splitlines()
        if line.strip() and not line.strip().startswith(INSPECTION_DATES_BACKUP_PREFIX)
    ]
    unique: dict[date, date | datetime] = {}
    for value in values:
        calendar_date = value.date() if isinstance(value, datetime) else value
        if calendar_date not in unique or isinstance(value, datetime):
            unique[calendar_date] = value
    ordered_values = sorted(unique.values(), key=lambda value: _inspection_sort_datetime(value) or datetime.max)
    if ordered_values:
        payload = [value.isoformat() for value in ordered_values[:MAX_APARTMENT_INSPECTIONS]]
        retained.append(INSPECTION_DATES_BACKUP_PREFIX + json.dumps(payload, ensure_ascii=False))
    return "\n".join(retained) or None


def _remove_inspection_schedule_and_extra_dates(note: str | None) -> str | None:
    retained = []
    for line in str(note or "").splitlines():
        if line.strip().startswith("__inspection_schedule__:"):
            continue
        if re.fullmatch(r"\s*Дополнительный осмотр:\s*\d{2}\.\d{2}\.\d{4}\s*", line):
            continue
        retained.append(line.strip())
    return "\n".join(line for line in retained if line) or None


def _inspection_sort_datetime(value: date | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, datetime.max.time().replace(microsecond=0))


def _format_inspection_display_value(value: date | datetime | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        if value < datetime.now():
            return value.strftime("%d.%m.%Y")
        return value.strftime("%d.%m.%Y %H:%M")
    return value.strftime("%d.%m.%Y")


def _apartment_inspection_date(apartments: list[Apartment]) -> date | None:
    dates: list[date] = []
    for apartment in apartments:
        for value in _apartment_inspection_values(apartment):
            if isinstance(value, datetime):
                dates.append(value.date())
            elif isinstance(value, date):
                dates.append(value)
    return min(dates) if dates else None


def _apartment_inspection_display(apartments: list[Apartment]) -> str:
    values = [value for apartment in apartments for value in _apartment_inspection_values(apartment)]
    values = [value for value in values if value is not None]
    if not values:
        return "—"
    chosen = min(values, key=lambda value: _inspection_sort_datetime(value) or datetime.max)
    return _format_inspection_display_value(chosen)


def _apartment_inspection_displays(apartments: list[Apartment]) -> list[str]:
    values = [value for apartment in apartments for value in _apartment_inspection_values(apartment)]
    unique: dict[date, date | datetime] = {}
    for value in values:
        if value is None:
            continue
        calendar_date = value.date() if isinstance(value, datetime) else value
        if calendar_date not in unique or isinstance(value, datetime):
            unique[calendar_date] = value
    return [
        _format_inspection_display_value(value)
        for value in sorted(
            unique.values(),
            key=lambda value: _inspection_sort_datetime(value) or datetime.max,
        )
    ]


def _apartment_inspection_items(apartments: list[Apartment]) -> list[dict[str, str]]:
    values = [value for apartment in apartments for value in _apartment_inspection_values(apartment)]
    unique: dict[date, date | datetime] = {}
    for value in values:
        if value is None:
            continue
        calendar_date = value.date() if isinstance(value, datetime) else value
        if calendar_date not in unique or isinstance(value, datetime):
            unique[calendar_date] = value
    items: list[dict[str, str]] = []
    for value in sorted(unique.values(), key=lambda value: _inspection_sort_datetime(value) or datetime.max):
        label = _format_inspection_display_value(value)
        if isinstance(value, datetime):
            raw_value = value.date().isoformat()
        else:
            raw_value = value.isoformat()
        items.append({"label": label, "value": raw_value})
    return items


def _add_apartment_inspection_date(apartment: Apartment, inspection_date: date) -> bool:
    existing_dates = {
        value.date() if isinstance(value, datetime) else value
        for value in (
            _apartment_inspection_values(apartment)
            + ([] if apartment.first_inspection_present else _inspection_dates_from_backup(apartment.inspection_note))
        )
        if value is not None
    }
    if inspection_date in existing_dates:
        apartment.first_inspection_present = True
        return False
    if len(existing_dates) >= MAX_APARTMENT_INSPECTIONS:
        return False
    if apartment.inspection_date is None:
        apartment.inspection_date = inspection_date
    elif apartment.first_inspection_date is None:
        apartment.first_inspection_date = inspection_date
    elif apartment.reinspection_date is None:
        apartment.reinspection_date = inspection_date
    else:
        note = str(apartment.inspection_note or "").strip()
        line = f"Дополнительный осмотр: {inspection_date.strftime('%d.%m.%Y')}"
        if line not in note:
            apartment.inspection_note = f"{note}\n{line}".strip() if note else line
    if apartment.first_inspection_date is None:
        apartment.first_inspection_date = inspection_date
    apartment.first_inspection_present = True
    apartment.inspection_date_backup = apartment.inspection_date or apartment.first_inspection_date or inspection_date
    return True


def _remove_apartment_inspection_date(apartment: Apartment, inspection_date: date) -> bool:
    changed = False
    for field_name in ("inspection_date", "first_inspection_date", "reinspection_date"):
        value = getattr(apartment, field_name)
        if value == inspection_date:
            setattr(apartment, field_name, None)
            changed = True
    note = str(apartment.inspection_note or "")
    if note:
        target_extra_line = f"Дополнительный осмотр: {inspection_date.strftime('%d.%m.%Y')}"
        lines = note.splitlines()
        next_lines: list[str] = []
        for line in lines:
            if line.strip() == target_extra_line:
                changed = True
                continue
            marker_date = _parse_inspection_schedule_marker(line)
            marker_day = marker_date.date() if isinstance(marker_date, datetime) else marker_date
            if marker_day == inspection_date:
                changed = True
                continue
            next_lines.append(line)
        if changed:
            apartment.inspection_note = "\n".join(line.strip() for line in next_lines if line.strip()) or None
    backup_values = _inspection_dates_from_backup(apartment.inspection_note)
    retained_backup_values = [
        value
        for value in backup_values
        if (value.date() if isinstance(value, datetime) else value) != inspection_date
    ]
    if len(retained_backup_values) != len(backup_values):
        apartment.inspection_note = _set_inspection_dates_backup(apartment.inspection_note, retained_backup_values)
        changed = True
    if not _apartment_inspection_values(apartment):
        apartment.first_inspection_present = False
    return changed


def _apartment_inspection_status_class(status: str | None) -> str:
    if status == "Будет":
        return "status-pill-warning"
    if status == "Был":
        return "status-pill-danger"
    return "status-pill-muted"



def _group_remark_deadline(apartments: list[Apartment]) -> date | None:
    deadlines = [apartment.effective_app_deadline_date() for apartment in apartments]
    deadlines = [deadline for deadline in deadlines if deadline]
    return min(deadlines) if deadlines else None


def _deadline_status(deadline: date | None, stored_status: str | None = None) -> dict | None:
    # «Без замечаний» и пустой срок показываем как «Нет срока», без тревожной плашки.
    if not deadline:
        return None
    days_left = (deadline - date.today()).days
    if days_left < 0:
        return {"label": "Срок истёк", "class": "expired", "days_left": days_left}
    if days_left <= 15:
        return {"label": "Истекает", "class": "expiring", "days_left": days_left}
    return None


def _remark_deadline_status_for_group(apartments: list[Apartment], deadline: date | None, stored_status: str | None = None) -> dict | None:
    status = _deadline_status(deadline, stored_status)
    if status and _group_avr_status(apartments) == AVR_STATUS_SIGNED:
        return {"label": "Устранили", "class": "resolved", "days_left": status.get("days_left")}
    return status


def _app_deadline_display(apartment: Apartment) -> str:
    return apartment.app_deadline_label()


def _group_app_deadline_display(apartments: list[Apartment]) -> str:
    deadline = _group_remark_deadline(apartments)
    if deadline:
        return format_ru_date(deadline)
    for apartment in apartments:
        raw = str(getattr(apartment, "app_deadline_raw", None) or "").strip()
        if raw and not Apartment._is_no_deadline_text(raw):
            return raw
    return "Нет срока"


def _group_avr_status(apartments: list[Apartment]) -> str:
    if any(apartment.avr_status == AVR_STATUS_SIGNED for apartment in apartments):
        return AVR_STATUS_SIGNED
    return AVR_STATUS_NEEDED


def _group_avr_signed_date(apartments: list[Apartment]) -> date | None:
    dates = [apartment.avr_signed_date for apartment in apartments if apartment.avr_signed_date]
    return min(dates) if dates else None


def _group_has_dop_agreement_task(apartments: list[Apartment]) -> bool:
    for apartment in apartments:
        for task in apartment.tasks or []:
            if task.is_archived:
                continue
            if is_dop_agreement_point(task.work_point):
                return True
    return False


def _group_addendum_status(apartments: list[Apartment]) -> str:
    if _apartment_group_mode(apartments) != "АПП":
        return ADDENDUM_STATUS_NONE
    manual_statuses = [
        apartment.addendum_status or ADDENDUM_STATUS_NONE
        for apartment in apartments
        if getattr(apartment, "addendum_status_manual", False)
    ]
    if manual_statuses:
        if ADDENDUM_STATUS_SIGNED in manual_statuses:
            return ADDENDUM_STATUS_SIGNED
        if ADDENDUM_STATUS_NEEDED in manual_statuses:
            return ADDENDUM_STATUS_NEEDED
        return ADDENDUM_STATUS_NONE
    if _group_has_dop_agreement_task(apartments):
        return ADDENDUM_STATUS_NEEDED
    stored_statuses = [apartment.addendum_status or ADDENDUM_STATUS_NONE for apartment in apartments]
    if ADDENDUM_STATUS_SIGNED in stored_statuses:
        return ADDENDUM_STATUS_SIGNED
    if ADDENDUM_STATUS_NEEDED in stored_statuses:
        return ADDENDUM_STATUS_NEEDED
    return ADDENDUM_STATUS_NONE


def _group_addendum_signed_date(apartments: list[Apartment]) -> date | None:
    dates = [apartment.addendum_signed_date for apartment in apartments if apartment.addendum_signed_date]
    return min(dates) if dates else None


def _group_app_signed_date(apartments: list[Apartment]) -> date | None:
    dates = [apartment.deadline_date for apartment in apartments if apartment.deadline_date]
    return min(dates) if dates else None


def _group_app_status(apartments: list[Apartment]) -> str:
    if apartments and all(apartment.app_deadline_status == APP_DEADLINE_NO_REMARKS for apartment in apartments):
        return APP_DEADLINE_NO_REMARKS
    return APP_DEADLINE_NORMAL


def _app_status_label(status: str | None) -> str:
    return "Без замечаний" if status == APP_DEADLINE_NO_REMARKS else "Есть замечания"


def _group_app_deadline_status(apartments: list[Apartment]) -> str | None:
    deadline = _group_remark_deadline(apartments)
    if not deadline:
        return None
    days_left = (deadline - date.today()).days
    if days_left < 0:
        return APP_DEADLINE_EXPIRED
    if days_left <= 15:
        return APP_DEADLINE_EXPIRING
    return None


def _apartment_inspection_status(apartments: list[Apartment]) -> str | None:
    if apartments and any(_is_unsold_apartment(apartment) for apartment in apartments):
        return "не продана"
    values = [value for apartment in apartments for value in _apartment_inspection_values(apartment)]
    values = [value for value in values if value is not None]
    if values:
        now = to_moscow_datetime(utc_now()).replace(tzinfo=None)
        bookings=[booking for apartment in apartments for booking in apartment.inspection_bookings]
        completed_days={booking.slot.day for booking in bookings if booking.status=='completed'}
        pending_days={booking.slot.day for booking in bookings if booking.status=='booked'}
        if any(
            (converted := _inspection_sort_datetime(value)) is not None
            and (converted >= now if isinstance(value, datetime) else converted.date() >= now.date())
            and (converted.date() not in completed_days or converted.date() in pending_days)
            for value in values
        ):
            return "Будет"
        return "Был"
    if any(apartment.first_inspection_present or apartment.is_app_mode for apartment in apartments):
        return "Был"
    return "Не был"


def _is_app_inspection_locked(apartments: list[Apartment]) -> bool:
    return _apartment_group_mode(apartments) == "АПП" and _apartment_inspection_date(apartments) is not None


def _premise_label(apartment: Apartment) -> str:
    premise_type = apartment.premise_type or "apartment"
    if premise_type == "commercial":
        return "Комм"
    if premise_type == "storeroom":
        return "КЛ"
    if premise_type == "parking":
        return "П"
    return "кв"


def _apartment_contract_number(apartment: Apartment) -> str:
    premise_type = apartment.premise_type or "apartment"
    stored_contract_number = str(getattr(apartment, "contract_number", "") or "").strip()
    candidates = [
        str(apartment.apartment_number or "").strip(),
        str(apartment.construction_number or "").strip(),
    ]
    def format_contract_number(number: str) -> str:
        number = normalize_number_cell(number) or number
        if premise_type == "commercial":
            return number
        if premise_type == "storeroom":
            normalized = Apartment._number_without_prefix(number, "КЛ")
            normalized = normalize_number_cell(normalized) or normalized
            return f"Кладовка {normalized}"
        if premise_type == "parking":
            normalized = Apartment._number_without_prefix(number, "П")
            normalized = normalize_number_cell(normalized) or normalized
            return f"Парковка {normalized}"
        return f"Квартира {number}"

    if stored_contract_number:
        return format_contract_number(stored_contract_number)
    if premise_type == "commercial":
        return format_contract_number(candidates[0]) if candidates and candidates[0] else ""
    for value in candidates:
        match = re.search(r"\(([^()]+)\)", value)
        if match:
            number = match.group(1).strip()
            if number:
                return format_contract_number(number)
    for value in candidates:
        if value.count("/") == 1:
            right_part = value.rsplit("/", 1)[1].strip()
            if right_part:
                return format_contract_number(right_part)
    for value in candidates:
        if value:
            return format_contract_number(value)
    return ""


def _apartment_contract_input_value(apartment: Apartment) -> str:
    return _apartment_contract_number(apartment)


def _normalize_apartment_contract_form_value(apartment: Apartment, value: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    premise_type = apartment.premise_type or "apartment"
    lowered = text.lower().replace("ё", "е")
    prefixes = {
        "apartment": ("квартира", "кв."),
        "storeroom": ("кладовка", "кладовая", "кл."),
        "parking": ("парковка", "паркинг", "п."),
    }.get(premise_type, ())
    for prefix in prefixes:
        if lowered.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    if premise_type == "parking":
        text = Apartment._number_without_prefix(text, "П")
    elif premise_type == "storeroom":
        text = Apartment._number_without_prefix(text, "КЛ")
    return normalize_number_cell(text) or text


def _floor_from_construction_number(value: str | None) -> str:
    parts = [part.strip() for part in str(value or "").split("-")]
    return parts[1] if len(parts) >= 2 and parts[1] else ""


def _avr_floor(apartment: Apartment | None) -> str:
    if apartment is None:
        return ""
    return _floor_from_construction_number(apartment.construction_number) or (apartment.floor or "")


def _avr_owner_options(owner_name: str | None) -> list[str]:
    text = str(owner_name or "").strip()
    if not text:
        return []
    parts = [part.strip(" \t\r\n") for part in re.split(r"[\r\n;]+|\s+/\s+", text) if part.strip()]
    seen = set()
    options = []
    for part in parts:
        key = " ".join(part.lower().split())
        if key and key not in seen:
            seen.add(key)
            options.append(part)
    return options or [text]


def _contractor_point_options() -> list[dict[str, str]]:
    return _remark_point_options(min_number=10)


def _contractor_apartment_options(project_id: int) -> list[dict]:
    apartments = Apartment.query.filter(Apartment.project_id == project_id).all()
    groups: dict[str, list[Apartment]] = {}
    for apartment in apartments:
        if not _is_visible_apartment_row(apartment):
            continue
        groups.setdefault(_apartment_group_key(apartment), []).append(apartment)

    options = []
    for group in groups.values():
        representative = _pick_apartment_representative(group)
        options.append({
            "id": representative.id,
            "apartment_ids": sorted(apartment.id for apartment in group),
            "label": representative.full_label(),
            "building": str(representative.building or "").strip(),
            "entrance": str(representative.entrance or "").strip(),
            "floor": str(representative.floor or "").strip(),
            "finishing_type": str(representative.finishing_type or "").strip(),
            "number": re.sub(r"\D+", "", str(representative.apartment_number or representative.construction_number or "").strip()),
            "_sort_key": _apartment_sort_value(representative),
        })
    options.sort(key=lambda option: option["_sort_key"])
    return options


def _group_project_apartments(project_id: int, include_activity: bool = True) -> list[list[Apartment]]:
    load_options = [
        selectinload(Apartment.tasks).selectinload(Task.work_point),
        selectinload(Apartment.tasks).selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items),
    ]
    if include_activity:
        load_options.extend([
            selectinload(Apartment.tasks).selectinload(Task.comments),
            selectinload(Apartment.tasks).selectinload(Task.changes),
        ])
    apartments = (
        Apartment.query.options(*load_options)
        .filter(Apartment.project_id == project_id)
        .all()
    )
    groups: dict[str, list[Apartment]] = {}
    for apartment in apartments:
        if not _is_visible_apartment_row(apartment):
            continue
        groups.setdefault(_apartment_group_key(apartment), []).append(apartment)
    return list(groups.values())


def _apartment_group_contact_values(apartments: list[Apartment], field_name: str) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for apartment in apartments:
        raw_value = str(getattr(apartment, field_name, "") or "")
        parts = re.split(r"[,;\r\n]+", raw_value) if field_name == "phone" else raw_value.splitlines()
        for part in parts:
            value = part.strip()
            if field_name == "owner_name" and is_unsold_owner_name(value):
                continue
            normalized = value.casefold()
            if value and normalized not in seen:
                seen.add(normalized)
                values.append(value)
    return values


def _build_apartment_overview(apartment_or_group, include_activity: bool = True) -> dict:
    apartments = apartment_or_group if isinstance(apartment_or_group, list) else [apartment_or_group]
    apartment = _pick_apartment_representative(apartments)
    construction_numbers = {
        str(item.construction_number).strip() for item in apartments
        if str(item.construction_number or "").strip()
    }
    construction_number = str(apartment.construction_number or "").strip()
    if not construction_number and len(construction_numbers) == 1:
        construction_number = next(iter(construction_numbers))
    all_tasks = sorted(
        [task for item in apartments for task in list(item.tasks or [])],
        key=lambda task: (
            1 if task.is_done else 0,
            int(task.work_point.point_number) if task.work_point and str(task.work_point.point_number).isdigit() else 9999,
            task.created_at or datetime.min,
            task.id,
        ),
    )
    from app.work_points import is_retired_point_label
    tasks = [task for task in all_tasks if (task.source_sheet_name or "") != "apartment_history"
             and not (task.work_point and (is_retired_point_label(task.work_point.short_name)
                      or is_retired_point_label(task.work_point.original_column_name)
                      or str(task.work_point.point_number) == '16'))]
    active_tasks = [task for task in tasks if not task.is_archived and not task.is_missing_in_latest_sync]
    done_tasks = [task for task in active_tasks if task.is_done]
    left_tasks = [task for task in active_tasks if not task.is_done]
    problem_tasks = [task for task in active_tasks if task.status == "problem"]
    replaced_glass = [task.glass_measurement for task in tasks if task.glass_measurement and task.glass_measurement.status == GLASS_STATUS_REPLACED]
    ordered_glass = [task.glass_measurement for task in tasks if task.glass_measurement and task.glass_measurement.status == GLASS_STATUS_ORDERED]
    comments = []
    changes = []
    if include_activity:
        for task in tasks:
            for comment in task.comments:
                comments.append({"task": task, "comment": comment})
        for task in all_tasks:
            for change in task.changes:
                changes.append({"task": task, "change": change})
        comments.sort(key=lambda row: row["comment"].created_at, reverse=True)
        changes.sort(key=lambda row: row["change"].created_at, reverse=True)
    total = len(active_tasks)
    done = len(done_tasks)
    left = len(left_tasks)
    mode = _apartment_group_mode(apartments)
    percent = round((done / total * 100), 1) if total else (100 if mode == "АПП" else 0)
    remark_deadline = _group_remark_deadline(apartments)
    app_deadline_status = _group_app_deadline_status(apartments)
    app_status = _group_app_status(apartments)
    return {
        "apartment": apartment,
        "premise_label": _premise_label(apartment),
        "contract_number": _apartment_contract_number(apartment),
        "contract_number_input": _apartment_contract_input_value(apartment),
        "apartments": apartments,
        "group_count": len(apartments),
        "construction_number": construction_number,
        "owner_names": _apartment_group_contact_values(apartments, "owner_name"),
        "phones": _apartment_group_contact_values(apartments, "phone"),
        "mode": mode,
        "inspection_comment": _apartment_inspection_comment(apartments),
        "manual_comment": _apartment_manual_comment(apartments),
        "office_manager_comment": _apartment_office_manager_comment(apartments),
        "inspection_date": _apartment_inspection_date(apartments),
        "inspection_display": _apartment_inspection_display(apartments),
        "inspection_displays": _apartment_inspection_displays(apartments),
        "inspection_items": _apartment_inspection_items(apartments),
        "inspection_status": _apartment_inspection_status(apartments),
        "inspection_status_class": _apartment_inspection_status_class(_apartment_inspection_status(apartments)),
        "tasks": tasks,
        "active_tasks": active_tasks,
        "done_tasks": done_tasks,
        "left_tasks": left_tasks,
        "problem_tasks": problem_tasks,
        "comments": comments,
        "changes": changes,
        "total": total,
        "done": done,
        "left": left,
        "problem": len(problem_tasks),
        "percent": percent,
        "remark_deadline": remark_deadline,
        "remark_deadline_display": _group_app_deadline_display(apartments),
        "remark_deadline_status": _remark_deadline_status_for_group(apartments, remark_deadline, app_deadline_status),
        "app_signed_date": _group_app_signed_date(apartments),
        "app_status": app_status,
        "app_status_label": _app_status_label(app_status),
        "addendum_status": _group_addendum_status(apartments),
        "addendum_status_label": ADDENDUM_STATUS_LABELS.get(_group_addendum_status(apartments), "Нет"),
        "addendum_signed_date": _group_addendum_signed_date(apartments),
        "has_addendum_task": _group_has_dop_agreement_task(apartments),
        "avr_status": _group_avr_status(apartments),
        "avr_signed_date": _group_avr_signed_date(apartments),
        "show_avr": mode == "АПП" and (apartment.premise_type or "apartment") in {"apartment", "storeroom", "parking"} and app_status != APP_DEADLINE_NO_REMARKS,
        "po_status": _po_status_for_group(apartments, active_tasks),
        "has_ordered_glass": bool(ordered_glass),
        "has_replaced_glass": bool(replaced_glass),
        "glass_status_label": glass_measurement_action_label(replaced_glass[0] if replaced_glass else (ordered_glass[0] if ordered_glass else None)),
    }


def _load_apartment_group(apartment: Apartment, *load_options) -> list[Apartment]:
    # Grouping uses normalized numbers, including older imports with padded numbers.
    group_key = _apartment_group_key(apartment)
    candidates = Apartment.query.options(load_only(
        Apartment.apartment_number, Apartment.construction_number,
        Apartment.premise_type, Apartment.building, Apartment.source_row_id,
    )).filter_by(project_id=apartment.project_id).all()
    ids = [item.id for item in candidates if _apartment_group_key(item) == group_key]
    group = Apartment.query.options(*load_options).filter(
        Apartment.project_id == apartment.project_id, Apartment.id.in_(ids),
    ).all()
    return [item for item in group if _is_visible_apartment_row(item)] or [apartment]


def _apartment_live_stats_for_task(task: Task) -> dict[str, int | float] | None:
    if not task.apartment_id:
        return None
    apartment = db.session.get(Apartment, task.apartment_id)
    if not apartment:
        return None
    group = _load_apartment_group(
        apartment,
        selectinload(Apartment.tasks).selectinload(Task.work_point),
        selectinload(Apartment.tasks).selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items),
    )
    overview = _build_apartment_overview(group, include_activity=False)
    return {
        "total": overview["total"],
        "done": overview["done"],
        "left": overview["left"],
        "problem": overview["problem"],
        "percent": overview["percent"],
    }


@bp.route("/apartments")
@login_required
def apartments():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    entrance_options = sorted({
        entrance for (number,) in db.session.query(Apartment.construction_number).filter(
            Apartment.project_id == project.id,
            or_(Apartment.premise_type == "apartment", Apartment.premise_type.is_(None)),
        ).all()
        if (entrance := construction_entrance(number))
    }, key=int)
    is_mobile_request = _is_mobile_phone_request()
    has_active_filters = any(
        str(value or "").strip()
        for key, value in request.args.items()
        if key not in {"page", "_project"}
    )
    per_page = 10 if is_mobile_request else 20
    mobile_page = 1
    mobile_total_pages = 1
    mobile_pagination_args = request.args.to_dict(flat=False)
    mobile_pagination_args.pop("page", None)
    try:
        mobile_page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        mobile_page = 1

    groups = _group_project_apartments(project.id, include_activity=False)
    po_alert_count = 0
    if current_user.role in {ROLE_ADMIN, ROLE_MANAGER}:
        for group in groups:
            tasks = [
                task for apartment in group for task in apartment.tasks
                if (task.source_sheet_name or "") != "apartment_history"
                and not task.is_archived
                and not task.is_missing_in_latest_sync
            ]
            if _po_status_for_group(group, tasks) == PO_STATUS_TO_THROW:
                po_alert_count += 1

    if not has_active_filters:
        groups.sort(key=lambda group: _apartment_sort_value(_pick_apartment_representative(group)))
        total_count = len(groups)
        mobile_total_pages = max(1, (total_count + per_page - 1) // per_page)
        mobile_page = min(mobile_page, mobile_total_pages)
        start = (mobile_page - 1) * per_page
        visible_groups = groups[start:start + per_page]
        rows = [_build_apartment_overview(group, include_activity=False) for group in visible_groups]
        premise_selectors = []
        po_only = False
    else:
        rows, premise_selectors, po_only = _filtered_apartment_overview_rows(
            project.id, request.args, source_groups=groups
        )
        total_count = len(rows)
        mobile_total_pages = max(1, (total_count + per_page - 1) // per_page)
        mobile_page = min(mobile_page, mobile_total_pages)
        start = (mobile_page - 1) * per_page
        rows = rows[start:start + per_page]
    finishing_types = [
        x[0]
        for x in db.session.query(distinct(Apartment.finishing_type))
        .filter(Apartment.project_id == project.id, Apartment.finishing_type.isnot(None), Apartment.finishing_type != "")
        .order_by(Apartment.finishing_type.asc())
        .all()
    ]
    return render_template(
        "apartments.html",
        project=project,
        rows=rows,
        args=request.args,
        export_args=request.args.to_dict(flat=False),
        finishing_types=finishing_types,
        entrance_options=entrance_options,
        total_count=total_count,
        mobile_page=mobile_page,
        mobile_total_pages=mobile_total_pages,
        mobile_pagination_args=mobile_pagination_args,
        po_only=po_only,
        po_alert_count=po_alert_count,
        po_status_labels=PO_STATUS_LABELS,
        po_status_classes=PO_STATUS_CLASSES,
        avr_status_needed=AVR_STATUS_NEEDED,
        avr_status_signed=AVR_STATUS_SIGNED,
        app_deadline_normal=APP_DEADLINE_NORMAL,
        app_deadline_no_remarks=APP_DEADLINE_NO_REMARKS,
    )


def _apartment_overview_search_haystack(row: dict) -> str:
    values: list[str] = []
    for apartment in row.get("apartments") or []:
        values.extend([
            apartment.label(),
            apartment.full_label(),
            apartment.detail_label(),
            apartment.apartment_number or "",
            apartment.construction_number or "",
            apartment.owner_name or "",
            apartment.phone or "",
            apartment.finishing_type or "",
            apartment.comment or "",
            apartment.correction_comment or "",
        ])
    values.append(str(row.get("glass_status_label") or ""))
    values.append(str(row.get("mode") or ""))
    values.append(str(PO_STATUS_LABELS.get(row.get("po_status"), row.get("po_status") or "")))
    return " ".join(values).lower().replace("ё", "е")


def _inspection_sort_rank(row: dict, order: str) -> int:
    status = str(row.get("inspection_status") or "").strip()
    was_statuses = {"Был"}
    not_was_statuses = {"Не был", "Будет"}
    if order == "was_first":
        if status in was_statuses:
            return 0
        if status in not_was_statuses:
            return 1
        return 2
    if order == "not_was_first":
        if status in not_was_statuses:
            return 0
        if status in was_statuses:
            return 1
        return 2
    return 0


def _filtered_apartment_overview_rows(
    project_id: int,
    args,
    source_groups: list[list[Apartment]] | None = None,
) -> tuple[list[dict], list[dict], bool]:
    q = (args.get("q") or "").strip()
    q = re.sub(r"(?i)(?<!\w)k(?=\s*\d)", "к", q)
    premise_selectors, tail_query = parse_multi_premise_search(q)
    search_mode, search_value = detect_search_mode(q)
    if q.casefold().rstrip(".") in {"ком", "комм", "коммерция", "коммерции"}:
        search_mode, search_value = "premise_type", "commercial"

    po_only = args.get("po") == "1"
    inspection_filter = (args.get("inspection_status") or "").strip()
    inspection_order = (args.get("inspection_order") or "").strip()
    app_status_filter = (args.get("app_status") or "").strip()
    avr_status_filter = (args.get("avr_status") or "").strip()
    entrance_filter = avr_status_filter.removeprefix("entrance:") if avr_status_filter.startswith("entrance:") else ""
    po_status_filter = (args.get("po_status") or "").strip()
    if current_user.is_authenticated and current_user.role == ROLE_OFFICE:
        po_only = False
        po_status_filter = ""
    finishing_groups = set(get_multi_param_values(args, "finishing_group"))
    rows = []
    groups = source_groups if source_groups is not None else _group_project_apartments(project_id)
    structured_modes = {
        "premise_type", "premise_number", "premise_number_or_building",
        "commercial_pair", "construction_number", "typed_premise_number",
    }
    for group in groups:
        if premise_selectors and not any(
            premise_matches_selector(item, selector) for item in group for selector in premise_selectors
        ):
            continue
        if search_mode in structured_modes and (not premise_selectors or search_mode == "premise_type"):
            if not any(premise_matches_search(item, search_mode, search_value) for item in group):
                continue
        if entrance_filter and not any(
            (item.premise_type or "apartment") == "apartment"
            and construction_entrance(item.construction_number) == entrance_filter
            for item in group
        ):
            continue
        row = _build_apartment_overview(group, include_activity=source_groups is None)
        text_filter = tail_query if premise_selectors else search_value if search_mode not in structured_modes else ""
        if q and text_filter and text_filter.lower().replace("ё", "е") not in _apartment_overview_search_haystack(row):
            continue
        if po_only and row.get("po_status") != PO_STATUS_TO_THROW:
            continue
        if app_status_filter == "accepted" and row.get("mode") != "АПП":
            continue
        if app_status_filter == "not_accepted" and row.get("mode") != "не принята":
            continue
        if avr_status_filter == "with_remarks" and (row.get("mode") != "АПП" or row.get("app_status") != APP_DEADLINE_NORMAL):
            continue
        if avr_status_filter == APP_DEADLINE_NO_REMARKS and (row.get("mode") != "АПП" or row.get("app_status") != APP_DEADLINE_NO_REMARKS):
            continue
        if avr_status_filter in {AVR_STATUS_NEEDED, AVR_STATUS_SIGNED} and (not row.get("show_avr") or row.get("avr_status") != avr_status_filter):
            continue
        if avr_status_filter == "addendum" and not row.get("has_addendum_task"):
            continue
        if avr_status_filter == "addendum_signed" and (not row.get("has_addendum_task") or row.get("addendum_status") != ADDENDUM_STATUS_SIGNED):
            continue
        if avr_status_filter == "addendum_not_signed" and (not row.get("has_addendum_task") or row.get("addendum_status") == ADDENDUM_STATUS_SIGNED):
            continue
        if po_status_filter and row.get("po_status") != po_status_filter:
            continue
        if finishing_groups and not _apartment_row_matches_finishing_groups(row, finishing_groups):
            continue
        if inspection_filter == "was" and row.get("inspection_status") != "Был":
            continue
        if inspection_filter == "not_was" and row.get("inspection_status") not in {"Не был", "Будет"}:
            continue
        rows.append(row)

    if premise_selectors:
        rows.sort(
            key=lambda row: (
                next(
                    (
                        index
                        for index, selector in enumerate(premise_selectors)
                        if any(premise_matches_selector(item, selector) for item in row["apartments"])
                    ),
                    len(premise_selectors),
                ),
                _inspection_sort_rank(row, inspection_order),
                _apartment_sort_value(row["apartment"]),
            )
        )
    else:
        rows.sort(
            key=lambda row: (
                _inspection_sort_rank(row, inspection_order),
                _apartment_sort_value(row["apartment"]),
            )
        )
    return rows, premise_selectors, po_only


def _apartment_row_matches_finishing_groups(row: dict, finishing_groups: set[str]) -> bool:
    for apartment in row.get("apartments") or []:
        finish = str(apartment.finishing_type or "").strip()
        is_white = "бел" in finish.lower().replace("ё", "е")
        is_none = not finish
        if "white" in finishing_groups and is_white:
            return True
        if "none" in finishing_groups and is_none:
            return True
        if "clean" in finishing_groups and not is_white and not is_none:
            return True
    return False


def _apartments_export_filename_stem(project_name: str | None) -> str:
    text = str(project_name or "").strip()
    match = re.search(r"\b(\d+)\s+Квартал\s+(\d+)\b", text, flags=re.IGNORECASE)
    if match:
        return f"Квартал {match.group(1)}-{match.group(2)}"
    return _safe_filename_part(text or "квартиры")


@bp.route("/apartments/export")
@login_required
def apartments_export():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    rows, _premise_selectors, _po_only = _filtered_apartment_overview_rows(project.id, request.args)
    wb = Workbook()
    ws = wb.active
    ws.title = "Помещения"
    ws.append([
        "Помещение",
        "Отделка",
        "Режим",
        "Осмотр",
        "Срок устранения",
        "Комментарий",
    ])
    for row in rows:
        apartment = row["apartment"]
        ws.append([
            apartment.full_label(),
            apartment.finishing_type or "",
            row.get("mode") or "",
            row.get("inspection_status") or "",
            row.get("remark_deadline_display") or "",
            row.get("manual_comment") or row.get("inspection_comment") or "",
        ])
    _style_excel_header(ws)
    ws.column_dimensions["F"].width = 48
    filename = f"{_apartments_export_filename_stem(project.name)}_квартиры.xlsx"
    return _make_excel_response(wb, filename)


@bp.route("/avr", methods=["GET", "POST"])
@login_required
def avr():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if request.method == "POST" and current_user.role == "viewer":
        abort(403)

    apartments = _project_apartment_options(project.id)
    inspection_groups: dict[str, list[Apartment]] = {}
    for item in Apartment.query.filter_by(project_id=project.id).all():
        if _is_visible_apartment_row(item):
            inspection_groups.setdefault(_apartment_group_key(item), []).append(item)
    first_inspection_dates = {
        key: _apartment_inspection_date(group) for key, group in inspection_groups.items()
    }
    representative_name = format_avr_person_name(current_user.full_name, decline_surname=False)
    apartment_rows = []
    for apartment in apartments:
        number = apartment.apartment_number or apartment.construction_number or ""
        floor = _avr_floor(apartment)
        owner_options = _avr_owner_options(apartment.owner_name)
        first_inspection_date = first_inspection_dates.get(_apartment_group_key(apartment))
        inspection_date = format_input_date(first_inspection_date)
        apartment_rows.append(
            {
                "id": apartment.id,
                "label": apartment.label(),
                "premise_type": apartment.premise_type or "apartment",
                "number": number,
                "floor": floor,
                "owner": owner_options[0] if owner_options else (apartment.owner_name or ""),
                "owner_options": owner_options,
                "owner_selected": owner_options[:1] if owner_options else ([apartment.owner_name] if apartment.owner_name else []),
                "inspection_date": inspection_date,
                "address": project.address or "",
                "phrase": default_avr_phrase(first_inspection_date),
            }
        )

    selected_apartment = None
    selected_id = request.form.get("apartment_id") or request.args.get("apartment_id")
    if selected_id:
        try:
            selected_apartment = next((item for item in apartments if item.id == int(selected_id)), None)
        except ValueError:
            selected_apartment = None
    selected_inspection_date = first_inspection_dates.get(_apartment_group_key(selected_apartment)) if selected_apartment else None
    today_input = date.today().strftime("%Y-%m-%d")
    selected_floor = _avr_floor(selected_apartment) if selected_apartment else ""
    selected_owner_options = _avr_owner_options(selected_apartment.owner_name if selected_apartment else "")
    defaults = {
        "apartment_id": str(selected_apartment.id) if selected_apartment else "",
        "apartment_number": (selected_apartment.apartment_number or selected_apartment.construction_number or "") if selected_apartment else "",
        "floor": selected_floor,
        "premise_type": (selected_apartment.premise_type or "apartment") if selected_apartment else "apartment",
        "owner_name": (selected_owner_options[0] if selected_owner_options else (selected_apartment.owner_name or "")) if selected_apartment else "",
        "owner_options": selected_owner_options,
        "owner_selected": selected_owner_options[:1] if selected_owner_options else ([selected_apartment.owner_name] if selected_apartment and selected_apartment.owner_name else []),
        "developer_representative": representative_name,
        "act_date": today_input,
        "inspection_date": format_input_date(selected_inspection_date),
        "address": project.address or "",
        "completion_phrase": default_avr_phrase(selected_inspection_date),
    }

    if request.method == "POST":
        if selected_apartment is None:
            flash("Выберите квартиру для формирования АВР.", "warning")
            return render_template("avr.html", apartments=apartment_rows, defaults=defaults, today=today_input)

        representative_name = " ".join(request.form.get("developer_representative", representative_name).split())
        if not representative_name:
            flash("Укажите ФИО представителя застройщика.", "warning")
            return render_template("avr.html", apartments=apartment_rows,
                                   defaults=defaults | {"developer_representative": ""}, today=today_input)

        selected_owners = [owner.strip() for owner in request.form.getlist("owner_names") if owner.strip()]
        owner_name = "\n".join(selected_owners) if selected_owners else (request.form.get("owner_name") or "").strip()
        values = defaults | {
            "apartment_number": (request.form.get("apartment_number") or defaults["apartment_number"]).strip(),
            "floor": (request.form.get("floor") or defaults["floor"]).strip(),
            "premise_type": selected_apartment.premise_type or "apartment",
            "owner_name": owner_name,
            "owner_selected": selected_owners or ([owner_name] if owner_name else []),
            "developer_representative": representative_name,
            "act_date": format_doc_date(request.form.get("act_date") or today_input),
            "inspection_date": format_doc_date(selected_inspection_date),
            "address": (request.form.get("address") or project.address or "").strip(),
            "completion_phrase": completion_phrase_with_inspection_date(request.form.get("completion_phrase"), selected_inspection_date),
        }

        if (values["premise_type"] != "commercial" and not values["floor"]) or not values["owner_name"]:
            flash("Заполните этаж и ФИО собственника.", "warning")
            form_defaults = defaults | values
            return render_template("avr.html", apartments=apartment_rows, defaults=form_defaults, today=today_input)

        exports_dir = Path(current_app.config["EXPORT_FOLDER"]) / "avr"
        filename = safe_avr_filename(project.name, values["apartment_number"], selected_apartment.premise_type)
        output_path = exports_dir / filename
        try:
            if current_app.config.get("DEMO_MODE"):
                from app.crm_design import published_design

                design = published_design()
                filename_logo = design.get("logos", {}).get("sidebar") or design.get("logo")
                directory = current_app.config.get("DEMO_PUBLISHED_LOGO_DIR")
                logo_path = directory / filename_logo if directory and filename_logo else None
                build_avr_docx(output_path, values, replace_logo=True, logo_path=logo_path)
            else:
                build_avr_docx(output_path, values)
        except Exception as exc:
            current_app.logger.exception("AVR document generation failed")
            flash(f"Не удалось сформировать АВР: {exc}", "danger")
            return render_template("avr.html", apartments=apartment_rows, defaults=defaults, today=today_input)

        return send_file(output_path, as_attachment=True, download_name=filename)

    return render_template("avr.html", apartments=apartment_rows, defaults=defaults, today=today_input)


# Retired URLs deliberately remain unavailable, including direct downloads.
@bp.route("/documents")
@login_required
def documents():
    abort(404)


@bp.route("/documents/addendum", methods=["GET", "POST"])
@login_required
def documents_addendum():
    abort(404)


@bp.route("/documents/download/<path:filename>")
@login_required
def documents_download(filename: str):
    abort(404)


@bp.route("/apartments/<int:apartment_id>/po-status", methods=["POST"])
@login_required
def update_apartment_po_status(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    status = (request.form.get("po_status") or "").strip()
    if status not in PO_STATUS_LABELS:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_status = _build_apartment_overview(target_group).get("po_status")
    for item in group or [apartment]:
        item.po_status = status
        item.po_status_manual = True
    logged_change = _log_apartment_field_change(target_group, "po_status", old_status, status)
    history_entry = None
    if logged_change:
        history_entry = _build_change_history_entry(logged_change[0], task=logged_change[1], users_cache={})
    db.session.commit()
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": "Внутренний статус обновлён",
            "po_status": status,
            "po_label": PO_STATUS_LABELS.get(status, status),
            "history_entry": history_entry,
        })
    flash("Внутренний статус обновлён", "success")
    return redirect(request.referrer or url_for("main.apartments"))


@bp.route("/apartments/<int:apartment_id>/details", methods=["POST"])
@login_required
def update_apartment_details(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)

    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_overview = _build_apartment_overview(target_group, include_activity=False)
    old_owner = "\n".join(old_overview.get("owner_names") or [])
    old_phone = "\n".join(old_overview.get("phones") or [])
    old_contract_number = str(_pick_apartment_representative(target_group).contract_number or "").strip()
    old_construction_number = str(apartment.construction_number or "").strip()
    old_finish = str(_pick_apartment_representative(target_group).finishing_type or "").strip()
    old_mode = old_overview.get("mode") or ""

    owner_name = str(request.form.get("owner_name") or "").strip()
    phone = str(request.form.get("phone") or "").strip()
    contract_number = _normalize_apartment_contract_form_value(apartment, request.form.get("contract_number"))
    construction_number = str(request.form.get("construction_number", old_construction_number) or "").strip()
    finishing_type = str(request.form.get("finishing_type") or "").strip()
    mode_value = str(request.form.get("mode") or "").strip()
    if mode_value not in APARTMENT_DETAIL_MODE_LABELS:
        abort(400)

    def reject_details(message, status=400):
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), status
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))

    if any(len(value) > 255 for value in (owner_name, phone, finishing_type)) or any(len(value) > 80 for value in (contract_number, construction_number)):
        return reject_details("ФИО, телефон и отделка не должны превышать 255 символов, номера по договору и строительный — 80 символов.")

    # The card can display a construction number from another imported row
    # of the same premise. Submitting that unchanged display value is not an
    # identity edit of the representative row (which may have an empty number).
    displayed_construction_number = str(old_overview.get("construction_number") or "").strip()
    construction_changed = construction_number != displayed_construction_number

    if construction_changed and construction_number:
        duplicate = Apartment.query.filter(
            Apartment.project_id == project.id,
            Apartment.apartment_number == apartment.apartment_number,
            Apartment.construction_number == construction_number,
            Apartment.id != apartment.id,
        ).first()
        if duplicate:
            return reject_details("Помещение с таким строительным номером и номером квартиры уже существует.", 409)

    try:
        for item in target_group:
            item.owner_name = owner_name or None
            item.phone = phone or None
            item.contract_number = contract_number or None
            item.finishing_type = finishing_type or None
            item.is_unsold = mode_value == "unsold"
            item.is_app_mode = mode_value == "app"
            if mode_value != "app":
                item.addendum_status = ADDENDUM_STATUS_NONE
                item.addendum_signed_date = None
                item.addendum_status_manual = False

        # Construction numbers identify individual imported rows; changing the
        # selected record must not collapse other source rows in the same card.
        if construction_changed:
            apartment.construction_number = construction_number or None
        new_mode = APARTMENT_DETAIL_MODE_LABELS[mode_value]
        history_changes = [
            _log_apartment_field_change([apartment], "construction_number", old_construction_number, construction_number) if construction_changed else None,
            _log_apartment_field_change(target_group, "owner_name", old_owner, owner_name),
            _log_apartment_field_change(target_group, "phone", old_phone, phone),
            _log_apartment_field_change(target_group, "contract_number", old_contract_number, contract_number),
            _log_apartment_field_change(target_group, "finishing_type", old_finish, finishing_type),
            _log_apartment_field_change(target_group, "apartment_mode", old_mode, new_mode),
        ]
        db.session.commit()

    except IntegrityError:
        db.session.rollback()
        return reject_details("Помещение с таким строительным номером и номером квартиры уже существует.", 409)

    changed_count = sum(1 for item in history_changes if item)
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": "Данные помещения обновлены." if changed_count else "Данные помещения не изменились.",
            "changed": changed_count,
            "mode": new_mode,
            "owner_name": owner_name,
            "phone": phone,
            "contract_number": contract_number,
            "construction_number": construction_number,
            "finishing_type": finishing_type,
        })
    flash("Данные помещения обновлены." if changed_count else "Данные помещения не изменились.", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/inspection-status", methods=["POST"])
@login_required
def update_apartment_inspection_status(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    status = (request.form.get("inspection_status") or "").strip()
    if status not in {"was", "not_was"}:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    if _is_app_inspection_locked(target_group) and status != "not_was":
        message = "В режиме АПП осмотр с датой изменить нельзя"
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))
    old_status = _apartment_inspection_status(target_group) or ""
    if any(_is_unsold_apartment(item) for item in target_group):
        for item in target_group:
            item.first_inspection_present = False
            item.first_inspection_date = None
            item.inspection_date = None
            item.reinspection_date = None
            item.inspection_note = _remove_inspection_schedule_and_extra_dates(item.inspection_note)
        _log_apartment_field_change(target_group, "apartment_inspection_status", old_status, _apartment_inspection_status(target_group) or "")
        db.session.commit()
        flash("У непроданной квартиры осмотр фиксируется автоматически: Не был", "info")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))

    was_present = status == "was"
    for item in target_group:
        if was_present:
            item.first_inspection_present = True
            restored_date = _apartment_inspection_date([item]) or item.inspection_date_backup
            item.first_inspection_date = restored_date or date.today()
            item.inspection_date = restored_date or item.first_inspection_date
            item.inspection_date_backup = item.inspection_date
        else:
            previous_values = _apartment_inspection_values(item)
            previous_date = min(
                previous_values,
                key=lambda value: _inspection_sort_datetime(value) or datetime.max,
            ) if previous_values else item.inspection_date_backup
            if previous_date:
                item.inspection_date_backup = previous_date.date() if isinstance(previous_date, datetime) else previous_date
            item.inspection_note = _set_inspection_dates_backup(
                _remove_inspection_schedule_and_extra_dates(item.inspection_note),
                previous_values or ([previous_date] if previous_date else []),
            )
            item.first_inspection_present = False
            item.inspection_date = None
            item.first_inspection_date = None
            item.reinspection_date = None
            item.inspection_note = _remove_inspection_schedule_and_extra_dates(item.inspection_note)
            item.first_inspection_present = False
    new_status = _apartment_inspection_status(target_group) or ""
    history_change = _log_apartment_field_change(target_group, "apartment_inspection_status", old_status, new_status)
    db.session.commit()
    if _wants_json_response():
        overview = _build_apartment_overview(target_group)
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({
            "ok": True,
            "message": "Статус осмотра обновлён",
            "inspection_date": overview.get("inspection_date").isoformat() if overview.get("inspection_date") else "",
            "inspection_date_label": overview.get("inspection_display") or "—",
            "inspection_status": overview.get("inspection_status") or "",
            "inspection_status_class": overview.get("inspection_status_class") or "status-pill-muted",
            "history_entry": history_entry,
        })
    flash("Статус осмотра обновлён", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/inspection-date", methods=["POST"])
@login_required
def update_apartment_inspection_date(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)

    inspection_date = parse_date(request.form.get("inspection_date"))
    if inspection_date is None:
        message = "Выберите дату осмотра"
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    if _is_app_inspection_locked(target_group):
        message = "В режиме АПП осмотр с датой изменить нельзя"
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))
    old_date_label = ", ".join(_apartment_inspection_displays(target_group)) or "—"
    added_count = 0
    for item in target_group:
        if _add_apartment_inspection_date(item, inspection_date):
            added_count += 1
    if not added_count and all(
        inspection_date not in {
            value.date() if isinstance(value, datetime) else value
            for value in _apartment_inspection_values(item)
        }
        for item in target_group
    ):
        message = f"Можно добавить не более {MAX_APARTMENT_INSPECTIONS} дат осмотра"
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))
    new_date_label = ", ".join(_apartment_inspection_displays(target_group)) or "—"
    history_change = _log_apartment_field_change(target_group, "apartment_inspection_date", old_date_label, new_date_label)
    db.session.commit()

    message = "Дата осмотра добавлена" if added_count else "Такая дата осмотра уже есть"
    if _wants_json_response():
        overview = _build_apartment_overview(target_group)
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({
            "ok": True,
            "message": message,
            "inspection_date": inspection_date.isoformat() if inspection_date else "",
            "inspection_date_label": ", ".join(overview.get("inspection_displays") or []) or "—",
            "inspection_date_labels": overview.get("inspection_displays") or [],
            "inspection_items": overview.get("inspection_items") or [],
            "inspection_delete_url": url_for("main.delete_apartment_inspection_date", apartment_id=apartment.id),
            "inspection_max": MAX_APARTMENT_INSPECTIONS,
            "inspection_status": overview.get("inspection_status") or "",
            "inspection_status_class": overview.get("inspection_status_class") or "status-pill-muted",
            "history_entry": history_entry,
        })
    flash(message, "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/inspection-date/delete", methods=["POST"])
@login_required
def delete_apartment_inspection_date(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)

    inspection_date = parse_date(request.form.get("inspection_date"))
    if inspection_date is None:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    if _is_app_inspection_locked(target_group):
        message = "В режиме АПП осмотр с датой изменить нельзя"
        if _wants_json_response():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))

    old_date_label = ", ".join(_apartment_inspection_displays(target_group)) or "—"
    removed_count = 0
    for item in target_group:
        if _remove_apartment_inspection_date(item, inspection_date):
            removed_count += 1
    new_date_label = ", ".join(_apartment_inspection_displays(target_group)) or "—"
    history_change = _log_apartment_field_change(target_group, "apartment_inspection_date", old_date_label, new_date_label)
    db.session.commit()

    message = "Дата осмотра удалена" if removed_count else "Дата осмотра уже удалена"
    if _wants_json_response():
        overview = _build_apartment_overview(target_group)
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({
            "ok": True,
            "message": message,
            "inspection_date": overview.get("inspection_date").isoformat() if overview.get("inspection_date") else "",
            "inspection_date_label": ", ".join(overview.get("inspection_displays") or []) or "—",
            "inspection_date_labels": overview.get("inspection_displays") or [],
            "inspection_status": overview.get("inspection_status") or "",
            "inspection_status_class": overview.get("inspection_status_class") or "status-pill-muted",
            "history_entry": history_entry,
        })
    flash(message, "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/inspection-note", methods=["POST"])
@login_required
def update_apartment_inspection_note(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role in {ROLE_VIEWER, ROLE_SUPERVISOR} and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    note = (request.form.get("inspection_note") or "").strip()
    if len(note) > 4000:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_note = _apartment_inspection_comment(target_group) or ""
    updated_note = f"{old_note}\n\n{note}" if old_note and note else note
    for item in group or [apartment]:
        item.correction_comment = updated_note or None
    history_change = _log_apartment_field_change(target_group, "apartment_inspection_note", old_note, updated_note)
    db.session.commit()
    if _wants_json_response():
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({"ok": True, "message": "Комментарий сохранен", "inspection_note": updated_note, "comment_entry": {"body": note, "author": current_user.full_name or current_user.username, "date": format_ru_datetime(history_change[0].created_at) if history_change else format_ru_datetime()}, "history_entry": history_entry})
    flash("Комментарий сохранен", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/comment", methods=["POST"])
@login_required
def update_apartment_comment(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role in {ROLE_VIEWER, ROLE_SUPERVISOR} and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    comment = (request.form.get("apartment_comment") or "").strip()
    if len(comment) > 4000:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_comment = _apartment_manual_comment(target_group) or ""
    updated_comment = f"{old_comment}\n\n{comment}" if old_comment and comment else comment
    for item in group or [apartment]:
        item.comment = updated_comment or None
    history_change = _log_apartment_field_change(target_group, "apartment_comment", old_comment, updated_comment)
    db.session.commit()
    if _wants_json_response():
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({"ok": True, "message": "Комментарий сохранен", "comment": updated_comment, "comment_entry": {"body": comment, "author": current_user.full_name or current_user.username, "date": format_ru_datetime(history_change[0].created_at) if history_change else format_ru_datetime()}, "history_entry": history_entry})
    flash("Комментарий сохранен", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/office-manager-comment", methods=["POST"])
@login_required
def update_apartment_office_manager_comment(apartment_id: int):
    if current_user.role not in {ROLE_ADMIN, ROLE_OFFICE_MANAGER} and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    comment = (request.form.get("office_manager_comment") or "").strip()
    if len(comment) > 4000:
        abort(400)
    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_comment = _apartment_office_manager_comment(target_group) or ""
    updated_comment = f"{old_comment}\n\n{comment}" if old_comment and comment else comment
    for item in target_group:
        item.office_manager_comment = updated_comment or None
    history_change = _log_apartment_field_change(
        target_group, "apartment_office_manager_comment", old_comment, updated_comment
    )
    db.session.commit()
    if _wants_json_response():
        history_entry = _build_change_history_entry(history_change[0], task=history_change[1]) if history_change else None
        return jsonify({
            "ok": True,
            "message": "Комментарий сохранен",
            "office_manager_comment": updated_comment,
            "comment_entry": {"body": comment, "author": current_user.full_name or current_user.username, "date": format_ru_datetime(history_change[0].created_at) if history_change else format_ru_datetime()},
            "history_entry": history_entry,
        })
    flash("Комментарий сохранен", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/app-status", methods=["POST"])
@login_required
def update_apartment_app_status(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)

    status = (request.form.get("app_status") or APP_DEADLINE_NORMAL).strip()
    if status not in {APP_DEADLINE_NORMAL, APP_DEADLINE_NO_REMARKS}:
        abort(400)
    signed_date = parse_date(request.form.get("app_signed_date"))
    posted_deadline = parse_date(request.form.get("app_deadline_date"))
    calculated_deadline = signed_date + timedelta(days=60) if signed_date else None
    deadline_manual = (request.form.get("app_deadline_manual") or "").strip() == "1"
    if posted_deadline and posted_deadline != calculated_deadline:
        deadline_manual = True
    deadline_date = posted_deadline if deadline_manual else calculated_deadline

    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_overview = _build_apartment_overview(target_group, include_activity=False)
    old_signed_date = old_overview.get("app_signed_date")
    old_deadline = old_overview.get("remark_deadline")
    old_status = old_overview.get("app_status")
    old_avr_status = old_overview.get("avr_status")
    old_avr_signed_date = old_overview.get("avr_signed_date")

    for item in target_group:
        item.is_app_mode = True
        item.is_unsold = False
        item.deadline_date = signed_date
        if status == APP_DEADLINE_NO_REMARKS:
            item.app_deadline_status = APP_DEADLINE_NO_REMARKS
            item.app_deadline_date = None
            item.remark_deadline_date = None
            item.app_deadline_raw = "без замечаний"
            item.avr_status = AVR_STATUS_NEEDED
            item.avr_signed_date = None
        else:
            item.app_deadline_status = APP_DEADLINE_NORMAL
            item.app_deadline_date = deadline_date
            item.remark_deadline_date = deadline_date
            item.app_deadline_raw = None
            if item.avr_status != AVR_STATUS_SIGNED:
                item.avr_status = AVR_STATUS_NEEDED

    history_changes = [
        _log_apartment_field_change(
            target_group,
            "deadline_date",
            old_signed_date.isoformat() if old_signed_date else "",
            signed_date.isoformat() if signed_date else "",
        ),
        _log_apartment_field_change(
            target_group,
            "app_deadline_date",
            old_deadline.isoformat() if old_deadline else "",
            deadline_date.isoformat() if deadline_date and status != APP_DEADLINE_NO_REMARKS else "",
        ),
        _log_apartment_field_change(target_group, "app_deadline_status", old_status, status),
        _log_apartment_field_change(target_group, "avr_status", old_avr_status, _group_avr_status(target_group)),
        _log_apartment_field_change(
            target_group,
            "avr_signed_date",
            old_avr_signed_date.isoformat() if old_avr_signed_date else "",
            _group_avr_signed_date(target_group).isoformat() if _group_avr_signed_date(target_group) else "",
        ),
    ]
    db.session.commit()

    history_entry = None
    for history_change in history_changes:
        if history_change:
            history_entry = _build_change_history_entry(history_change[0], task=history_change[1], users_cache={})
            break
    message = "Данные АПП обновлены"
    if _wants_json_response():
        return jsonify({
            "ok": True,
            "message": message,
            "app_status": status,
            "app_status_label": _app_status_label(status),
            "app_signed_date": signed_date.isoformat() if signed_date else "",
            "app_signed_date_label": format_ru_date(signed_date) if signed_date else "—",
            "app_deadline_date": deadline_date.isoformat() if deadline_date and status != APP_DEADLINE_NO_REMARKS else "",
            "app_deadline_date_label": format_ru_date(deadline_date) if deadline_date and status != APP_DEADLINE_NO_REMARKS else "Нет срока",
            "show_avr": status != APP_DEADLINE_NO_REMARKS,
            "history_entry": history_entry,
        })
    flash(message, "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/avr-status", methods=["POST"])
@login_required
def update_apartment_avr_status(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    status = (request.form.get("avr_status") or "").strip()
    if status not in {AVR_STATUS_NEEDED, AVR_STATUS_SIGNED}:
        abort(400)
    signed_date = parse_date(request.form.get("avr_signed_date"))
    if status == AVR_STATUS_SIGNED and signed_date is None:
        signed_date = date.today()

    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    old_status = _group_avr_status(target_group)
    old_signed_date = next((item.avr_signed_date for item in target_group if item.avr_signed_date), None)
    for item in target_group:
        item.avr_status = status
        item.avr_signed_date = signed_date if status == AVR_STATUS_SIGNED else None
    status_history_change = _log_apartment_field_change(target_group, "avr_status", old_status, status)
    date_history_change = _log_apartment_field_change(
        target_group,
        "avr_signed_date",
        old_signed_date.isoformat() if old_signed_date else "",
        signed_date.isoformat() if signed_date and status == AVR_STATUS_SIGNED else "",
    )
    db.session.commit()
    if _wants_json_response():
        history_entry = None
        for history_change in (date_history_change, status_history_change):
            if history_change:
                history_entry = _build_change_history_entry(history_change[0], task=history_change[1], users_cache={})
                break
        return jsonify({
            "ok": True,
            "message": "Статус АВР обновлен",
            "avr_status": status,
            "avr_signed_date": signed_date.isoformat() if signed_date and status == AVR_STATUS_SIGNED else "",
            "avr_signed_date_label": format_ru_date(signed_date) if signed_date and status == AVR_STATUS_SIGNED else "",
            "history_entry": history_entry,
        })
    flash("Статус АВР обновлен", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>/addendum-status", methods=["POST"])
@login_required
def update_apartment_addendum_status(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    status = (request.form.get("addendum_status") or "").strip()
    if status not in {ADDENDUM_STATUS_NONE, ADDENDUM_STATUS_NEEDED, ADDENDUM_STATUS_SIGNED}:
        abort(400)
    signed_date = parse_date(request.form.get("addendum_signed_date"))
    if status == ADDENDUM_STATUS_SIGNED and signed_date is None:
        signed_date = date.today()

    group_key = _apartment_group_key(apartment)
    group = [
        item
        for item in Apartment.query.filter(Apartment.project_id == project.id).all()
        if _is_visible_apartment_row(item) and _apartment_group_key(item) == group_key
    ]
    target_group = group or [apartment]
    if _apartment_group_mode(target_group) != "АПП":
        abort(400)
    old_status = _group_addendum_status(target_group)
    old_signed_date = _group_addendum_signed_date(target_group)
    for item in target_group:
        item.addendum_status = status
        item.addendum_signed_date = signed_date if status == ADDENDUM_STATUS_SIGNED else None
        item.addendum_status_manual = True
    status_history_change = _log_apartment_field_change(target_group, "addendum_status", old_status, status)
    date_history_change = _log_apartment_field_change(
        target_group,
        "addendum_signed_date",
        old_signed_date.isoformat() if old_signed_date else "",
        signed_date.isoformat() if signed_date and status == ADDENDUM_STATUS_SIGNED else "",
    )
    db.session.commit()
    if _wants_json_response():
        history_entry = None
        for history_change in (date_history_change, status_history_change):
            if history_change:
                history_entry = _build_change_history_entry(history_change[0], task=history_change[1], users_cache={})
                break
        return jsonify({
            "ok": True,
            "message": "Статус доп. соглашения обновлен",
            "addendum_status": status,
            "addendum_status_label": ADDENDUM_STATUS_LABELS.get(status, status),
            "addendum_signed_date": signed_date.isoformat() if signed_date and status == ADDENDUM_STATUS_SIGNED else "",
            "addendum_signed_date_label": format_ru_date(signed_date) if signed_date and status == ADDENDUM_STATUS_SIGNED else "",
            "history_entry": history_entry,
        })
    flash("Статус доп. соглашения обновлен", "success")
    return redirect(request.referrer or url_for("main.apartment_detail", apartment_id=apartment.id))


@bp.route("/apartments/<int:apartment_id>")
@login_required
def apartment_detail(apartment_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    apartment = db.session.get(Apartment, apartment_id) or abort(404)
    if apartment.project_id != project.id:
        abort(404)
    group = _load_apartment_group(
        apartment,
        selectinload(Apartment.tasks).selectinload(Task.work_point),
        selectinload(Apartment.tasks).selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items),
        selectinload(Apartment.tasks).selectinload(Task.responsible),
        selectinload(Apartment.tasks).selectinload(Task.comments).selectinload(TaskComment.user),
        selectinload(Apartment.tasks).selectinload(Task.changes),
    )
    overview = _build_apartment_overview(group)
    if not can_view_task_comments(current_user):
        overview["comments"] = []
    apartment_comment_entries = {
        "office": _apartment_comment_entries(overview["changes"], "apartment_comment", overview["manual_comment"] or ""),
        "engineers": _apartment_comment_entries(overview["changes"], "apartment_inspection_note", overview["inspection_comment"] or ""),
        "office_manager": _apartment_comment_entries(overview["changes"], "apartment_office_manager_comment", overview["office_manager_comment"] or ""),
    }
    users_cache: dict[int, str] = {}
    history_scope = history_access(current_user, "apartments")
    history_entries_all = [
        _build_change_history_entry(item["change"], task=item["task"], users_cache=users_cache)
        for item in overview["changes"]
        if not _is_legacy_problem_comment_change(item["change"], item["task"])
        and _history_change_visible_to_current_user(item["change"], history_scope)
        and not (current_user.role in OFFICE_ROLES and item["change"].field_name == "po_status")
    ]
    history_page = max(request.args.get("history_page", 1, type=int), 1)
    history_per_page = 12
    history_total = len(history_entries_all)
    history_pages = max((history_total + history_per_page - 1) // history_per_page, 1)
    if history_page > history_pages:
        history_page = history_pages
    history_start = (history_page - 1) * history_per_page
    history_entries = history_entries_all[history_start:history_start + history_per_page]
    requested_back_url = request.args.get("back")
    back_url = requested_back_url if _is_local_redirect(requested_back_url) else url_for("main.apartments")
    return render_template(
        "apartment_detail.html",
        row=overview,
        apartment_comment_entries=apartment_comment_entries,
        history_entries=history_entries,
        history_scope=history_scope,
        history_page=history_page,
        history_pages=history_pages,
        apartment=overview["apartment"],
        back_url=back_url,
        today=date.today(),
        po_status_labels=PO_STATUS_LABELS,
        po_status_classes=PO_STATUS_CLASSES,
        avr_status_needed=AVR_STATUS_NEEDED,
        avr_status_signed=AVR_STATUS_SIGNED,
        app_deadline_normal=APP_DEADLINE_NORMAL,
        app_deadline_no_remarks=APP_DEADLINE_NO_REMARKS,
        addendum_status_none=ADDENDUM_STATUS_NONE,
        addendum_status_needed=ADDENDUM_STATUS_NEEDED,
        addendum_status_signed=ADDENDUM_STATUS_SIGNED,
    )


@bp.route("/apartments/<int:apartment_id>/source-table/export")
@login_required
def apartment_source_export(apartment_id):
    if not can_export(current_user):
        abort(403)
    project=selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    apartment = db.session.get(Apartment,apartment_id) or abort(404)
    if apartment.project_id!=project.id or not _is_visible_apartment_row(apartment):
        abort(404)
    key=_apartment_group_key(apartment)
    group=[item for item in Apartment.query.filter_by(project_id=project.id).all()
           if _is_visible_apartment_row(item) and _apartment_group_key(item)==key]
    tasks=Task.query.options(selectinload(Task.work_point)).filter(Task.project_id==project.id,
        Task.apartment_id.in_([item.id for item in group]),Task.is_archived.is_(False),
        Task.is_missing_in_latest_sync.is_(False)).order_by(Task.id).all()
    from app.services.excel_export import export_apartment_source_table
    filename=f"{project.name}_{apartment.label()}_таблица"
    path=export_apartment_source_table(group,tasks,filename)
    try:
        payload = BytesIO(path.read_bytes())
    finally:
        path.unlink(missing_ok=True)
    download_name = f"{path.stem.rsplit('_', 1)[0]}.xlsx"
    return send_file(payload, as_attachment=True, download_name=download_name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.post("/apartments/remarks/export", endpoint="apartments_remarks_export", defaults={"apartment_id": None})
@bp.route("/apartments/<int:apartment_id>/remarks/export")
@login_required
def apartment_remarks_export(apartment_id: int | None):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    bulk = apartment_id is None
    if bulk:
        selection = request.form.get("apartment_ids", "")
        if not re.fullmatch(r"[1-9][0-9]{0,9}(?:,[1-9][0-9]{0,9})*", selection):
            abort(400)
        selected_ids = set(map(int, selection.split(",")))
    else:
        selected_ids = {apartment_id}
    project_apartments = Apartment.query.filter_by(project_id=project.id).order_by(Apartment.id).all()
    selected = {
        item.id: item for item in project_apartments
        if item.id in selected_ids and (not bulk or _is_visible_apartment_row(item))
    }
    if selected.keys() != selected_ids:
        abort(404)
    group_keys = {_apartment_group_key(item) for item in selected.values()}
    matching = {
        item.id: key for item in project_apartments
        if (key := _apartment_group_key(item)) in group_keys and _is_visible_apartment_row(item)
    }
    apartment_ids = list(matching) or list(selected_ids)
    tasks = (
        Task.query.join(Apartment).join(WorkPoint)
        .options(
            selectinload(Task.apartment).selectinload(Apartment.contractors),
            selectinload(Task.work_point).selectinload(WorkPoint.contractors),
            selectinload(Task.responsible),
        )
        .filter(
            Task.project_id == project.id,
            Task.apartment_id.in_(apartment_ids),
            Task.is_archived.is_(False),
        )
        .order_by(
            cast(WorkPoint.point_number, Integer).asc(),
            WorkPoint.point_number.asc(),
            Task.updated_at.desc(),
        )
        .all()
    )
    if bulk:
        groups_with_tasks = {matching[task.apartment_id] for task in tasks}
        empty_groups = {}
        for item in selected.values():
            key = matching[item.id]
            if key not in groups_with_tasks:
                empty_groups.setdefault(key, item)
        path = export_remark_tasks_excel(
            tasks, f"{project.name}_замечания_по_помещениям",
            title="Замечания по выбранным помещениям",
            empty_apartments=empty_groups.values(), unique_file=True,
        )
        try:
            payload = BytesIO(path.read_bytes())
        finally:
            path.unlink(missing_ok=True)
        download_name = f"{path.stem.rsplit('_', 1)[0]}.xlsx"
        return send_file(payload, as_attachment=True, download_name=download_name)
    apartment = selected[apartment_id]
    premise_label = apartment.full_label() if apartment.premise_type == "commercial" else apartment.label()
    filename_prefix = f"{project.name}_{premise_label}_помещение_замечания"
    path = export_remark_tasks_excel(tasks, filename_prefix, title=f"Карточка помещения: {premise_label}")
    return send_file(path, as_attachment=True, download_name=Path(path).name)


@bp.route("/report")
@login_required
def work_report():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    today = date.today()
    start = today - timedelta(days=55)
    # Every terminal workflow status represents completed work.  Restricting
    # this list to ``done``/``concession`` made reports empty for tasks moved
    # to finishers, contractor, or guarantee after completion.
    report_statuses = tuple(DONE_STATUSES)
    tasks = (
        Task.query.join(Apartment)
        .join(WorkPoint)
        .filter(
            Task.project_id == project.id,
            Task.is_done.is_(True),
            Task.status.in_(report_statuses),
            non_dop_agreement_work_point_clause(),
            Task.completed_date.isnot(None),
            Task.completed_date >= start,
        )
        .order_by(Task.completed_date.desc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc())
        .all()
    )
    buckets = []
    bucket_index = 1
    cursor = today
    while cursor >= start:
        period_start = cursor - timedelta(days=6)
        period_tasks = [task for task in tasks if period_start <= task.completed_date.date() <= cursor]
        buckets.append({"index": bucket_index, "start": period_start, "end": cursor, "tasks": period_tasks})
        bucket_index += 1
        cursor = period_start - timedelta(days=1)
    return render_template("work_report.html", buckets=buckets, project=project)


@bp.route("/report/export")
@login_required
def work_report_export():
    if current_user.role != ROLE_ADMIN and current_user.role not in OFFICE_MANAGER_ROLES and not getattr(g, "role_access_granted", False):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    today = date.today()
    week = request.args.get("week", type=int)
    all_statuses = request.args.get("all_statuses") == "1"
    include_executor = request.args.get("include_executor") == "1"
    if week and week > 0:
        end = today - timedelta(days=(week - 1) * 7)
        start = end - timedelta(days=6)
        filename_prefix = f"{project.name}_отчет_{start.strftime('%d.%m.%Y')}-{end.strftime('%d.%m.%Y')}"
    elif all_statuses:
        start = today - timedelta(days=55)
        end = today
        filename_prefix = f"{project.name}_отчет_все замечания"
    else:
        start = today - timedelta(days=55)
        end = today
        filename_prefix = f"{project.name}_отчет_весь период"
    if week and week > 0:
        # Недельные ссылки остаются прежними: это история выполненных работ.
        base_query = Task.query.filter(
            Task.project_id == project.id,
            Task.is_done.is_(True),
            Task.status.in_(DONE_STATUSES),
            Task.work_point.has(non_dop_agreement_work_point_clause()),
            Task.completed_date.isnot(None),
            Task.completed_date >= start,
            Task.completed_date <= end + timedelta(days=1),
        )
        split_by_status = False
    elif all_statuses:
        # Общий десктопный отчёт содержит все актуальные замечания независимо от статуса.
        base_query = Task.query.filter(
            Task.project_id == project.id,
            Task.is_archived.is_(False),
            Task.work_point.has(non_dop_agreement_work_point_clause()),
        )
        split_by_status = True
    else:
        # Мобильная общая выгрузка остаётся без изменений.
        base_query = Task.query.filter(
            Task.project_id == project.id,
            Task.is_done.is_(True),
            Task.status.in_(DONE_STATUSES),
            Task.work_point.has(non_dop_agreement_work_point_clause()),
            Task.completed_date.isnot(None),
            Task.completed_date >= start,
            Task.completed_date <= end + timedelta(days=1),
        )
        split_by_status = False
    task_count, last_updated = base_query.with_entities(func.count(Task.id), func.max(Task.updated_at)).one()
    cache_stamp = last_updated.strftime("%Y%m%d%H%M%S") if last_updated else "empty"
    cache_key = (
        f"report-v6-done-executor-only-all-statuses-{int(split_by_status)}"
        f"_executor-{int(include_executor)}_count-{task_count}_updated-{cache_stamp}"
    )
    path = build_export_path(filename_prefix, cache_key=cache_key)
    download_name = f"{_safe_filename_part(filename_prefix)}_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
    if path.exists():
        return send_file(path, as_attachment=True, download_name=download_name)
    tasks = (
        base_query.options(selectinload(Task.apartment), selectinload(Task.responsible))
        .join(Apartment)
        .order_by(Task.completed_date.desc(), cast(Apartment.apartment_number, Integer).asc(), Apartment.apartment_number.asc())
        .all()
    )
    path = export_report_tasks_excel(
        tasks,
        filename_prefix,
        cache_key=cache_key,
        split_by_status=split_by_status,
        include_executor=include_executor,
    )
    return send_file(path, as_attachment=True, download_name=download_name)


def _delete_task_with_relations(task: Task, project_id: int) -> None:
    repeat_tasks = Task.query.filter(
        Task.project_id == project_id,
        Task.glass_parent_task_id == task.id,
    ).all()
    related_task_ids = [task.id, *(repeat_task.id for repeat_task in repeat_tasks if repeat_task.id)]
    SyncConflict.query.filter(SyncConflict.task_id.in_(related_task_ids)).delete(synchronize_session=False)
    for repeat_task in repeat_tasks:
        for writeoff in list(repeat_task.material_writeoffs):
            writeoff.tasks.remove(repeat_task)
        db.session.delete(repeat_task)

    _record_simple_deletion(
        "task_delete",
        "task",
        task,
        f"Замечание #{task.id}",
        f"Удалено ручное замечание: {(task.description or task.source_cell_value or '')[:180]}",
        project_id=project_id,
        extra={
            "apartment_label": task.apartment.label() if task.apartment else None,
            "work_point": task.work_point.display_name if task.work_point else None,
            "comments": _snapshot_children(task.comments),
            "changes": _snapshot_children(task.changes),
            "glass_measurement": (
                _snapshot_model(
                    task.glass_measurement,
                    extra={"items": _snapshot_children(task.glass_measurement.items)},
                )
                if task.glass_measurement
                else None
            ),
            "material_writeoff_ids": [writeoff.id for writeoff in list(task.material_writeoffs)],
            "comment_count": len(task.comments),
            "change_count": len(task.changes),
        },
    )
    for writeoff in list(task.material_writeoffs):
        writeoff.tasks.remove(task)
    db.session.delete(task)


@bp.route("/tasks/delete-selected", methods=["POST"])
@login_required
def tasks_bulk_delete():
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)

    next_url = request.form.get("next")
    task_ids = _selected_task_ids_from_form()
    if not task_ids:
        flash("Выберите хотя бы одно замечание для удаления", "warning")
        return _safe_redirect(next_url, "main.task_list")

    order_map = {task_id: index for index, task_id in enumerate(task_ids)}
    tasks = (
        Task.query.options(
            selectinload(Task.apartment),
            selectinload(Task.work_point),
            selectinload(Task.comments),
            selectinload(Task.changes),
            selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items),
        )
        .filter(Task.project_id == project.id, Task.id.in_(task_ids))
        .all()
    )
    tasks.sort(key=lambda task: order_map.get(task.id, len(order_map)))

    if not tasks:
        flash("Выбранные замечания не найдены", "warning")
        return _safe_redirect(next_url, "main.task_list")

    deleted_count = 0
    for task in tasks:
        _delete_task_with_relations(task, project.id)
        deleted_count += 1

    if deleted_count:
        db.session.commit()

    if deleted_count == 1:
        flash("Замечание удалено", "success")
    elif deleted_count > 1:
        flash(f"Удалено замечаний: {deleted_count}", "success")

    return _safe_redirect(next_url, "main.task_list")


@bp.route("/tasks/<int:task_id>")
@login_required
def task_detail(task_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    ensure_default_categories()
    db.session.commit()
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if current_user.role in WORKER_ROLES and task.responsible_id != current_user.id:
        abort(403)
    edit_form = TaskEditForm(obj=task)
    edit_form.responsible_id.choices = [("", "Не назначен")] + [
        (str(u.id), u.full_name or u.username)
        for u in _active_users_for_project(project.id)
    ]
    edit_form.responsible_id.data = str(task.responsible_id or "")
    edit_form.planned_date.data = task.planned_date.isoformat() if task.planned_date else ""
    comment_form = CommentForm()
    history_scope = history_access(current_user, "remarks")
    visible_changes = [
        change
        for change in task.changes
        if not _is_legacy_problem_comment_change(change, task)
        and _history_change_visible_to_current_user(change, history_scope)
    ]
    users_cache: dict[int, str] = {}
    history_entries = [_build_change_history_entry(change, task=task, users_cache=users_cache) for change in visible_changes]
    other_tasks = (
        Task.query.join(WorkPoint)
        .options(selectinload(Task.work_point), selectinload(Task.glass_measurement).selectinload(GlassMeasurement.items))
        .filter(
            Task.project_id == project.id,
            Task.apartment_id == task.apartment_id,
            Task.id != task.id,
            Task.is_archived.is_(False),
        )
        .order_by(Task.is_done.asc(), WorkPoint.point_number.asc(), Task.updated_at.desc())
        .limit(30)
        .all()
    )
    requested_back_url = request.args.get("back")
    back_url = requested_back_url if _is_local_redirect(requested_back_url) else url_for("main.task_list")
    return render_template(
        "task_detail.html",
        task=task,
        edit_form=edit_form,
        comment_form=comment_form,
        visible_comments=list(task.comments) if can_view_task_comments(current_user) else [],
        points=_remark_point_options(min_number=10),
        visible_changes=visible_changes,
        history_scope=history_scope,
        history_entries=history_entries,
        other_open_tasks=other_tasks,
        back_url=back_url,
        can_delete_task=current_user.role != "viewer",
        can_change_point=role_section_access("main.update_task_point") and can_change_task(current_user, task),
        can_manage_comments=can_view_task_comments(current_user) and can_change_task(current_user, task),
    )


@bp.route("/tasks/<int:task_id>/delete", methods=["POST"])
@login_required
def task_delete(task_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role == "viewer" and not getattr(g, "role_access_granted", False):
        abort(403)
    task = (
        Task.query.filter(Task.id == task_id, Task.project_id == project.id)
        .first()
        or abort(404)
    )
    apartment_id = task.apartment_id
    _delete_task_with_relations(task, project.id)
    db.session.commit()
    if _wants_json_response():
        return jsonify(ok=True, message="Замечание удалено", redirect_url=(
            url_for("main.apartment_detail", apartment_id=apartment_id) if apartment_id
            else url_for("main.task_list")
        ))
    flash("Замечание удалено", "success")
    if apartment_id:
        return redirect(url_for("main.apartment_detail", apartment_id=apartment_id))
    return _safe_redirect(request.form.get("next"), "main.task_list")


@bp.route("/tasks/<int:task_id>/update", methods=["POST"])
@login_required
def update_task(task_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    form = TaskEditForm()
    form.responsible_id.choices = [("", "Не назначен")] + [
        (str(u.id), u.full_name or u.username)
        for u in _active_users_for_project(project.id)
    ]
    if form.validate_on_submit():
        fields = {
            "status": form.status.data,
            "priority": form.priority.data,
            "responsible_id": int(form.responsible_id.data) if form.responsible_id.data else None,
            "planned_date": parse_date(form.planned_date.data),
            "comment": form.comment.data,
        }
        if fields["responsible_id"]:
            responsible = db.session.get(User, fields["responsible_id"])
            if not _user_can_work_in_project(responsible, project):
                flash("Выберите корректного исполнителя", "danger")
                return redirect(url_for("main.task_detail", task_id=task.id))
        for field, new_value in fields.items():
            old_value = getattr(task, field)
            if old_value != new_value:
                setattr(task, field, new_value)
                log_change(task, "field_update", field, old_value, new_value)
        if is_problem_details_required(task.status, task.comment):
            flash("Для статуса 'Проблема' нужно заполнить описание проблемы", "danger")
            return redirect(url_for("main.task_detail", task_id=task.id))
        from app.services.reopened_remarks import restore_reopened_remark
        restore_reopened_remark(task, task.status, current_user.id)
        task.is_done = task.status in DONE_STATUSES
        if task.is_done and not task.completed_date:
            task.completed_date = utc_now()
        if not task.is_done and task.completed_date:
            task.completed_date = None
        task.manually_edited = True
        db.session.commit()
        flash("Карточка задачи обновлена", "success")
    else:
        flash("Проверьте поля формы", "danger")
    return redirect(url_for("main.task_detail", task_id=task.id))


@bp.route("/tasks/<int:task_id>/point", methods=["POST"])
@login_required
def update_task_point(task_id: int):
    wants_json = _wants_json_response()
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    point_number = (request.form.get("point_number") or "").strip()
    if not point_number.isdigit() or int(point_number) < 10:
        if wants_json:
            return jsonify(ok=False, message="Выберите корректный пункт с 10-го и дальше."), 400
        flash("Выберите корректный пункт", "danger")
        return redirect(url_for("main.task_detail", task_id=task.id, back=request.form.get("next")))
    old_point = task.work_point
    new_point = _resolve_remark_work_point(point_number)
    if new_point is None:
        if wants_json:
            return jsonify(ok=False, message="Выберите корректный пункт с 10-го и дальше."), 400
        flash("Выберите корректный пункт", "danger")
        return redirect(url_for("main.task_detail", task_id=task.id, back=request.form.get("next")))
    if old_point and old_point.id == new_point.id:
        if wants_json:
            return jsonify(ok=True, changed=False, point_number=point_number, label=new_point.display_name, message="Пункт не изменился.")
        flash("Пункт не изменился", "info")
        return redirect(url_for("main.task_detail", task_id=task.id, back=request.form.get("next")))
    old_label = old_point.display_name if old_point else ""
    new_label = new_point.display_name
    task.work_point = new_point
    task.work_point_id = new_point.id
    if task.remark_point_review:
        from app.services.remark_catalog import fingerprint
        task.remark_point_review.corrected_point_id = new_point.id
        task.remark_point_review.fingerprint = fingerprint(task)
        task.remark_point_review.user_id = current_user.id
    task.manually_edited = True
    log_change(task, "field_update", "work_point", old_label, new_label)
    db.session.commit()
    if wants_json:
        return jsonify(ok=True, changed=True, point_number=point_number, label=new_label, message="Пункт замечания обновлен.")
    flash("Пункт замечания обновлен", "success")
    return redirect(url_for("main.task_detail", task_id=task.id, back=request.form.get("next")))


@bp.route("/tasks/<int:task_id>/comment", methods=["POST"])
@login_required
def add_task_comment(task_id: int):
    if not can_view_task_comments(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    form = CommentForm()
    wants_json = _wants_json_response()
    if form.validate_on_submit():
        comment = TaskComment(task_id=task.id, user_id=current_user.id, body=form.body.data)
        db.session.add(comment)
        log_change(task, "comment_added", "comment", "", form.body.data)
        db.session.commit()
        if wants_json:
            history_change = next((change for change in reversed(task.changes) if change.action == "comment_added"), None)
            history_entry = _build_change_history_entry(history_change, task=task, users_cache={}) if history_change else None
            return jsonify({
                "ok": True,
                "message": "Комментарий добавлен",
                "comment": {
                    "author": current_user.full_name or current_user.username,
                    "timestamp": format_ru_datetime(comment.created_at),
                    "body": comment.body,
                    "delete_url": url_for("main.delete_task_comment", task_id=task.id, comment_id=comment.id),
                },
                "history_entry": history_entry,
            })
        flash("Комментарий добавлен", "success")
    elif wants_json:
        return jsonify({"ok": False, "message": "Не удалось добавить комментарий"}), 400
    return redirect(url_for("main.task_detail", task_id=task.id))


@bp.route("/tasks/<int:task_id>/comments/<int:comment_id>/delete", methods=["POST"])
@login_required
def delete_task_comment(task_id: int, comment_id: int):
    if not can_view_task_comments(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if current_user.role in {"viewer", "office", "office_manager"} or not can_change_task(current_user, task):
        abort(403)
    comment = db.session.get(TaskComment, comment_id) or abort(404)
    if comment.task_id != task.id:
        abort(404)
    if comment.user_id != current_user.id and current_user.role != ROLE_ADMIN:
        abort(403)
    history_change = log_change(task, "comment_deleted", "comment", comment.body, "")
    db.session.delete(comment)
    db.session.commit()
    if _wants_json_response():
        return jsonify(ok=True, message="Комментарий удалён", history_entry=
                       _build_change_history_entry(history_change, task=task, users_cache={}))
    flash("Комментарий удалён", "success")
    return redirect(url_for("main.task_detail", task_id=task.id))


@bp.route("/tasks/<int:task_id>/status/<status>", methods=["POST"])
@login_required
def quick_status(task_id: int, status: str):
    wants_json = _wants_json_response()
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    if status not in TASK_STATUSES:
        abort(400)
    if status == STATUS_GUARANTEE:
        eligible_contractors = task.guarantee_contractors()
        requested_contractor_id = request.form.get("guarantee_contractor_id", type=int)
        selected_contractor = next(
            (contractor for contractor in eligible_contractors if contractor.id == requested_contractor_id),
            None,
        )
        requires_choice = request.form.get("require_contractor_choice") == "1"
        if requested_contractor_id and selected_contractor is None:
            message = "Выбранный подрядчик не отвечает за этот пункт и помещение."
            if wants_json:
                return jsonify({"ok": False, "message": message}), 400
            flash(message, "warning")
            return redirect(request.referrer or url_for("main.task_list"))
        if len(eligible_contractors) > 1 and selected_contractor is None and requires_choice:
            return jsonify({
                "ok": False,
                "requires_contractor_choice": True,
                "message": "Выберите подрядчика для гарантии.",
                "contractors": [
                    {"id": contractor.id, "name": contractor.name}
                    for contractor in eligible_contractors
                ],
            }), 409
        if selected_contractor is None and len(eligible_contractors) == 1:
            selected_contractor = eligible_contractors[0]
        if selected_contractor is not None:
            set_setting(
                task_guarantee_contractor_setting_key(task.project_id, task.id),
                str(selected_contractor.id),
            )
    if is_problem_details_required(status, request.form.get("problem_comment") or task.comment):
        if wants_json:
            return jsonify({"ok": False, "message": "Для статуса 'Проблема' нужно заполнить описание проблемы"}), 400
        flash("Для статуса 'Проблема' нужно заполнить описание проблемы", "danger")
        return redirect(request.referrer or url_for("main.task_list"))
    if status == "problem":
        problem_comment = (request.form.get("problem_comment") or "").strip()
        if problem_comment:
            task.comment = problem_comment
    change_task_status(task, status, user_id=current_user.id)
    if wants_json:
        history_change = (
            ChangeLog.query
            .filter_by(task_id=task.id, action="status_change", field_name="status")
            .order_by(ChangeLog.id.desc())
            .first()
        )
        history_entry = _build_change_history_entry(history_change, task=task, users_cache={}) if history_change else None
        apartment_stats = _apartment_live_stats_for_task(task)
        return jsonify(
            {
                "ok": True,
                "task_id": task.id,
                "status": task.status,
                "status_label": task.status_label(),
                "status_class": task.status_class(),
                "is_done": task.is_done,
                "is_missing_in_latest_sync": task.is_missing_in_latest_sync,
                "is_archived": task.is_archived,
                "message": f"Статус изменён: {TASK_STATUSES[status]['label']}",
                "history_entry": history_entry,
                "apartment_stats": apartment_stats,
            }
        )
    flash(f"Статус изменён: {TASK_STATUSES[status]['label']}", "success")
    return redirect(request.referrer or url_for("main.task_list"))


def _validate_uploaded_excel_kind(path: Path, expected_kind: str) -> None:
    remarks_info = inspect_remarks_workbook(path)
    transfer_info = inspect_transfer_workbook(path)
    if expected_kind == "remarks":
        if remarks_info.get("ok"):
            return
        if transfer_info.get("ok"):
            raise ValueError(
                "Похоже, вы загрузили таблицу статистики передач в блок замечаний. "
                "Загрузите этот файл в блок «Excel-файл передач»."
            )
        raise ValueError(
            "Не удалось распознать таблицу замечаний. "
            "Загрузите исходный Excel замечаний или файл, который подходит для этого раздела."
        )
    if expected_kind == "transfers":
        if transfer_info.get("ok"):
            return
        if remarks_info.get("ok"):
            raise ValueError(
                "Похоже, вы загрузили таблицу замечаний в блок статистики передач. "
                "Загрузите этот файл в блок «Excel-файл замечаний»."
            )
        raise ValueError(
            "Не удалось распознать таблицу статистики передач. "
            "Загрузите именно Excel-файл статистики передач, а не другую вкладку или таблицу."
        )
    raise ValueError("Неизвестный тип Excel-импорта.")


@bp.route("/upload-excel", methods=["GET", "POST"])
@login_required
def upload_excel():
    if not can_manage_sync(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    form = UploadExcelForm()
    transfer_form = UploadExcelForm(prefix="transfer")
    preview = None
    upload_kind = request.form.get("upload_kind")
    try:
        mark_stale_running_sync_logs(project.id)
    except Exception as exc:
        current_app.logger.exception("Failed to refresh running sync logs before upload")
        db.session.rollback()
        flash(f"Не удалось проверить текущую синхронизацию: {exc}", "danger")
        return render_template("upload_excel.html", form=form, transfer_form=transfer_form, preview=preview)
    if request.method == "POST" and upload_kind in {"remarks", "transfers"}:
        running_log = _active_running_sync_log(project.id)
        if running_log is not None:
            flash(
                "Синхронизация уже выполняется. Дождитесь завершения или откатите/удалите зависшую запись в журнале синхронизаций.",
                "warning",
            )
            return redirect(url_for("main.sync_logs"), code=303)
    if upload_kind == "remarks" and form.validate_on_submit():
        try:
            validate_upload(form.file.data, ["xlsx"], max_size=current_app.config.get("MAX_UPLOAD_FILE_BYTES"))
            path = save_upload(form.file.data)
            _validate_uploaded_excel_kind(path, "remarks")
            result = sync_excel_file(path, project_name=project.name)
            set_setting(f"latest_excel_path_project_{project.id}", str(path))
            pending_conflicts = _project_pending_conflicts_query(project.id).count()
            latest_log = SyncLog.query.filter(SyncLog.project_id == project.id).order_by(SyncLog.started_at.desc()).first()
            if latest_log:
                latest_log.missing_count = pending_conflicts
                db.session.commit()
            if pending_conflicts:
                flash(
                    f"Добавлено новых - {result.get('created_count', 0)} , несостыковок - {pending_conflicts}",
                    "warning",
                )
                return _redirect_after_sync_conflict(code=303)
            flash(
                f"Добавлено новых - {result.get('created_count', 0)} , несостыковок - {pending_conflicts}",
                "success",
            )
        except Exception as exc:
            current_app.logger.exception("Excel import failed")
            db.session.rollback()
            flash(f"Ошибка загрузки Excel: {exc}", "danger")
    elif upload_kind == "transfers" and transfer_form.validate_on_submit():
        try:
            validate_upload(transfer_form.file.data, ["xlsx"], max_size=current_app.config.get("MAX_UPLOAD_FILE_BYTES"))
            path = save_upload(transfer_form.file.data)
            _validate_uploaded_excel_kind(path, "transfers")
            sync_transfer_statistics(path, project_name=project.name)
            transfer_stats = dashboard_stats(
                project.id,
                include_all_completed_statuses=True,
            )
            flash(
                "Статистика передач обновлена: "
                f"принято - {transfer_stats.get('accepted', 0)}, "
                f"ждёт - {transfer_stats.get('not_accepted', 0)}, "
                f"не продано - {transfer_stats.get('unsold', 0)}",
                "success",
            )
        except Exception as exc:
            current_app.logger.exception("Transfer statistics import failed")
            db.session.rollback()
            flash(f"Не удалось загрузить статистику передач: {exc}", "danger")
    return render_template("upload_excel.html", form=form, transfer_form=transfer_form, preview=preview)


@bp.route("/export/tasks")
@login_required
def export_tasks():
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    category_id = request.args.get("category_id", type=int)
    tasks = _export_tasks_from_request(request.args.copy(), project.id, category_id=category_id).all()
    path = export_tasks_to_excel(tasks, filename_prefix=project.name)
    return send_file(path, as_attachment=True, download_name=Path(path).name)


@bp.route("/export/category/<int:category_id>")
@login_required
def export_category_tasks(category_id: int):
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    category = db.session.get(WorkCategory, category_id) or abort(404)
    tasks = _export_tasks_from_request(request.args.copy(), project.id, category_id=category_id).all()
    path = export_remark_tasks_excel(tasks, f"{project.name}_{category.name}", title=category.name)
    return send_file(path, as_attachment=True, download_name=Path(path).name)


@bp.route("/export/category/<int:category_id>/pdf")
@login_required
def export_category_tasks_pdf(category_id: int):
    if not can_export(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    category = db.session.get(WorkCategory, category_id) or abort(404)
    tasks = build_task_query({}, category_id=category_id, project_id=project.id).all()
    path = export_tasks_pdf(tasks, f"{project.name}_{category.name}", title=f"Замечания - {category.name}")
    return send_file(path, as_attachment=True, download_name=Path(path).name, mimetype="application/pdf")


@bp.route("/export/source-with-strikes")
@login_required
def export_source_with_strikes():
    if not can_export(current_user):
        abort(403)
    wants_json = _wants_json_response()
    try:
        project = selected_project()
        if project is None:
            if wants_json:
                return jsonify({"ok": False, "message": "Сначала выберите объект."}), 400
            return redirect(url_for("main.objects"))
        source_path = get_setting(f"latest_excel_path_project_{project.id}")
        if not source_path:
            raise FileNotFoundError("Для этого объекта ещё не загружали Excel с замечаниями.")
        resolved_source_path = resolve_source_excel_with_strikes_path(source_path=source_path, project_id=project.id)
        if str(resolved_source_path) != str(Path(source_path)):
            set_setting(f"latest_excel_path_project_{project.id}", str(resolved_source_path))
            db.session.commit()
        path = export_source_excel_with_strikes(
            source_path=str(resolved_source_path),
            project_name=project.name,
            project_id=project.id,
        )
        return send_file(path, as_attachment=True, download_name=Path(path).name)
    except FileNotFoundError as exc:
        tasks = (
            Task.query.filter(Task.project_id == project.id, Task.is_archived.is_(False), Task.is_missing_in_latest_sync.is_(False))
            .order_by(Task.apartment_id.asc(), Task.id.asc())
            .all()
        ) if project is not None else []
        if tasks:
            path = export_source_excel_reconstructed(tasks, filename_prefix=f"{project.name}_замечания")
            return send_file(path, as_attachment=True, download_name=Path(path).name)
        message = str(exc) or "Не удалось найти исходный Excel с замечаниями. Загрузите его заново."
        if wants_json:
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "warning")
        return redirect(url_for("main.upload_excel"))
    except Exception as exc:
        if wants_json:
            return jsonify({"ok": False, "message": str(exc) or "Не удалось подготовить Excel."}), 500
        flash(str(exc), "danger")
        return redirect(url_for("main.dashboard"))


@bp.route("/mappings", methods=["GET", "POST"])
@login_required
def mapping_settings():
    if not can_manage_mapping(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    points = ensure_mapping_catalog_points()
    ensure_default_categories()
    db.session.commit()
    hidden_point_numbers = {"7", "9", "26", "27", "28", "29", "30", "31", "32", "33", "43", "44", "45"}
    categories_to_show = [
        category
        for category in WorkCategory.query.filter(WorkCategory.is_active.is_(True)).order_by(WorkCategory.sort_order.asc()).all()
        if (category.name or "").strip().lower() not in {"все", "доп.соглашение"}
    ]
    point_groups = group_mapping_points(points)
    group_by_member = {
        member_id: group for group in point_groups for member_id in group["member_ids"]
    }
    selected_point_ids = {
        category.id: {
            group["id"] for group in point_groups
            if group["member_ids"] & {point.id for point in category.work_points}
        } for category in categories_to_show
    }
    if request.method == "POST":
        wants_json = _wants_json_response()
        allowed_point_ids = {point.id for point in points}
        for category in categories_to_show:
            selected = request.form.getlist(f"category_{category.id}")
            point_ids = {
                member_id for value in selected
                if value.isascii() and value.isdigit() and int(value) in allowed_point_ids
                for member_id in group_by_member[int(value)]["member_ids"]
            }
            # Keep assignments for hidden technical points outside this catalogue.
            point_ids.update(point.id for point in category.work_points if point.id not in allowed_point_ids)
            update_category_points(category.id, sorted(point_ids), commit=False)
        db.session.commit()
        if wants_json:
            return jsonify({"ok": True, "message": f"Распределение сохранено для объекта: {project.name}"})
        flash(f"Распределение сохранено для объекта: {project.name}", "success")
        return redirect(url_for("main.mapping_settings"))
    return render_template(
        "mapping_settings.html",
        categories=categories_to_show,
        points=point_groups,
        selected_point_ids=selected_point_ids,
        hidden_point_numbers=hidden_point_numbers,
        project=project,
    )




@bp.route("/settings/roles", methods=["GET", "POST"])
@login_required
def role_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    from app.role_settings import definitions, choices, effective, ACTIONS, HISTORY_SCOPES
    data=definitions()
    sections=[item for item in SECTION_LOCK_CHOICES if item['key'] not in {'service','users','site_errors','appeals'} and not item['key'].startswith('developer')]
    history_keys = {f"{section}_history_{scope}" for section in HISTORY_SCOPES for scope in ("own", "all")}
    if request.method == 'POST':
        role=(request.form.get('role') or '').strip()
        if request.form.get("operation") == "delete":
            if not role.startswith("custom_") or role not in data:
                abort(400)
            if User.query.filter_by(role=role).first() is not None:
                flash("Роль назначена сотрудникам. Сначала назначьте им другую роль.", "warning")
                return redirect(url_for("main.role_settings", role=role), code=303)
            del data[role]
            set_setting("role_section_permissions", json.dumps(data, ensure_ascii=False))
            db.session.commit()
            flash("Роль удалена.", "success")
            return redirect(url_for("main.role_settings"), code=303)
        name=(request.form.get('name') or '').strip()
        if role == 'new':
            draft=(request.form.get('draft_id') or '').strip()
            role='custom_'+(draft[:16] if re.fullmatch(r'[0-9a-f]{32}',draft) else uuid4().hex[:16])
        elif role not in dict(choices()) or role == ROLE_ADMIN:
            abort(400)
        if not name or len(name)>80:
            if _wants_json_response():
                return jsonify(ok=False,message='Укажите название роли до 80 символов.'),400
            flash('Укажите название роли до 80 символов.', 'warning')
        else:
            valid={item['key'] for item in sections}
            previous_policy = data.get(role, {})
            previous_access = effective(role if previous_policy or not role.startswith("custom_") else "new")
            data[role]={'name':name, 'sections':[value for value in request.form.getlist('sections') if value in valid], 'actions':[value for value in request.form.getlist('actions') if value in {item[0] for item in ACTIONS}]}
            if "appeals" in previous_access["sections"]:
                data[role]["sections"].append("appeals")
            appeal_keys = {key for key, section, _, _ in ACTIONS if section == "appeals"}
            data[role]["actions"] = [key for key in data[role]["actions"] if key not in appeal_keys]
            data[role]["actions"].extend(key for key in previous_access["actions"] if key in appeal_keys)
            if "premise_remarks_export_permissions_present" in request.form or previous_policy.get("premise_remarks_export_permissions_saved"):
                data[role]["premise_remarks_export_permissions_saved"] = True
            if "premise_comment_permissions_present" in request.form:
                data[role]["premise_comment_permissions_saved"] = True
            if "history_permissions_present" in request.form:
                data[role]["history_permissions_saved"] = True
            elif previous_policy.get("history_permissions_saved"):
                data[role]["history_permissions_saved"] = True
                data[role]["actions"].extend(sorted(history_keys.intersection(previous_policy.get("actions", [])).difference(data[role]["actions"])))
            if "show_support_present" in request.form:
                data[role]["show_support"] = request.form.get("show_support") == "1"
            elif "show_support" in previous_policy:
                data[role]["show_support"] = previous_policy["show_support"]
            set_setting('role_section_permissions',json.dumps(data,ensure_ascii=False))
            db.session.commit()
            if _wants_json_response():
                return jsonify(ok=True,role=role,name=name)
            flash('Роль сохранена', 'success')
            return redirect(url_for('main.role_settings',role=role))
    selected=request.args.get('role','new')
    if selected != 'new' and selected not in dict(choices()):
        abort(400)
    comment_keys = {"premise_comment_office", "premise_comment_engineer", "premise_comment_office_manager",
                    "remark_comments", "remark_view_comments", "assignment_comments", "worker_comment"}
    comment_actions = [action for action in ACTIONS if action[0] in comment_keys]
    return render_template('role_settings.html',roles=[(key,label) for key,label in choices() if key != ROLE_ADMIN], definitions=data, sections=sections, selected=selected, policy=effective(selected), actions=[action for action in ACTIONS if action[0] not in history_keys | comment_keys], comment_actions=comment_actions, history_actions=[action for action in ACTIONS if action[0] in history_keys], show_support=selected != "new" and _role_shows_support(selected), draft_id=uuid4().hex)


@bp.route("/settings", methods=["GET", "POST"])
@login_required
def site_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    if request.method == "POST":
        if "objects_support_phone" in request.form:
            phone = request.form["objects_support_phone"].strip()
            if phone and (len(phone) > 40 or not re.fullmatch(r"\+?[0-9 ()-]+", phone) or not re.search(r"[0-9]", phone)):
                message = "Укажите корректный номер телефона поддержки."
                if _wants_json_response():
                    return jsonify(ok=False, message=message), 400
                flash(message, "warning")
                return redirect(url_for("main.site_settings"))
            if "objects_support_text" in request.form:
                support_text = request.form["objects_support_text"].strip()
                if len(support_text) > 180:
                    message = "Текст обращения должен быть не длиннее 180 символов."
                    if _wants_json_response():
                        return jsonify(ok=False, message=message), 400
                    flash(message, "warning")
                    return redirect(url_for("main.site_settings"))
                set_setting("objects_support_text", support_text)
            set_setting("objects_support_phone", phone)
            _set_setting_bool("objects_support_enabled", request.form.get("objects_support_enabled") == "1")
        _set_setting_bool("mobile_version_under_development", request.form.get("mobile_version_under_development") == "1")
        _set_setting_bool("site_maintenance_mode", request.form.get("site_maintenance_mode") == "1")
        _set_setting_bool("two_factor_every_login", request.form.get("two_factor_every_login") == "1")
        allowed_section_keys = {key for key, _, _ in SECTION_LOCK_GROUPS}
        _set_setting_csv("blocked_site_sections", [key for key in request.form.getlist("blocked_site_sections") if key in allowed_section_keys])
        db.session.commit()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify(ok=True)
        flash("Настройки сохранены", "success")
        return redirect(url_for("main.site_settings"))
    return render_template(
        "settings.html",
        mobile_version_under_development=_setting_bool("mobile_version_under_development"),
        site_maintenance_mode=_setting_bool("site_maintenance_mode"),
        two_factor_every_login=_setting_bool("two_factor_every_login"),
        blocked_site_sections={key for key, _, members in SECTION_LOCK_GROUPS if members & _blocked_section_keys()},
        section_lock_choices=_section_lock_controls(),
        objects_support_enabled=_setting_bool("objects_support_enabled"),
        objects_support_text=get_setting("objects_support_text", "По вопросам работы с CRM") or "",
        objects_support_phone=get_setting("objects_support_phone", "") or "",
    )


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    user = db.session.get(User, current_user.id) or abort(404)
    pending_secret = session.get("account_2fa_pending_secret")
    provisioning = ""
    qr_data_uri = ""

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accept_mimetypes.best == "application/json"
        if action == "start_2fa":
            pending_secret = generate_totp_secret()
            session["account_2fa_pending_secret"] = pending_secret
            if wants_json:
                provisioning = provisioning_uri(user.username, pending_secret)
                return jsonify(
                    ok=True,
                    message="Отсканируйте QR-код или введите ключ вручную, затем подтвердите кодом.",
                    pending_secret=pending_secret,
                    qr_data_uri=qr_svg_data_uri(provisioning),
                )
            flash("Отсканируйте QR-код или введите ключ вручную, затем подтвердите кодом.", "info")
        elif action == "confirm_2fa":
            secret = pending_secret or user.two_factor_secret
            code = request.form.get("two_factor_code")
            if verify_totp(secret, code):
                user.two_factor_secret = secret
                user.two_factor_enabled = True
                user.two_factor_confirmed_at = utc_now()
                db.session.commit()
                session.pop("account_2fa_pending_secret", None)
                pending_secret = None
                flash("Двухэтапная аутентификация подключена.", "success")
            else:
                flash("Код не подошёл. Проверьте время на телефоне и попробуйте ещё раз.", "danger")
        elif action == "disable_2fa":
            code = request.form.get("two_factor_code")
            if user.two_factor_enabled and not verify_totp(user.two_factor_secret, code):
                flash("Введите действующий код, чтобы отключить двухэтапную аутентификацию.", "danger")
            else:
                user.two_factor_enabled = False
                user.two_factor_secret = None
                user.two_factor_confirmed_at = None
                db.session.commit()
                session.pop("account_2fa_pending_secret", None)
                pending_secret = None
                flash("Двухэтапная аутентификация отключена.", "success")
        elif action == "update_contacts":
            full_name = str(request.form.get("full_name") or "").strip()
            email = str(request.form.get("email") or "").strip()
            phone = str(request.form.get("phone") or "").strip()
            contact_error = ""
            if len(full_name) > 160:
                contact_error = "ФИО не должно превышать 160 символов."
            elif len(email) > 180:
                contact_error = "Email не должен превышать 180 символов."
            elif email and ("@" not in email or "." not in email.rsplit("@", 1)[-1]):
                contact_error = "Укажите корректный email."
            elif len(phone) > 80:
                contact_error = "Номер телефона не должен превышать 80 символов."
            if contact_error:
                if wants_json:
                    return jsonify(ok=False, message=contact_error), 400
                flash(contact_error, "warning")
            else:
                user.full_name = full_name or None
                user.email = email or None
                user.phone = phone or None
                db.session.commit()
                if wants_json:
                    return jsonify(ok=True, message="Контакты сохранены.")
                flash("Контакты сохранены.", "success")
        elif action == "change_password":
            return redirect(url_for("main.account_password"))
        return redirect(url_for("main.account"))

    if pending_secret:
        provisioning = provisioning_uri(user.username, pending_secret)
        qr_data_uri = qr_svg_data_uri(provisioning)

    return render_template(
        "account.html",
        pending_secret=pending_secret,
        provisioning_uri=provisioning,
        qr_data_uri=qr_data_uri,
    )


@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def account_password():
    user = db.session.get(User, current_user.id) or abort(404)
    if request.method == "POST":
        current_password = request.form.get("current_password") or ""
        new_password = request.form.get("new_password") or ""
        confirm_password = request.form.get("confirm_password") or ""
        if not user.check_password(current_password):
            flash("Текущий пароль указан неверно.", "danger")
        elif len(new_password) < 8:
            flash("Новый пароль должен быть не короче 8 символов.", "warning")
        elif new_password != confirm_password:
            flash("Новый пароль и подтверждение не совпадают.", "warning")
        else:
            remember_name = current_app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
            remembered = bool(request.cookies.get(remember_name))
            user.set_password(new_password)
            db.session.commit()
            # Keep this verified browser signed in; other sessions stay revoked.
            login_user(user, remember=remembered, fresh=True)
            session["session_version"] = int(user.session_version or 0)
            flash("Пароль изменён.", "success")
            return redirect(url_for("main.account"))
    return render_template("account_password.html")


def _requested_project_access():
    if request.form.get("limit_group_projects") == "1":
        return [], False, [], None
    selection = request.form.get("access_group", "")
    if selection == "all":
        return [], False, [], "all"
    group_id = request.form.get("access_group", type=int)
    group = db.session.get(ProjectGroup, group_id) if group_id else None
    if group is None:
        return [], False, [], None
    return [], False, [group.id], None


@bp.post("/users/project-groups")
@login_required
@role_required(ROLE_ADMIN)
def project_groups_save():
    group_id = request.form.get("group_id", type=int)
    if group_id is not None:
        group = db.session.get(ProjectGroup, group_id) or abort(404)
        project_id = request.form.get("project_id", type=int)
        if project_id is None:
            return jsonify(ok=False, message="Выберите объект."), 400
        assigned = request.form.get("assigned") == "1"
        projects = Project.query.filter_by(id=project_id)
        if assigned:
            updated = projects.filter(Project.group_id.is_(None)).update({"group_id": group.id})
            if not updated and not projects.filter_by(group_id=group.id).first():
                db.session.rollback()
                return jsonify(ok=False, message="Объект уже занят или удалён. Обновите страницу."), 409
        else:
            projects.filter_by(group_id=group.id).update({"group_id": None})
        db.session.commit()
        return jsonify(ok=True, group_id=group.id if assigned else None)

    name = (request.form.get("group_name") or "").strip()
    if not name or len(name) > 120:
        flash("Укажите название раздела длиной до 120 символов.", "warning")
        return redirect(url_for("main.user_new"))
    group = ProjectGroup(name=name)
    db.session.add(group)
    try:
        db.session.flush()
        selected_ids = {int(value) for value in request.form.getlist("group_project_ids") if value.isdigit()}
        if selected_ids:
            updated = Project.query.filter(Project.id.in_(selected_ids), Project.group_id.is_(None)).update({"group_id": group.id})
            if updated != len(selected_ids):
                db.session.rollback()
                flash("Один из объектов уже занят или удалён. Выберите объекты заново.", "warning")
                return redirect(url_for("main.user_new"))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Раздел с таким названием уже существует.", "warning")
    else:
        flash("Раздел сохранён.", "success")
    return redirect(url_for("main.user_new"))


@bp.post("/users/project-groups/order")
@login_required
@role_required(ROLE_ADMIN)
def project_group_order():
    payload = request.get_json(silent=True)
    ids = payload.get("ids") if isinstance(payload, dict) else None
    existing = {group.id for group in ProjectGroup.query.all()}
    if not isinstance(ids, list) or any(type(value) is not int for value in ids) or len(ids) != len(existing) or set(ids) != existing:
        return jsonify(ok=False, message="Список разделов изменился. Обновите страницу."), 409
    set_setting("project_group_order", ",".join(map(str, ids)))
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/users/project-groups/<int:group_id>/delete")
@login_required
@role_required(ROLE_ADMIN)
def project_group_delete(group_id):
    group = db.session.get(ProjectGroup, group_id) or abort(404)
    Project.query.filter_by(group_id=group.id).update({"group_id": None})
    for user in User.query.filter(User.project_group_ids_json.isnot(None)):
        policy = user.project_group_policy
        groups = user.project_group_ids
        if policy.get("scope") == group.id:
            user.set_project_access(group_ids=groups - {group.id})
        elif group.id in groups:
            policy["groups"] = sorted(groups - {group.id})
            user.project_group_ids_json = json.dumps(policy)
    db.session.delete(group)
    db.session.commit()
    flash("Раздел удалён. Объекты сохранены без раздела.", "success")
    return redirect(url_for("main.user_new"))


USER_CITIES = ("Северодвинск", "Архангельск")


@bp.post("/users/<int:user_id>/city")
@login_required
@role_required(ROLE_ADMIN)
def user_update_city(user_id):
    city = request.form.get("city", "")
    if city not in USER_CITIES:
        return jsonify(ok=False, message="Выберите город из списка."), 400
    updated = User.query.filter(User.id == user_id, db.or_(User.city.is_(None), User.city == "")).update({"city": city})
    if not updated:
        db.session.rollback()
        return jsonify(ok=False, message="Город уже указан. Обновите страницу."), 409
    db.session.commit()
    return jsonify(ok=True, city=city)


@bp.route("/users/new", methods=["GET", "POST"], endpoint="user_new")
@bp.route("/users", methods=["GET", "POST"])
@login_required
@role_required(ROLE_ADMIN)
def users():
    create_mode = request.endpoint == "main.user_new" or request.method == "POST"
    form = UserForm()
    project_groups = sorted(ProjectGroup.query.all(), key=_project_group_sort_key())
    all_projects = Project.query.order_by(Project.name.asc(), Project.id.asc()).all()
    if form.validate_on_submit():
        user = User.query.filter_by(username=form.username.data.strip()).first()
        if user:
            flash("Пользователь с таким логином уже есть", "danger")
        else:
            project = None
            project_ids, all_projects_access, group_ids, group_scope = _requested_project_access()
            if not (group_ids or group_scope == "all"):
                flash("Для нового пользователя выберите раздел целиком или все разделы.", "danger")
                users = User.query.order_by(User.created_at.desc()).all()
                return render_template("users.html", create_mode=True, users=users, form=form, project=project, all_projects=all_projects, project_groups=project_groups, protected_user_ids=_protected_user_ids(users))
            user = User(
                username=form.username.data.strip(),
                full_name=form.full_name.data.strip() if form.full_name.data else None,
                city=form.city.data,
                email=form.email.data.strip() if form.email.data else None,
                phone=form.phone.data.strip() if form.phone.data else None,
                role=form.role.data,
                is_active=True,
            )
            user.set_project_access(project_ids, all_projects=all_projects_access, group_ids=group_ids, group_scope=group_scope)
            password = form.password.data
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash("Поздравляем, пользователь создан.", "success")
            return redirect(url_for("main.users"))
    project = None
    users = User.query.order_by(User.created_at.desc()).all()
    filters = {key: request.args.get(key, "").strip()
               for key in ("q", "role", "section")}
    if not create_mode:
        query = filters["q"].casefold().split()
        section_id = request.args.get("section", type=int)
        section_project_ids = {item.id for item in all_projects if item.group_id == section_id} if section_id else set()
        all_project_ids = {item.id for item in all_projects}

        def matches(user):
            name = f"{user.username} {user.full_name or ''}".casefold()
            if any(word not in name for word in query):
                return False
            if filters["role"] and user.role != filters["role"]:
                return False
            if filters["section"] == "all":
                return user.can_access_all_projects or bool(user.project_group_policy.get("all_sections"))
            if section_id:
                ids = all_project_ids if user.can_access_all_projects else user.project_access_ids
                if not (ids & section_project_ids or section_id in user.project_group_ids):
                    return False
            return True

        users = [user for user in users if matches(user)]
    protected_user_ids = _protected_user_ids(users)
    return render_template(
        "users.html",
        create_mode=create_mode,
        users=users,
        form=form,
        project=project,
        all_projects=all_projects,
        project_groups=project_groups,
        user_filters=filters,
        user_filter_options=[
            ("role", "Роль", {**ROLE_LABELS, **dict(form.role.choices)}.items()),
            ("section", "Раздел", [("all", "Все разделы"), *((item.id, item.name) for item in project_groups)]),
        ],
        user_cities=USER_CITIES,
        protected_user_ids=protected_user_ids,
    )


@bp.route("/users/<int:user_id>/projects", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_update_projects(user_id: int):
    wants_json = _wants_json_response()
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "изменять")
    if rejection:
        return rejection
    if user.role == ROLE_ADMIN:
        if wants_json:
            return jsonify(ok=False, message="Разработчику всегда доступны все объекты."), 400
        flash("Разработчику всегда доступны все объекты.", "info")
        return redirect(url_for("main.users"))
    project_ids, all_projects_access, group_ids, group_scope = _requested_project_access()
    if not all_projects_access and not project_ids and not group_ids and group_scope != "all":
        if wants_json:
            return jsonify(ok=False, message="Выберите раздел целиком или все разделы."), 400
        flash("Выберите раздел целиком или все разделы.", "danger")
        return redirect(url_for("main.users"))
    user.set_project_access(project_ids, all_projects=all_projects_access, group_ids=group_ids, group_scope=group_scope)
    db.session.commit()
    if wants_json:
        count = Project.query.count() if all_projects_access else len(user.project_access_ids)
        label = "1 объект" if count == 1 else (f"{count} объекта" if 2 <= count <= 4 else f"{count} объектов")
        if all_projects_access:
            label = "Все объекты"
        return jsonify(
            ok=True,
            project_ids=project_ids,
            project_group_ids=sorted(user.project_group_ids),
            all_projects_access=all_projects_access,
            count=count,
            label=label,
            message="Доступ к объектам сохранён.",
        )
    flash("Доступ к объектам обновлён.", "success")
    return redirect(url_for("main.users"))


@bp.route("/users/<int:user_id>/role", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_update_role(user_id: int):
    wants_json = _wants_json_response()
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "изменять роль")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    if user.role == ROLE_ADMIN:
        if wants_json:
            return jsonify(ok=False, message="Роль разработчика нельзя изменить здесь."), 400
        flash("Роль разработчика нельзя изменить здесь.", "danger")
        return redirect(url_for("main.users"))
    if user.id == current_user.id:
        if wants_json:
            return jsonify(ok=False, message="Нельзя изменить роль текущего пользователя."), 400
        flash("Нельзя изменить роль текущего пользователя.", "danger")
        return redirect(url_for("main.users"))

    from app.role_settings import choices
    role_choices = dict(choices())
    role = str(request.form.get("role") or "").strip()
    if role not in role_choices:
        if wants_json:
            return jsonify(ok=False, message="Выберите допустимую роль."), 400
        flash("Выберите допустимую роль.", "danger")
        return redirect(url_for("main.users"))

    user.role = role
    if role == ROLE_ADMIN:
        user.set_project_access([], all_projects=True)
    db.session.commit()

    label = ROLE_LABELS.get(user.role, user.role)
    if wants_json:
        return jsonify(ok=True, role=user.role, label=label, message="Роль пользователя сохранена.")
    flash("Роль пользователя обновлена.", "success")
    return redirect(url_for("main.users"))


@bp.route("/users/<int:user_id>/name", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_update_name(user_id: int):
    wants_json = _wants_json_response()
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "переименовывать")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    full_name = str(request.form.get("full_name") or "").strip()
    if len(full_name) > 160:
        if wants_json:
            return jsonify(ok=False, message="ФИО не должно превышать 160 символов."), 400
        flash("ФИО не должно превышать 160 символов.", "danger")
        return redirect(url_for("main.users"))
    user.full_name = full_name or None
    db.session.commit()
    if wants_json:
        return jsonify(ok=True, full_name=user.full_name or "", label=user.full_name or "—", message="ФИО сохранено.")
    flash("ФИО пользователя обновлено.", "success")
    return redirect(url_for("main.users"))


@bp.post("/users/<int:user_id>/contacts/<field>")
@login_required
@role_required(ROLE_ADMIN)
def user_update_contact(user_id: int, field: str):
    if field not in {"phone", "email"}:
        abort(404)
    user = db.session.get(User, user_id) or abort(404)
    if is_protected_developer_user(user) and user.id != current_user.id:
        abort(403)
    if field not in request.form:
        abort(400)
    value = request.form[field].strip()
    if field == "phone" and len(value) > 80:
        return jsonify(ok=False, message="Номер телефона не должен превышать 80 символов."), 400
    if field == "email" and value and (len(value) > 180 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value)):
        return jsonify(ok=False, message="Укажите корректный email."), 400
    setattr(user, field, value or None)
    db.session.commit()
    return jsonify(ok=True, **{field: value})


@bp.route("/users/<int:user_id>/captcha", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_toggle_captcha(user_id: int):
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "изменять")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    user.captcha_disabled = request.form.get("captcha_disabled") == "1"
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(
            ok=True,
            captcha_disabled=user.captcha_disabled,
            message="Настройка капчи сохранена.",
        )
    flash("Настройка капчи для пользователя обновлена.", "success")
    return redirect(url_for("main.users"))


@bp.route("/users/<int:user_id>/password", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_set_password(user_id: int):
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "менять пароль")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    if user.id == current_user.id:
        flash("Нельзя изменить пароль текущего пользователя здесь", "danger")
        return redirect(url_for("main.users"))
    password = (request.form.get("password") or "").strip()
    if len(password) < 8:
        flash("Пароль должен быть минимум 8 символов", "danger")
        return redirect(url_for("main.users"))
    user.set_password(password)
    db.session.commit()
    flash("Пароль обновлён", "success")
    return redirect(url_for("main.users"))


@bp.route("/users/<int:user_id>/password", methods=["GET"])
@login_required
@role_required(ROLE_ADMIN)
def user_set_password_page(user_id: int):
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "менять пароль")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    if user.id == current_user.id:
        flash("Нельзя изменить пароль текущего пользователя здесь", "danger")
        return redirect(url_for("main.users"))
    form = UserPasswordForm()
    return render_template("user_password.html", user=user, form=form)


@bp.route("/users/<int:user_id>/delete/confirm", methods=["GET"])
@login_required
@role_required(ROLE_ADMIN)
def user_delete_confirm(user_id: int):
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "удалять")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    if user.id == current_user.id:
        flash("Нельзя удалить текущего пользователя", "danger")
        return redirect(url_for("main.users"))
    return render_template("user_delete_confirm.html", user=user)


@bp.route("/users/<int:user_id>/delete", methods=["POST"])
@login_required
@role_required(ROLE_ADMIN)
def user_delete(user_id: int):
    user = db.session.get(User, user_id) or abort(404)
    rejection = _reject_protected_developer_user(user, "удалять")
    if rejection:
        return rejection
    _abort_if_user_outside_current_project(user)
    if user.id == current_user.id:
        flash("Нельзя удалить текущего пользователя", "danger")
        return redirect(url_for("main.users"))
    project = selected_project()
    _record_simple_deletion(
        "user_delete",
        "user",
        user,
        user.full_name or user.username,
        f"Удалён аккаунт пользователя: {user.full_name or user.username}.",
        project_id=project.id if project else None,
        extra={"project_ids": sorted(user.project_access_ids), "all_projects": user.can_access_all_projects},
    )
    Task.query.filter_by(responsible_id=user.id).update({"responsible_id": None}, synchronize_session=False)
    MaterialRequest.query.filter_by(author_id=user.id).update({"author_id": None}, synchronize_session=False)
    MaterialWriteOff.query.filter_by(author_id=user.id).update({"author_id": None}, synchronize_session=False)
    SyncConflict.query.filter_by(resolved_by_user_id=user.id).update({"resolved_by_user_id": None}, synchronize_session=False)
    ChangeLog.query.filter_by(user_id=user.id).update({"user_id": None}, synchronize_session=False)
    SiteErrorReport.query.filter_by(user_id=user.id).update({"user_id": None}, synchronize_session=False)
    SiteErrorReport.query.filter_by(developer_reply_user_id=user.id).update({"developer_reply_user_id": None}, synchronize_session=False)
    ChatMessage.query.filter(
        or_(ChatMessage.sender_id == user.id, ChatMessage.recipient_id == user.id)
    ).delete(synchronize_session=False)
    SiteVisit.query.filter_by(user_id=user.id).update({"user_id": None}, synchronize_session=False)
    DeletionActionLog.query.filter_by(user_id=user.id).update({"user_id": None}, synchronize_session=False)
    DeletionActionLog.query.filter_by(undone_by_user_id=user.id).update({"undone_by_user_id": None}, synchronize_session=False)
    SecurityEvent.query.filter_by(user_id=user.id).update({"user_id": None}, synchronize_session=False)
    TaskComment.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.delete(user)
    db.session.commit()
    flash("Аккаунт удалён", "success")
    return redirect(url_for("main.users"))


@bp.route("/sync-logs")
@login_required
def sync_logs():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    mark_stale_running_sync_logs(project.id)
    logs = SyncLog.query.filter(SyncLog.project_id == project.id, SyncLog.started_at >= sync_history_cutoff()).order_by(SyncLog.started_at.desc()).limit(100).all()
    return render_template("sync_logs.html", logs=logs, project=project, interrupted_message=SYNC_INTERRUPTED_MESSAGE)


def _sync_log_snapshot_payload(log: SyncLog | None) -> dict:
    if log is None or not log.rollback_data:
        return {}
    try:
        payload = json.loads(log.rollback_data)
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _sync_log_after_payload(log: SyncLog, project_id: int) -> tuple[dict, bool]:
    next_log = (
        SyncLog.query.filter(
            SyncLog.project_id == project_id,
            SyncLog.started_at > log.started_at,
            SyncLog.rollback_data.isnot(None),
        )
        .order_by(SyncLog.started_at.asc(), SyncLog.id.asc())
        .first()
    )
    payload = _sync_log_snapshot_payload(next_log)
    if payload:
        return payload, True
    return {
        "apartments": [
            {
                "id": apartment.id,
                "apartment_number": apartment.apartment_number,
                "construction_number": apartment.construction_number,
                "premise_type": apartment.premise_type,
                "building": apartment.building,
                "owner_name": apartment.owner_name,
                "finishing_type": apartment.finishing_type,
                "is_unsold": apartment.is_unsold,
                "is_app_mode": apartment.is_app_mode,
            }
            for apartment in Apartment.query.filter_by(project_id=project_id).all()
        ],
        "tasks": [
            {
                "id": task.id,
                "apartment_id": task.apartment_id,
                "work_point_id": task.work_point_id,
                "description": task.description,
                "source_cell_value": task.source_cell_value,
                "source_sheet_name": task.source_sheet_name,
                "source_cell_address": task.source_cell_address,
                "is_missing_in_latest_sync": task.is_missing_in_latest_sync,
            }
            for task in Task.query.filter_by(project_id=project_id).all()
        ],
    }, False


def _sync_snapshot_premise_number(apartment: dict | None) -> str:
    apartment = apartment or {}
    premise_type = apartment.get("premise_type") or "apartment"
    for candidate in (apartment.get("apartment_number"), apartment.get("construction_number")):
        number = str(candidate or "").strip()
        if not number:
            continue
        if premise_type == "commercial" or looks_like_apartment_identifier(number):
            return number
    return ""


def _sync_snapshot_premise_label(apartment: dict | None) -> str:
    apartment = apartment or {}
    number = _sync_snapshot_premise_number(apartment) or "—"
    if (apartment.get("premise_type") or "apartment") == "commercial":
        building = str(apartment.get("building") or "").strip()
        return f"Комм. {number}" + (f", корпус {building}" if building else "")
    return f"кв {number}"


def _sync_log_conflicts(log: SyncLog, project_id: int) -> list[SyncConflict]:
    next_log = (
        SyncLog.query.filter(SyncLog.project_id == project_id, SyncLog.started_at > log.started_at)
        .order_by(SyncLog.started_at.asc(), SyncLog.id.asc())
        .first()
    )
    query = (
        SyncConflict.query.outerjoin(Task, SyncConflict.task_id == Task.id)
        .outerjoin(Apartment, SyncConflict.apartment_id == Apartment.id)
        .filter(SyncConflict.created_at >= log.started_at - timedelta(seconds=5))
        .filter(or_(Task.project_id == project_id, Apartment.project_id == project_id))
    )
    if next_log is not None:
        query = query.filter(SyncConflict.created_at < next_log.started_at)
    elif log.finished_at is not None:
        query = query.filter(SyncConflict.created_at <= log.finished_at + timedelta(seconds=5))
    return query.order_by(SyncConflict.created_at.asc(), SyncConflict.id.asc()).all()


@bp.route("/sync-logs/<int:log_id>/details")
@login_required
def sync_log_details(log_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    log = db.session.get(SyncLog, log_id) or abort(404)
    if not log.project_id or log.project_id != project.id:
        abort(404)
    if current_user.role != ROLE_ADMIN:
        abort(403)

    after_payload, exact_snapshot = _sync_log_after_payload(log, project.id)
    apartments = {
        int(item["id"]): item
        for item in (after_payload.get("apartments") or [])
        if isinstance(item, dict) and item.get("id") is not None
    }
    details: list[dict] = []
    current_task_ids = {
        task_id for (task_id,) in db.session.query(Task.id).filter(Task.project_id == project.id).all()
    }

    if log.source_type == "excel":
        task_rows = [
            item for item in (after_payload.get("tasks") or [])
            if isinstance(item, dict) and item.get("is_missing_in_latest_sync")
        ]
        work_point_ids = {
            int(item["work_point_id"])
            for item in task_rows
            if item.get("work_point_id") is not None
        }
        work_points = {
            point.id: point
            for point in WorkPoint.query.filter(WorkPoint.id.in_(work_point_ids)).all()
        } if work_point_ids else {}
        for item in task_rows:
            point = work_points.get(int(item.get("work_point_id") or 0))
            if point is not None and str(point.point_number or "") not in VISIBLE_WORK_POINT_NUMBERS:
                continue
            apartment = apartments.get(int(item.get("apartment_id") or 0))
            if not _sync_snapshot_premise_number(apartment):
                continue
            details.append({
                "premise": _sync_snapshot_premise_label(apartment),
                "field": point.display_name if point else "Замечание",
                "value": str(item.get("description") or item.get("source_cell_value") or "").strip(),
                "location": " · ".join(filter(None, [
                    str(item.get("source_sheet_name") or "").strip(),
                    str(item.get("source_cell_address") or "").strip(),
                ])),
                "reason": "Не найдено в загруженной таблице",
                "task_id": item.get("id") if item.get("id") in current_task_ids else None,
            })
    elif log.source_type == "transfer_excel":
        for apartment in apartments.values():
            if (
                not _sync_snapshot_premise_number(apartment)
                or apartment.get("is_unsold")
                or apartment.get("is_app_mode")
            ):
                continue
            details.append({
                "premise": _sync_snapshot_premise_label(apartment),
                "field": "Статус передачи",
                "value": str(apartment.get("owner_name") or apartment.get("finishing_type") or "").strip(),
                "location": "",
                "reason": "Ожидает приёмки (не АПП)",
                "task_id": None,
            })

    conflicts = _sync_log_conflicts(log, project.id)
    details.sort(key=lambda item: (_apartment_number_sort_value(item["premise"]), item["field"]))
    return render_template(
        "sync_log_details.html",
        log=log,
        project=project,
        details=details,
        conflicts=conflicts,
        exact_snapshot=exact_snapshot,
    )


@bp.route("/sync-logs/<int:log_id>/delete", methods=["POST"])
@login_required
def delete_sync_log(log_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    if current_user.role != ROLE_ADMIN:
        abort(403)
    Project.query.filter_by(id=project.id).with_for_update().first_or_404()
    log = SyncLog.query.filter_by(id=log_id).with_for_update().first()
    if log is None:
        flash("Запись синхронизации уже удалена", "warning")
        return redirect(url_for("main.sync_logs"))
    if log.project_id != project.id:
        abort(404)
    delete_from = log.started_at
    if not log.rolled_back_at:
        ok, message = apply_sync_rollback(log, commit=False)
        if not ok:
            flash(message, "warning")
            return redirect(url_for("main.sync_logs"))
        affected_logs = SyncLog.query.filter(
            SyncLog.project_id == project.id,
            SyncLog.started_at >= delete_from,
        ).with_for_update().all()
    else:
        affected_logs = [log]
    deleted_logs = len(affected_logs)
    for affected_log in affected_logs:
        _record_simple_deletion(
            "sync_log_delete",
            "sync_log",
            affected_log,
            f"Синхронизация #{affected_log.id}",
            f"Удалена запись журнала синхронизации: {affected_log.source_type} {affected_log.source_name or ''}.",
            project_id=project.id,
        )
        db.session.delete(affected_log)
    _refresh_sync_dashboard_settings(project.id)
    db.session.commit()
    flash(f"Синхронизация откатана, данные загрузки удалены, записей журнала удалено: {deleted_logs}", "success")
    return redirect(url_for("main.sync_logs"))


@bp.route("/sync-logs/<int:log_id>/rollback", methods=["POST"])
@login_required
def rollback_sync_log(log_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    log = db.session.get(SyncLog, log_id) or abort(404)
    if not log.project_id or log.project_id != project.id:
        abort(404)
    if current_user.role != ROLE_ADMIN:
        abort(403)
    ok, message = apply_sync_rollback(log, commit=False)
    if ok:
        _refresh_sync_dashboard_settings(project.id)
        db.session.commit()
    flash(message, "success" if ok else "warning")
    return redirect(url_for("main.sync_logs"))


def _parse_conflict_value_for_field(field_name: str | None, value: str | None):
    text = (value or "").strip()
    if field_name in {"inspection_date", "reinspection_date", "deadline_date", "remark_deadline_date", "app_deadline_date", "avr_signed_date", "addendum_signed_date"}:
        return parse_date(text)
    if field_name == "is_app_mode":
        return text.lower() in {"1", "true", "yes", "да", "апп"}
    if field_name in {"owner_name", "phone", "contract_number", "finishing_type", "entrance", "floor", "app_deadline_raw", "app_deadline_status", "avr_status", "addendum_status", "comment", "inspection_note"}:
        return text or None
    return text or None


SYNC_CONFLICT_FIELD_LABELS = {
    "status": "Статус замечания",
    "is_done": "Статус замечания",
    "source_cell_value": "Текст замечания",
    "description": "Текст замечания",
    "owner_name": "Собственник",
    "contract_number": "По договору",
    "is_unsold": "Статус продажи",
    "phone": "Телефон",
    "finishing_type": "Вид отделки",
    "entrance": "Подъезд / секция",
    "floor": "Этаж",
    "inspection_date": "Дата осмотра",
    "inspection_note": "Комментарий осмотра",
    "reinspection_date": "Дата повторного осмотра",
    "deadline_date": "Дата АПП / срок передачи",
    "remark_deadline_date": "Срок устранения замечаний по АПП",
    "app_deadline_date": "Срок устранения замечаний по АПП",
    "app_deadline_raw": "Срок устранения замечаний по АПП",
    "app_deadline_status": "Статус срока АПП",
    "is_app_mode": "Режим АПП",
    "avr_status": "Статус АВР",
    "avr_signed_date": "Дата подписания АВР",
    "addendum_status": "Доп. соглашение",
    "addendum_signed_date": "Дата подписания доп. соглашения",
    "comment": "Комментарий",
}

SYNC_CONFLICT_VALUE_LABELS = {
    "normal": "Есть замечания",
    "no_remarks": "Без замечаний",
    "expiring": "Срок скоро истекает",
    "expired": "Срок истёк",
    "needed": "Требуется АВР",
    "signed": "АВР подписан",
    "none": "Нет",
    "true": "Да",
    "false": "Нет",
    "yes": "Да",
    "no": "Нет",
}


def _repair_legacy_mojibake(value: str | None) -> str:
    """Repair UTF-8 text that an old import decoded as Windows-1251."""
    text = str(value or "").strip()
    for _ in range(3):
        try:
            repaired = text.encode("cp1251").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        if repaired == text:
            break
        text = repaired
    return text


def _format_sync_conflict_datetime(value: str) -> str | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        return None
    date_label = parsed.strftime("%d.%m.%Y")
    return date_label if parsed.time() == time.min else f"{date_label} {parsed.strftime('%H:%M')}"


def _sync_conflict_field_label(conflict: SyncConflict) -> str:
    known_label = SYNC_CONFLICT_FIELD_LABELS.get(conflict.field_name or "")
    if known_label:
        return known_label
    return _repair_legacy_mojibake(conflict.field_label) or "Ячейка замечания"


def _sync_conflict_value_label(conflict: SyncConflict, value: str | None) -> str:
    text = _repair_legacy_mojibake(value)
    if not text:
        return "Не указано"
    if text.startswith("__inspection_schedule__:"):
        payload = text.partition(":")[2]
        return _format_sync_conflict_datetime(payload) or "Дата осмотра не указана"
    task_status = TASK_STATUSES.get(text)
    if task_status:
        return task_status.get("label", text)
    if conflict.field_name == "is_app_mode":
        return "Да" if text.casefold() in {"1", "true", "yes", "да", "апп"} else "Нет"
    if conflict.field_name == "addendum_status":
        return ADDENDUM_STATUS_LABELS.get(text, text)
    translated = SYNC_CONFLICT_VALUE_LABELS.get(text.casefold())
    if translated:
        return translated
    formatted_datetime = _format_sync_conflict_datetime(text)
    return formatted_datetime or text


def _apply_sync_conflict_new_value(conflict: SyncConflict) -> None:
    if (conflict.target_type or "task") == "apartment":
        apartment = conflict.apartment or (conflict.task.apartment if conflict.task else None)
        if apartment is None or not conflict.field_name:
            return
        setattr(apartment, conflict.field_name, _parse_conflict_value_for_field(conflict.field_name, conflict.new_value))
        return

    task = conflict.task
    if not task:
        return
    if conflict.field_name == "status":
        old_status = task.status
        new_status = str(conflict.new_value or "").strip() or STATUS_NOT_STARTED
        task.status = new_status
        task.is_done = new_status in DONE_STATUSES
        if task.is_done:
            task.completed_date = task.completed_date or utc_now()
        elif old_status in DONE_STATUSES:
            task.completed_date = None
        task.manually_edited = True
        if old_status != new_status:
            log_change(task, "status_change", "status", old_status, new_status, user_id=current_user.id)
        return
    task.source_cell_value = conflict.new_value
    task.source_hash = conflict.new_hash
    # Пользователь нажал «Принять новое» — значит новый текст из Excel должен стать видимым текстом замечания.
    if conflict.field_name in {None, "source_cell_value", "description"}:
        task.description = conflict.new_value
        split_task_into_entities(task, action="sync_conflict_sentence_split")


def _create_task_from_sync_conflict(conflict: SyncConflict) -> Task | None:
    task = conflict.task
    if not task or not task.project or not task.apartment or not task.work_point:
        return None
    new_text = str(conflict.new_value or "").strip()
    if not new_text:
        return None
    if normalize_text(_task_effective_remark_text(task)) == normalize_text(new_text):
        return None
    for sibling in _remark_task_candidates(task.project_id, task.apartment_id, task.work_point_id):
        if sibling.id == task.id:
            continue
        if normalize_text(_task_effective_remark_text(sibling)) == normalize_text(new_text):
            return sibling
        pending_conflict = _pending_task_sync_conflict(sibling.id)
        if pending_conflict and normalize_text(pending_conflict.new_value or "") == normalize_text(new_text):
            return sibling
    source_sheet_name = (task.source_sheet_name or "").strip() or "manual"
    if (conflict.source_type or "").strip() == "pdf_recognition":
        source_sheet_name = "pdf_recognition"
    elif (conflict.source_type or "").strip() == "manual_act":
        source_sheet_name = "manual_act"
    elif (conflict.source_type or "").strip() == "manual":
        source_sheet_name = "manual"
    elif (conflict.source_type or "").strip() == "excel" and conflict.sheet_name:
        source_sheet_name = conflict.sheet_name
    return _create_manual_remark_task(
        project=task.project,
        apartment=task.apartment,
        point_number=task.work_point.point_number,
        text=new_text,
        source_sheet_name=source_sheet_name,
        action="sync_conflict_keep_both_created",
    )


def _redirect_after_sync_conflict(code: int = 302):
    if can_manage_sync(current_user):
        return redirect(url_for("main.sync_conflicts"), code=code)
    flash("Конфликт передан администратору для проверки.", "info")
    return redirect(url_for("main.dashboard"), code=code)


@bp.route("/conflicts")
@login_required
def sync_conflicts():
    if not can_manage_sync(current_user):
        g.http_error_reason = "sync_management_permission_required"
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    conflicts = (
        _project_pending_conflicts_query(project.id)
        .order_by(SyncConflict.created_at.desc())
        .limit(500)
        .all()
    )
    return render_template(
        "sync_conflicts.html",
        conflicts=conflicts,
        conflict_field_label=_sync_conflict_field_label,
        conflict_value_label=_sync_conflict_value_label,
    )


def _latest_sync_log_for_pending_conflicts(project_id: int) -> SyncLog | None:
    latest_conflict = (
        _project_pending_conflicts_query(project_id)
        .order_by(SyncConflict.created_at.desc(), SyncConflict.id.desc())
        .first()
    )
    query = SyncLog.query.filter(
        SyncLog.project_id == project_id,
        SyncLog.rollback_data.isnot(None),
        SyncLog.rolled_back_at.is_(None),
        SyncLog.status.in_(("success", "error", "running")),
    )
    if latest_conflict is not None and latest_conflict.created_at is not None:
        query = query.filter(SyncLog.started_at <= latest_conflict.created_at + timedelta(seconds=5))
    return query.order_by(SyncLog.started_at.desc(), SyncLog.id.desc()).first()


@bp.route("/conflicts/cancel-sync", methods=["POST"])
@login_required
def cancel_sync_from_conflicts():
    if not can_manage_sync(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    log = _latest_sync_log_for_pending_conflicts(project.id)
    try:
        rollback_message = None
        if log is not None:
            ok, rollback_message = apply_sync_rollback(log, commit=False)
            if not ok:
                db.session.rollback()
                flash(rollback_message, "warning")
                return _redirect_after_sync_conflict()
            _refresh_sync_dashboard_settings(project.id)

        closed_conflicts = 0
        for conflict in _project_pending_conflicts_query(project.id).all():
            conflict.status = "keep_old"
            conflict.resolved_at = utc_now()
            conflict.resolved_by_user_id = current_user.id
            closed_conflicts += 1
        db.session.commit()
    except Exception as exc:
        current_app.logger.exception("Failed to cancel sync from conflicts")
        db.session.rollback()
        flash(f"Не удалось отменить синхронизацию: {exc}", "danger")
        return _redirect_after_sync_conflict()

    if rollback_message:
        flash(rollback_message, "success")
    else:
        flash(f"Синхронизация отменена, несостыковок закрыто: {closed_conflicts}", "success")
    return _redirect_after_sync_conflict(code=303)


@bp.route("/conflicts/<int:conflict_id>/<action>", methods=["POST"])
@login_required
def resolve_conflict(conflict_id: int, action: str):
    if not can_manage_sync(current_user):
        abort(403)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    conflict = db.session.get(SyncConflict, conflict_id) or abort(404)
    conflict_project_id = None
    if conflict.task:
        conflict_project_id = conflict.task.project_id
    elif conflict.apartment:
        conflict_project_id = conflict.apartment.project_id
    if conflict_project_id != project.id:
        abort(404)
    if conflict.status != "pending":
        return _redirect_after_sync_conflict()
    if action not in {"keep_old", "apply_new", "keep_both"}:
        abort(400)
    if action == "apply_new":
        _apply_sync_conflict_new_value(conflict)
    elif action == "keep_both":
        if (conflict.target_type or "task") != "task" or conflict.field_name not in {None, "source_cell_value", "description"}:
            abort(400)
        _create_task_from_sync_conflict(conflict)
    conflict.status = action
    conflict.resolved_at = utc_now()
    conflict.resolved_by_user_id = current_user.id
    db.session.commit()
    flash("Конфликт синхронизации решён", "success")
    return _redirect_after_sync_conflict()


@bp.route("/conflicts/bulk/<action>", methods=["POST"])
@login_required
def resolve_conflicts_bulk(action: str):
    if not can_manage_sync(current_user):
        abort(403)
    if action not in {"keep_old", "apply_new"}:
        abort(400)
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    conflicts = _project_pending_conflicts_query(project.id).all()
    changed = 0
    for conflict in conflicts:
        if action == "apply_new":
            _apply_sync_conflict_new_value(conflict)
        conflict.status = action
        conflict.resolved_at = utc_now()
        conflict.resolved_by_user_id = current_user.id
        changed += 1
    db.session.commit()
    flash(f"Готово: обработано несостыковок {changed}", "success")
    return _redirect_after_sync_conflict()


@bp.route("/tasks/<int:task_id>/inline-text", methods=["POST"])
@login_required
def inline_update_text(task_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text") or "").strip()
    old_text = task.description
    task.description = text or None
    if old_text != task.description:
        log_change(task, "field_update", "description", old_text, task.description, user_id=current_user.id)
    task.manually_edited = True
    split_tasks = split_task_into_entities(
        task,
        action="inline_sentence_split",
        preserve_source_identity=False,
    )
    db.session.commit()
    history_change = next((change for change in reversed(task.changes) if change.action == "field_update" and change.field_name == "description"), None)
    history_entry = _build_change_history_entry(history_change, task=task, users_cache={}) if history_change else None
    return jsonify(
        {
            "ok": True,
            "text": task.description or "",
            "history_entry": history_entry,
            "reload_required": len(split_tasks) > 1,
            "created_task_ids": [item.id for item in split_tasks[1:]],
        }
    )


@bp.route("/tasks/<int:task_id>/split", methods=["POST"])
@login_required
def split_task_remark(task_id: int):
    project = selected_project()
    if project is None:
        return redirect(url_for("main.objects"))
    task = db.session.get(Task, task_id) or abort(404)
    if task.project_id != project.id:
        abort(404)
    if not can_change_task(current_user, task):
        abort(403)
    payload = request.get_json(silent=True) or {}
    current_text = " ".join(str(payload.get("current_text") or "").split()).strip()
    new_text = " ".join(str(payload.get("new_text") or "").split()).strip()
    current_status = str(payload.get("current_status") or task.status or STATUS_NOT_STARTED).strip()
    new_status = str(payload.get("new_status") or STATUS_NOT_STARTED).strip()

    if not current_text or not new_text:
        return jsonify({"ok": False, "message": "Заполните обе части замечания"}), 400
    if current_text == new_text:
        return jsonify({"ok": False, "message": "Тексты частей должны отличаться"}), 400
    if current_status not in TASK_STATUSES or new_status not in TASK_STATUSES:
        return jsonify({"ok": False, "message": "Выбран некорректный статус"}), 400
    if current_status == "problem" or new_status == "problem":
        return jsonify({"ok": False, "message": "Статус «Проблема» задайте после разделения через обычную кнопку проблемы"}), 400

    previous_text = task.description or task.source_cell_value or ""
    task.description = current_text
    task.manually_edited = True
    if previous_text != current_text:
        split_payload = json.dumps({"first": current_text, "second": new_text}, ensure_ascii=False)
        log_change(task, "manual_split", "description", previous_text, split_payload, user_id=current_user.id)
    change_task_status(task, current_status, user_id=current_user.id, commit=False)

    point_number = task.work_point.point_number if task.work_point and task.work_point.point_number else "22"
    new_task = _create_manual_remark_task(
        project=project,
        apartment=task.apartment,
        point_number=point_number,
        text=new_text,
        source_sheet_name="assignment_manual" if task.source_sheet_name == "assignment_manual" else "manual_split",
        work_point=task.work_point,
        action="manual_split_created",
    )
    change_task_status(new_task, new_status, user_id=current_user.id, commit=False)
    db.session.commit()
    return jsonify(
        {
            "ok": True,
            "message": "Замечание разделено на две части",
            "current_task_id": task.id,
            "new_task_id": new_task.id,
            "current_text": task.description or "",
            "new_text": new_task.description or new_task.source_cell_value or "",
        }
    )



# Register the project workspaces after the shared scope helpers are defined.
from app import workflows as _workflows  # noqa: E402,F401

from app import remark_suggestions as _remark_suggestions  # noqa: E402,F401

from app import developer_news as _developer_news  # noqa: E402,F401
