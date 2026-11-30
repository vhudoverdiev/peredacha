"""Restore only source-missing remarks explicitly returned to work by a person."""
from sqlalchemy import func, and_, or_
from app import db
from app.models import Task, ChangeLog, DONE_STATUSES
from app.services.changelog_service import log_change

REOPENED_ACTION = 'restored_after_manual_reopen'
OPEN_STATUSES = {'not_started', 'in_progress', 'problem'}


def preserved_reopened_task_clause():
    return and_(Task.is_done.is_(False), Task.status.in_(OPEN_STATUSES),
                or_(Task.changes.any(action=REOPENED_ACTION), Task.changes.any(and_(
                    ChangeLog.action == 'status_change', ChangeLog.user_id.isnot(None),
                    ChangeLog.old_value.in_(DONE_STATUSES), ChangeLog.new_value.in_(OPEN_STATUSES),
                ))))


def restore_reopened_remark(task, new_status, user_id):
    if user_id is not None and new_status in OPEN_STATUSES and task.is_missing_in_latest_sync and not task.is_archived:
        task.is_missing_in_latest_sync = False
        log_change(task, REOPENED_ACTION, 'is_missing_in_latest_sync', True, False, user_id=user_id)
        return True
    return False


def repair_manually_reopened_missing_tasks():
    """Use audit order, not the broad manually_edited flag, as recovery evidence."""
    latest_status = db.session.query(ChangeLog.task_id.label('task_id'), func.max(ChangeLog.id).label('log_id')).filter(
        ChangeLog.action.in_(['status_change', 'field_update']), ChangeLog.field_name == 'status',
    ).group_by(ChangeLog.task_id).subquery()
    latest_missing = db.session.query(ChangeLog.task_id.label('task_id'), func.max(ChangeLog.id).label('log_id')).filter(
        ChangeLog.field_name == 'is_missing_in_latest_sync', ChangeLog.new_value.in_(['True', 'true', '1']),
    ).group_by(ChangeLog.task_id).subquery()
    candidates = db.session.query(Task.id).join(latest_status, latest_status.c.task_id == Task.id).join(
        ChangeLog, ChangeLog.id == latest_status.c.log_id,
    ).join(latest_missing, latest_missing.c.task_id == Task.id).filter(
        Task.is_missing_in_latest_sync.is_(True), Task.is_archived.is_(False),
        Task.is_done.is_(False), Task.status.in_(OPEN_STATUSES),
        ChangeLog.user_id.isnot(None), ChangeLog.new_value == Task.status,
        or_(latest_status.c.log_id > latest_missing.c.log_id, preserved_reopened_task_clause()),
    ).all()
    changed = 0
    for (task_id,) in candidates:
        # The conditional update also makes simultaneous application starts safe.
        updated = Task.query.filter_by(id=task_id, is_missing_in_latest_sync=True, is_archived=False).update(
            {Task.is_missing_in_latest_sync: False}, synchronize_session='fetch',
        )
        if updated:
            task = db.session.get(Task, task_id)
            log_change(task, REOPENED_ACTION, 'is_missing_in_latest_sync', True, False)
            changed += 1
        if changed and changed % 200 == 0:
            db.session.commit()
    if changed:
        db.session.commit()
    return changed
