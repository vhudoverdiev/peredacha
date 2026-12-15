from urllib.parse import urlparse
from datetime import timedelta

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user
from flask_wtf.csrf import generate_csrf

from app import db
from app.forms import LoginCaptchaForm, LoginForm, LoginTwoFactorForm
from app.models import SiteErrorReport, User, WORKER_ROLES, ROLE_ADMIN
from app.services.developer_news import claim_desktop_login_notice, has_unread_personal_message
from app.services.task_service import get_setting
from app.security import (
    clear_captcha,
    clear_auth_session,
    client_ip,
    generate_captcha,
    hit_rate_limit,
    is_account_locked,
    login_ip_password_limit_reached,
    mark_login_failure,
    mark_login_success,
    security_event,
    site_error_daily_ip_limit_reached,
    verify_captcha,
)
from app.two_factor import verify_totp

bp = Blueprint("auth", __name__)


def _is_safe_next(target: str | None) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def _clear_pending_login() -> None:
    session.pop("pending_login_user_id", None)
    session.pop("pending_login_remember", None)
    session.pop("pending_login_next", None)
    session.pop("pending_login_2fa", None)
    session.pop("pending_login_2fa_verified", None)


def _render_login(form: LoginForm):
    clear_captcha()
    _clear_pending_login()
    registration_captcha_question = generate_captcha(prefix="registration")
    return render_template("login.html", form=form, registration_captcha_question=registration_captcha_question)


def _render_login_captcha(form: LoginCaptchaForm):
    captcha_question = generate_captcha()
    return render_template("login_captcha.html", form=form, captcha_question=captcha_question)


def _render_login_2fa(form: LoginTwoFactorForm):
    return render_template("login_2fa.html", form=form)


def _needs_two_factor_for_ip(user: User) -> bool:
    if not user.two_factor_enabled or not user.two_factor_secret:
        return False
    if user.role != ROLE_ADMIN and str(get_setting("two_factor_every_login", "0") or "").strip().lower() in {"1", "true", "yes", "on", "да", "checked"}:
        return True
    current_ip = client_ip()[:80]
    return not user.last_login_ip or user.last_login_ip != current_ip


def _complete_pending_login(user: User):
    persistent_worker = user.role in {"painter", "glazier", "handyman"}
    remember = persistent_worker or bool(session.get("pending_login_remember"))
    next_url = session.get("pending_login_next") or None
    current_project_id = session.get("current_project_id")
    clear_auth_session()
    login_user(user, remember=remember, duration=timedelta(days=365) if persistent_worker else None)
    session.permanent = True
    session["session_version"] = int(user.session_version or 0)
    if current_project_id:
        session["current_project_id"] = current_project_id
    mark_login_success(user)
    clear_captcha()
    security_event("login_success", f"Успешный вход {user.username}", user_id=user.id)
    from app.routes import _is_mobile_phone_request

    if _is_mobile_phone_request():
        if has_unread_personal_message(user):
            session["developer_personal_alert"] = True
    elif message_id := claim_desktop_login_notice(user):
        session["developer_desktop_notice"] = message_id
    return _redirect_after_login(user, next_url)


def _continue_after_password(user: User):
    clear_captcha()
    if not user.captcha_disabled:
        return redirect(url_for("auth.login_captcha"))
    if _needs_two_factor_for_ip(user) and not session.get("pending_login_2fa_verified"):
        session["pending_login_2fa"] = True
        return redirect(url_for("auth.login_2fa"))
    return _complete_pending_login(user)


def _redirect_after_login(user: User, next_url: str | None = None):
    is_worker = user.role in WORKER_ROLES
    next_path = urlparse(next_url or "").path
    next_is_worker_page = next_path.startswith("/my-tasks")

    next_is_updates = next_path.rstrip("/") in {
        url_for("main.updates_archive"), url_for("main.updates_card"),
    }
    if _is_safe_next(next_url) and not next_is_updates and (is_worker or not next_is_worker_page):
        return redirect(next_url)
    if is_worker:
        return redirect(url_for("main.my_tasks"))
    return redirect(url_for("main.dashboard"))


@bp.get("/csrf-token")
def csrf_token_refresh():
    """Return a token tied to the current PWA session, never a cached page token."""
    response = jsonify({"csrf_token": generate_csrf()})
    response.headers["Cache-Control"] = "private, no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return _redirect_after_login(current_user)

    form = LoginForm()
    if form.validate_on_submit():
        username = (form.username.data or "").strip()
        user = User.query.filter(db.func.lower(User.username) == username.lower()).order_by(User.id.asc()).first()

        if hit_rate_limit("login-ip", 40, 300) or hit_rate_limit(f"login-user:{username.lower()}", 10, 300):
            security_event("login_rate_limited", f"Слишком много попыток входа для логина {username}", user_id=user.id if user else None, severity="warning")
            flash("Слишком много попыток входа. Попробуйте позже.", "danger")
            return _render_login(form)

        if login_ip_password_limit_reached():
            security_event("login_ip_password_limited", f"Достигнут лимит неверных паролей с IP для логина {username}", user_id=user.id if user else None, severity="warning")
            flash("С этого IP адреса было слишком много неверных попыток входа. Попробуйте через 30 минут.", "danger")
            return _render_login(form)

        if user and is_account_locked(user):
            security_event("login_locked", f"Попытка входа в заблокированный аккаунт {username}", user_id=user.id, severity="warning")
            flash("Аккаунт временно заблокирован из-за неверных попыток входа. Попробуйте позже.", "danger")
            return _render_login(form)

        if user is None or not user.check_password(form.password.data) or not user.is_active:
            mark_login_failure(user)
            security_event("login_failed", f"Неверный логин/пароль для {username}", user_id=user.id if user else None, severity="warning")
            flash("Неверный логин или пароль", "danger")
            return _render_login(form)

        remember = bool(form.remember.data)
        next_url = request.args.get("next") or request.form.get("next")
        session["pending_login_user_id"] = int(user.id)
        session["pending_login_remember"] = remember
        session["pending_login_next"] = next_url if _is_safe_next(next_url) else ""
        return _continue_after_password(user)

    return _render_login(form)


@bp.route("/login/captcha", methods=["GET", "POST"])
def login_captcha():
    if current_user.is_authenticated:
        return _redirect_after_login(current_user)

    user_id = session.get("pending_login_user_id")
    if not user_id:
        flash("Сначала введите логин и пароль.", "warning")
        return redirect(url_for("auth.login"))

    user = db.session.get(User, int(user_id))
    if user is None or not user.is_active:
        _clear_pending_login()
        clear_captcha()
        flash("Неверный логин или пароль", "danger")
        return redirect(url_for("auth.login"))

    if is_account_locked(user):
        _clear_pending_login()
        clear_captcha()
        security_event("login_locked", f"Попытка входа в заблокированный аккаунт {user.username}", user_id=user.id, severity="warning")
        flash("Аккаунт временно заблокирован из-за неверных попыток входа. Попробуйте позже.", "danger")
        return redirect(url_for("auth.login"))

    form = LoginCaptchaForm()
    if form.validate_on_submit():
        if not verify_captcha(form.captcha_answer.data):
            mark_login_failure(user)
            security_event("captcha_failed", f"Неверная CAPTCHA для логина {user.username}", user_id=user.id, severity="warning")
            flash("Проверка от ботов не пройдена. Решите пример ещё раз.", "danger")
            return _render_login_captcha(form)

        clear_captcha()
        if _needs_two_factor_for_ip(user) and not session.get("pending_login_2fa_verified"):
            session["pending_login_2fa"] = True
            return redirect(url_for("auth.login_2fa"))
        return _complete_pending_login(user)

    return _render_login_captcha(form)


@bp.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    if current_user.is_authenticated:
        return _redirect_after_login(current_user)

    user_id = session.get("pending_login_user_id")
    if not user_id or not session.get("pending_login_2fa"):
        flash("Сначала введите логин и пароль.", "warning")
        return redirect(url_for("auth.login"))

    user = db.session.get(User, int(user_id))
    if user is None or not user.is_active:
        _clear_pending_login()
        clear_captcha()
        flash("Неверный логин или пароль", "danger")
        return redirect(url_for("auth.login"))

    if not user.two_factor_enabled or not user.two_factor_secret:
        return _complete_pending_login(user)

    form = LoginTwoFactorForm()
    if form.validate_on_submit():
        if not verify_totp(user.two_factor_secret, form.two_factor_code.data):
            mark_login_failure(user)
            security_event("two_factor_failed", f"Неверный 2FA-код для {user.username}", user_id=user.id, severity="warning")
            flash("Неверный код двухэтапной аутентификации.", "danger")
            return _render_login_2fa(form)
        session.pop("pending_login_2fa", None)
        session["pending_login_2fa_verified"] = True
        return _complete_pending_login(user)

    return _render_login_2fa(form)


@bp.route("/registration-request", methods=["POST"])
def registration_request():
    """Принимает заявку на регистрацию без создания аккаунта.

    Заявка сохраняется в разделе «Для разработчика» отдельным типом registration,
    чтобы разработчик/администратор увидел, кто пытался зарегистрироваться.
    """
    if current_user.is_authenticated:
        return _redirect_after_login(current_user)

    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    captcha_answer = (request.form.get("captcha_answer") or "").strip()

    if hit_rate_limit("registration-request-ip", 8, 300):
        security_event("registration_request_rate_limited", "Слишком много заявок на регистрацию", severity="warning")
        flash("Слишком много заявок. Попробуйте немного позже.", "warning")
        return redirect(url_for("auth.login"))

    if site_error_daily_ip_limit_reached("registration", 1):
        security_event("registration_request_daily_ip_limited", "Достигнут суточный лимит заявок на регистрацию с IP", severity="warning")
        flash("С этого IP адреса уже отправлена заявка на регистрацию. Повторить можно через сутки.", "warning")
        return redirect(url_for("auth.login"))

    if not verify_captcha(captcha_answer, prefix="registration"):
        security_event("registration_request_bad_captcha", "Неверная капча при заявке на регистрацию", severity="warning")
        clear_captcha(prefix="registration")
        flash("Подтвердите регистрацию: решите капчу правильно.", "warning")
        return redirect(url_for("auth.login"))

    if len(name) < 2 or len(name) > 160:
        flash("Укажите корректное имя.", "warning")
        return redirect(url_for("auth.login"))
    if len(email) > 180 or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        flash("Укажите корректный email.", "warning")
        return redirect(url_for("auth.login"))

    message = (
        "Новая заявка на регистрацию в CRM\n"
        f"Имя: {name}\n"
        f"Email: {email}\n"
        f"IP: {request.headers.get('X-Forwarded-For', request.remote_addr or '—')}"
    )
    report = SiteErrorReport(
        kind="registration",
        message=message[:5000],
        page_url=request.referrer or request.url,
        user_agent=(request.headers.get("User-Agent") or "")[:500],
        ip_address=client_ip()[:80],
        status="new",
    )
    db.session.add(report)
    db.session.commit()
    clear_captcha(prefix="registration")
    security_event("registration_request", f"Заявка на регистрацию от {email}", severity="info")
    flash("Заявка отправлена. Разработчик данной CRM свяжется с вами.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    if current_app.config.get("DEMO_MODE"):
        return redirect(url_for("main.objects"), code=303)
    clear_auth_session()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(ok=True)
    flash("Вы вышли из CRM", "info")
    return redirect(url_for("auth.login"))
