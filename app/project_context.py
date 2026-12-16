"""Keep the project in each page URL rather than relying on shared cookies."""
from flask import abort, has_request_context, request
from flask_login import current_user


GLOBAL_ENDPOINTS = {
    'main.objects', 'main.object_order', 'main.object_open',
    'main.crm_design_settings', 'main.landing_settings', 'main.site_branding_settings', 'main.landing_preview', 'main.landing_draft_asset', 'main.demo_settings',
    'main.developer_updates', 'main.developer_update_edit',
    'main.developer_update_withdraw', 'main.developer_update_delete',
    'main.developer_message_send', 'main.developer_message_revoke',
    'main.developer_message_delete',
}


def requested_project_id():
    if request.endpoint in GLOBAL_ENDPOINTS:
        return None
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
        if not endpoint.startswith(('main.', 'ai_assistant.')) or endpoint in GLOBAL_ENDPOINTS:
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
