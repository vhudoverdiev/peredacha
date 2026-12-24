from __future__ import annotations

import json
import hashlib
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.exc import StaleDataError

from app import db
from app.models import Apartment, ChangeLog, Project, SyncConflict, SyncLog, Task, WorkPoint
from app.time_utils import utc_now


APARTMENT_FIELDS = [
    "id",
    "project_id",
    "apartment_number",
    "construction_number",
    "contract_number",
    "owner_name",
    "is_unsold",
    "phone",
    "finishing_type",
    "premise_type",
    "building",
    "entrance",
    "floor",
    "inspection_date",
    "first_inspection_date",
    "first_inspection_present",
    "reinspection_date",
    "deadline_date",
    "remark_deadline_date",
    "inspection_note",
    "is_app_mode",
    "po_status",
    "po_status_manual",
    "avr_archived_at",
    "avr_status",
    "avr_signed_date",
    "app_deadline_date",
    "app_deadline_raw",
    "app_deadline_status",
    "comment",
    "source_row_id",
]

TASK_FIELDS = [
    "id",
    "source_uid",
    "project_id",
    "apartment_id",
    "work_point_id",
    "title",
    "description",
    "source_cell_value",
    "responsible_id",
    "status",
    "priority",
    "planned_date",
    "completed_date",
    "comment",
    "source_sheet_name",
    "source_row_index",
    "source_column_index",
    "source_cell_address",
    "source_hash",
    "is_done",
    "is_archived",
    "is_missing_in_latest_sync",
    "manually_edited",
    "last_seen_at",
]

TASK_FIELDS_WITHOUT_SOURCE_UID = [field for field in TASK_FIELDS if field != "source_uid"]
SOURCE_UID_MAX_LENGTH = 64
SOURCE_UID_QUERY_BATCH_SIZE = 500

DATE_FIELDS = {
    "inspection_date",
    "first_inspection_date",
    "reinspection_date",
    "deadline_date",
    "remark_deadline_date",
    "avr_signed_date",
    "app_deadline_date",
    "planned_date",
}
DATETIME_FIELDS = {"completed_date", "last_seen_at", "avr_archived_at"}


def _serialize_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _deserialize_value(field_name: str, value: Any) -> Any:
    if value in (None, ""):
        return None if field_name in DATE_FIELDS or field_name in DATETIME_FIELDS else value
    if field_name in DATE_FIELDS:
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None
    if field_name in DATETIME_FIELDS:
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return value


def _snapshot_row(obj: Any, fields: list[str]) -> dict[str, Any]:
    return {field: _serialize_value(getattr(obj, field)) for field in fields}


SYNC_HISTORY_RETENTION = timedelta(days=30)


def sync_history_cutoff() -> datetime:
    return utc_now() - SYNC_HISTORY_RETENTION


def expired_sync_history():
    return SyncLog.query.filter(
        SyncLog.started_at < sync_history_cutoff(),
        SyncLog.status != "running",
    )


def prune_sync_history() -> int:
    """Remove expired versions and journal entries in the caller's transaction."""
    return expired_sync_history().delete(synchronize_session="fetch")


def try_prune_sync_history() -> None:
    """Best-effort retention in a separate, short transaction after import setup."""
    from flask import current_app

    table = SyncLog.__table__
    cutoff = sync_history_cutoff()
    expired = (table.c.started_at < cutoff, table.c.status != "running")
    try:
        with db.engine.connect() as connection:
            mysql = connection.dialect.name in {"mysql", "mariadb"}
            lock_name = "peredacha:sync_history:" + str(connection.engine.url.database or "")[:35]
            if mysql and not connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}):
                return
            try:
                ids = connection.scalars(select(table.c.id).where(*expired).order_by(table.c.id).limit(50)).all()
                if ids:
                    connection.execute(delete(table).where(table.c.id.in_(ids), *expired))
                connection.commit()
            finally:
                if mysql:
                    connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
    except OperationalError:
        current_app.logger.warning("Sync history cleanup deferred", exc_info=True)


def build_project_rollback_data(project_id: int | None) -> str:
    """Сохраняет состояние объекта перед синхронизацией.

    Это нужно, чтобы кнопка «Откатить» не была декоративной: после импорта можно
    вернуть квартиры и замечания к состоянию до загрузки таблицы.
    """
    apartments: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []
    if project_id:
        apartments = [_snapshot_row(row, APARTMENT_FIELDS) for row in Apartment.query.filter_by(project_id=project_id).all()]
        tasks = [_snapshot_row(row, TASK_FIELDS) for row in Task.query.filter_by(project_id=project_id).all()]
    payload = {
        "version": 1,
        "created_at_utc": utc_now().isoformat(),
        "project_id": project_id,
        "apartments": apartments,
        "tasks": tasks,
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def _restore_fields(obj: Any, snapshot: dict[str, Any], fields: list[str]) -> None:
    for field in fields:
        if field == "id":
            continue
        if field in snapshot:
            setattr(obj, field, _deserialize_value(field, snapshot[field]))


def _snapshot_payload(log: SyncLog | None) -> dict[str, Any]:
    if log is None or not log.rollback_data:
        return {}
    try:
        payload = json.loads(log.rollback_data)
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _next_snapshot_log(log: SyncLog, project_id: int) -> SyncLog | None:
    if not log.started_at:
        return None
    return (
        SyncLog.query.filter(
            SyncLog.project_id == project_id,
            SyncLog.id != log.id,
            SyncLog.started_at > log.started_at,
            SyncLog.rollback_data.isnot(None),
        )
        .order_by(SyncLog.started_at.asc(), SyncLog.id.asc())
        .first()
    )


def _hash_token(*parts: Any, length: int = 16) -> str:
    raw = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:length]


def _temporary_source_uid(project_id: int, task_id: int) -> str:
    return f"rbtmp-{project_id}-{task_id}-{_hash_token(project_id, task_id)}"[:SOURCE_UID_MAX_LENGTH]


def _fallback_source_uid(project_id: int, task_id: int, original_uid: str | None) -> str:
    return f"rbuid-{project_id}-{task_id}-{_hash_token(original_uid, project_id, task_id)}"[:SOURCE_UID_MAX_LENGTH]


def _source_uid_variant(base: str, attempt: int) -> str:
    base = str(base or "").strip()[:SOURCE_UID_MAX_LENGTH]
    if not base:
        base = _hash_token("empty-source-uid", attempt, length=SOURCE_UID_MAX_LENGTH)
    if attempt <= 0:
        return base
    suffix = f"-{attempt}-{_hash_token(base, attempt, length=8)}"
    return f"{base[:SOURCE_UID_MAX_LENGTH - len(suffix)]}{suffix}"


def _source_uid_exists(source_uid: str, *, owner_task_id: int | None = None) -> bool:
    query = Task.query.filter(Task.source_uid == source_uid)
    if owner_task_id is not None:
        query = query.filter(Task.id != owner_task_id)
    with db.session.no_autoflush:
        return query.first() is not None


def _reserve_snapshot_source_uid(
    candidate: str,
    reserved: set[str],
    *,
    project_id: int,
    task_id: int,
) -> str:
    base = str(candidate or "").strip()[:SOURCE_UID_MAX_LENGTH]
    if not base:
        base = _fallback_source_uid(project_id, task_id, candidate)
    for attempt in range(1000):
        source_uid = _source_uid_variant(base, attempt)
        if source_uid not in reserved:
            reserved.add(source_uid)
            return source_uid
    source_uid = _fallback_source_uid(project_id, task_id, base)
    reserved.add(source_uid)
    return source_uid


def _reserve_database_source_uid(
    candidate: str,
    reserved: set[str] | None = None,
    *,
    owner_task_id: int | None = None,
) -> str:
    base = str(candidate or "").strip()[:SOURCE_UID_MAX_LENGTH]
    if not base:
        base = _hash_token("restored-source-uid", owner_task_id, length=SOURCE_UID_MAX_LENGTH)
    reserved = reserved if reserved is not None else set()
    for attempt in range(1000):
        source_uid = _source_uid_variant(base, attempt)
        if source_uid in reserved:
            continue
        if not _source_uid_exists(source_uid, owner_task_id=owner_task_id):
            reserved.add(source_uid)
            return source_uid
    fallback = _source_uid_variant(_hash_token("restored-source-uid", base, owner_task_id, length=SOURCE_UID_MAX_LENGTH), 0)
    reserved.add(fallback)
    return fallback


def _iter_batches(values: list[str], batch_size: int = SOURCE_UID_QUERY_BATCH_SIZE):
    for index in range(0, len(values), batch_size):
        yield values[index : index + batch_size]


def _snapshot_task_source_uids(project_id: int, task_snapshots: dict[int, dict[str, Any]]) -> dict[int, str]:
    reserved: set[str] = set()
    source_uids: dict[int, str] = {}
    for task_id, snapshot in task_snapshots.items():
        source_uid = str(snapshot.get("source_uid") or "").strip()
        if not source_uid:
            source_uid = _fallback_source_uid(project_id, task_id, source_uid)
        source_uids[task_id] = _reserve_snapshot_source_uid(
            source_uid,
            reserved,
            project_id=project_id,
            task_id=task_id,
        )
    return source_uids


def _prepare_task_source_uid_restore(
    project_id: int,
    task_snapshots: dict[int, dict[str, Any]],
) -> dict[int, str]:
    """Free snapshot source_uid values before restoring task rows.

    During sync rollback the same source_uid can temporarily belong to another
    row (for example after sentence splitting or a later sync). Updating rows
    directly then violates the global unique constraint on tasks.source_uid.
    The rollback therefore moves existing snapshot rows to temporary UIDs,
    removes same-project blockers that are not in the target snapshot, and only
    then restores the final source_uid values.
    """
    source_uids_by_task = _snapshot_task_source_uids(project_id, task_snapshots)
    if not source_uids_by_task:
        return {}

    task_ids_before = set(task_snapshots)
    temporary_uids: set[str] = set()
    for task_id in task_ids_before:
        task = db.session.get(Task, task_id)
        if task is None:
            continue
        task.source_uid = _reserve_database_source_uid(
            _temporary_source_uid(project_id, task_id),
            temporary_uids,
            owner_task_id=task.id,
        )
    db.session.flush()

    uid_to_task_id = {source_uid: task_id for task_id, source_uid in source_uids_by_task.items()}
    reserved_final_uids = set(source_uids_by_task.values())
    for batch in _iter_batches(list(uid_to_task_id)):
        with db.session.no_autoflush:
            blockers = Task.query.filter(Task.source_uid.in_(batch)).all()
        for blocker in blockers:
            intended_task_id = uid_to_task_id.get(blocker.source_uid)
            if intended_task_id is None or blocker.id == intended_task_id:
                continue
            if blocker.project_id == project_id:
                if blocker.id not in task_ids_before:
                    db.session.delete(blocker)
                else:
                    blocker.source_uid = _reserve_database_source_uid(
                        _temporary_source_uid(project_id, blocker.id),
                        temporary_uids,
                        owner_task_id=blocker.id,
                    )
                continue

            old_source_uid = source_uids_by_task[intended_task_id]
            reserved_final_uids.discard(old_source_uid)
            source_uids_by_task[intended_task_id] = _reserve_database_source_uid(
                _fallback_source_uid(project_id, intended_task_id, old_source_uid),
                reserved_final_uids,
                owner_task_id=intended_task_id,
            )
    db.session.flush()
    return source_uids_by_task


def _project_conflicts_query(project_id: int, started_at: datetime, end_at: datetime | None = None):
    start = started_at - timedelta(seconds=5)
    query = (
        SyncConflict.query.outerjoin(Task, SyncConflict.task_id == Task.id)
        .outerjoin(Apartment, SyncConflict.apartment_id == Apartment.id)
        .filter(SyncConflict.created_at >= start)
        .filter(or_(Task.project_id == project_id, Apartment.project_id == project_id))
    )
    if end_at is not None:
        query = query.filter(SyncConflict.created_at < end_at)
    return query


def apply_sync_rollback(log: SyncLog, *, commit: bool = True) -> tuple[bool, str]:
    """Откатывает синхронизацию и возвращает (успешно, сообщение)."""
    if log.project_id is not None:
        db.session.execute(
            select(Project.id).where(Project.id == log.project_id).with_for_update()
        ).scalar_one_or_none()
    log = db.session.execute(
        select(SyncLog).where(SyncLog.id == log.id)
        .with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if log is None:
        return False, "Запись синхронизации уже удалена"
    if log.started_at and log.started_at < sync_history_cutoff():
        return False, "Откат доступен в течение 30 дней после синхронизации."
    if log.source_type == "maintenance":
        return False, "Снимок обслуживания предназначен для восстановления разработчиком."
    if log.rolled_back_at:
        return False, "Эта синхронизация уже была откатана"
    try:
        result = _rollback_from_snapshot(log) if log.rollback_data else _rollback_from_legacy_change_log(log)
        if result[0]:
            db.session.flush()
            if commit:
                db.session.commit()
        return result
    except StaleDataError:
        db.session.rollback()
        return False, "Данные синхронизации изменились. Обновите журнал и повторите попытку."


def _rollback_from_snapshot(log: SyncLog) -> tuple[bool, str]:
    payload = _snapshot_payload(log)
    if not payload:
        return False, "Откат невозможен: данные восстановления повреждены"

    project_id = int(log.project_id or payload.get("project_id") or 0)
    if not project_id:
        return False, "Откат невозможен: синхронизация не привязана к объекту"

    next_log = _next_snapshot_log(log, project_id)
    next_payload = _snapshot_payload(next_log)
    if next_payload:
        payload = next_payload

    # Import rollback must keep the current outcome of point retirement.
    from app.models import AppSetting
    from app.services.retired_work_point import MARKER

    marker = AppSetting.query.filter_by(key=MARKER).first()
    policy = json.loads(marker.value) if marker else {}
    retired_ids = {int(value) for value in policy.get("retired_point_ids", [])}
    legacy_map = policy.get("legacy_point_map", {})
    apartment_snapshots = {int(row["id"]): row for row in payload.get("apartments", []) if row.get("id") is not None}
    apartment_ids_before = set(apartment_snapshots)
    task_snapshots = {}
    retired_task_ids = set()
    mapped_points = {}
    for row in payload.get("tasks", []):
        if row.get("id") is None:
            continue
        task_id = int(row["id"])
        point_id = int(row.get("work_point_id") or 0)
        legacy_number = legacy_map.get(str(point_id))
        if legacy_number:
            if legacy_number not in mapped_points:
                point = WorkPoint.query.filter_by(point_number=legacy_number).first()
                mapped_points[legacy_number] = point.id if point else None
            if mapped_points[legacy_number] is not None:
                point_id = mapped_points[legacy_number]
                row = {**row, "work_point_id": point_id}
            elif point_id not in retired_ids:
                return False, "Синхронизацию не удалось отменить. Для одного из замечаний в резервной копии не найден соответствующий пункт в справочнике. Данные объекта не изменились."
        if point_id in retired_ids:
            retired_task_ids.add(task_id)
        else:
            task_snapshots[task_id] = row

    protected_tasks = {}
    if retired_task_ids:
        protected_tasks.update(db.session.query(Task.id, Task.apartment_id).filter(
            Task.project_id == project_id, Task.id.in_(retired_task_ids),
        ).all())
        protected_tasks.update(db.session.query(Task.id, Task.apartment_id).join(
            ChangeLog, ChangeLog.task_id == Task.id,
        ).filter(
            Task.project_id == project_id,
            ChangeLog.action == "retired_point_duplicate_merged",
            ChangeLog.old_value.in_([str(task_id) for task_id in retired_task_ids]),
        ).all())
        if set(protected_tasks.values()) - apartment_ids_before:
            return False, "Синхронизацию не удалось отменить. В резервной копии нет помещения, к которому привязаны ранее объединённые или архивные замечания. Данные объекта не изменились."
        for task_id in protected_tasks:
            task_snapshots.pop(task_id, None)

    task_ids_before = set(task_snapshots) | protected_tasks.keys()

    # Убираем несостыковки, которые появились во время откатываемой загрузки.
    deleted_conflicts = 0
    conflict_end = next_log.started_at if next_payload and next_log is not None else None
    for conflict in _project_conflicts_query(project_id, log.started_at or utc_now(), end_at=conflict_end).all():
        db.session.delete(conflict)
        deleted_conflicts += 1
    db.session.flush()

    # Снимок является источником истины: после отката в объекте должны остаться
    # только те задачи и помещения, которые были до выбранной загрузки.
    # Старое ограничение по created_at могло пропустить строки последней загрузки,
    # из-за чего после отката последней таблицы дашборд не обнулялся.
    new_tasks_query = Task.query.filter(Task.project_id == project_id)
    if task_ids_before:
        new_tasks_query = new_tasks_query.filter(~Task.id.in_(task_ids_before))
    new_tasks = new_tasks_query.all()
    new_apartments_query = Apartment.query.filter(Apartment.project_id == project_id)
    if apartment_ids_before:
        new_apartments_query = new_apartments_query.filter(~Apartment.id.in_(apartment_ids_before))
    new_apartments = new_apartments_query.all()
    # References created before or after this import still block deletion.
    # Remove every conflict referring to an entity the snapshot discards.
    removed_apartment_ids = [apartment.id for apartment in new_apartments]
    removed_task_ids = {task.id for task in new_tasks}
    removed_task_ids.update(
        task_id for (task_id,) in db.session.query(Task.id).filter(
            Task.apartment_id.in_(removed_apartment_ids),
        ).all()
    )
    references = SyncConflict.query.filter(or_(
        SyncConflict.task_id.in_(removed_task_ids),
        SyncConflict.apartment_id.in_(removed_apartment_ids),
    )).all()
    for conflict in references:
        db.session.delete(conflict)
    deleted_conflicts += len(references)
    db.session.flush()

    deleted_tasks = len(new_tasks)
    for task in new_tasks:
        db.session.delete(task)
    db.session.flush()

    deleted_apartments = len(new_apartments)
    for apartment in new_apartments:
        db.session.delete(apartment)
    db.session.flush()

    restored_apartments = 0
    for apartment_id, snapshot in apartment_snapshots.items():
        apartment = db.session.get(Apartment, apartment_id)
        if apartment is None:
            apartment = Apartment(id=apartment_id, project_id=project_id)
            db.session.add(apartment)
        _restore_fields(apartment, snapshot, APARTMENT_FIELDS)
        restored_apartments += 1

    source_uids_by_task = _prepare_task_source_uid_restore(project_id, task_snapshots)
    restored_final_uids: set[str] = set()
    restored_tasks = 0
    for task_id, snapshot in task_snapshots.items():
        task = db.session.get(Task, task_id)
        if task is None:
            # Восстанавливаем удаленную задачу только если ее помещение и пункт существуют.
            apartment = db.session.get(Apartment, int(snapshot.get("apartment_id") or 0))
            work_point = db.session.get(WorkPoint, int(snapshot.get("work_point_id") or 0))
            if apartment is None or work_point is None:
                continue
            task = Task(
                id=task_id,
                source_uid=_reserve_database_source_uid(
                    _temporary_source_uid(project_id, task_id),
                    owner_task_id=task_id,
                ),
                project_id=project_id,
                apartment_id=apartment.id,
                work_point_id=work_point.id,
            )
            db.session.add(task)
        _restore_fields(task, snapshot, TASK_FIELDS_WITHOUT_SOURCE_UID)
        task.source_uid = _reserve_database_source_uid(
            source_uids_by_task.get(task_id) or _fallback_source_uid(project_id, task_id, None),
            restored_final_uids,
            owner_task_id=task.id or task_id,
        )
        restored_tasks += 1

    from app.services.remark_entities import migrate_existing_compound_tasks

    split_result = migrate_existing_compound_tasks(
        force=True, project_id=project_id, commit=False, exclude_task_ids=set(protected_tasks),
    )

    log.rolled_back_at = utc_now()
    log.rollback_note = None
    message = (
        "Синхронизация отменена. "
        f"Восстановлено помещений — {restored_apartments}, замечаний — {restored_tasks}. "
        f"Удалено помещений — {deleted_apartments}, замечаний — {deleted_tasks}, "
        f"записей о расхождениях — {deleted_conflicts}. "
        f"Разделено составных замечаний — {split_result.get('split_tasks', 0)}."
    )
    if retired_task_ids:
        message += (
            f" В старой копии найдено замечаний по бывшему пункту «Разнорабочие» — {len(retired_task_ids)}. "
            "Этот пункт больше не используется в справочнике замечаний. "
            f"Сохранено в прежнем состоянии объединённых или архивных замечаний — {len(protected_tasks)}."
        )
    return True, message


def _rollback_from_legacy_change_log(log: SyncLog) -> tuple[bool, str]:
    """Мягкий откат старых записей, где еще не было полного снимка восстановления."""
    project_id = int(log.project_id or 0)
    if not project_id:
        return False, "Откат невозможен: синхронизация не привязана к объекту"

    start = (log.started_at or utc_now()) - timedelta(seconds=5)
    finish = (log.finished_at or utc_now()) + timedelta(seconds=5)
    changes = (
        ChangeLog.query.join(Task, ChangeLog.task_id == Task.id)
        .filter(Task.project_id == project_id, ChangeLog.created_at >= start, ChangeLog.created_at <= finish)
        .order_by(ChangeLog.id.desc())
        .all()
    )
    if not changes:
        return False, "Откат невозможен: для этой старой синхронизации нет данных восстановления"

    restored_missing = 0
    deleted_tasks = 0
    for change in changes:
        task = db.session.get(Task, change.task_id)
        if task is None:
            continue
        if change.action == "created_from_sync" and task.created_at >= start:
            for conflict in SyncConflict.query.filter_by(task_id=task.id).all():
                db.session.delete(conflict)
            db.session.flush()
            db.session.delete(task)
            db.session.flush()
            deleted_tasks += 1
        elif change.action == "missing_in_latest_sync" and change.field_name == "is_missing_in_latest_sync":
            task.is_missing_in_latest_sync = False
            restored_missing += 1

    log.rolled_back_at = utc_now()
    log.rollback_note = None
    return True, f"Старая синхронизация частично откатана: удалено новых замечаний {deleted_tasks}, возвращено пропавших {restored_missing}. Для полного отката следующих загрузок теперь сохраняется снимок восстановления."
