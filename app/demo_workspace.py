"""Run real CRM routes on an isolated demo origin with disposable sample data."""
import hmac
import ipaddress
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import time as clock_time, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from flask import abort, redirect, render_template, request, send_file, session, url_for
from flask_login import login_required, login_user, logout_user
from itsdangerous import BadSignature, URLSafeSerializer
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.wrappers import Request, Response

from app.models import ROLE_ADMIN, ROLE_EXECUTOR, ROLE_LABELS, ROLE_MANAGER, ROLE_OFFICE_MANAGER, ROLE_VIEWER, WORKER_ROLES
from config import Config

DEMO_ROLES = {
    role: label for role, label in ROLE_LABELS.items()
    if role not in {ROLE_ADMIN, ROLE_EXECUTOR, ROLE_OFFICE_MANAGER, ROLE_VIEWER}
}
WORKSPACE_COOKIE = "peredacha_demo_workspace"
PUBLIC_DEMO_GENERATION = "public"
MAX_WORKSPACES = 500
WORKSPACE_LIFETIME_SECONDS = 2 * 60 * 60
TOUR_COOLDOWN_SECONDS = 24 * 60 * 60
DEMO_ACT_PATH = Path(__file__).resolve().parent / "document_templates" / "demo_inspection_act.pdf"
DEMO_ACT_NAME = "Учебный акт осмотра.pdf"
DEMO_CONTRACTOR = "Демонстрационный подрядчик"


def _claim_tour_start(database, address, secret_key):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    key = secret_key.encode() if isinstance(secret_key, str) else secret_key
    visitor = hmac.digest(key, ip.packed, "sha256")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS tour_starts (visitor BLOB PRIMARY KEY, expires_at INTEGER NOT NULL)"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS tour_starts_expiry ON tour_starts (expires_at)")
        now = int(time.time())
        connection.execute("DELETE FROM tour_starts WHERE expires_at <= ?", (now,))
        inserted = connection.execute(
            "INSERT OR IGNORE INTO tour_starts (visitor, expires_at) VALUES (?, ?)",
            (visitor, now + TOUR_COOLDOWN_SECONDS),
        )
        return inserted.rowcount == 1


def demo_origin(value):
    parsed = urlsplit(value or "")
    host = parsed.hostname
    if not host or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    if parsed.scheme == "https" or (parsed.scheme == "http" and host in {"localhost", "127.0.0.1"}):
        return f"{parsed.scheme}://{parsed.netloc.lower()}"
    return None


def _seed_workspace():
    from app import db
    from app.models import (
        Apartment, Appeal, Contractor, InspectionBooking, InspectionSlot, Project,
        STATUS_DONE, Task, User, WorkCategory, WorkPoint,
    )
    from app.time_utils import to_moscow_datetime, utc_now
    from app.services.task_service import ensure_default_categories, get_setting, set_setting

    if get_setting("demo_workspace_seeded"):
        return
    project = Project(name="ЖК «Демо»", address="Тестовый объект", has_storerooms=True, has_parking=True)
    db.session.add(project)
    users = {}
    for role, label in DEMO_ROLES.items():
        user = User(username=f"demo-{role}", full_name=label, role=role, project=project,
                    all_projects_access=True, password_hash="!")
        users[role] = user
        db.session.add(user)
    contractor = Contractor(project=project, name=DEMO_CONTRACTOR)
    db.session.add(contractor)
    apartments = {}
    today = to_moscow_datetime(utc_now()).date()
    for number, premise_type, mode, finish in (
        ("12", "apartment", "accepted", "Белая"), ("13", "apartment", "waiting", "Чистовая"),
        ("14", "apartment", "waiting", "Без отделки"), ("15", "apartment", "unsold", "Белая"),
        ("1", "commercial", "waiting", ""), ("2", "parking", "waiting", ""),
        ("3", "storeroom", "accepted", ""),
    ):
        apartment = Apartment(
            project=project, apartment_number=number, premise_type=premise_type,
            owner_name="" if mode == "unsold" else f"Демо-собственник №{number}",
            finishing_type=finish, is_app_mode=mode == "accepted", is_unsold=mode == "unsold",
        )
        apartments[number] = apartment
        db.session.add(apartment)
    ensure_default_categories()
    categories = {category.name: category for category in WorkCategory.query.all()}
    for number, premise, worker, category, description, done in (
        ("9001", "13", "painter", "Маляры", "Устранить царапину на двери", False),
        ("9002", "13", "handyman", "Разнорабочие", "Закрепить розетку в прихожей", False),
        ("9003", "14", "glazier", "Витражники", "Отрегулировать оконную ручку", False),
        ("9004", "12", "painter", "Маляры", "Восстановить окраску откоса", True),
    ):
        point = WorkPoint(point_number=number, source_sheet_name="Демо", short_name=description)
        if category in categories:
            point.categories.append(categories[category])
        db.session.add(Task(project=project, apartment=apartments[premise], work_point=point,
                            responsible=users[worker], source_uid=f"demo-{number}", description=description,
                            is_done=done, **({"status": STATUS_DONE, "completed_date": utc_now()} if done else {})))
    for hour, premise in ((10, "13"), (11, None), (12, None)):
        slot = InspectionSlot(project=project, day=today, start_time=clock_time(hour))
        db.session.add(slot)
        if premise is not None:
            db.session.flush()
            db.session.add(InspectionBooking(
                slot=slot, active_slot_id=slot.id, apartment=apartments[premise],
                created_by=users["office"], staff=users["manager"],
                contact=apartments[premise].owner_name, note="Первичный осмотр квартиры",
            ))
    db.session.add(Appeal(
        project=project, apartment=apartments["14"], created_by=users["office"],
        caller_name=apartments["14"].owner_name, body="Уточнить дату повторного осмотра окна.",
    ))
    set_setting("demo_workspace_seeded", "1")
    db.session.commit()


def _seed_tour():
    from app import db
    from app.models import Apartment, Contractor, Project, STATUS_DONE, Task, WorkPoint
    from app.services.task_service import get_setting, set_setting
    from app.time_utils import utc_now

    if get_setting("demo_tour_seeded"):
        return
    contractor = Contractor.query.filter_by(name=DEMO_CONTRACTOR).order_by(Contractor.id).first()
    project = contractor.project if contractor else Project.query.filter_by(name="ЖК «Демо»").first()
    if project:
        project.developer_name = "Демонстрационный застройщик"
        if contractor is None:
            contractor = Contractor(project=project, name=DEMO_CONTRACTOR)
        contractor.contract_number = contractor.contract_number or "ДЕМО-01"
        apartments = {
            item.apartment_number: item for item in Apartment.query.filter_by(project_id=project.id).all()
            if item.premise_type == "apartment"
        }
        for number, point_number, description, done in (
            ("13", "11", "Повреждён уплотнитель входной двери", False),
            ("13", "13", "На стене в прихожей остался непрокрашенный участок", False),
            ("14", "20", "Оконная ручка заедает при закрывании", False),
            ("12", "13", "Восстановлена окраска откоса у окна", True),
            ("14", "25", "Не закреплён плинтус в комнате", False),
        ):
            apartment = apartments.get(number)
            if apartment is None:
                continue
            apartment.floor = apartment.floor or "3"
            point = WorkPoint.query.filter_by(point_number=point_number).order_by(WorkPoint.id).first()
            if point is None:
                point = WorkPoint(point_number=point_number, source_sheet_name="Демо",
                                  short_name=description)
                db.session.add(point)
            if apartment not in contractor.apartments:
                contractor.apartments.append(apartment)
            if point not in contractor.work_points:
                contractor.work_points.append(point)
            db.session.add(Task(
                project=project, apartment=apartment, work_point=point, description=description,
                source_uid=f"demo-tour-{number}-{point_number}", is_done=done,
                **({"status": STATUS_DONE, "completed_date": utc_now()} if done else {}),
            ))
    set_setting("demo_tour_seeded", "1")
    db.session.commit()


def _seed_section_examples():
    from app import db
    from app.models import (
        DeveloperUpdate, GlassMeasurement, InspectionSlot, MaterialRequest, MaterialRequestItem,
        MaterialWriteOff, MaterialWriteOffItem, Task,
    )
    from app.services.task_service import get_setting, set_setting
    from app.time_utils import to_moscow_datetime, utc_now

    if get_setting("demo_section_examples_seeded"):
        return
    now = utc_now()
    today = to_moscow_datetime(now).date()
    window_task = Task.query.filter_by(source_uid="demo-tour-14-20").first()
    if window_task:
        project = window_task.project
        if not InspectionSlot.query.filter_by(project_id=project.id, day=today).first():
            db.session.add_all([
                InspectionSlot(project=project, day=today, start_time=clock_time(hour))
                for hour in (10, 11, 12)
            ])
        request_item = MaterialRequestItem(name="Стеклопакет 720 × 1150 мм", quantity=1, unit="шт.")
        db.session.add(MaterialRequest(
            project=project, request_date=today, title="Замена стеклопакета в квартире № 14",
            items=[request_item],
        ))
        if window_task.glass_measurement is None:
            db.session.add(GlassMeasurement(
                project=project, task=window_task, apartment=window_task.apartment,
                width=720, height=1150, glass_type="Двухкамерный", status="ordered",
                measured_at=today, ordered_at=today, material_request_item=request_item,
            ))
        db.session.add(MaterialWriteOff(
            project=project, writeoff_date=today, comment="Устранение замечаний по отделке",
            items=[MaterialWriteOffItem(name="Краска интерьерная", quantity=2, unit="л")],
        ))
    for task in Task.query.filter(Task.source_uid.in_(["demo-9001", "demo-9002", "demo-9003"])):
        task.planned_date = task.planned_date or today
    db.session.add(DeveloperUpdate(
        title="Демонстрационная CRM готова к знакомству",
        body="В учебном объекте есть замечания, записи на осмотр, обращения, задачи и примеры документов.",
        published_at=now,
    ))
    set_setting("demo_section_examples_seeded", "1")
    db.session.commit()


def _tour_pages(user):
    from app.role_settings import allowed
    from app.routes import _is_mobile_phone_request, _mobile_phone_allowed_endpoints

    if user.role in WORKER_ROLES:
        return {"main.my_tasks": url_for("main.my_tasks")}
    endpoints = (
        "task_recognition", "contractor_directory", "contractors_list", "avr",
        "records", "work_report", "appeals", "assignments", "glass_measurements",
    )
    mobile = _mobile_phone_allowed_endpoints() if _is_mobile_phone_request() else None
    pages = {}
    for name in endpoints:
        endpoint = f"main.{name}"
        if allowed(user, endpoint) and (mobile is None or endpoint in mobile):
            params = {"tour_contractor": 1} if name == "contractors_list" else {}
            pages[endpoint] = url_for(endpoint, **params)
    return pages


def _start_tour(user):
    first_page = next(iter(_tour_pages(user).values()), None)
    if first_page is None:
        return redirect(url_for("main.objects"), code=303)
    separator = "&" if "?" in first_page else "?"
    return redirect(f"{first_page}{separator}tour=start", code=303)


def _open_workspace(folder, secret, secure):
    from app import create_app

    class DemoConfig(Config):
        SECRET_KEY = secret
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{folder / 'crm.sqlite3'}"
        SQLALCHEMY_ENGINE_OPTIONS = {"pool_size": 1, "max_overflow": 2}
        ALLOW_SQLITE_RUNTIME = True
        DEMO_MODE = True
        DEMO_WORKSPACE_ID = folder.name
        DEMO_ORIGIN = ""
        SESSION_COOKIE_NAME = "peredacha_demo_session"
        REMEMBER_COOKIE_NAME = "peredacha_demo_remember"
        SESSION_COOKIE_SECURE = secure
        REMEMBER_COOKIE_SECURE = secure
        TRUSTED_PROXY_COUNT = 0
        WTF_CSRF_SSL_STRICT = False
        PROTECTED_DEVELOPER_USERNAMES = set()
        MAX_CONTENT_LENGTH = 8 * 1024 * 1024
        MAX_UPLOAD_FILE_BYTES = MAX_CONTENT_LENGTH

    DemoConfig.UPLOAD_FOLDER = str(folder / "uploads")
    DemoConfig.EXPORT_FOLDER = str(folder / "exports")
    app = create_app(DemoConfig)
    with app.app_context():
        _seed_workspace()
        _seed_tour()
        _seed_section_examples()

    def enter(role, tour=False):
        from app.models import User

        user = User.query.filter_by(username=f"demo-{role}", role=role, is_active=True).first()
        if user is None:
            abort(409, "Демонстрационный аккаунт был изменён. Откройте ссылку в новом приватном окне.")
        logout_user()
        session.clear()
        login_user(user)
        session["session_version"] = int(user.session_version or 0)
        session["current_project_id"] = user.project_id
        if tour:
            return _start_tour(user)
        endpoint = "main.my_tasks" if role in WORKER_ROLES else "main.objects"
        return redirect(url_for(endpoint), code=303)

    @app.before_request
    def replace_retired_demo_role():
        from flask_login import current_user

        if request.endpoint != "demo_start" and current_user.is_authenticated and current_user.role not in DEMO_ROLES:
            return enter(ROLE_MANAGER)

    @app.get("/demo-session/start")
    def demo_start():
        from flask_login import current_user

        if current_user.is_authenticated and current_user.role in DEMO_ROLES:
            endpoint = "main.my_tasks" if current_user.role in WORKER_ROLES else "main.objects"
            return redirect(url_for(endpoint), code=303)
        claim_tour = app.config.get("DEMO_CLAIM_TOUR")
        show_tour = bool(claim_tour and request.remote_addr and claim_tour(request.remote_addr))
        return enter(ROLE_MANAGER, tour=show_tour)

    @app.get("/demo-session/engineer")
    def demo_engineer():
        return enter(ROLE_MANAGER)

    @app.route("/demo-session/roles", methods=["GET", "POST"])
    def demo_roles():
        if request.method == "POST":
            role = request.form.get("role")
            if role not in DEMO_ROLES:
                abort(400)
            return enter(role)
        return render_template("demo_roles.html", roles=DEMO_ROLES)

    @app.post("/demo-session/tour")
    @login_required
    def demo_tour_start():
        from flask_login import current_user

        return _start_tour(current_user)

    @app.get("/demo-session/sample-act.pdf")
    @login_required
    def demo_sample_act():
        return send_file(DEMO_ACT_PATH, as_attachment=True, download_name=DEMO_ACT_NAME)

    @app.context_processor
    def demo_role_options():
        from flask_login import current_user

        pages = _tour_pages(current_user) if current_user.is_authenticated else {}
        return {"demo_role_options": DEMO_ROLES, "demo_tour_pages": list(pages.items())}

    @app.after_request
    def demo_headers(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    return app


def install_demo_workspace(app):
    origin = demo_origin(app.config.get("DEMO_ORIGIN"))
    if not origin or app.config.get("DEMO_MODE"):
        return

    import fcntl

    from app.crm_design import published_design
    from app.demo_access import _active_demo, _signer
    from app.landing_editor import _asset_dir

    host = urlsplit(origin).netloc
    secure = origin.startswith("https:")
    trusted_proxy_count = int(app.config.get("TRUSTED_PROXY_COUNT") or 0)
    normal_app = app.wsgi_app
    signer = URLSafeSerializer(app.secret_key, salt="peredacha-demo-workspace")
    root = Path(app.instance_path) / "demo-workspaces"

    def active(generation):
        if not isinstance(generation, str):
            return False
        if generation == PUBLIC_DEMO_GENERATION:
            return True
        with app.app_context():
            demo = _active_demo()
            return bool(demo and secrets.compare_digest(generation, demo["generation"]))

    def grant_data(value):
        try:
            grant = signer.loads(value or "")
            generation, workspace_id = grant
            if re.fullmatch(r"[a-f0-9]{32}", workspace_id) and active(generation):
                return grant
        except (BadSignature, TypeError, ValueError):
            pass
        return None

    def main_design():
        with app.app_context():
            return published_design()

    with app.app_context():
        main_logo_dir = _asset_dir(True).resolve()

    def claim_tour(address):
        try:
            return _claim_tour_start(root / ".tour-starts.sqlite3", address, app.secret_key)
        except sqlite3.Error:
            app.logger.exception("Could not record demo tour cooldown")
            return False

    @lru_cache(maxsize=4)
    def workspace(workspace_id):
        folder = root / workspace_id
        with (folder / ".initialize").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            secret_file = folder / ".secret"
            if not secret_file.exists():
                secret_file.write_text(secrets.token_hex(32), encoding="ascii")
            demo_app = _open_workspace(folder, secret_file.read_text(encoding="ascii"), secure)
            demo_app.config.update(
                DEMO_PUBLISHED_DESIGN=main_design,
                DEMO_PUBLISHED_LOGO_DIR=main_logo_dir,
                DEMO_CLAIM_TOUR=claim_tour,
            )
            if trusted_proxy_count:
                demo_app.wsgi_app = ProxyFix(
                    demo_app.wsgi_app, x_for=trusted_proxy_count,
                    x_proto=0, x_host=0, x_port=0, x_prefix=0,
                )
            return demo_app

    def allocate_workspace():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / ".allocate").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            folders = [item for item in root.iterdir() if item.is_dir()]
            oldest = time.time() - WORKSPACE_LIFETIME_SECONDS
            for item in folders[:]:
                if created_at(item) < oldest:
                    shutil.rmtree(item)
                    folders.remove(item)
            if len(folders) >= MAX_WORKSPACES:
                return None
            workspace_id = secrets.token_hex(16)
            folder = root / workspace_id
            folder.mkdir(mode=0o700)
            (folder / ".created").write_text(str(time.time()), encoding="ascii")
            return workspace_id

    def created_at(folder):
        marker = folder / ".created"
        if not marker.exists():
            marker.write_text(str(time.time()), encoding="ascii")
        return float(marker.read_text(encoding="ascii"))

    ready = []
    ready_lock = Lock()
    refill = Event()

    def take_workspace():
        with ready_lock:
            while ready:
                workspace_id, _ = ready.pop()
                folder = root / workspace_id
                try:
                    if time.time() - created_at(folder) < WORKSPACE_LIFETIME_SECONDS:
                        (folder / ".created").write_text(str(time.time()), encoding="ascii")
                        refill.set()
                        return workspace_id
                except FileNotFoundError:
                    continue
        refill.set()
        return allocate_workspace()

    def prepare_workspaces():
        while True:
            with ready_lock:
                cutoff = time.time() - WORKSPACE_LIFETIME_SECONDS + 60
                ready[:] = [(workspace_id, prepared) for workspace_id, prepared in ready
                            if prepared > cutoff]
                needed = len(ready) < 2
            if needed:
                try:
                    workspace_id = allocate_workspace()
                    if workspace_id:
                        workspace(workspace_id)
                        with ready_lock:
                            ready.append((workspace_id, time.time()))
                        continue
                except Exception:
                    app.logger.exception("Could not prepare demo workspace")
            refill.wait(30)
            refill.clear()

    def start_pool():
        Thread(target=prepare_workspaces, name="demo-workspace-pool", daemon=True).start()

    app.extensions["start_demo_workspace_pool"] = start_pool

    def middleware(environ, start_response):
        if environ.get("HTTP_HOST", "").lower() != host:
            return normal_app(environ, start_response)
        incoming = Request(environ)
        if incoming.path in {"/service-worker.js", "/service-worker-reset"}:
            return Response(status=404)(environ, start_response)
        grant = grant_data(incoming.cookies.get(WORKSPACE_COOKIE))
        if grant:
            folder = root / grant[1]
            try:
                expired = not folder.is_dir() or time.time() - created_at(folder) >= WORKSPACE_LIFETIME_SECONDS
            except FileNotFoundError:
                expired = True
            if expired:
                grant = None
        if incoming.method in {"GET", "HEAD"} and incoming.path == "/" and (not grant or "_project" not in incoming.args):
            return redirect(f"/demo/{PUBLIC_DEMO_GENERATION}?role=engineer", code=303)(environ, start_response)
        if incoming.method == "GET" and incoming.path.startswith("/demo/"):
            token = incoming.path.removeprefix("/demo/")
            if token == PUBLIC_DEMO_GENERATION:
                generation = PUBLIC_DEMO_GENERATION
            else:
                try:
                    with app.app_context():
                        generation = _signer().loads(token) if len(token) <= 160 else None
                except BadSignature:
                    generation = None
            if active(generation):
                workspace_id = grant[1] if grant else take_workspace()
                if not workspace_id:
                    return Response("Все демонстрационные кабинеты заняты.", status=503)(environ, start_response)
                target = "/demo-session/engineer" if incoming.args.get("role") == "engineer" else "/demo-session/start"
                response = redirect(target, code=303)
                response.set_cookie(WORKSPACE_COOKIE, signer.dumps([generation, workspace_id]),
                                    httponly=True, secure=secure, samesite="Lax")
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["Cache-Control"] = "private, no-store"
                return response(environ, start_response)
        elif grant and (root / grant[1]).is_dir():
            environ["wsgi.url_scheme"] = "https" if secure else "http"
            return workspace(grant[1]).wsgi_app(environ, start_response)
        if incoming.path in {"/demo-session/start", "/demo-session/engineer"}:
            response = Response(
                '<!doctype html><html lang="ru"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<title>Вход в демо</title><main><h1>Демо не открылось</h1>'
                '<p>Браузер не сохранил сессию демо. Попробуйте открыть её ещё раз.</p>'
                '<p><a href="/">Открыть демо заново</a></p></main></html>',
                status=409, content_type="text/html; charset=utf-8",
            )
        else:
            response = redirect("/", code=303)
        response.headers["Cache-Control"] = "private, no-store"
        return response(environ, start_response)

    app.wsgi_app = middleware
