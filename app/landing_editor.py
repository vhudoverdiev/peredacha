"""Publish the content of the static landing page from CRM settings."""
import hashlib
import json
import re
from urllib.parse import urljoin, urlsplit
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from flask import (
    Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request,
    send_file, send_from_directory, url_for,
)
from flask_login import current_user, login_required
from PIL import Image, ImageOps

from app import db
from app.landing_markup import connect_editor
from app.models import ROLE_ADMIN
from app.routes import bp
from app.services.favicon import rounded_favicon
from app.services.task_service import get_setting, set_setting

public_bp = Blueprint("landing_public", __name__)
LANDING_DIR = Path(__file__).resolve().parents[1] / "landing"
GROUPS = json.loads(Path(__file__).with_name("landing_fields.json").read_text(encoding="utf-8"))
TEXT_FIELDS = {key: (label, default, limit) for group in GROUPS for key, label, default, limit in group["fields"]}
THEMES = {
    "brand": ("Фирменная зелёная", "Зелёные акценты и светлый фон"),
    "blue": ("Синий акцент", "Приглушённый синий для кнопок и декоративных деталей"),
}
COLOR_TARGETS = {
    "hero_button": ("Кнопка «Перейти в кабинет»", "#8fd52b"),
    "final_button": ("Кнопка в заключительном блоке", "#8fd52b"),
    "tablet_glow": ("Подсветка за планшетом", "#96d23c"),
}
BUTTON_DESTINATIONS = ("hero_button", "final_button")
HEX_COLOR = re.compile(r"#[a-fA-F0-9]{6}")
BUTTON_FONTS = {"system": "Системный", "arial": "Arial", "georgia": "Georgia"}
BUTTON_LEVELS = {
    "shade": ("Затемнение", 0),
    "opacity": ("Непрозрачность фона", 100),
    "glow": ("Подсветка", 0),
}
DEFAULT_THEME = "brand"
ASSETS = {
    "logo": ("Логотип", "assets/brand-logo.png", 384),
    "hero_image": ("Изображение интерфейса", "assets/crm-dashboard-laptop.jpg", 1600),
    "portrait": ("Фото разработчика", "assets/developer-photo-vladimir.jpg", 640),
}
SITE_BRANDING_FIELDS = {
    "app_name": ("Название приложения", "Передача", 40),
    "login_title": ("Название рядом с логотипом на входе", "Передача", 60),
    "back_label": ("Подпись ссылки назад", "на лендинг", 60),
    "kicker": ("Подпись страницы установки", "Установка на iPhone", 80),
    "title": ("Заголовок страницы установки", "Мобильное приложение", 100),
    "lead": ("Описание страницы установки", "Открывайте систему одним касанием — без поиска сайта и лишних вкладок.", 250),
    "web_button": ("Кнопка веб-версии", "Использовать веб-версию", 70),
    "web_hint": ("Подпись кнопки", "Перейти к окну входа", 80),
    "step_1_title": ("Шаг 1 — заголовок", "Откройте сайт в Safari", 90),
    "step_1_body": ("Шаг 1 — описание", "В нижней панели Safari нажмите кнопку «Поделиться».", 200),
    "step_2_title": ("Шаг 2 — заголовок", "Выберите «На экран Домой»", 90),
    "step_2_body": ("Шаг 2 — описание", "Прокрутите меню действий вниз и нажмите этот пункт.", 200),
    "step_3_title": ("Шаг 3 — заголовок", "Подтвердите добавление", 90),
    "step_3_body": ("Шаг 3 — описание", "Нажмите «Добавить». Иконка приложения появится на главном экране.", 200),
    "ready_title": ("Финальный блок — заголовок", "Поздравляем", 80),
    "ready_body": ("Финальный блок — описание", "Открывайте приложение с домашнего экрана одним касанием.", 200),
}


def site_branding():
    try:
        saved = json.loads(get_setting("site_branding", "{}") or "{}")
    except (TypeError, ValueError):
        saved = {}
    original = get_setting("site_branding_version") == "original"
    if original:
        saved = {key: saved[key] for key in ("landing_url", "login_url", "demo_url", "hide_install") if key in saved}
    result = {"original": original}
    result.update({key: value[1] for key, value in SITE_BRANDING_FIELDS.items()})
    result.update({key: value for key, value in saved.items()
                   if key in SITE_BRANDING_FIELDS and isinstance(value, str) and 0 < len(value) <= SITE_BRANDING_FIELDS[key][2]})
    result["accent"] = saved.get("accent") if isinstance(saved.get("accent"), str) and HEX_COLOR.fullmatch(saved["accent"]) else "#7bcc18"
    for slot in ("install_logo", "login_logo"):
        filename = saved.get(slot)
        if isinstance(filename, str) and ASSET_PATTERN.fullmatch(filename):
            result[slot] = filename
    host = request.host
    landing_host = host.removeprefix("lk.").removeprefix("demo.")
    scheme = "http" if landing_host.startswith(("localhost", "127.0.0.1")) else "https"
    defaults = {
        "landing_url": f"{scheme}://{landing_host}/",
        "login_url": f"{scheme}://{host if host.startswith('lk.') else 'lk.' + landing_host}/login",
        "demo_url": current_app.config.get("DEMO_ORIGIN") or f"{scheme}://demo.{landing_host}/",
    }
    for key, default in defaults.items():
        value = saved.get(key)
        result[key] = value if isinstance(value, str) and _valid_site_url(value) else default
    result["hide_install"] = saved.get("hide_install") is True
    result["app_host"] = urlsplit(result["login_url"]).netloc
    result["install_url"] = urljoin(result["landing_url"], "install.html")
    landing_logo = _content()["images"].get("logo")
    icon = result.get("install_logo") or landing_logo or "default"
    result["icon_version"] = "original-v1" if original else "branding-" + icon
    default_tab_icon = url_for("landing_public.stock_favicon", v="stock-1")
    published_logo = landing_logo if landing_logo and not original and _active_version() != "stock" else None
    for key, logo in (
        ("tab_icon_url", result.get("login_logo") or result.get("install_logo") or published_logo),
        ("install_tab_icon_url", result.get("install_logo") or published_logo),
    ):
        result[key] = (url_for("landing_public.asset", filename=logo, format="favicon", v=3)
                       if logo else default_tab_icon)
    return result


def _valid_site_url(value):
    if len(value) > 2048 or any(character.isspace() for character in value) or "\\" in value:
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    return bool(parsed.hostname and port != 0 and not parsed.username and not parsed.password and not parsed.fragment
                and (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"})))
BLOCKS = {
    "hero_visual": "Изображение на первом экране",
    "tablet_glow": "Подсветка за планшетом",
    "features": "Ключевые возможности",
    "benefits": "Преимущества",
    "modules": "Рабочие модули",
    "final": "Заключительный блок",
    "founder": "Комментарий разработчика",
}
CARD_BLOCKS = {group["block"] for group in GROUPS if "block" in group}
ASSET_PATTERN = re.compile(r"[a-f0-9]{64}\.webp")
MAX_IMAGE_BYTES = 4 * 1024 * 1024


def _button_effects(values):
    effects = {}
    for key in BUTTON_DESTINATIONS:
        style = values.get(key)
        if not isinstance(style, dict):
            continue
        valid = {}
        ink = style.get("ink")
        if isinstance(ink, str) and HEX_COLOR.fullmatch(ink):
            valid["ink"] = ink.lower()
        font = style.get("font")
        if isinstance(font, str) and font in BUTTON_FONTS:
            valid["font"] = font
        for name in BUTTON_LEVELS:
            value = str(style.get(name, ""))
            if re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
                valid[name] = int(value)
        if valid:
            effects[key] = valid
    return effects


def _content(setting="landing_content"):
    saved = json.loads(get_setting(setting, "{}") or "{}") if setting else {}
    theme = saved.get("theme")
    if theme == "neutral":
        theme = "blue"
    return {
        "text": saved.get("text", {}),
        "theme": theme if isinstance(theme, str) and theme in THEMES else DEFAULT_THEME,
        "accent_overrides": {
            key: value for key, value in (saved.get("accent_overrides") or {}).items()
            if key in COLOR_TARGETS and isinstance(value, str) and HEX_COLOR.fullmatch(value)
        },
        "button_effects": _button_effects(saved.get("button_effects") or {}),
        "destinations": {
            key: "demo" for key in BUTTON_DESTINATIONS if (saved.get("destinations") or {}).get(key) == "demo"
        },
        "hidden": saved.get("hidden", []),
        "show_feature_descriptions": saved.get("show_feature_descriptions", False),
        "images": saved.get("images", {}),
    }


def _active_version():
    existing = _content()
    default = "custom" if existing != _content(None) else "stock"
    return get_setting("landing_active_version", default) or default


def _draft():
    if get_setting("landing_draft"):
        return _content("landing_draft")
    return _content()


def _asset_dir(draft=False):
    return Path(current_app.config["UPLOAD_FOLDER"]) / ("landing-draft" if draft else "landing-content")


def _draft_image_urls(images):
    return {key: url_for("main.landing_draft_asset", filename=name) for key, name in images.items()}



def _prepare_image(upload, max_side):
    data = upload.stream.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Размер файла должен быть не больше 4 МБ.")
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as source:
            if source.width * source.height > 20_000_000:
                raise ValueError("Слишком большое разрешение. Допустимо до 20 мегапикселей.")
            image = ImageOps.exif_transpose(source)
            image.thumbnail((max_side, max_side))
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
            output = BytesIO()
            image.save(output, "WEBP", quality=86, method=4)
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("Выберите корректное изображение PNG, JPEG или WebP.") from error
    return output.getvalue()


def _store_image(data, *, draft=False):
    name = hashlib.sha256(data).hexdigest() + ".webp"
    directory = _asset_dir(draft)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    if not target.is_file():
        with NamedTemporaryFile(dir=directory, delete=False) as pending:
            temporary_path = Path(pending.name)
            try:
                pending.write(data)
                pending.close()
                temporary_path.replace(target)
            finally:
                temporary_path.unlink(missing_ok=True)
    return name


@bp.route("/settings/landing", methods=["GET", "POST"])
@login_required
def landing_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    content = _draft()
    active_version = _active_version()
    errors = []
    if request.method == "POST":
        intent = request.form.get("intent", "publish")
        if intent == "activate":
            version = request.form.get("version")
            if version not in {"stock", "custom"} or (version == "custom" and not get_setting("landing_content")):
                abort(400)
            set_setting("landing_active_version", version)
            db.session.commit()
            flash("Версия лендинга переключена.", "success")
            return redirect(url_for("main.landing_settings"), code=303)
        if intent == "reset":
            set_setting("landing_draft", json.dumps(_content(None), ensure_ascii=False))
            db.session.commit()
            return redirect(url_for("main.landing_settings"), code=303)
        if intent not in {"draft", "publish"}:
            abort(400)
        images = content["images"].copy()
        theme = request.form.get("theme", content["theme"])
        if theme == "neutral":
            theme = "blue"
        if theme not in THEMES:
            errors.append("Выберите одну из двух тем лендинга.")
            theme = content["theme"]
        content = {
            "text": {}, "theme": theme, "images": images, "hidden": [],
            "show_feature_descriptions": request.form.get("show_feature_descriptions") == "1",
        }
        for key, (label, default, limit) in TEXT_FIELDS.items():
            value = (request.form.get(key, default) or "").strip()
            if len(value) > limit:
                errors.append(f"«{label}» — максимум {limit} символов.")
            if value != default:
                content["text"][key] = value
        content["destinations"] = {
            key: "demo" for key in BUTTON_DESTINATIONS if request.form.get(f"destination_{key}") == "demo"
        }
        content["button_effects"] = _button_effects({
            key: {
                "ink": request.form.get(f"ink_{key}") if request.form.get(f"custom_ink_{key}") == "1" else None,
                "font": request.form.get(f"font_{key}"),
                **{name: request.form.get(f"{name}_{key}") for name in BUTTON_LEVELS},
            }
            for key in BUTTON_DESTINATIONS
        })
        content["accent_overrides"] = {}
        for key, (label, _) in COLOR_TARGETS.items():
            if request.form.get(f"override_{key}") != "1":
                continue
            value = request.form.get(f"color_{key}", "")
            if HEX_COLOR.fullmatch(value):
                content["accent_overrides"][key] = value.lower()
            else:
                errors.append(f"Выберите корректный цвет для поля «{label}».")
        content["hidden"] = sorted(set(request.form.getlist("hidden")) & (BLOCKS.keys() | CARD_BLOCKS))

        prepared = {}
        for key, (label, _, max_side) in ASSETS.items():
            upload = request.files.get(key)
            if upload and upload.filename:
                try:
                    prepared[key] = _prepare_image(upload, max_side)
                except ValueError as error:
                    errors.append(f"«{label}». {error}")
            elif request.form.get(f"reset_{key}") == "1":
                images.pop(key, None)
        if not errors:
            images.update({key: _store_image(data, draft=True) for key, data in prepared.items()})
            if intent == "draft":
                set_setting("landing_draft", json.dumps(content, ensure_ascii=False))
                db.session.commit()
                return jsonify(images=_draft_image_urls(images))
            for filename in set(images.values()):
                source = _asset_dir(True) / filename
                if source.is_file():
                    _store_image(source.read_bytes())
            serialized = json.dumps(content, ensure_ascii=False)
            set_setting("landing_content", serialized)
            set_setting("landing_draft", None)
            set_setting("landing_active_version", "custom")
            db.session.commit()
            flash("Своя версия лендинга опубликована.", "success")
            return redirect(url_for("main.landing_settings"), code=303)
        if intent == "draft":
            return jsonify(errors=errors), 400
    return render_template(
        "landing_settings.html", content=content, groups=GROUPS, themes=THEMES,
        assets=ASSETS, blocks=BLOCKS, errors=errors, color_targets=COLOR_TARGETS,
        button_fonts=BUTTON_FONTS, button_levels=BUTTON_LEVELS,
        active_version=active_version, has_custom=bool(get_setting("landing_content")),
        has_draft=bool(get_setting("landing_draft")), can_reset=content != _content(None) or bool(errors),
    ), 400 if errors else 200


@bp.route("/settings/site-branding", methods=["GET", "POST"])
@login_required
def site_branding_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    branding = site_branding()
    errors = []
    if request.method == "POST":
        version = request.form.get("branding_version")
        if version in {"original", "custom"}:
            set_setting("site_branding_version", version)
            db.session.commit()
            flash("Оформление переключено.", "success")
            return redirect(url_for("main.site_branding_settings"), code=303)
        if branding["original"]:
            abort(400)
        updated = {}
        for key, (label, default, limit) in SITE_BRANDING_FIELDS.items():
            value = (request.form.get(key, default) or "").strip()
            if not value or len(value) > limit:
                errors.append(f"«{label}» — от 1 до {limit} символов.")
            else:
                updated[key] = value
        accent = request.form.get("accent", "")
        if HEX_COLOR.fullmatch(accent):
            updated["accent"] = accent.lower()
        else:
            errors.append("Выберите корректный цвет акцента.")
        for key, label in (("landing_url", "Адрес лендинга"), ("login_url", "Адрес входа в CRM"), ("demo_url", "Адрес демо")):
            value = (request.form.get(key) or "").strip()
            if _valid_site_url(value):
                updated[key] = value
            else:
                errors.append(f"Укажите корректный HTTPS-адрес: «{label}».")
        updated["hide_install"] = request.form.get("hide_install") == "1"
        prepared = {}
        for slot, label in (("install_logo", "Иконка установки"), ("login_logo", "Логотип входа")):
            if request.form.get(f"reset_{slot}") != "1" and branding.get(slot):
                updated[slot] = branding[slot]
            upload = request.files.get(slot)
            if upload and upload.filename:
                try:
                    prepared[slot] = _prepare_image(upload, 512)
                except ValueError as error:
                    errors.append(f"«{label}». {error}")
        if not errors:
            updated.update({slot: _store_image(data) for slot, data in prepared.items()})
            set_setting("site_branding", json.dumps(updated, ensure_ascii=False))
            db.session.commit()
            flash("Оформление установки и входа обновлено.", "success")
            return redirect(url_for("main.site_branding_settings"), code=303)
        branding = {**branding, **updated}
    return render_template("site_branding_settings.html", branding=branding,
                           fields=SITE_BRANDING_FIELDS, errors=errors), 400 if errors else 200


@public_bp.get("/install.html")
def install_page():
    branding = site_branding()
    if branding["hide_install"] and request.args.get("preview") != "1":
        return redirect(branding["login_url"], code=303)
    return render_template("install.html", branding=branding)


@public_bp.get("/landing-login")
def landing_login():
    return redirect(site_branding()["login_url"], code=303)


@bp.get("/settings/landing/draft-assets/<filename>")
@login_required
def landing_draft_asset(filename):
    if current_user.role != ROLE_ADMIN:
        abort(403)
    if not ASSET_PATTERN.fullmatch(filename):
        abort(404)
    directory = _asset_dir(True)
    if not (directory / filename).is_file():
        directory = _asset_dir()
    response = send_from_directory(directory, filename, mimetype="image/webp")
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/settings/landing/preview/")
@bp.get("/settings/landing/preview/index.html")
@login_required
def landing_preview():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    index = LANDING_DIR / "index.html"
    if not index.is_file():
        abort(404)
    response = Response(connect_editor(index.read_text(encoding="utf-8")), mimetype="text/html")
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; script-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:"
    )
    return response


@bp.get("/settings/landing/preview/install.html")
@login_required
def landing_preview_install():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    return send_from_directory(LANDING_DIR, "install.html")


@public_bp.get("/settings/landing/preview/<path:filename>")
def preview_asset(filename):
    # These are the same bundled files available from the public landing.
    allowed_files = {
        "styles.css", "landing-content.js", "landing-editor.css", "install.css",
        "assets/favicon.ico", "assets/favicon-32x32.png", *(asset[1] for asset in ASSETS.values()),
    }
    if filename not in allowed_files:
        abort(404)
    return send_from_directory(LANDING_DIR, filename)


@public_bp.get("/landing-content.json")
def content():
    published = _content(None) if _active_version() == "stock" else _content()
    branding = site_branding()
    published["demo_url"] = branding["demo_url"]
    published["login_url"] = branding["login_url"]
    published["install_url"] = branding["install_url"]
    published["hide_install"] = branding["hide_install"]
    published["apple_icon_url"] = "/apple-touch-icon.png?v=" + branding["icon_version"]
    published["images"] = {key: url_for("landing_public.asset", filename=name)
                           for key, name in published["images"].items()}
    response = jsonify(published)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Cache-Control"] = "public, no-cache"
    return response


@public_bp.get("/landing-demo")
def landing_demo():
    from app.demo_access import _private_headers

    return redirect(site_branding()["demo_url"], code=303), _private_headers()


@public_bp.get("/landing-content/assets/<filename>")
def asset(filename):
    if not ASSET_PATTERN.fullmatch(filename):
        abort(404)
    if request.args.get("format") == "favicon":
        try:
            png = rounded_favicon(_asset_dir() / filename)
        except OSError:
            abort(404)
        response = send_file(png, mimetype="image/png", max_age=31536000)
    else:
        response = send_from_directory(_asset_dir(), filename, mimetype="image/webp", max_age=31536000)
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@public_bp.get("/assets/favicon-32x32.png")
def stock_favicon():
    return send_from_directory(LANDING_DIR / "assets", "favicon-32x32.png")


@public_bp.get("/landing-logo.png")
def public_logo():
    branding = site_branding() if request.path == "/apple-touch-icon.png" else {}
    if branding.get("original"):
        return current_app.send_static_file("apple-touch-icon.png")
    filename = branding.get("install_logo") or _content()["images"].get("logo")
    if not filename or not ASSET_PATTERN.fullmatch(filename):
        return send_from_directory(LANDING_DIR / "assets", "brand-logo.png", mimetype="image/png")
    path = _asset_dir() / filename
    try:
        with Image.open(path) as source:
            logo = source.convert("RGBA")
            logo.thumbnail((384, 384), Image.Resampling.LANCZOS)
            output = BytesIO()
            logo.save(output, format="PNG")
            output.seek(0)
    except OSError:
        abort(404)
    response = send_file(output, mimetype="image/png")
    response.headers["Cache-Control"] = "public, max-age=300, must-revalidate"
    return response
