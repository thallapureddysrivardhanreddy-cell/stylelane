from __future__ import annotations

from flask import Flask

from routes.admin import admin_bp
from routes.auth import auth_bp
from routes.inventory import inventory_bp
from routes.main import main_bp
from routes.operations import operations_bp


def register_blueprints(app: Flask) -> None:
    """Register all application blueprints."""
    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(inventory_bp)
    app.register_blueprint(operations_bp)
    app.register_blueprint(admin_bp)
