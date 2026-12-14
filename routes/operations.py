from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from extensions import db
from models import (
    InventoryItem,
    LowStockAlert,
    NotificationLog,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    ROLE_ADMIN,
    ROLE_MANAGER,
    Sale,
    SaleItem,
    Shipment,
    StockMovement,
    Store,
    Supplier,
)
from routes.common import enforce_store_access, parse_date, parse_decimal, parse_int, roles_required
from services import (
    InventoryServiceError,
    SNSNotificationService,
    adjust_stock,
    receive_purchase_order,
    record_audit,
    record_sale,
    stock_in,
    stock_out,
    transfer_stock,
)
from timeutils import utcnow

operations_bp = Blueprint("operations", __name__, url_prefix="/operations")


@operations_bp.route("/stock")
@login_required
def stock():
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    products = list(db.session.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name)).all())

    store_id = parse_int(request.args.get("store_id"))
    movement_type = (request.args.get("movement_type") or "").strip()
    q = (request.args.get("q") or "").strip()

    if not current_user.is_admin and current_user.store_id and store_id is None:
        store_id = current_user.store_id

    mv_query = (
        select(StockMovement)
        .join(StockMovement.product)
        .options(joinedload(StockMovement.store), joinedload(StockMovement.product), joinedload(StockMovement.user))
        .order_by(StockMovement.created_at.desc())
        .limit(100)
    )
    if store_id:
        mv_query = mv_query.where(StockMovement.store_id == store_id)
    if movement_type:
        mv_query = mv_query.where(StockMovement.movement_type == movement_type)
    if q:
        pattern = f"%{q}%"
        mv_query = mv_query.where(
            or_(Product.sku.ilike(pattern), Product.name.ilike(pattern), StockMovement.reference.ilike(pattern))
        )

    movements = list(db.session.scalars(mv_query).all())

    inv_query = (
        select(InventoryItem)
        .join(InventoryItem.product)
        .options(joinedload(InventoryItem.store), joinedload(InventoryItem.product))
        .order_by(Product.sku.asc())
    )
    if store_id:
        inv_query = inv_query.where(InventoryItem.store_id == store_id)
    inventory_items = list(db.session.scalars(inv_query).all())

    return render_template(
        "operations/stock.html",
        stores=stores,
        products=products,
        movements=movements,
        inventory_items=inventory_items,
        selected_store_id=store_id,
        selected_type=movement_type,
        q=q,
    )


@operations_bp.route("/stock/move", methods=["POST"])
@login_required
def stock_move():
    store_id = parse_int(request.form.get("store_id"))
    product_id = parse_int(request.form.get("product_id"))
    action_type = (request.form.get("action_type") or "").strip()
    quantity = parse_int(request.form.get("quantity"))
    reference = (request.form.get("reference") or "").strip()
    notes = (request.form.get("notes") or "").strip()

    if not store_id or not product_id or quantity is None:
        flash("Store, product, and quantity are required.", "danger")
        return redirect(url_for("operations.stock"))

    enforce_store_access(store_id)

    if action_type == "adjustment" and current_user.role not in {ROLE_ADMIN, ROLE_MANAGER}:
        abort(403)

    try:
        if action_type == "stock_in":
            mv = stock_in(store_id, product_id, quantity, current_user, reference=reference or "MANUAL-IN", notes=notes)
            record_audit("stock_in", "StockMovement", mv.id, f"+{quantity} units at store #{store_id}")
            flash(f"Added {quantity} units to store inventory.", "success")
        elif action_type == "stock_out":
            mv = stock_out(store_id, product_id, quantity, current_user, reference=reference or "MANUAL-OUT", notes=notes)
            record_audit("stock_out", "StockMovement", mv.id, f"-{quantity} units at store #{store_id}")
            flash(f"Deducted {quantity} units from store inventory.", "success")
        elif action_type == "adjustment":
            mv = adjust_stock(store_id, product_id, quantity, current_user, reference=reference or "STOCKTAKE", notes=notes)
            record_audit("stock_adjusted", "StockMovement", mv.id, f"Set stock count to {quantity} at store #{store_id}")
            flash(f"Inventory count adjusted to {quantity}.", "info")
        else:
            flash("Unsupported stock movement type.", "danger")
            return redirect(url_for("operations.stock"))

        db.session.commit()
    except InventoryServiceError as exc:
        db.session.rollback()
        flash(str(exc), "danger")

    return redirect(url_for("operations.stock", store_id=store_id))


@operations_bp.route("/stock/transfer", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def stock_transfer():
    source_store_id = parse_int(request.form.get("source_store_id"))
    dest_store_id = parse_int(request.form.get("dest_store_id"))
    product_id = parse_int(request.form.get("product_id"))
    quantity = parse_int(request.form.get("quantity"))
    notes = (request.form.get("notes") or "").strip()

    if not source_store_id or not dest_store_id or not product_id or quantity is None:
        flash("Source store, destination store, product, and quantity are required.", "danger")
        return redirect(url_for("operations.stock"))

    enforce_store_access(source_store_id)

    try:
        out_mv, _ = transfer_stock(source_store_id, dest_store_id, product_id, quantity, current_user, notes=notes)
        record_audit(
            "stock_transfer",
            "StockMovement",
            out_mv.id,
            f"Transferred {quantity} units from store #{source_store_id} to #{dest_store_id}",
        )
        db.session.commit()
        flash(f"Transferred {quantity} units ({out_mv.reference}).", "success")
    except InventoryServiceError as exc:
        db.session.rollback()
        flash(str(exc), "danger")

    return redirect(url_for("operations.stock", store_id=source_store_id))


@operations_bp.route("/sales")
@login_required
def sales():
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    products = list(db.session.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name)).all())

    store_id = parse_int(request.args.get("store_id"))
    if not current_user.is_admin and current_user.store_id and store_id is None:
        store_id = current_user.store_id

    sales_query = (
        select(Sale)
        .options(joinedload(Sale.store), joinedload(Sale.cashier), joinedload(Sale.items).joinedload(SaleItem.product))
        .order_by(Sale.created_at.desc())
        .limit(50)
    )
    if store_id:
        sales_query = sales_query.where(Sale.store_id == store_id)
    recent_sales = list(db.session.scalars(sales_query).unique().all())

    inv_rows = list(
        db.session.scalars(select(InventoryItem).options(joinedload(InventoryItem.product))).all()
    )
    stock_lookup = {f"{it.store_id}:{it.product_id}": it.quantity for it in inv_rows}

    return render_template(
        "operations/sales.html",
        stores=stores,
        products=products,
        recent_sales=recent_sales,
        selected_store_id=store_id,
        stock_lookup=stock_lookup,
    )


@operations_bp.route("/sales/create", methods=["POST"])
@login_required
def sale_create():
    store_id = parse_int(request.form.get("store_id"))
    customer_name = (request.form.get("customer_name") or "Walk-in Customer").strip()
    payment_method = (request.form.get("payment_method") or "Card").strip()
    notes = (request.form.get("notes") or "").strip()

    if not store_id:
        flash("Select a store before recording a sale.", "danger")
        return redirect(url_for("operations.sales"))

    enforce_store_access(store_id)

    product_ids = request.form.getlist("product_id[]")
    quantities = request.form.getlist("quantity[]")

    line_items: list[tuple[int, int]] = []
    for p_raw, q_raw in zip(product_ids, quantities):
        pid = parse_int(p_raw)
        qty = parse_int(q_raw)
        if pid and qty and qty > 0:
            line_items.append((pid, qty))

    try:
        sale = record_sale(
            store_id=store_id,
            cashier=current_user,
            line_items=line_items,
            customer_name=customer_name,
            payment_method=payment_method,
            notes=notes,
        )
        db.session.commit()
        flash(f"Sale {sale.invoice_number} recorded (${sale.total_amount:.2f}).", "success")
    except InventoryServiceError as exc:
        db.session.rollback()
        flash(str(exc), "danger")

    return redirect(url_for("operations.sales", store_id=store_id))


@operations_bp.route("/purchase-orders")
@login_required
def purchase_orders():
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    suppliers = list(db.session.scalars(select(Supplier).where(Supplier.is_active.is_(True)).order_by(Supplier.name)).all())
    products = list(db.session.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name)).all())

    status_filter = (request.args.get("status") or "").strip()
    store_id = parse_int(request.args.get("store_id"))

    if not current_user.is_admin and current_user.store_id and store_id is None:
        store_id = current_user.store_id

    query = (
        select(PurchaseOrder)
        .options(
            joinedload(PurchaseOrder.store),
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.created_by),
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.product),
            joinedload(PurchaseOrder.shipments),
        )
        .order_by(PurchaseOrder.created_at.desc())
    )
    if status_filter:
        query = query.where(PurchaseOrder.status == status_filter)
    if store_id:
        query = query.where(PurchaseOrder.store_id == store_id)

    orders = list(db.session.scalars(query).unique().all())
    return render_template(
        "operations/purchase_orders.html",
        orders=orders,
        stores=stores,
        suppliers=suppliers,
        products=products,
        selected_store_id=store_id,
        status_filter=status_filter,
    )


@operations_bp.route("/purchase-orders/create", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def po_create():
    store_id = parse_int(request.form.get("store_id"))
    supplier_id = parse_int(request.form.get("supplier_id"))
    expected_date = parse_date(request.form.get("expected_date"))
    status = (request.form.get("status") or "ordered").strip()
    notes = (request.form.get("notes") or "").strip()

    if not store_id or not supplier_id:
        flash("Destination store and supplier are required.", "danger")
        return redirect(url_for("operations.purchase_orders"))

    enforce_store_access(store_id)
    if status not in {"draft", "ordered"}:
        status = "ordered"

    product_ids = request.form.getlist("product_id[]")
    quantities = request.form.getlist("quantity[]")
    unit_costs = request.form.getlist("unit_cost[]")

    po_items: list[PurchaseOrderItem] = []
    for p_raw, q_raw, c_raw in zip(product_ids, quantities, unit_costs):
        pid = parse_int(p_raw)
        qty = parse_int(q_raw)
        if not pid or not qty or qty <= 0:
            continue
        product = db.session.get(Product, pid)
        if not product:
            continue
        cost = parse_decimal(c_raw, product.cost_price)
        if cost is None or cost < 0:
            cost = product.cost_price
        po_items.append(
            PurchaseOrderItem(product_id=product.id, quantity_ordered=qty, unit_cost=cost)
        )

    if not po_items:
        flash("Add at least one valid product line item to the purchase order.", "danger")
        return redirect(url_for("operations.purchase_orders"))

    po_number = f"PO-{utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    po = PurchaseOrder(
        po_number=po_number,
        store_id=store_id,
        supplier_id=supplier_id,
        created_by_id=current_user.id,
        status=status,
        expected_date=expected_date,
        notes=notes,
        items=po_items,
    )
    po.recalculate_total()
    db.session.add(po)
    db.session.flush()

    record_audit(
        action="po_created",
        entity_type="PurchaseOrder",
        entity_id=po.id,
        details=f"Created {po.po_number} (${po.total_cost:.2f}) for store #{store_id}",
    )
    db.session.commit()
    flash(f"Purchase order {po.po_number} created.", "success")
    return redirect(url_for("operations.purchase_orders"))


@operations_bp.route("/purchase-orders/<int:po_id>/status", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def po_update_status(po_id: int):
    po = db.get_or_404(PurchaseOrder, po_id)
    enforce_store_access(po.store_id)
    new_status = (request.form.get("status") or "").strip()

    if new_status not in {"ordered", "in_transit", "cancelled"}:
        flash("Invalid purchase order status transition.", "danger")
        return redirect(url_for("operations.purchase_orders"))

    if po.status == "received":
        flash("Received purchase orders cannot be modified.", "warning")
        return redirect(url_for("operations.purchase_orders"))

    po.status = new_status
    record_audit(
        action="po_status_updated",
        entity_type="PurchaseOrder",
        entity_id=po.id,
        details=f"Updated {po.po_number} status to {new_status}",
    )
    db.session.commit()
    flash(f"Purchase order {po.po_number} marked as {new_status.replace('_', ' ')}.", "info")
    return redirect(url_for("operations.purchase_orders"))


@operations_bp.route("/purchase-orders/<int:po_id>/receive", methods=["POST"])
@login_required
def po_receive(po_id: int):
    po = db.session.scalar(
        select(PurchaseOrder)
        .options(joinedload(PurchaseOrder.items), joinedload(PurchaseOrder.shipments))
        .where(PurchaseOrder.id == po_id)
    )
    if po is None:
        abort(404)

    enforce_store_access(po.store_id)
    try:
        receive_purchase_order(po, current_user)
        db.session.commit()
        flash(f"Purchase order {po.po_number} received into store inventory.", "success")
    except InventoryServiceError as exc:
        db.session.rollback()
        flash(str(exc), "danger")

    return redirect(url_for("operations.purchase_orders"))


@operations_bp.route("/shipments")
@login_required
def shipments():
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    open_pos = list(
        db.session.scalars(
            select(PurchaseOrder)
            .where(PurchaseOrder.status.in_(["ordered", "in_transit"]))
            .order_by(PurchaseOrder.created_at.desc())
        ).all()
    )

    status_filter = (request.args.get("status") or "").strip()
    store_id = parse_int(request.args.get("store_id"))
    if not current_user.is_admin and current_user.store_id and store_id is None:
        store_id = current_user.store_id

    query = (
        select(Shipment)
        .options(joinedload(Shipment.destination_store), joinedload(Shipment.purchase_order))
        .order_by(Shipment.shipped_at.desc())
    )
    if status_filter:
        query = query.where(Shipment.status == status_filter)
    if store_id:
        query = query.where(Shipment.destination_store_id == store_id)

    shipment_list = list(db.session.scalars(query).all())
    return render_template(
        "operations/shipments.html",
        shipments=shipment_list,
        stores=stores,
        open_pos=open_pos,
        selected_store_id=store_id,
        status_filter=status_filter,
    )


@operations_bp.route("/shipments/create", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def shipment_create():
    tracking_number = (request.form.get("tracking_number") or "").strip().upper()
    carrier = (request.form.get("carrier") or "").strip()
    po_id = parse_int(request.form.get("purchase_order_id"))
    destination_store_id = parse_int(request.form.get("destination_store_id"))
    origin_location = (request.form.get("origin_location") or "Regional Distribution Hub").strip()
    estimated_arrival = parse_date(request.form.get("estimated_arrival"))
    status = (request.form.get("status") or "dispatched").strip()
    notes = (request.form.get("notes") or "").strip()

    if not tracking_number:
        tracking_number = f"TRK-{uuid.uuid4().hex[:8].upper()}"

    if not carrier or not destination_store_id:
        flash("Carrier and destination store are required.", "danger")
        return redirect(url_for("operations.shipments"))

    enforce_store_access(destination_store_id)

    if db.session.scalar(select(Shipment).where(Shipment.tracking_number == tracking_number)):
        flash(f"Tracking number '{tracking_number}' already exists.", "danger")
        return redirect(url_for("operations.shipments"))

    shipment = Shipment(
        tracking_number=tracking_number,
        carrier=carrier,
        purchase_order_id=po_id,
        destination_store_id=destination_store_id,
        origin_location=origin_location,
        status=status if status in {"pending", "dispatched", "in_transit", "out_for_delivery", "delayed"} else "dispatched",
        estimated_arrival=estimated_arrival,
        notes=notes,
    )
    db.session.add(shipment)

    if po_id:
        po = db.session.get(PurchaseOrder, po_id)
        if po and po.status == "ordered":
            po.status = "in_transit"

    db.session.flush()
    record_audit(
        action="shipment_created",
        entity_type="Shipment",
        entity_id=shipment.id,
        details=f"Created shipment {shipment.tracking_number} via {carrier}",
    )
    db.session.commit()
    flash(f"Shipment {shipment.tracking_number} created.", "success")
    return redirect(url_for("operations.shipments"))


@operations_bp.route("/shipments/<int:shipment_id>/update", methods=["POST"])
@login_required
def shipment_update(shipment_id: int):
    shipment = db.get_or_404(Shipment, shipment_id)
    enforce_store_access(shipment.destination_store_id)

    new_status = (request.form.get("status") or "").strip()
    notes = (request.form.get("notes") or "").strip()
    valid = {"pending", "dispatched", "in_transit", "out_for_delivery", "delivered", "delayed"}
    if new_status not in valid:
        flash("Invalid shipment status.", "danger")
        return redirect(url_for("operations.shipments"))

    shipment.status = new_status
    if notes:
        shipment.notes = notes[:255]
    if new_status == "delivered" and shipment.delivered_at is None:
        shipment.delivered_at = utcnow()

    record_audit(
        action="shipment_updated",
        entity_type="Shipment",
        entity_id=shipment.id,
        details=f"Shipment {shipment.tracking_number} updated to {new_status}",
    )
    db.session.commit()
    flash(f"Shipment {shipment.tracking_number} marked as {new_status.replace('_', ' ')}.", "success")
    return redirect(url_for("operations.shipments"))


@operations_bp.route("/notifications")
@login_required
def notifications():
    alert_query = (
        select(LowStockAlert)
        .options(joinedload(LowStockAlert.store), joinedload(LowStockAlert.product))
        .order_by(LowStockAlert.created_at.desc())
    )
    if not current_user.is_admin and current_user.store_id:
        alert_query = alert_query.where(LowStockAlert.store_id == current_user.store_id)
    alerts = list(db.session.scalars(alert_query).all())

    logs = list(
        db.session.scalars(select(NotificationLog).order_by(NotificationLog.created_at.desc()).limit(40)).all()
    )
    sns_status = SNSNotificationService.get_status_summary()

    return render_template(
        "operations/notifications.html",
        alerts=alerts,
        logs=logs,
        sns_status=sns_status,
    )


@operations_bp.route("/alerts/<int:alert_id>/acknowledge", methods=["POST"])
@login_required
def alert_acknowledge(alert_id: int):
    alert = db.get_or_404(LowStockAlert, alert_id)
    enforce_store_access(alert.store_id)
    if alert.status == "open":
        alert.status = "acknowledged"
        alert.acknowledged_at = utcnow()
        record_audit("alert_acknowledged", "LowStockAlert", alert.id, f"Acknowledged alert #{alert.id}")
        db.session.commit()
        flash("Low-stock alert acknowledged.", "info")
    return redirect(url_for("operations.notifications"))


@operations_bp.route("/alerts/<int:alert_id>/resolve", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def alert_resolve(alert_id: int):
    alert = db.get_or_404(LowStockAlert, alert_id)
    enforce_store_access(alert.store_id)
    alert.status = "resolved"
    alert.resolved_at = utcnow()
    record_audit("alert_resolved", "LowStockAlert", alert.id, f"Manually resolved alert #{alert.id}")
    db.session.commit()
    flash("Alert marked as resolved.", "success")
    return redirect(url_for("operations.notifications"))


@operations_bp.route("/notifications/test", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def notification_test():
    subject = (request.form.get("subject") or "RetailPulse SNS Connectivity Test").strip()
    message = (request.form.get("message") or "Automated test alert from RetailPulse Inventory Management System.").strip()
    sms_number = (request.form.get("sms_number") or "").strip() or None

    logs = SNSNotificationService.publish_alert(subject=subject, message=message, sms_number=sms_number)
    record_audit(
        action="sns_test_sent",
        entity_type="NotificationLog",
        entity_id=logs[0].id if logs else "",
        details=f"Triggered SNS test notification ({logs[0].status if logs else 'none'})",
    )
    db.session.commit()

    if any(l.status == "failed" for l in logs):
        flash("SNS test recorded a delivery error. Check Notification Logs below for details.", "warning")
    elif any(l.status == "sent" for l in logs):
        flash("AWS SNS test notification published successfully.", "success")
    else:
        flash("SNS test logged in local simulation mode (SNS_ENABLED=false).", "info")
    return redirect(url_for("operations.notifications"))


@operations_bp.route("/notifications/subscribe", methods=["POST"])
@roles_required(ROLE_ADMIN)
def notification_subscribe():
    protocol = (request.form.get("protocol") or "email").strip()
    endpoint = (request.form.get("endpoint") or "").strip()
    ok, msg = SNSNotificationService.subscribe_endpoint(protocol, endpoint)
    record_audit(
        action="sns_subscribe",
        entity_type="NotificationLog",
        entity_id=endpoint,
        details=f"SNS subscribe ({protocol}): {endpoint} -> {'ok' if ok else 'failed'}",
    )
    db.session.commit()
    flash(msg, "success" if ok else "danger")
    return redirect(url_for("operations.notifications"))
