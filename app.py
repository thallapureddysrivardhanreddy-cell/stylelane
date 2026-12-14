from __future__ import annotations

import os

import click
from flask import Flask, render_template
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, DevelopmentConfig, ProductionConfig
from database import get_database_backend, init_db
from extensions import csrf, db, login_manager
from models import LowStockAlert, ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, User
from routes import register_blueprints
from services import record_audit
from timeutils import ensure_utc


def create_app(config_object=None) -> Flask:
    """Application factory for RetailPulse Inventory Management System."""
    app = Flask(__name__)

    if config_object is not None:
        app.config.from_object(config_object)
    else:
        env = os.getenv("FLASK_ENV", "development").strip().lower()
        app.config.from_object(ProductionConfig if env == "production" else DevelopmentConfig)

    secret_key = app.config.get("SECRET_KEY", "")
    if app.config.get("REQUIRE_SECRET_KEY") and (
        not secret_key or len(secret_key) < 32 or secret_key == "dev-only-insecure-key-change-in-production"
    ):
        raise RuntimeError("Production requires a SECRET_KEY containing at least 32 characters.")

    # Respect reverse proxy headers from AWS Elastic Beanstalk / ALB / Nginx
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to access RetailPulse."
    login_manager.login_message_category = "warning"

    @login_manager.user_loader
    def load_user(user_id: str) -> User | None:
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    init_db(app)
    register_blueprints(app)
    _register_cli_commands(app)
    _register_template_helpers(app)
    _register_error_handlers(app)
    _register_security_headers(app)

    return app


def _register_cli_commands(app: Flask) -> None:
    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--full-name", prompt=True)
    @click.option("--email", prompt=True)
    @click.password_option(confirmation_prompt=True)
    def create_admin(username: str, full_name: str, email: str, password: str) -> None:
        """Create the initial administrator without enabling demo accounts."""
        username = username.strip().lower()
        full_name = full_name.strip()
        email = email.strip().lower()
        if not username or not full_name or "@" not in email:
            raise click.ClickException("Enter a username, full name, and valid email address.")
        if len(password) < 12:
            raise click.ClickException("The initial administrator password must be at least 12 characters.")
        if db.session.scalar(select(User.id).where(User.role == ROLE_ADMIN).limit(1)):
            raise click.ClickException("An administrator already exists.")
        if db.session.scalar(
            select(User.id).where(or_(User.username == username, User.email == email)).limit(1)
        ):
            raise click.ClickException("That username or email address is already in use.")

        user = User(
            username=username,
            full_name=full_name,
            email=email,
            role=ROLE_ADMIN,
            store_id=None,
            is_active=True,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        record_audit(
            action="initial_admin_created",
            entity_type="User",
            entity_id=user.id,
            details=f"Initial administrator '{username}' created through the Flask CLI",
            user=user,
        )
        try:
            db.session.commit()
        except IntegrityError as exc:
            db.session.rollback()
            raise click.ClickException("Could not create the administrator; check for duplicate account details.") from exc
        click.echo(f"Administrator '{username}' created.")


def _register_template_helpers(app: Flask) -> None:
    @app.template_filter("fmt_dt")
    def fmt_dt(value, fmt: str = "%Y-%m-%d %H:%M") -> str:
        dt = ensure_utc(value)
        return dt.strftime(fmt) if dt else "-"

    @app.template_filter("currency")
    def currency(value) -> str:
        try:
            return f"${float(value):,.2f}"
        except (TypeError, ValueError):
            return "$0.00"

    @app.context_processor
    def inject_globals():
        open_alert_count = 0
        if getattr(current_user, "is_authenticated", False):
            q = select(func.count(LowStockAlert.id)).where(LowStockAlert.status.in_(["open", "acknowledged"]))
            if not current_user.is_admin and current_user.store_id:
                q = q.where(LowStockAlert.store_id == current_user.store_id)
            open_alert_count = db.session.scalar(q) or 0

        return {
            "app_name": app.config.get("APP_NAME", "RetailPulse Inventory"),
            "db_backend": get_database_backend(app),
            "sns_enabled": bool(app.config.get("SNS_ENABLED", False)),
            "open_alert_count": open_alert_count,
            "ROLE_ADMIN": ROLE_ADMIN,
            "ROLE_MANAGER": ROLE_MANAGER,
            "ROLE_STAFF": ROLE_STAFF,
        }


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(CSRFError)
    def handle_csrf_error(exc: CSRFError):
        return (
            render_template(
                "errors/error.html",
                code=400,
                title="Security Verification Failed",
                message=f"Invalid or missing CSRF token ({exc.description}). Please refresh the page and try again.",
            ),
            400,
        )

    @app.errorhandler(403)
    def handle_forbidden(_exc):
        return (
            render_template(
                "errors/error.html",
                code=403,
                title="Access Denied",
                message="You do not have permission to perform this action or access this store resource.",
            ),
            403,
        )

    @app.errorhandler(404)
    def handle_not_found(_exc):
        return (
            render_template(
                "errors/error.html",
                code=404,
                title="Page Not Found",
                message="The requested page or inventory record could not be found.",
            ),
            404,
        )

    @app.errorhandler(500)
    def handle_server_error(_exc):
        db.session.rollback()
        return (
            render_template(
                "errors/error.html",
                code=500,
                title="Unexpected Server Error",
                message="An internal error occurred while processing your request.",
            ),
            500,
        )


def _register_security_headers(app: Flask) -> None:
    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response


app = create_app(Config if os.getenv("TESTING") == "1" else None)
application = app

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=os.getenv("FLASK_ENV", "development") == "development")
