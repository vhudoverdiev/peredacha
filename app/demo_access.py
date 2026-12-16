"""Public, read-only demonstration with sample records."""
import json
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from itsdangerous import BadSignature, URLSafeSerializer

from app import db
from app.models import ROLE_ADMIN
from app.routes import bp
from app.services.task_service import get_setting, set_setting

public_bp = Blueprint("demo_public", __name__)
DURATIONS = {1: "1 день", 7: "7 дней", 30: "30 дней"}
SECTIONS = {"overview": "Главная", "premises": "Помещения", "remarks": "Замечания"}
PREMISES = (
    {"number": "12", "finish": "Белая", "accepted": True},
    {"number": "13", "finish": "Чистовая", "accepted": False},
    {"number": "14", "finish": "Без отделки", "accepted": False},
)
REMARKS = (
    {"number": "12", "text": "Отрегулировать оконную ручку", "done": True},
    {"number": "13", "text": "Устранить царапину на входной двери", "done": False},
    {"number": "13", "text": "Закрепить розетку в прихожей", "done": True},
    {"number": "14", "text": "Проверить показания счётчика", "done": False},
)


def _active_demo():
    saved = json.loads(get_setting("demo_access", "{}") or "{}")
    if not saved:
        return None
    expires = datetime.fromisoformat(saved["expires"])
    if expires <= datetime.now(timezone.utc):
        return None
    return saved


def _signer():
    return URLSafeSerializer(current_app.secret_key, salt="peredacha-demo-access")


def full_demo_link(demo):
    from app.demo_workspace import demo_origin

    origin = demo_origin(current_app.config.get("DEMO_ORIGIN"))
    if not demo or not origin:
        return None
    return origin + url_for("demo_public.show", token=_signer().dumps(demo["generation"]))


@bp.route("/settings/demo", methods=["GET", "POST"])
@login_required
def demo_settings():
    if current_user.role != ROLE_ADMIN:
        abort(403)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "issue":
            days = request.form.get("days", type=int)
            if days not in DURATIONS:
                abort(400)
            expires = datetime.now(timezone.utc) + timedelta(days=days)
            set_setting("demo_access", json.dumps({
                "generation": secrets.token_hex(24), "expires": expires.isoformat(),
            }))
            flash("Ссылка на демо создана.", "success")
        elif action == "revoke":
            set_setting("demo_access", None)
            flash("Доступ по демо-ссылке отключён.", "success")
        else:
            abort(400)
        db.session.commit()
        return redirect(url_for("main.demo_settings"), code=303)
    from app.demo_workspace import demo_origin

    demo = _active_demo()
    origin = demo_origin(current_app.config.get("DEMO_ORIGIN"))
    link = full_demo_link(demo)
    if demo and not link:
        link = url_for("demo_public.show", token=_signer().dumps(demo["generation"]), _external=True)
    return render_template(
        "demo_settings.html", durations=DURATIONS, demo_link=link,
        expires=datetime.fromisoformat(demo["expires"]) if demo else None,
        full_demo_available=bool(origin),
    )


@public_bp.get("/demo/<token>")
def show(token):
    from app.demo_workspace import demo_origin

    origin = demo_origin(current_app.config.get("DEMO_ORIGIN"))
    demo = _active_demo()
    if not demo or len(token) > 160:
        if origin:
            return redirect(origin + "/", code=303), _private_headers()
        return render_template("demo_public.html", available=False), 404, _private_headers()
    try:
        generation = _signer().loads(token)
    except BadSignature:
        generation = None
    if not isinstance(generation, str) or not secrets.compare_digest(generation, demo["generation"]):
        if origin:
            return redirect(origin + "/", code=303), _private_headers()
        return render_template("demo_public.html", available=False), 404, _private_headers()
    if origin and not current_app.config.get("DEMO_MODE"):
        path = url_for("demo_public.show", token=token)
        return redirect(origin + path, code=303), _private_headers()

    section = request.args.get("section", "overview")
    if section not in SECTIONS:
        return redirect(url_for("demo_public.show", token=token)), 302, _private_headers()
    number = request.args.get("q", "").strip()
    premises = [premise for premise in PREMISES if not number or premise["number"] == number]
    remarks = [remark for remark in REMARKS if not number or remark["number"] == number]
    return render_template(
        "demo_public.html", available=True, token=token, section=section, sections=SECTIONS,
        premises=premises, remarks=remarks, query=number, total_premises=len(PREMISES),
        total_remarks=len(REMARKS), completed=sum(remark["done"] for remark in REMARKS),
    ), 200, _private_headers()


def _private_headers():
    return {
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
    }
