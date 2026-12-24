"""Project-authorized autocomplete from the shared remark library."""
from flask import abort, current_app, jsonify, request
from sqlalchemy.exc import OperationalError
from app import db
from flask_login import current_user, login_required
from app.permissions import role_required
from app.models import ROLE_MANAGER
from app.routes import bp, selected_project
from app.security import hit_rate_limit
from app.services.remark_catalog import get_base_catalog, get_catalog
from app.work_points import WORK_POINT_LABELS, display_point_number


def project_required():
    project=selected_project()
    if project is None: abort(400, description='Сначала выберите объект.')
    if not current_user.can_access_project(project): abort(404)
    return project


@bp.get('/remarks/suggestions')
@login_required
@role_required(ROLE_MANAGER)
def remark_suggestions():
    project_required()
    if hit_rate_limit('remark-suggestions',120,60,subject=f'user:{current_user.id}'): abort(429)
    query=(request.args.get('q') or '').strip()
    if len(query)>500: abort(400)
    if len(query)<3: return jsonify(items=[])
    point=request.args.get('point','')
    try:
        catalog = get_catalog()
    except OperationalError as error:
        db.session.rollback()
        code = getattr(error.orig, "args", (None,))[0]
        if code not in {2006, 2013, 2055} and not error.connection_invalidated:
            raise
        current_app.logger.warning("Remark library connection interrupted; serving base catalog")
        catalog = get_base_catalog()
    items=catalog.suggestions(query,point=point or None)
    response=jsonify(items=[{'text':row['text'],'points':[{'number':p,'display_number':display_point_number(p),'label':WORK_POINT_LABELS[p]} for p in row['points']]} for row in items])
    response.headers['Cache-Control']='private, no-store'
    return response
