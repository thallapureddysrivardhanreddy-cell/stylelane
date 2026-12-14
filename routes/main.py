from __future__ import annotations

from flask import Blueprint, Response, current_app, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from database import check_database_health, get_database_backend
from extensions import db
from models import Category, Store
from routes.common import parse_date, parse_int
from services import (
    export_inventory_csv,
    export_low_stock_csv,
    export_sales_csv,
    get_dashboard_metrics,
    get_inventory_report,
    get_sales_report,
)

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("auth.login"))


@main_bp.route("/health")
def health():
    ok, detail = check_database_health()
    payload = {
        "status": "healthy" if ok else "unhealthy",
        "database": get_database_backend(current_app),
        "database_check": detail,
        "sns_enabled": bool(current_app.config.get("SNS_ENABLED", False)),
    }
    return jsonify(payload), (200 if ok else 503)


@main_bp.route("/dashboard")
@login_required
def dashboard():
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    requested_store_id = parse_int(request.args.get("store_id"))
    if not current_user.is_admin and current_user.store_id and requested_store_id is None:
        selected_store_id = current_user.store_id
    else:
        selected_store_id = requested_store_id

    metrics = get_dashboard_metrics(store_id=selected_store_id)
    return render_template(
        "dashboard/index.html",
        stores=stores,
        selected_store_id=selected_store_id,
        metrics=metrics,
    )


@main_bp.route("/reports")
@login_required
def reports():
    stores = list(db.session.scalars(select(Store).order_by(Store.code)).all())
    categories = list(db.session.scalars(select(Category).order_by(Category.name)).all())

    store_id = parse_int(request.args.get("store_id"))
    category_id = parse_int(request.args.get("category_id"))
    start_date = parse_date(request.args.get("start_date"))
    end_date = parse_date(request.args.get("end_date"))

    if not current_user.is_admin and current_user.store_id and store_id is None:
        store_id = current_user.store_id

    inv_report = get_inventory_report(store_id=store_id, category_id=category_id)
    sales_report = get_sales_report(start_date=start_date, end_date=end_date, store_id=store_id)
    low_stock_rows = [r for r in inv_report["rows"] if r["status"] in {"low_stock", "out_of_stock"}]

    return render_template(
        "reports/index.html",
        stores=stores,
        categories=categories,
        selected_store_id=store_id,
        selected_category_id=category_id,
        start_date=start_date.isoformat() if start_date else "",
        end_date=end_date.isoformat() if end_date else "",
        inv_report=inv_report,
        sales_report=sales_report,
        low_stock_rows=low_stock_rows,
    )


@main_bp.route("/reports/export/<string:report_type>")
@login_required
def export_report(report_type: str):
    store_id = parse_int(request.args.get("store_id"))
    category_id = parse_int(request.args.get("category_id"))
    start_date = parse_date(request.args.get("start_date"))
    end_date = parse_date(request.args.get("end_date"))

    if report_type == "inventory":
        csv_data = export_inventory_csv(store_id=store_id, category_id=category_id)
        filename = "inventory_valuation_report.csv"
    elif report_type == "sales":
        csv_data = export_sales_csv(start_date=start_date, end_date=end_date, store_id=store_id)
        filename = "sales_performance_report.csv"
    elif report_type == "low_stock":
        csv_data = export_low_stock_csv(store_id=store_id)
        filename = "low_stock_reorder_report.csv"
    else:
        return redirect(url_for("main.reports"))

    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
