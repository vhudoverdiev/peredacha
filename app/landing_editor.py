"""Publish the content of the static landing page from CRM settings."""
import hashlib
import json
import re
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from flask import (
    Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request,
    send_from_directory, url_for,
)
from flask_login import current_user, login_required
from PIL import Image, ImageOps

from app import db
from app.landing_markup import connect_editor
from app.models import ROLE_ADMIN
from app.routes import bp
from app.services.task_service import get_setting, set_setting

public_bp = Blueprint("landing_public", __name__)
LANDING_DIR = Path(__file__).resolve().parents[1] / "landing"
GROUPS = json.loads(Path(__file__).with_name("landing_fields.json").read_text(encoding="utf-8"))
TEXT_FIELDS = {key: (label, default, limit) for group in GROUPS for key, label, default, limit in group["fields"]}
COLORS = {
    "accent": ("Акцентный цвет", "#93d72b"),
    "background": ("Фон страницы", "#f6f8ef"),
    "ink": ("Основной текст", "#101828"),
    "button": ("Фон основных кнопок", "#8fd52b"),
    "button_text": ("Текст на основных кнопках", "#ffffff"),
}
ASSETS = {
    "logo": ("Логотип", "assets/brand-logo.png", 384),
    "hero_image": ("Изображение интерфейса", "assets/crm-dashboard-laptop.jpg", 1600),
    "portrait": ("Фото разработчика", "assets/developer-photo-vladimir.jpg", 640),
}
BLOCKS = {
    "hero_visual": "Изображение на первом экране",
    "features": "Ключевые возможности",
    "benefits": "Преимущества",
    "modules": "Рабочие модули",
    "final": "Заключительный блок",
    "founder": "Комментарий разработчика",
}
CARD_BLOCKS = {group["block"] for group in GROUPS if "block" in group}
COLOR_PATTERN = re.compile(r"#[0-9a-f]{6}")
ASSET_PATTERN = re.compile(r"[a-f0-9]{64}\.webp")
MAX_IMAGE_BYTES = 4 * 1024 * 1024


def _content():
    saved = json.loads(get_setting("landing_content", "{}") or "{}")
    return {
        "text": saved.get("text", {}),
        "colors": saved.get("colors", {}),
        "hidden": saved.get("hidden", []),
        "show_feature_descriptions": saved.get("show_feature_descriptions", False),
        "images": saved.get("images", {}),
    }


def _asset_dir():
    return Path(current_app.config["UPLOAD_FOLDER"]) / "landing-content"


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


def _store_image(data):
    name = hashlib.sha256(data).hexdigest() + ".webp"
    directory = _asset_dir()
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
    content = _content()
    errors = []
    if request.method == "POST":
        images = content["images"].copy()
        content = {
            "text": {}, "colors": {}, "images": images, "hidden": [],
            "show_feature_descriptions": request.form.get("show_feature_descriptions") == "1",
        }
        for key, (label, default, limit) in TEXT_FIELDS.items():
            value = (request.form.get(key, default) or "").strip()
            if len(value) > limit:
                errors.append(f"«{label}» — максимум {limit} символов.")
            if value != default:
                content["text"][key] = value
        for key, (label, default) in COLORS.items():
            value = request.form.get(f"color_{key}", default).lower()
            if not COLOR_PATTERN.fullmatch(value):
                errors.append(f"Выберите корректный цвет для поля «{label}».")
            elif value != default:
                content["colors"][key] = value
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
            images.update({key: _store_image(data) for key, data in prepared.items()})
            set_setting("landing_content", json.dumps(content, ensure_ascii=False))
            db.session.commit()
            flash("Изменения лендинга опубликованы.", "success")
            return redirect(url_for("main.landing_settings"), code=303)
    return render_template(
        "landing_settings.html", content=content, groups=GROUPS, colors=COLORS,
        assets=ASSETS, blocks=BLOCKS, errors=errors,
    ), 400 if errors else 200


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
    published = _content()
    published["images"] = {key: url_for("landing_public.asset", filename=name)
                           for key, name in published["images"].items()}
    response = jsonify(published)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Cache-Control"] = "public, no-cache"
    return response


@public_bp.get("/landing-content/assets/<filename>")
def asset(filename):
    if not ASSET_PATTERN.fullmatch(filename):
        abort(404)
    response = send_from_directory(_asset_dir(), filename, mimetype="image/webp", max_age=31536000)
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
