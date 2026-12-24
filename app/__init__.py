import sys
import time
import json
from uuid import uuid4
from pathlib import Path

from flask import Flask, abort, g, redirect, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, current_user, login_user, user_loaded_from_cookie
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from flask_compress import Compress
from werkzeug.middleware.proxy_fix import ProxyFix
from config import Config
from sqlalchemy import inspect, text
from datetime import date, datetime, timedelta

from app.time_utils import to_moscow_datetime


db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()
compress = Compress()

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


def _format_ru_date(value) -> str:
    if not value:
        return "—"
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        return str(value)
    return f"{value.day} {RU_MONTHS_GENITIVE.get(value.month, '')} {value.year}".strip()


def _format_ru_datetime(value) -> str:
    if not value:
        return "—"
    if not isinstance(value, datetime):
        return str(value)
    value = to_moscow_datetime(value)
    return f"{_format_ru_date(value)} {value.strftime('%H:%M')}"


def _is_static_asset_request() -> bool:
    endpoint = request.endpoint or ""
    path = request.path or ""
    return endpoint in {"static", "landing_public.content", "landing_public.asset", "landing_public.preview_asset", "landing_public.public_logo", "crm_design_assets.logo"} or path.startswith("/static/") or endpoint == "main.service_worker" or path == "/service-worker.js" or path in {"/favicon.ico", "/apple-touch-icon.png", "/robots.txt"}


def _is_flask_push_cli_invocation() -> bool:
    argv = [str(arg).lower() for arg in sys.argv]
    executable = Path(argv[0]).name if argv else ""
    return executable.startswith("flask") and "push" in argv[1:]


def _is_mysql_database_uri(uri: str) -> bool:
    return uri.startswith("mysql:") or uri.startswith("mysql+")


def _is_sqlite_database_uri(uri: str) -> bool:
    return uri.startswith("sqlite:")


def _ensure_mysql_utf8mb4() -> None:
    bind = db.engine
    if bind.dialect.name not in {"mysql", "mariadb"}:
        return

    inspector = inspect(bind)
    db.session.execute(text("ALTER DATABASE CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
    for table_name in inspector.get_table_names():
        quoted_table = bind.dialect.identifier_preparer.quote(table_name)
        db.session.execute(text(f"ALTER TABLE {quoted_table} CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
    db.session.commit()


def create_app(config_class=Config):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_class)
    config_class.init_app(app)
    trusted_proxy_count = int(app.config.get("TRUSTED_PROXY_COUNT") or 0)
    if trusted_proxy_count > 0:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=trusted_proxy_count,
            x_proto=trusted_proxy_count,
            x_host=trusted_proxy_count,
        )

    secret_key = str(app.config.get("SECRET_KEY") or "").strip()
    insecure_secret_keys = {"", "change-me", "change-this", "dev", "development"}
    if (
        not app.config.get("TESTING")
        and secret_key.lower() in insecure_secret_keys
        and not _is_flask_push_cli_invocation()
    ):
        raise RuntimeError(
            "SECRET_KEY must be set to a strong, unique value in the environment."
        )

    uri = (app.config.get("SQLALCHEMY_DATABASE_URI") or "").lower()
    allow_sqlite_runtime = bool(app.config.get("ALLOW_SQLITE_RUNTIME"))
    if not app.config.get("TESTING") and not _is_flask_push_cli_invocation():
        if not uri:
            raise RuntimeError("DATABASE_URL must be set to a MariaDB connection string.")
        if _is_sqlite_database_uri(uri) and not allow_sqlite_runtime:
            raise RuntimeError("SQLite DATABASE_URL is not supported. Use a MariaDB DATABASE_URL.")
        if not _is_sqlite_database_uri(uri) and not _is_mysql_database_uri(uri):
            raise RuntimeError("Only MariaDB DATABASE_URL values are supported.")

    if _is_mysql_database_uri(uri):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_pre_ping": True,
            "pool_recycle": 300,
            **app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}),
        }
    db.init_app(app)
    migrate.init_app(app, db)
    @app.get("/favicon.ico")
    def public_favicon():
        response = app.send_static_file("favicon.ico")
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    @app.get("/apple-touch-icon.png")
    def public_apple_touch_icon():
        from app.landing_editor import public_logo

        return public_logo()

    @app.get("/robots.txt")
    def public_robots():
        return app.response_class("User-agent: *\nDisallow: /\n", mimetype="text/plain")

    login_manager.init_app(app)
    @app.before_request
    def initialize_request_diagnostics():
        g.http_error_reason = None

    csrf.init_app(app)
    compress.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Войдите в CRM, чтобы продолжить"
    login_manager.login_message_category = "warning"
    login_manager.session_protection = "strong"
    login_manager.id_attribute = "get_auth_id"

    def authentication_required():
        from app.security import clear_auth_session

        clear_auth_session()
        next_url = None
        if request.method == "GET" and request.blueprint != "auth":
            next_url = request.full_path.rstrip("?")
        login_url = url_for("auth.login", next=next_url)
        wants_json = (
            request.is_json
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.accept_mimetypes.best == "application/json"
        )
        if wants_json:
            from flask import current_app

            response = current_app.json.response({
                "ok": False,
                "error": "authentication_required",
                "message": "Сессия завершена. Войдите в CRM снова.",
                "login_url": login_url,
            })
            response.status_code = 401
            response.headers["X-CRM-Auth-Required"] = "1"
            response.headers["X-CRM-Login-URL"] = login_url
        else:
            # Never show raw Unauthorized HTML, including on /login itself.
            # POST requests are not replayed after authentication.
            response = redirect(login_url, code=303)
        response.headers["Cache-Control"] = "private, no-store, no-cache, must-revalidate, max-age=0"
        return response

    login_manager.unauthorized_handler(authentication_required)

    @app.errorhandler(401)
    def handle_unauthorized(error):
        return authentication_required()

    @app.before_request
    def enforce_global_security():
        g.request_started_at = time.perf_counter()
        if request.content_length and request.content_length > int(app.config.get("MAX_CONTENT_LENGTH") or 0):
            abort(413)
        if _is_static_asset_request():
            return
        if current_user.is_authenticated:
            from app.security import is_session_version_valid, hit_rate_limit, security_event
            if not is_session_version_valid():
                security_event("session_revoked", "Сессия устарела или была отозвана", severity="warning")
                return authentication_required()
            # Renew only the three field-worker roles, without changing other accounts.
            if current_user.role in {"painter", "glazier", "handyman"}:
                from datetime import datetime as worker_datetime, timezone as worker_timezone
                renewal_day = worker_datetime.now(worker_timezone.utc).date().isoformat()
                if session.get("worker_remember_renewed") != renewal_day:
                    session["_remember"] = "set"
                    session["_remember_seconds"] = 365 * 24 * 60 * 60
                    session["worker_remember_renewed"] = renewal_day
                    session.permanent = True
            # Мягкий лимит на частые POST-действия, чтобы не сломать обычную работу, но закрыть бесконечный спам.
            if request.method == "POST" and hit_rate_limit(f"post:{request.endpoint or request.path}", 180, 60):
                security_event("rate_limit", "Слишком много POST-запросов", severity="warning")
                abort(429)

    @app.after_request
    def add_security_headers(response):
        from app.security import record_site_visit

        # Authenticated pages may be embedded only by this same origin. Desktop
        # Firefox uses that narrow permission to double-buffer internal page
        # transitions without exposing Gecko's white top-level canvas. Public
        # and authentication pages keep the stricter cross-origin protection.
        is_static_asset = _is_static_asset_request()
        allow_same_origin_frame = False if is_static_asset else current_user.is_authenticated
        frame_ancestors = "'self'" if allow_same_origin_frame else "'none'"
        response.headers.setdefault(
            "X-Frame-Options",
            "SAMEORIGIN" if allow_same_origin_frame else "DENY",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        demo_mode = app.config.get("DEMO_MODE")
        action_scope = request.url_root if demo_mode and request.script_root else "'self'"
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "base-uri 'self'; "
            f"form-action {action_scope}; "
            f"frame-ancestors {frame_ancestors}; "
            "img-src 'self' data:; "
            "font-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; "
            f"connect-src {action_scope}",
        )
        if app.config.get("FORCE_HSTS") or request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.endpoint == "static" or request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif (not is_static_asset and current_user.is_authenticated) or response.mimetype == "text/html" or request.blueprint == "auth":
            # An installed iOS PWA can restore an old login document from its
            # page cache after the session cookie has changed.  Never cache
            # dynamic HTML or authentication responses with an embedded CSRF
            # token.
            response.headers["Cache-Control"] = "private, no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        if not demo_mode and not is_static_asset and current_user.is_authenticated:
            response.headers['X-CRM-Account'] = str(current_user.id)
        if not demo_mode and not is_static_asset and response.mimetype == 'text/html':
            if current_user.is_authenticated and current_user.role in {'painter', 'glazier', 'handyman'}:
                if request.endpoint == 'main.my_tasks' and response.status_code == 200:
                    import hashlib
                    identity = f'{current_user.id}:{current_user.session_version}:{current_user.role}'
                    response.headers['X-CRM-Worker-Cache'] = hashlib.sha256(identity.encode()).hexdigest()
            else:
                response.headers['X-CRM-Worker-Cache'] = 'clear'
        started_at = getattr(g, "request_started_at", None)
        if started_at is not None and not is_static_asset:
            elapsed_ms = max(0, round((time.perf_counter() - started_at) * 1000, 1))
            response.headers.add("Server-Timing", f"app;dur={elapsed_ms}")
            if elapsed_ms >= 2000:
                app.logger.warning("slow_request %s", json.dumps({
                    "method": request.method, "path": request.path,
                    "endpoint": request.endpoint, "status": response.status_code,
                    "duration_ms": elapsed_ms,
                    "user_id": current_user.id if current_user.is_authenticated else None,
                }, ensure_ascii=True))
        # Only metadata: never log query strings, form contents, tokens or cookies.
        if response.status_code >= 400:
            request_id = uuid4().hex
            response.headers["X-Request-ID"] = request_id
            details = {
                "request_id": request_id, "status": response.status_code,
                "method": request.method, "path": request.path,
                "endpoint": request.endpoint,
                "user_id": current_user.id if current_user.is_authenticated else None,
                "role": current_user.role if current_user.is_authenticated else None,
                "project_id": session.get("current_project_id"),
                "reason": getattr(g, "http_error_reason", None) or "http_response",
            }
            app.logger.warning("http_error %s", json.dumps(details, ensure_ascii=True))
        record_site_visit(response)
        return response

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        g.http_error_reason = f"csrf_validation: {error.description}"
        # Do not leave the PWA on Flask's raw 400 page when WebKit restored a
        # stale login form.  A fresh GET creates a matching session/token pair.
        if request.endpoint in {"auth.login", "auth.login_2fa"} or request.path in {"/login", "/login/2fa"}:
            # Reject the stale POST, then render a fresh form. Preserve the
            # pending 2FA challenge and never replay credentials or codes.
            destination = "auth.login_2fa" if request.endpoint == "auth.login_2fa" else "auth.login"
            return redirect(url_for(destination), code=303)
        # CSRF runs before the authentication guard. An old form from an
        # expired/revoked session must use the same login recovery as GETs;
        # the rejected mutation is never executed or replayed.
        submitted_token = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRFToken")
            or request.headers.get("X-CSRF-Token")
        )
        if request.blueprint == "main" and request.endpoint != "main.report_error" and submitted_token:
            from app.security import is_session_version_valid

            if not current_user.is_authenticated or not is_session_version_valid():
                return authentication_required()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in (request.headers.get("Accept") or ""):
            if request.endpoint == 'main.worker_offline_operation':
                return {"ok": False, "code": "csrf_expired", "message": "Нужно обновить защитный токен. Очередь сохранена."}, 400
            return {"ok": False, "message": "Сессия устарела. Обновите страницу и отправьте сообщение еще раз."}, 400
        return error.get_response()

    @app.template_filter("msk_datetime")
    def msk_datetime(value, fmt=None):
        if not value:
            return "—"
        value = to_moscow_datetime(value)
        if fmt:
            return value.strftime(fmt)
        return f"{_format_ru_date(value)} {value.strftime('%H:%M')}"

    @app.template_filter("ru_date")
    def ru_date(value):
        return _format_ru_date(value)

    @app.template_filter("ru_datetime")
    def ru_datetime(value):
        return _format_ru_datetime(value)


    from app.models import User

    @login_manager.user_loader
    def load_user(user_id):
        try:
            identifier, separator, version = str(user_id).partition(":")
            user = db.session.get(User, int(identifier))
            if user is None or not user.is_active:
                return None
            if separator and int(version) != int(user.session_version or 0):
                return None
            # Existing signed sessions still carry a plain ID and are checked
            # by is_session_version_valid. Old remember cookies lack a version
            # and must require a fresh login rather than bypass revocation.
            return user
        except (TypeError, ValueError, OverflowError):
            return None

    @user_loaded_from_cookie.connect_via(app)
    def restore_remembered_session(sender, user):
        if session.get("_user_id") != user.get_auth_id():
            return
        login_user(user, fresh=False)
        session.permanent = True
        session["session_version"] = int(user.session_version or 0)

    # Bootstrap DB for fresh installs / new tables (no Alembic migrations yet).
    from app import models  # noqa: F401
    from app.services import crm_audit, remark_learning  # noqa: F401

    with app.app_context():
        uri = (app.config.get("SQLALCHEMY_DATABASE_URI") or "").lower()
        if _is_sqlite_database_uri(uri):
            db.create_all()
            project_columns = {column["name"] for column in inspect(db.engine).get_columns("projects")}
            if "signature_image" not in project_columns:
                db.session.execute(text("ALTER TABLE projects ADD COLUMN signature_image TEXT"))
                db.session.commit()
        elif _is_mysql_database_uri(uri):
            db.create_all()
            _ensure_mysql_utf8mb4()

        # Additive migration: old appeals remain readable with unknown caller data.
        if _is_sqlite_database_uri(uri) or _is_mysql_database_uri(uri):
            if "login_notified_at" not in {column["name"] for column in inspect(db.engine).get_columns("developer_personal_messages")}:
                db.session.execute(text("ALTER TABLE developer_personal_messages ADD COLUMN login_notified_at DATETIME"))
                db.session.commit()
            project_columns = {column["name"] for column in inspect(db.engine).get_columns("projects")}
            if "group_id" not in project_columns:
                db.session.execute(text("ALTER TABLE projects ADD COLUMN group_id INTEGER REFERENCES project_groups(id)"))
            user_columns = {column["name"] for column in inspect(db.engine).get_columns("users")}
            if "city" not in user_columns:
                db.session.execute(text("ALTER TABLE users ADD COLUMN city VARCHAR(40)"))
            if "project_group_ids_json" not in user_columns:
                db.session.execute(text("ALTER TABLE users ADD COLUMN project_group_ids_json TEXT"))
            if "handover_waiting" not in project_columns:
                db.session.execute(text("ALTER TABLE projects ADD COLUMN handover_waiting BOOLEAN NOT NULL DEFAULT 0"))
            if "handover_date" not in project_columns:
                db.session.execute(text("ALTER TABLE projects ADD COLUMN handover_date DATE"))
            apartment_columns = {column["name"] for column in inspect(db.engine).get_columns("apartments")}
            if "call_list_hidden" not in apartment_columns:
                db.session.execute(text("ALTER TABLE apartments ADD COLUMN call_list_hidden BOOLEAN NOT NULL DEFAULT 0"))
            appeal_columns = {column["name"] for column in inspect(db.engine).get_columns("appeals")}
            for column, length in (("caller_name", 180), ("caller_phone", 100)):
                if column not in appeal_columns:
                    db.session.execute(text(f"ALTER TABLE appeals ADD COLUMN {column} VARCHAR({length}) NOT NULL DEFAULT ''"))
            slot_columns = {column["name"] for column in inspect(db.engine).get_columns("inspection_slots")}
            if "closed_reason" not in slot_columns:
                db.session.execute(text("ALTER TABLE inspection_slots ADD COLUMN closed_reason VARCHAR(300)"))
            if "closed_by_interval" not in slot_columns:
                db.session.execute(text("ALTER TABLE inspection_slots ADD COLUMN closed_by_interval BOOLEAN NOT NULL DEFAULT 0"))
                db.session.execute(text("UPDATE inspection_slots SET closed_by_interval = 1 WHERE is_open = 0 AND closed_reason IS NOT NULL"))
            if "closed_by_user_id" not in slot_columns:
                db.session.execute(text("ALTER TABLE inspection_slots ADD COLUMN closed_by_user_id INTEGER"))
            booking_columns = {column["name"] for column in inspect(db.engine).get_columns("inspection_bookings")}
            if "appointment_time" not in booking_columns:
                db.session.execute(text("ALTER TABLE inspection_bookings ADD COLUMN appointment_time TIME"))
            db.session.commit()

        if _is_mysql_database_uri(uri):
            inspector = inspect(db.engine)
            if "projects" in inspector.get_table_names():
                project_columns = {column["name"] for column in inspector.get_columns("projects")}
                if "signature_image" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN signature_image LONGTEXT"))
                if "technical_customer" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN technical_customer VARCHAR(255)"))
                if "developer_name" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN developer_name VARCHAR(255)"))
                if "inn_kpp" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN inn_kpp VARCHAR(80)"))
                if "ogrn" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN ogrn VARCHAR(80)"))
                if "legal_address" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN legal_address VARCHAR(255)"))
                if "developer_director" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN developer_director VARCHAR(255)"))
                if "developer_representative" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN developer_representative VARCHAR(255)"))
                if "developer_representative_phone" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN developer_representative_phone VARCHAR(80)"))
                if "has_apartments" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN has_apartments BOOLEAN NOT NULL DEFAULT 1"))
                if "has_commercial" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN has_commercial BOOLEAN NOT NULL DEFAULT 1"))
                if "has_storerooms" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN has_storerooms BOOLEAN NOT NULL DEFAULT 0"))
                if "has_parking" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN has_parking BOOLEAN NOT NULL DEFAULT 0"))
                if "created_by_id" not in project_columns:
                    db.session.execute(text("ALTER TABLE projects ADD COLUMN created_by_id INTEGER"))
                db.session.commit()
            if "users" in inspector.get_table_names():
                user_columns = {column["name"] for column in inspector.get_columns("users")}
                added_project_access_mode = False
                if "password_plain" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN password_plain VARCHAR(255)"))
                if "email" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(180)"))
                if "phone" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR(80)"))
                if "project_id" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN project_id INTEGER"))
                if "all_projects_access" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN all_projects_access BOOLEAN NOT NULL DEFAULT 0"))
                    added_project_access_mode = True
                if "project_access_ids_json" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN project_access_ids_json TEXT"))
                if "failed_login_count" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN failed_login_count INTEGER NOT NULL DEFAULT 0"))
                if "locked_until" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN locked_until DATETIME"))
                if "last_login_at" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN last_login_at DATETIME"))
                if "last_login_ip" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN last_login_ip VARCHAR(80)"))
                if "session_version" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"))
                if "captcha_disabled" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN captcha_disabled BOOLEAN NOT NULL DEFAULT 0"))
                if "two_factor_enabled" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN two_factor_enabled BOOLEAN NOT NULL DEFAULT 0"))
                if "two_factor_secret" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN two_factor_secret VARCHAR(64)"))
                if "two_factor_confirmed_at" not in user_columns:
                    db.session.execute(text("ALTER TABLE users ADD COLUMN two_factor_confirmed_at DATETIME"))
                if added_project_access_mode:
                    db.session.execute(text("UPDATE users SET all_projects_access = 1 WHERE project_id IS NULL OR role IN ('admin', 'manager')"))
                db.session.execute(text("UPDATE users SET role = 'viewer', all_projects_access = 0 WHERE role = 'verifier'"))
                # Больше не держим пароли в открытом виде в БД.
                db.session.execute(text("UPDATE users SET password_plain = NULL WHERE password_plain IS NOT NULL"))
                db.session.commit()
            if "apartments" in inspector.get_table_names():
                apartment_columns = {column["name"] for column in inspector.get_columns("apartments")}
                if "avr_archived_at" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN avr_archived_at DATETIME"))
                if "inspection_note" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN inspection_note TEXT"))
                    db.session.execute(text("UPDATE apartments SET inspection_note = comment WHERE comment IS NOT NULL AND comment != ''"))
                if "correction_comment" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN correction_comment TEXT"))
                if "is_unsold" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN is_unsold BOOLEAN NOT NULL DEFAULT 0"))
                    # В старых версиях строка «не продано» сохранялась как пустой собственник.
                    # Один раз переносим такие уже загруженные строки в явный флаг,
                    # чтобы откат/дашборд не зависели от пустого ФИО.
                    db.session.execute(text("UPDATE apartments SET is_unsold = 1 WHERE owner_name IS NULL OR TRIM(owner_name) = '' OR owner_name LIKE '%не прод%' OR owner_name LIKE '%НЕ ПРОД%'"))
                if "first_inspection_date" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN first_inspection_date DATE"))
                if "inspection_date_backup" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN inspection_date_backup DATE"))
                    db.session.execute(text("UPDATE apartments SET inspection_date_backup = inspection_date WHERE inspection_date IS NOT NULL"))
                if "first_inspection_present" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN first_inspection_present BOOLEAN NOT NULL DEFAULT 0"))
                    db.session.execute(text("UPDATE apartments SET first_inspection_present = 1 WHERE first_inspection_date IS NOT NULL"))
                if "is_app_mode" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN is_app_mode BOOLEAN NOT NULL DEFAULT 0"))
                    db.session.execute(text("UPDATE apartments SET is_app_mode = 1 WHERE deadline_date IS NOT NULL"))
                if "po_status" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN po_status VARCHAR(30) NOT NULL DEFAULT 'not_ready'"))
                if "remark_deadline_date" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN remark_deadline_date DATE"))
                if "po_status_manual" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN po_status_manual BOOLEAN NOT NULL DEFAULT 0"))
                if "premise_type" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN premise_type VARCHAR(30) NOT NULL DEFAULT 'apartment'"))
                if "contract_number" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN contract_number VARCHAR(80)"))
                if "building" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN building VARCHAR(50)"))
                if "avr_status" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN avr_status VARCHAR(30) NOT NULL DEFAULT 'needed'"))
                if "avr_signed_date" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN avr_signed_date DATE"))
                if "addendum_status" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN addendum_status VARCHAR(30) NOT NULL DEFAULT 'none'"))
                if "addendum_signed_date" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN addendum_signed_date DATE"))
                if "addendum_status_manual" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN addendum_status_manual BOOLEAN NOT NULL DEFAULT 0"))
                if "app_deadline_date" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN app_deadline_date DATE"))
                if "app_deadline_raw" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN app_deadline_raw VARCHAR(255)"))
                if "app_deadline_status" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN app_deadline_status VARCHAR(30) NOT NULL DEFAULT 'normal'"))
                if "office_manager_comment" not in apartment_columns:
                    db.session.execute(text("ALTER TABLE apartments ADD COLUMN office_manager_comment TEXT"))
                db.session.commit()

            if "site_error_reports" in inspector.get_table_names():
                site_error_columns = {column["name"] for column in inspector.get_columns("site_error_reports")}
                if "developer_reply" not in site_error_columns:
                    db.session.execute(text("ALTER TABLE site_error_reports ADD COLUMN developer_reply TEXT"))
                if "developer_replied_at" not in site_error_columns:
                    db.session.execute(text("ALTER TABLE site_error_reports ADD COLUMN developer_replied_at DATETIME"))
                if "developer_reply_user_id" not in site_error_columns:
                    db.session.execute(text("ALTER TABLE site_error_reports ADD COLUMN developer_reply_user_id INTEGER"))
                if "user_reply_read_at" not in site_error_columns:
                    db.session.execute(text("ALTER TABLE site_error_reports ADD COLUMN user_reply_read_at DATETIME"))
                db.session.commit()

            if "chat_messages" not in inspector.get_table_names():
                db.session.execute(text(
                    "CREATE TABLE chat_messages ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "project_id INTEGER, "
                    "sender_id INTEGER NOT NULL, "
                    "recipient_id INTEGER NOT NULL, "
                    "body TEXT NOT NULL, "
                    "read_at DATETIME, "
                    "created_at DATETIME NOT NULL, "
                    "updated_at DATETIME NOT NULL)"
                ))
                db.session.execute(text("CREATE INDEX ix_chat_messages_project_id ON chat_messages (project_id)"))
                db.session.execute(text("CREATE INDEX ix_chat_messages_sender_id ON chat_messages (sender_id)"))
                db.session.execute(text("CREATE INDEX ix_chat_messages_recipient_id ON chat_messages (recipient_id)"))
                db.session.execute(text("CREATE INDEX ix_chat_messages_read_at ON chat_messages (read_at)"))
                db.session.commit()

            if "work_points" in inspector.get_table_names():
                from app.work_points import WORK_POINT_LABELS

                split_21_done = db.session.execute(
                    text(
                        "SELECT COUNT(*) FROM work_points "
                        "WHERE point_number = '22' "
                        "AND (short_name IN (:canalization, :old_canalization) "
                        "OR original_column_name IN (:canalization, :old_canalization))"
                    ),
                    {
                        "canalization": WORK_POINT_LABELS["22"],
                        "old_canalization": "Работы по монтажу канализации",
                    },
                ).scalar()
                if not split_21_done:
                    all_point_rows = db.session.execute(
                        text("SELECT id, point_number FROM work_points")
                    ).mappings().all()
                    rows_to_shift = [
                        row
                        for row in all_point_rows
                        if str(row["point_number"] or "").isdigit() and int(row["point_number"]) >= 22
                    ]
                    for row in rows_to_shift:
                        db.session.execute(
                            text("UPDATE work_points SET point_number = :temporary_number WHERE id = :id"),
                            {"id": row["id"], "temporary_number": f"__split21_{row['id']}"},
                        )
                    for row in sorted(rows_to_shift, key=lambda item: int(item["point_number"]), reverse=True):
                        new_number = str(int(row["point_number"]) + 1)
                        label = WORK_POINT_LABELS.get(new_number)
                        if label:
                            db.session.execute(
                                text(
                                    "UPDATE work_points "
                                    "SET point_number = :new_number, short_name = :label, original_column_name = :label "
                                    "WHERE id = :id"
                                ),
                                {"id": row["id"], "new_number": new_number, "label": label},
                            )
                        else:
                            db.session.execute(
                                text("UPDATE work_points SET point_number = :new_number WHERE id = :id"),
                                {"id": row["id"], "new_number": new_number},
                            )

                for number, label in WORK_POINT_LABELS.items():
                    db.session.execute(
                        text(
                            "UPDATE work_points "
                            "SET short_name = :label, original_column_name = :label "
                            "WHERE point_number = :number"
                        ),
                        {"number": number, "label": label},
                    )
                db.session.commit()

            if "tasks" in inspector.get_table_names():
                task_column_info = {column["name"]: column for column in inspector.get_columns("tasks")}
                task_columns = set(task_column_info)
                if not task_column_info["apartment_id"]["nullable"]:
                    db.session.execute(text("ALTER TABLE tasks MODIFY COLUMN apartment_id INTEGER NULL"))
                task_columns = {column["name"] for column in inspector.get_columns("tasks")}
                if "glass_parent_task_id" not in task_columns:
                    db.session.execute(text("ALTER TABLE tasks ADD COLUMN glass_parent_task_id INTEGER"))
                db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_glass_parent_task_id ON tasks (glass_parent_task_id)"))
                db.session.commit()

            if "material_requests" in inspector.get_table_names():
                material_request_columns = {column["name"] for column in inspector.get_columns("material_requests")}
                if "title" not in material_request_columns:
                    db.session.execute(text("ALTER TABLE material_requests ADD COLUMN title VARCHAR(255)"))
                    db.session.commit()

            if "glass_measurements" in inspector.get_table_names():
                glass_columns = {column["name"] for column in inspector.get_columns("glass_measurements")}
                if "apartment_id" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN apartment_id INTEGER"))
                if "width" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN width FLOAT"))
                if "height" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN height FLOAT"))
                if "quantity" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1"))
                if "glass_type" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN glass_type VARCHAR(160)"))
                if "measured_at" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN measured_at DATE"))
                if "ordered_at" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN ordered_at DATE"))
                if "replaced_at" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN replaced_at DATE"))
                if "material_request_item_id" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN material_request_item_id INTEGER"))
                if "material_writeoff_id" not in glass_columns:
                    db.session.execute(text("ALTER TABLE glass_measurements ADD COLUMN material_writeoff_id INTEGER"))
                db.session.execute(text("UPDATE glass_measurements SET status = 'measure_needed' WHERE status = 'not_ordered'"))
                db.session.execute(text("UPDATE glass_measurements SET apartment_id = (SELECT apartment_id FROM tasks WHERE tasks.id = glass_measurements.task_id) WHERE apartment_id IS NULL"))
                db.session.commit()

            if "site_visits" in inspector.get_table_names():
                site_visit_columns = {column["name"] for column in inspector.get_columns("site_visits")}
                if "visit_kind" not in site_visit_columns:
                    db.session.execute(text("ALTER TABLE site_visits ADD COLUMN visit_kind VARCHAR(20) NOT NULL DEFAULT 'request'"))
                if "tab_id" not in site_visit_columns:
                    db.session.execute(text("ALTER TABLE site_visits ADD COLUMN tab_id VARCHAR(80)"))
                db.session.execute(text("UPDATE site_visits SET visit_kind = 'request' WHERE visit_kind IS NULL OR TRIM(visit_kind) = ''"))
                db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_site_visits_visit_kind ON site_visits (visit_kind)"))
                db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_site_visits_tab_id ON site_visits (tab_id)"))
                db.session.commit()

            if "site_error_reports" in inspector.get_table_names():
                site_error_columns = {column["name"] for column in inspector.get_columns("site_error_reports")}
                if "ip_address" not in site_error_columns:
                    db.session.execute(text("ALTER TABLE site_error_reports ADD COLUMN ip_address VARCHAR(80)"))
                db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_site_error_reports_ip_address ON site_error_reports (ip_address)"))
                db.session.commit()

            if "sync_conflicts" in inspector.get_table_names():
                sync_conflict_columns = {column["name"] for column in inspector.get_columns("sync_conflicts")}
                if "apartment_id" not in sync_conflict_columns:
                    db.session.execute(text("ALTER TABLE sync_conflicts ADD COLUMN apartment_id INTEGER"))
                if "target_type" not in sync_conflict_columns:
                    db.session.execute(text("ALTER TABLE sync_conflicts ADD COLUMN target_type VARCHAR(30) NOT NULL DEFAULT 'task'"))
                if "field_name" not in sync_conflict_columns:
                    db.session.execute(text("ALTER TABLE sync_conflicts ADD COLUMN field_name VARCHAR(120)"))
                if "field_label" not in sync_conflict_columns:
                    db.session.execute(text("ALTER TABLE sync_conflicts ADD COLUMN field_label VARCHAR(160)"))
                db.session.commit()

            if "contractors" in inspector.get_table_names():
                contractor_columns = {column["name"] for column in inspector.get_columns("contractors")}
                for field in ("emails_json", "point_apartments_json"):
                    if field not in contractor_columns:
                        db.session.execute(text(f"ALTER TABLE contractors ADD COLUMN {field} TEXT"))
                if "legal_address" not in contractor_columns:
                    db.session.execute(text("ALTER TABLE contractors ADD COLUMN legal_address VARCHAR(255)"))
                if "contract_number" not in contractor_columns:
                    db.session.execute(text("ALTER TABLE contractors ADD COLUMN contract_number VARCHAR(255)"))
                if "contract_date" not in contractor_columns:
                    db.session.execute(text("ALTER TABLE contractors ADD COLUMN contract_date VARCHAR(50)"))
                if "director_full_name" not in contractor_columns:
                    db.session.execute(text("ALTER TABLE contractors ADD COLUMN director_full_name VARCHAR(255)"))
                if "email" not in contractor_columns:
                    db.session.execute(text("ALTER TABLE contractors ADD COLUMN email VARCHAR(255)"))
                db.session.commit()

            if "deletion_action_logs" in inspector.get_table_names() and _is_mysql_database_uri(uri):
                snapshot_column = next(
                    (column for column in inspector.get_columns("deletion_action_logs")
                     if column["name"] == "snapshot_json"), None,
                )
                if snapshot_column and str(snapshot_column["type"]).upper() != "LONGTEXT":
                    db.session.execute(text("ALTER TABLE deletion_action_logs MODIFY COLUMN snapshot_json LONGTEXT"))
                    db.session.commit()

            if "sync_logs" in inspector.get_table_names():
                sync_log_columns = {column["name"] for column in inspector.get_columns("sync_logs")}
                if "project_id" not in sync_log_columns:
                    db.session.execute(text("ALTER TABLE sync_logs ADD COLUMN project_id INTEGER"))
                if "rolled_back_at" not in sync_log_columns:
                    db.session.execute(text("ALTER TABLE sync_logs ADD COLUMN rolled_back_at DATETIME"))
                if "rollback_note" not in sync_log_columns:
                    db.session.execute(text("ALTER TABLE sync_logs ADD COLUMN rollback_note TEXT"))
                if "rollback_data" not in sync_log_columns:
                    rollback_data_type = "LONGTEXT" if _is_mysql_database_uri(uri) else "TEXT"
                    db.session.execute(text(f"ALTER TABLE sync_logs ADD COLUMN rollback_data {rollback_data_type}"))
                elif _is_mysql_database_uri(uri):
                    db.session.execute(text("ALTER TABLE sync_logs MODIFY COLUMN rollback_data LONGTEXT"))
                db.session.commit()
                # Для старых баз: если объект один, привязываем прежние записи журнала к нему.
                first_project_id = db.session.execute(text("SELECT id FROM projects ORDER BY id ASC LIMIT 1")).scalar()
                project_count = db.session.execute(text("SELECT COUNT(*) FROM projects")).scalar() or 0
                if first_project_id and project_count == 1:
                    db.session.execute(text("UPDATE sync_logs SET project_id = :project_id WHERE project_id IS NULL"), {"project_id": first_project_id})
                    db.session.commit()

        table_names = set(inspect(db.engine).get_table_names())
        if {"tasks", "app_settings", "sync_conflicts"}.issubset(table_names):
            from app.services.remark_entities import migrate_existing_compound_tasks

            migrate_existing_compound_tasks()

        if {"tasks", "work_points", "remark_library_entries", "app_settings"}.issubset(table_names):
            from app.services.retired_work_point import retire_handyman_remark_point
            retire_handyman_remark_point()

        if {"tasks", "change_logs", "app_settings"}.issubset(table_names):
            from app.services.task_service import get_setting, set_setting
            if get_setting('repair_manually_reopened_missing_v1') != 'done':
                from app.services.reopened_remarks import repair_manually_reopened_missing_tasks
                repair_manually_reopened_missing_tasks()
                set_setting('repair_manually_reopened_missing_v1', 'done')
                db.session.commit()

        if _is_sqlite_database_uri(uri) or _is_mysql_database_uri(uri):
            if not app.config.get('TESTING') or app.config.get('REMARK_LIBRARY_FILE'):
                from app.services.remark_library_file import import_library, LIBRARY_PATH
                import_library(app.config.get('REMARK_LIBRARY_FILE') or LIBRARY_PATH)
            remark_learning.backfill_existing_phrases()


    from app.auth import bp as auth_bp
    from app.routes import bp as main_bp

    from app.demo_access import public_bp as demo_public_bp
    from app.landing_editor import public_bp as landing_public_bp

    from app.crm_design import assets_bp as crm_design_assets_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(landing_public_bp)
    app.register_blueprint(demo_public_bp)
    app.register_blueprint(crm_design_assets_bp)
    from app.ai_assistant import bp as ai_bp
    app.register_blueprint(ai_bp)
    from app.project_context import install_project_context
    install_project_context(app)

    from app.cli import register_cli

    register_cli(app)

    from app.demo_workspace import install_demo_workspace

    install_demo_workspace(app)
    return app
