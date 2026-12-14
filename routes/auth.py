from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import select

from extensions import db
from models import User
from routes.common import is_safe_redirect_url
from services import record_audit
from timeutils import utcnow

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        remember = request.form.get("remember") == "on"

        user = db.session.scalar(select(User).where(User.username == username))
        if user is None or not user.check_password(password):
            record_audit(
                action="login_failed",
                entity_type="User",
                entity_id=username or "unknown",
                details=f"Failed login attempt for username '{username}'",
            )
            db.session.commit()
            flash("Invalid username or password.", "danger")
            return render_template("auth/login.html", username=username), 401

        if not user.is_active:
            record_audit(
                action="login_blocked",
                entity_type="User",
                entity_id=user.id,
                details=f"Disabled account '{user.username}' attempted login",
                user=user,
            )
            db.session.commit()
            flash("Your account is deactivated. Contact an administrator.", "warning")
            return render_template("auth/login.html", username=username), 403

        user.last_login_at = utcnow()
        login_user(user, remember=remember)
        session.permanent = True
        record_audit(
            action="login_success",
            entity_type="User",
            entity_id=user.id,
            details=f"User '{user.username}' signed in as {user.role}",
            user=user,
        )
        db.session.commit()

        next_url = request.args.get("next") or request.form.get("next")
        if next_url and is_safe_redirect_url(next_url):
            return redirect(next_url)
        return redirect(url_for("main.dashboard"))

    return render_template("auth/login.html", username="")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    record_audit(
        action="logout",
        entity_type="User",
        entity_id=current_user.id,
        details=f"User '{current_user.username}' signed out",
    )
    db.session.commit()
    logout_user()
    flash("You have been signed out securely.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/profile/password", methods=["POST"])
@login_required
def change_password():
    current_pw = request.form.get("current_password") or ""
    new_pw = request.form.get("new_password") or ""
    confirm_pw = request.form.get("confirm_password") or ""

    if not current_user.check_password(current_pw):
        flash("Current password is incorrect.", "danger")
        return redirect(request.referrer or url_for("main.dashboard"))

    if len(new_pw) < 8:
        flash("New password must be at least 8 characters long.", "danger")
        return redirect(request.referrer or url_for("main.dashboard"))

    if new_pw != confirm_pw:
        flash("New password and confirmation do not match.", "danger")
        return redirect(request.referrer or url_for("main.dashboard"))

    current_user.set_password(new_pw)
    record_audit(
        action="password_changed",
        entity_type="User",
        entity_id=current_user.id,
        details="User updated account password",
    )
    db.session.commit()
    flash("Password updated successfully.", "success")
    return redirect(request.referrer or url_for("main.dashboard"))
