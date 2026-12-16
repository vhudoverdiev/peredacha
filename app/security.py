from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path
from typing import Iterable

from flask import current_app, g, request, session
from flask_login import current_user, logout_user
from sqlalchemy import inspect, select, update
from sqlalchemy.orm.exc import ObjectDeletedError
from werkzeug.datastructures import FileStorage

from app import db
from app.time_utils import utc_now


# In-process limiter. It is deliberately dependency-free so the CRM keeps working
# on the current hosting. For multi-worker production, replace this with Redis.
_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def _write_site_visit(engine, table, payload: dict) -> None:
    try:
        with engine.begin() as connection:
            connection.execute(table.insert().values(**payload))
    except Exception:
        pass


def client_ip() -> str:
    return request.remote_addr or "unknown"


def ip_limit_key(ip_address: str | None = None) -> str:
    normalized_ip = (ip_address or client_ip() or "unknown")[:80]
    try:
        parsed_ip = ipaddress.ip_address(normalized_ip)
    except ValueError:
        return normalized_ip
    if parsed_ip.version == 4:
        parts = normalized_ip.split(".")
        return ".".join(parts[:3] + ["0"]) + "/24"
    return ":".join(parsed_ip.exploded.split(":")[:4]) + "::/64"


def _ip_bucket_filter(column, ip_address: str | None = None):
    normalized_ip = (ip_address or client_ip() or "unknown")[:80]
    try:
        parsed_ip = ipaddress.ip_address(normalized_ip)
    except ValueError:
        return column == normalized_ip
    if parsed_ip.version == 4:
        prefix = ".".join(normalized_ip.split(".")[:3]) + "."
        return column.like(f"{prefix}%")
    return column == normalized_ip


def _bucket_key(scope: str) -> str:
    return f"{scope}:{ip_limit_key()}"


def hit_rate_limit(scope: str, limit: int, window_seconds: int, *, subject: str | None = None) -> bool:
    now = time.time()
    key = f"{scope}:subject:{subject}" if subject is not None else _bucket_key(scope)
    demo_workspace = current_app.config.get("DEMO_WORKSPACE_ID")
    if demo_workspace:
        key = f"demo:{demo_workspace}:{key}"
    bucket = _BUCKETS[key]
    while bucket and bucket[0] <= now - window_seconds:
        bucket.popleft()
    if len(bucket) >= limit:
        return True
    bucket.append(now)
    return False


def site_error_daily_ip_limit_reached(kind: str, limit: int, *, ip_address: str | None = None, anonymous_only: bool = False) -> bool:
    from app.models import SiteErrorReport

    normalized_ip = (ip_address or client_ip() or "unknown")[:80]
    since = utc_now() - timedelta(days=1)
    count = (
        SiteErrorReport.query
        .filter(
            SiteErrorReport.kind == kind,
            _ip_bucket_filter(SiteErrorReport.ip_address, normalized_ip),
            SiteErrorReport.created_at >= since,
            *([SiteErrorReport.user_id.is_(None)] if anonymous_only else []),
        )
        .count()
    )
    return count >= limit


def site_error_daily_user_limit_reached(user_id: int, limit: int) -> bool:
    from app.models import SiteErrorReport, User

    # Serialise submissions for an account across production DB workers. The
    # report query is a locking/current read, including on MySQL REPEATABLE READ.
    db.session.execute(select(User.id).where(User.id == user_id).with_for_update()).first()
    reports = db.session.execute(select(SiteErrorReport.id).where(
        SiteErrorReport.kind == "user", SiteErrorReport.user_id == user_id,
        SiteErrorReport.created_at >= utc_now() - timedelta(days=1),
    ).limit(limit).with_for_update()).all()
    return len(reports) >= limit


def login_ip_password_limit_reached(*, ip_address: str | None = None) -> bool:
    from app.models import SecurityEvent

    normalized_ip = (ip_address or client_ip() or "unknown")[:80]
    since = utc_now() - timedelta(minutes=30)
    failed_count = (
        SecurityEvent.query
        .filter(
            SecurityEvent.kind == "login_failed",
            _ip_bucket_filter(SecurityEvent.ip_address, normalized_ip),
            SecurityEvent.created_at >= since,
        )
        .count()
    )
    return failed_count >= 5


def _captcha_session_key(prefix: str, name: str) -> str:
    prefix = re.sub(r"[^a-z0-9_]+", "_", (prefix or "login").lower())
    return f"{prefix}_captcha_{name}"


def generate_captcha(prefix: str = "login") -> str:
    """Generate a small server-side math challenge.

    The optional prefix allows login and registration forms to have separate
    captcha answers in the same browser session.
    """
    mode = secrets.randbelow(3)

    if mode == 0:
        a = secrets.randbelow(5) + 1  # 1..5
        b = secrets.randbelow(5) + 1  # 1..5
        question = f"{a} + {b}"
        expected = a + b
    elif mode == 1:
        a = secrets.randbelow(6) + 5  # 5..10
        b = secrets.randbelow(a) + 1  # 1..a
        question = f"{a} - {b}"
        expected = a - b
    else:
        a = secrets.randbelow(4) + 1  # 1..4
        b = secrets.randbelow(4) + 1  # 1..4
        c = secrets.randbelow(3) + 1  # 1..3
        question = f"{a} + {b} + {c}"
        expected = a + b + c

    session[_captcha_session_key(prefix, "answer")] = str(expected)
    session[_captcha_session_key(prefix, "question")] = question
    session[_captcha_session_key(prefix, "issued_at")] = int(time.time())
    session[_captcha_session_key(prefix, "nonce")] = secrets.token_urlsafe(16)
    return question


def verify_captcha(answer: str | None, max_age_seconds: int = 900, prefix: str = "login") -> bool:
    expected = session.get(_captcha_session_key(prefix, "answer"))
    issued_at = int(session.get(_captcha_session_key(prefix, "issued_at")) or 0)
    if not expected or not issued_at:
        return False
    if int(time.time()) - issued_at > max_age_seconds:
        return False
    normalized = str(answer or "").strip().replace(" ", "")
    return hmac.compare_digest(normalized, str(expected))


def clear_captcha(prefix: str = "login") -> None:
    session.pop(_captcha_session_key(prefix, "answer"), None)
    session.pop(_captcha_session_key(prefix, "question"), None)
    session.pop(_captcha_session_key(prefix, "issued_at"), None)
    session.pop(_captcha_session_key(prefix, "nonce"), None)


def security_event(kind: str, message: str, user_id: int | None = None, severity: str = "info") -> None:
    try:
        from app.models import SecurityEvent

        event = SecurityEvent(
            user_id=user_id or (current_user.id if getattr(current_user, "is_authenticated", False) else None),
            kind=kind[:80],
            severity=severity[:30],
            ip_address=client_ip()[:80],
            path=(request.path or "")[:500],
            method=(request.method or "")[:20],
            user_agent=(request.headers.get("User-Agent") or "")[:500],
            message=(message or "")[:2000],
        )
        db.session.add(event)
        db.session.commit()
    except Exception:
        db.session.rollback()


def should_record_site_visit() -> bool:
    if current_app.config.get("DEMO_MODE"):
        return False
    endpoint = request.endpoint or ""
    path = request.path or ""
    if request.method == "OPTIONS":
        return False
    if path.startswith("/static/") or path in {"/favicon.ico", "/apple-touch-icon.png", "/robots.txt"}:
        return False
    if path == "/service-worker.js" or endpoint == "main.service_worker":
        return False
    if endpoint == "static" or endpoint.startswith("static."):
        return False
    if request.blueprint == "demo_public" or endpoint in {"main.analytics_tab_open", "landing_public.content", "landing_public.asset", "landing_public.preview_asset"}:
        return False
    return True


def resolve_site_visit_project_id() -> int | None:
    if not getattr(current_user, "is_authenticated", False):
        return None
    from app.routes import selected_project
    from werkzeug.exceptions import HTTPException
    try:
        project = selected_project()
    except HTTPException:
        return None
    return project.id if project else None


def record_site_visit(response) -> None:
    if not should_record_site_visit():
        return
    try:
        from app.models import SiteVisit

        started_at = getattr(g, "request_started_at", None)
        duration_ms = None
        if started_at is not None:
            duration_ms = max(0, int((time.perf_counter() - started_at) * 1000))
        project_id = resolve_site_visit_project_id()
        full_path = request.full_path or request.path or ""
        path = full_path[:-1] if full_path.endswith("?") else full_path
        forwarded_for = (request.headers.get("X-Forwarded-For") or "")[:255] or None
        payload = {
            "project_id": project_id,
            "user_id": current_user.id if getattr(current_user, "is_authenticated", False) else None,
            "ip_address": client_ip()[:80],
            "forwarded_for": forwarded_for,
            "endpoint": (request.endpoint or "")[:120] or None,
            "method": (request.method or "")[:20] or None,
            "path": path[:500] or None,
            "referrer": (request.referrer or "")[:500] or None,
            "user_agent": (request.headers.get("User-Agent") or "")[:500] or None,
            "status_code": int(getattr(response, "status_code", 0) or 0),
            "duration_ms": duration_ms,
            "is_authenticated": bool(getattr(current_user, "is_authenticated", False)),
            "visit_kind": "request",
            "tab_id": None,
            "created_at": utc_now(),
            "updated_at": utc_now(),
        }
        _write_site_visit(db.engine, SiteVisit.__table__, payload)
    except Exception:
        pass


def _identity_id(obj) -> int | None:
    try:
        return getattr(obj, "id", None)
    except ObjectDeletedError:
        identity = inspect(obj).identity
        return identity[0] if identity else None


def _update_user_by_id(user_cls, user_id: int, values: dict) -> None:
    db.session.execute(
        update(user_cls).where(user_cls.id == user_id).values(**values),
        execution_options={"synchronize_session": "fetch"},
    )


def mark_login_success(user) -> None:
    if not user:
        return
    user_cls = type(user)
    user_id = _identity_id(user)
    values = {
        "failed_login_count": 0,
        "locked_until": None,
        "last_login_at": utc_now(),
        "last_login_ip": client_ip()[:80],
    }
    if user_id is not None:
        _update_user_by_id(user_cls, user_id, values)
        db.session.commit()
        return
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = values["last_login_at"]
    user.last_login_ip = values["last_login_ip"]
    db.session.commit()


def _lockout_until_for_failure_count(failed_login_count: int):
    if failed_login_count < 5:
        return None
    extra = max(failed_login_count - 5, 0)
    minutes = min(15 * (2 ** min(extra, 6)), 24 * 60)
    return utc_now() + timedelta(minutes=minutes)


def mark_login_failure(user) -> None:
    if not user:
        return
    user_cls = type(user)
    user_id = _identity_id(user)
    if user_id is not None:
        current_count = db.session.execute(
            select(user_cls.failed_login_count).where(user_cls.id == user_id)
        ).scalar_one_or_none()
        if current_count is None:
            return
        failed_login_count = int(current_count or 0) + 1
        values = {"failed_login_count": failed_login_count}
        locked_until = _lockout_until_for_failure_count(failed_login_count)
        if locked_until is not None:
            values["locked_until"] = locked_until
        _update_user_by_id(user_cls, user_id, values)
        db.session.commit()
        return
    user.failed_login_count = int(user.failed_login_count or 0) + 1
    locked_until = _lockout_until_for_failure_count(user.failed_login_count)
    if locked_until is not None:
        user.locked_until = locked_until
    db.session.commit()


def is_account_locked(user) -> bool:
    return bool(user and user.locked_until and user.locked_until > utc_now())


def bump_session_version(user) -> None:
    user.session_version = int(user.session_version or 0) + 1


def is_session_version_valid() -> bool:
    if not getattr(current_user, "is_authenticated", False):
        return True
    try:
        return int(session.get("session_version", -1)) == int(getattr(current_user, "session_version", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return False


def clear_auth_session() -> None:
    """Clear state without losing Flask-Login's remember-cookie deletion flag."""
    logout_user()
    session.clear()
    # Flask-Login consumes this flag in after_request to expire its configured
    # remember cookie. Clearing it would restore the same stale user next time.
    session["_remember"] = "clear"


def protected_developer_usernames() -> set[str]:
    return set(current_app.config.get("PROTECTED_DEVELOPER_USERNAMES") or set())


def is_protected_developer_user(user) -> bool:
    if not user:
        return False
    username = str(getattr(user, "username", "") or "").strip().lower()
    return bool(username and username in protected_developer_usernames())


def allowed_upload_suffix(filename: str, allowed: Iterable[str]) -> bool:
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    return suffix in {item.lower().lstrip(".") for item in allowed}


def validate_upload(file: FileStorage, allowed: Iterable[str], max_size: int | None = None) -> None:
    """Basic allow-list + magic-byte validation for user uploads."""
    filename = file.filename or ""
    if not allowed_upload_suffix(filename, allowed):
        raise ValueError("Недопустимый тип файла")
    if max_size is None:
        max_size = int(current_app.config.get("MAX_UPLOAD_FILE_BYTES") or current_app.config.get("MAX_CONTENT_LENGTH") or 0)
    stream = file.stream
    pos = stream.tell()
    header = stream.read(8)
    stream.seek(pos)
    if max_size:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(pos)
        if size > max_size:
            raise ValueError("Файл слишком большой")
    lower = filename.lower()
    if lower.endswith((".xlsx", ".docx")) and not header.startswith(b"PK"):
        raise ValueError("Файл повреждён или не соответствует расширению")
    if lower.endswith(".pdf") and not header.startswith(b"%PDF"):
        raise ValueError("Файл повреждён или не соответствует расширению")
    if lower.endswith((".jpg", ".jpeg")) and not header.startswith(b"\xff\xd8\xff"):
        raise ValueError("Файл повреждён или не соответствует расширению")
    if lower.endswith(".doc") and not header.startswith(bytes.fromhex("D0CF11E0")):
        raise ValueError("Файл повреждён или не соответствует расширению")
