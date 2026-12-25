import os

from flask import Flask, redirect, url_for, request, jsonify, g
from .controllers.settings_api import settings_api_bp
from .controllers.approximation_controller import approx_bp
from .controllers.blade_controller import blade_bp, assembly_bp
from .controllers.page_views import page_views_bp
from .controllers.material_controller import mat_bp, alloy_bp, element_bp
from .controllers.simulation_controller import sim_bp, ic_bp
from .controllers.assistant_controller import assistant_bp   # ← новая строка
from .controllers.material_catalog_controller import catalog_bp
from .utils.database import get_db_list

def create_app():
    app = Flask(__name__)
    app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-key')

    app.register_blueprint(page_views_bp)
    app.register_blueprint(blade_bp)
    app.register_blueprint(assembly_bp)
    app.register_blueprint(approx_bp)
    app.register_blueprint(mat_bp)
    app.register_blueprint(alloy_bp)
    app.register_blueprint(element_bp)
    app.register_blueprint(sim_bp)
    app.register_blueprint(ic_bp)
    app.register_blueprint(settings_api_bp)
    app.register_blueprint(assistant_bp)   # ← новая строка
    app.register_blueprint(catalog_bp)

    @app.before_request
    def check_db_selected():
        allowed_paths = ['/api/settings', '/static', '/', '/select-db', '/assistant']   # ← добавили /assistant
        if any(request.path.startswith(p) for p in allowed_paths):
            return

        dbs, current = get_db_list()
        if not current:
            if request.path.startswith('/api/'):
                return jsonify({"error": "DB_NOT_SELECTED"}), 403
            return redirect(url_for('page_views.index'))

    @app.teardown_appcontext
    def shutdown_session(exception=None):
        db_session = g.pop('db_session', None)
        if db_session is not None:
            db_session.remove()

    return app