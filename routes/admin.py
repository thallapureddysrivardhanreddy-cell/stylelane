from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from extensions import db
from models import AuditLog, ROLE_ADMIN, Store, User, VALID_ROLES
from routes.common import parse_int, roles_required
from services import record_audit

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/stores")
@roles_required(ROLE_ADMIN)
def stores():
    store_list = list(db.session.scalars(select(Store).order_by(Store.code)).all())
    return render_template("admin/stores.html", stores=store_list)


@admin_bp.route("/stores/save", methods=["POST"])
@roles_required(ROLE_ADMIN)
def store_save():
    store_id = parse_int(request.form.get("store_id"))
    code = (request.form.get("code") or "").strip().upper()
    name = (request.form.get("name") or "").strip()
    city = (request.form.get("city") or "").strip()
    state = (request.form.get("state") or "").strip()
    address = (request.form.get("address") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    manager_email = (request.form.get("manager_email") or "").strip()

    if not code or not name or not city:
        flash("Store code, name, and city are required.", "danger")
        return redirect(url_for("admin.stores"))

    if store_id:
        store = db.get_or_404(Store, store_id)
        conflict = db.session.scalar(select(Store).where(Store.code == code, Store.id != store.id))
        if conflict:
            flash(f"Store code '{code}' already exists.", "danger")
            return redirect(url_for("admin.stores"))
        store.code = code
        store.name = name
        store.city = city
        store.state = state
        store.address = address
        store.phone = phone
        store.manager_email = manager_email
        action = "store_updated"
    else:
        if db.session.scalar(select(Store).where(Store.code == code)):
            flash(f"Store code '{code}' already exists.", "danger")
            return redirect(url_for("admin.stores"))
        store = Store(
            code=code,
            name=name,
            city=city,
            state=state,
            address=address,
            phone=phone,
            manager_email=manager_email,
        )
        db.session.add(store)
        db.session.flush()
        action = "store_created"

    record_audit(action=action, entity_type="Store", entity_id=store.id, details=f"Store {store.code} - {store.name}")
    db.session.commit()
    flash(f"Store '{store.name}' saved.", "success")
    return redirect(url_for("admin.stores"))


@admin_bp.route("/stores/<int:store_id>/toggle", methods=["POST"])
@roles_required(ROLE_ADMIN)
def store_toggle(store_id: int):
    store = db.get_or_404(Store, store_id)
    store.is_active = not store.is_active
    record_audit(
        action="store_toggled",
        entity_type="Store",
        entity_id=store.id,
        details=f"{'Activated' if store.is_active else 'Deactivated'} store {store.code}",
    )
    db.session.commit()
    flash(f"Store {store.code} {'activated' if store.is_active else 'deactivated'}.", "info")
    return redirect(url_for("admin.stores"))


@admin_bp.route("/users")
@roles_required(ROLE_ADMIN)
def users():
    user_list = list(db.session.scalars(select(User).options(joinedload(User.store)).order_by(User.username)).all())
    store_list = list(db.session.scalars(select(Store).order_by(Store.code)).all())
    return render_template("admin/users.html", users=user_list, stores=store_list, valid_roles=VALID_ROLES)


@admin_bp.route("/users/save", methods=["POST"])
@roles_required(ROLE_ADMIN)
def user_save():
    user_id = parse_int(request.form.get("user_id"))
    username = (request.form.get("username") or "").strip().lower()
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    phone = (request.form.get("phone") or "").strip()
    role = (request.form.get("role") or "").strip()
    store_id = parse_int(request.form.get("store_id"))
    password = request.form.get("password") or ""

    if not username or not full_name or not email or role not in VALID_ROLES:
        flash("Username, full name, email, and a valid role are required.", "danger")
        return redirect(url_for("admin.users"))

    if role == ROLE_ADMIN:
        store_id = store_id  # Admin can optionally have None for global access

    if user_id:
        user = db.get_or_404(User, user_id)
        conflict = db.session.scalar(
            select(User).where(or_(User.username == username, User.email == email), User.id != user.id)
        )
        if conflict:
            flash("Another user already uses that username or email.", "danger")
            return redirect(url_for("admin.users"))

        user.username = username
        user.full_name = full_name
        user.email = email
        user.phone = phone
        user.role = role
        user.store_id = store_id
        if password:
            if len(password) < 8:
                flash("Password must be at least 8 characters.", "danger")
                return redirect(url_for("admin.users"))
            user.set_password(password)
        action = "user_updated"
    else:
        if len(password) < 8:
            flash("New users require a password of at least 8 characters.", "danger")
            return redirect(url_for("admin.users"))
        conflict = db.session.scalar(select(User).where(or_(User.username == username, User.email == email)))
        if conflict:
            flash("Username or email is already taken.", "danger")
            return redirect(url_for("admin.users"))
        user = User(
            username=username,
            full_name=full_name,
            email=email,
            phone=phone,
            role=role,
            store_id=store_id,
            is_active=True,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        action = "user_created"

    record_audit(
        action=action,
        entity_type="User",
        entity_id=user.id,
        details=f"User {user.username} role={user.role} store_id={user.store_id}",
    )
    db.session.commit()
    flash(f"User '{user.username}' saved.", "success")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/<int:user_id>/toggle", methods=["POST"])
@roles_required(ROLE_ADMIN)
def user_toggle(user_id: int):
    user = db.get_or_404(User, user_id)
    if user.id == current_user.id:
        flash("You cannot deactivate your own active Admin account.", "warning")
        return redirect(url_for("admin.users"))

    user.is_active = not user.is_active
    record_audit(
        action="user_toggled",
        entity_type="User",
        entity_id=user.id,
        details=f"{'Activated' if user.is_active else 'Deactivated'} user {user.username}",
    )
    db.session.commit()
    flash(f"User '{user.username}' {'activated' if user.is_active else 'deactivated'}.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/audit")
@roles_required(ROLE_ADMIN)
def audit():
    action_filter = (request.args.get("action") or "").strip()
    entity_filter = (request.args.get("entity_type") or "").strip()
    q = (request.args.get("q") or "").strip()

    query = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(200)
    if action_filter:
        query = query.where(AuditLog.action == action_filter)
    if entity_filter:
        query = query.where(AuditLog.entity_type == entity_filter)
    if q:
        pattern = f"%{q}%"
        query = query.where(or_(AuditLog.username.ilike(pattern), AuditLog.details.ilike(pattern)))

    logs = list(db.session.scalars(query).all())
    distinct_actions = sorted(set(db.session.scalars(select(AuditLog.action)).all()))
    distinct_entities = sorted(set(db.session.scalars(select(AuditLog.entity_type)).all()))

    return render_template(
        "admin/audit.html",
        logs=logs,
        distinct_actions=distinct_actions,
        distinct_entities=distinct_entities,
        filters={"action": action_filter, "entity_type": entity_filter, "q": q},
    )
