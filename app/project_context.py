"""Keep the project in each page URL rather than relying on shared cookies."""
from flask import abort, has_request_context, request
from flask_login import current_user


def requested_project_id():
    raw = request.args.get('_project')
    if raw is None:
        raw = request.form.get('_project')
    if raw is None:
        raw = request.headers.get('X-CRM-Project')
    if raw is None:
        return None
    try:
        project_id = int(raw)
    except (ValueError, TypeError):
        abort(400)
    if project_id < 1:
        abort(400)
    return project_id


def install_project_context(app):
    @app.url_defaults
    def project_urls(endpoint, values):
        if not has_request_context() or not current_user.is_authenticated:
            return
        if not endpoint.startswith(('main.', 'ai_assistant.')) or endpoint == 'main.object_open':
            return
        if '_project' in values:
            return
        from app.routes import selected_project
        from werkzeug.exceptions import HTTPException
        try:
            project = selected_project()
        except HTTPException:
            return
        if project:
            values['_project'] = project.id
