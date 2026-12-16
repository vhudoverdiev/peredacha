"""Visual settings shared by authenticated CRM pages."""
import json
import re

from flask import Blueprint, abort, current_app, jsonify, render_template, request, send_file, send_from_directory, url_for
from flask_login import current_user, login_required

from app import db
from app.models import Project, ROLE_ADMIN
from app.routes import bp, selected_project
from app.services.favicon import rounded_favicon
from app.services.task_service import get_setting, set_setting

assets_bp = Blueprint("crm_design_assets", __name__)
BUTTON_KEY = re.compile(r"[a-f0-9]{8}")
HEX_COLOR = re.compile(r"#[a-fA-F0-9]{6}")
LOGO_NAME = re.compile(r"[a-f0-9]{64}\.webp")

LOGO_SLOTS = {
    "header": "Верхняя панель",
    "sidebar": "Боковое меню",
    "tab": "Значок вкладки браузера",
    "login": "Экран входа",
    "loading": "Экран загрузки",
    "news": "Логотип в обновлениях CRM",
}
FIELDS = {
    "page": ("Фон страницы", "color", "#f4f6f8"),
    "header": ("Верхняя панель", "color", "#20272e"),
    "sidebar": ("Боковое меню", "color", "#242a31"),
    "surface": ("Фон карточек и таблиц", "color", "#ffffff"),
    "title": ("Заголовки", "color", "#17212c"),
    "accent": ("Основные кнопки", "color", "#68a71a"),
    "radius": ("Скругление карточек", "range", 18),
}
PAGES = (
    ("main.objects", "Объекты"), ("main.dashboard", "Главная"),
    ("main.apartments", "Помещения"), ("main.task_list", "Замечания"),
    ("main.contractors_list", "Подрядчики"), ("main.avr", "АВР"),
    ("main.materials", "Расход материалов"), ("main.glass_measurements", "Замеры"),
    ("main.assignments", "Выдача задач"), ("main.appeals", "Обращения"),
    ("main.records", "Записи"), ("main.work_report", "Отчёт"),
    ("main.updates_archive", "Обновления CRM"), ("main.site_errors", "Для разработчика"), ("main.account", "Аккаунт"),

)


def _button_style(value):
    if isinstance(value, str) and HEX_COLOR.fullmatch(value):
        return value.lower()
    if not isinstance(value, dict):
        return None
    clean = {}
    for key, item in value.items():
        if key in {"color", "ink"} and isinstance(item, str) and HEX_COLOR.fullmatch(item):
            clean[key] = item.lower()
        elif key in {"shade", "opacity", "glow"} and type(item) is int and 0 <= item <= 100:
            clean[key] = item
        else:
            return None
    return clean


def normalize_design(value):
    clean = {}
    if not isinstance(value, dict):
        return clean
    for key, raw in value.items():
        if key == "buttons" and isinstance(raw, dict) and len(raw) <= 400:
            styles = {item: "stock" if style == "stock" else _button_style(style) for item, style in raw.items()}
            if all(BUTTON_KEY.fullmatch(item) and style is not None for item, style in styles.items()):
                clean[key] = styles
        if key == "accent_effects" and isinstance(raw, dict) and "color" not in raw:
            style = _button_style(raw)
            if style is not None:
                clean[key] = style
        if key == "logos" and isinstance(raw, dict) and all(
            slot in LOGO_SLOTS and isinstance(filename, str) and LOGO_NAME.fullmatch(filename)
            for slot, filename in raw.items()
        ):
            clean[key] = raw
        if key == "logo" and isinstance(raw, str) and LOGO_NAME.fullmatch(raw):
            clean[key] = raw
        if key not in FIELDS:
            continue
        if key == "radius":
            if type(raw) is int and 0 <= raw <= 36:
                clean[key] = raw
        elif isinstance(raw, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", raw):
            clean[key] = raw.lower()
    return clean


def _read(key):
    try:
        return normalize_design(json.loads(get_setting(key, "{}") or "{}"))
    except (ValueError, TypeError):
        return {}


def published_design():
    inherited = current_app.config.get("DEMO_PUBLISHED_DESIGN")
    if inherited is not None:
        return inherited()
    return _read("crm_design_published")


def _draft_key():
    return f"crm_design_draft_{current_user.id}"


@bp.app_context_processor
def crm_design_context():
    from app.landing_editor import site_branding

    design = published_design()
    branding = site_branding()
    logos = {
        slot: url_for("crm_design_assets.logo", filename=filename)
        for slot, filename in {"default": design.get("logo"), **design.get("logos", {})}.items()
        if filename
    }
    login_logo = branding.get("login_logo") or branding.get("install_logo")
    if login_logo:
        logos["login"] = url_for("landing_public.asset", filename=login_logo)
    preview = (current_user.is_authenticated and current_user.role == ROLE_ADMIN
               and request.args.get("_crm_design_preview") == "1")
    return {
        "crm_design": design,
        "crm_design_logos": logos,
        "site_branding": branding,
        "crm_design_preview": preview,
        "crm_design_phone_preview": preview and request.args.get("_crm_design_device") == "phone",
    }


@assets_bp.get("/crm-design-assets/<filename>")
def logo(filename):
    from app.landing_editor import _asset_dir

    if not LOGO_NAME.fullmatch(filename):
        abort(404)
    design = published_design()
    published = filename == design.get("logo") or filename in design.get("logos", {}).values()
    if not published and (not current_user.is_authenticated or current_user.role != ROLE_ADMIN):
        abort(404)
    inherited_dir = current_app.config.get("DEMO_PUBLISHED_LOGO_DIR")
    directory = inherited_dir if published and inherited_dir is not None else _asset_dir(True)
    if request.args.get("format") == "favicon":
        try:
            png = rounded_favicon(directory / filename)
        except OSError:
            abort(404)
        response = send_file(png, mimetype="image/png")
    else:
        response = send_from_directory(directory, filename, mimetype="image/webp")
    response.headers["Cache-Control"] = "private, no-store"
    if published:
        response.headers["X-CRM-Published-Logo"] = "1"
    return response


@bp.route("/settings/crm-design", methods=["GET", "POST"])
@login_required
def crm_design_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    published = published_design()
    draft_key = _draft_key()
    if request.method == "POST":
        if request.form.get("action") == "upload_logo":
            from app.landing_editor import _prepare_image, _store_image

            upload = request.files.get("logo")
            if not upload or not upload.filename:
                return jsonify(message="Выберите изображение."), 400
            try:
                filename = _store_image(_prepare_image(upload, 512), draft=True)
            except ValueError as error:
                return jsonify(message=str(error)), 400
            return jsonify(logo=filename)
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        action = data.get("action")
        if action == "reset":
            set_setting(draft_key, None)
            db.session.commit()
            return jsonify(design=published)
        if action not in {"draft", "publish"}:
            abort(400)
        if action == "publish" and current_app.config.get("DEMO_PUBLISHED_DESIGN") is not None:
            return jsonify(message="Демо использует опубликованный дизайн основной CRM."), 403
        values = data.get("design")
        design = normalize_design(values)
        if not isinstance(values, dict) or len(design) != len(values):
            abort(400)
        logos = set(design.get("logos", {}).values())
        if design.get("logo"):
            logos.add(design["logo"])
        if logos:
            from app.landing_editor import _asset_dir

            inherited_dir = current_app.config.get("DEMO_PUBLISHED_LOGO_DIR")
            inherited_logos = {published.get("logo"), *published.get("logos", {}).values()}
            if any(
                not (_asset_dir(True) / filename).is_file()
                and not (inherited_dir is not None and filename in inherited_logos and (inherited_dir / filename).is_file())
                for filename in logos
            ):
                abort(400)
        encoded = json.dumps(design, ensure_ascii=False)
        if action == "publish":
            set_setting("crm_design_published", encoded)
            set_setting(draft_key, None)
        else:
            set_setting(draft_key, encoded)
        db.session.commit()
        return jsonify(design=design)

    project = selected_project() or Project.query.order_by(Project.id).first()
    pages = []
    for endpoint, label in PAGES:
        global_page = endpoint in {"main.objects", "main.updates_archive", "main.site_errors", "main.account"}
        if not global_page and project is None:
            continue
        args = {"_project": project.id} if not global_page else {}
        pages.append((url_for(endpoint, _crm_design_preview=1, **args), label))
    has_draft = get_setting(draft_key) is not None
    return render_template("crm_design_settings.html", fields=FIELDS, design=_read(draft_key) if has_draft else published,
                           pages=pages, has_draft=has_draft, published_design=published, logo_slots=LOGO_SLOTS)
