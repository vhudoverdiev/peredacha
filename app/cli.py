from __future__ import annotations

import subprocess
from pathlib import Path

import click

from app import db
from app.models import ROLE_ADMIN, User
from app.services.mapping_service import ensure_default_categories


def register_cli(app):
    repo_root = Path(__file__).resolve().parent.parent

    def _run_git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            text=True,
            capture_output=True,
        )

    @app.cli.command("prune-sync-history")
    @click.option("--apply", is_flag=True, help="Удалить версии и записи журнала старше 30 дней.")
    def prune_sync_history_command(apply):
        from app.services.sync_rollback import expired_sync_history, prune_sync_history

        if apply:
            removed = prune_sync_history()
            db.session.commit()
            click.echo(f"Удалено записей со снимками: {removed}")
        else:
            click.echo(f"Записей журнала старше 30 дней: {expired_sync_history().count()}")

    @app.cli.command("export-remark-library")
    @click.option("--output", type=click.Path(path_type=Path), default=None, help="Файл только с формулировками и пунктами.")
    def export_remark_library_command(output):
        from app.services.remark_library_file import export_library, LIBRARY_PATH
        count=export_library(output or LIBRARY_PATH)
        click.echo(f"Экспортировано формулировок: {count}. Файл: {output or LIBRARY_PATH}")

    @app.cli.command("seed-defaults")
    def seed_defaults_command():
        """Create default CRM tabs/categories."""
        with app.app_context():
            ensure_default_categories()
            db.session.commit()
            click.echo("Default categories created/updated")

    @app.cli.command("push")
    @click.option("--message", default="Версия v1", show_default=True, help="Commit message.")
    def push_command(message):
        """Stage, commit and push the current repository state."""
        try:
            status = _run_git("status", "--porcelain").stdout.strip()
            branch = _run_git("branch", "--show-current").stdout.strip() or "main"
        except subprocess.CalledProcessError as exc:
            raise click.ClickException((exc.stderr or exc.stdout or "git status failed").strip()) from exc

        if not status:
            click.echo("No changes to commit.")
            return

        try:
            _run_git("add", ".")
            commit_result = _run_git("commit", "-m", message)
            try:
                push_result = _run_git("push")
            except subprocess.CalledProcessError:
                push_result = _run_git("push", "-u", "origin", branch)
        except subprocess.CalledProcessError as exc:
            output = (exc.stderr or exc.stdout or str(exc)).strip()
            raise click.ClickException(output) from exc

        if commit_result.stdout.strip():
            click.echo(commit_result.stdout.strip())
        if push_result.stdout.strip():
            click.echo(push_result.stdout.strip())
        click.echo(f"Pushed from {repo_root}")

    @app.cli.command("create-developer")
    @click.argument("username")
    @click.argument("password")
    @click.option("--name", "full_name", default=None, help="Имя разработчика в интерфейсе.")
    def create_developer_command(username, password, full_name):
        """Create or update a console-only developer account."""
        username = (username or "").strip()
        password = password or ""
        if not username:
            raise click.ClickException("Укажите логин разработчика.")
        if len(password) < 8:
            raise click.ClickException("Пароль должен быть минимум 8 символов.")
        with app.app_context():
            user = User.query.filter_by(username=username).first()
            if user is None:
                user = User(username=username, full_name=(full_name or username).strip() or username, role=ROLE_ADMIN, is_active=True, project_id=None)
                db.session.add(user)
                action = "created"
            else:
                user.full_name = (full_name or user.full_name or username).strip() or username
                user.role = ROLE_ADMIN
                user.is_active = True
                user.project_id = None
                action = "updated"
            user.set_password(password)
            db.session.commit()
            click.echo(f"Developer account {action}: {username}")
