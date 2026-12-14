from __future__ import annotations

from decimal import Decimal
import uuid

from sqlalchemy import select

from extensions import db
from models import (
    InventoryItem,
    LowStockAlert,
    Product,
    PurchaseOrder,
    Sale,
    SaleItem,
    Shipment,
    StockMovement,
    Store,
    User,
)
from services.audit import record_audit
from services.notifications import SNSNotificationService
from timeutils import utcnow


class InventoryServiceError(ValueError):
    """Domain validation error for inventory and fulfillment operations."""


def get_or_create_inventory_item(
    store_id: int,
    product_id: int,
    default_reorder_level: int | None = None,
) -> InventoryItem:
    """Fetch store/product inventory row or initialize it at quantity 0."""
    item = db.session.scalar(
        select(InventoryItem).where(
            InventoryItem.store_id == store_id,
            InventoryItem.product_id == product_id,
        )
    )
    if item is not None:
        return item

    product = db.session.get(Product, product_id)
    if product is None:
        raise InventoryServiceError("Selected product does not exist.")
    store = db.session.get(Store, store_id)
    if store is None:
        raise InventoryServiceError("Selected store does not exist.")

    reorder = default_reorder_level if default_reorder_level is not None else product.default_reorder_level
    item = InventoryItem(
        store_id=store_id,
        product_id=product_id,
        quantity=0,
        reorder_level=max(0, int(reorder)),
    )
    db.session.add(item)
    db.session.flush()
    return item


def sync_low_stock_alert(item: InventoryItem, trigger_sns: bool = True) -> LowStockAlert | None:
    """Create, update, or auto-resolve low-stock alerts when stock crosses threshold."""
    active_alert = db.session.scalar(
        select(LowStockAlert).where(
            LowStockAlert.store_id == item.store_id,
            LowStockAlert.product_id == item.product_id,
            LowStockAlert.status.in_(["open", "acknowledged"]),
        )
    )

    if item.quantity <= item.reorder_level:
        if active_alert is None:
            active_alert = LowStockAlert(
                store_id=item.store_id,
                product_id=item.product_id,
                current_quantity=item.quantity,
                reorder_level=item.reorder_level,
                status="open",
                sns_notified=False,
            )
            db.session.add(active_alert)
            if trigger_sns:
                store = db.session.get(Store, item.store_id)
                product = db.session.get(Product, item.product_id)
                if store and product:
                    logs = SNSNotificationService.send_low_stock_alert(
                        store=store,
                        product=product,
                        current_quantity=item.quantity,
                        reorder_level=item.reorder_level,
                    )
                    active_alert.sns_notified = any(l.status in {"sent", "simulated"} for l in logs)
        else:
            active_alert.current_quantity = item.quantity
            active_alert.reorder_level = item.reorder_level
        return active_alert

    if active_alert is not None:
        active_alert.current_quantity = item.quantity
        active_alert.status = "resolved"
        active_alert.resolved_at = utcnow()
    return None


def stock_in(
    store_id: int,
    product_id: int,
    quantity: int,
    user: User,
    movement_type: str = "stock_in",
    reference: str = "",
    notes: str = "",
    trigger_sns: bool = True,
) -> StockMovement:
    """Increase inventory for a product at a store and log movement."""
    if quantity <= 0:
        raise InventoryServiceError("Quantity must be greater than zero.")

    item = get_or_create_inventory_item(store_id, product_id)
    item.quantity += quantity
    item.updated_at = utcnow()

    movement = StockMovement(
        store_id=store_id,
        product_id=product_id,
        user_id=user.id if user else None,
        movement_type=movement_type,
        quantity_delta=quantity,
        quantity_after=item.quantity,
        reference=reference[:80],
        notes=notes[:255],
    )
    db.session.add(movement)
    sync_low_stock_alert(item, trigger_sns=trigger_sns)
    return movement


def stock_out(
    store_id: int,
    product_id: int,
    quantity: int,
    user: User,
    movement_type: str = "stock_out",
    reference: str = "",
    notes: str = "",
    trigger_sns: bool = True,
) -> StockMovement:
    """Decrease inventory for a product at a store while preventing negative stock."""
    if quantity <= 0:
        raise InventoryServiceError("Quantity must be greater than zero.")

    item = get_or_create_inventory_item(store_id, product_id)
    if item.quantity < quantity:
        product = db.session.get(Product, product_id)
        sku = product.sku if product else str(product_id)
        raise InventoryServiceError(
            f"Insufficient stock for {sku}: available {item.quantity}, requested {quantity}."
        )

    item.quantity -= quantity
    item.updated_at = utcnow()

    movement = StockMovement(
        store_id=store_id,
        product_id=product_id,
        user_id=user.id if user else None,
        movement_type=movement_type,
        quantity_delta=-quantity,
        quantity_after=item.quantity,
        reference=reference[:80],
        notes=notes[:255],
    )
    db.session.add(movement)
    sync_low_stock_alert(item, trigger_sns=trigger_sns)
    return movement


def adjust_stock(
    store_id: int,
    product_id: int,
    new_quantity: int,
    user: User,
    reference: str = "STOCKTAKE",
    notes: str = "",
) -> StockMovement:
    """Set physical inventory count during a stocktake or cycle count."""
    if new_quantity < 0:
        raise InventoryServiceError("Stock quantity cannot be negative.")

    item = get_or_create_inventory_item(store_id, product_id)
    delta = new_quantity - item.quantity
    item.quantity = new_quantity
    item.updated_at = utcnow()

    movement = StockMovement(
        store_id=store_id,
        product_id=product_id,
        user_id=user.id if user else None,
        movement_type="adjustment",
        quantity_delta=delta,
        quantity_after=item.quantity,
        reference=reference[:80],
        notes=notes[:255] or "Physical stock adjustment",
    )
    db.session.add(movement)
    sync_low_stock_alert(item, trigger_sns=True)
    return movement


def transfer_stock(
    source_store_id: int,
    dest_store_id: int,
    product_id: int,
    quantity: int,
    user: User,
    notes: str = "",
) -> tuple[StockMovement, StockMovement]:
    """Transfer stock atomically between two stores."""
    if source_store_id == dest_store_id:
        raise InventoryServiceError("Source and destination stores must be different.")
    if quantity <= 0:
        raise InventoryServiceError("Transfer quantity must be greater than zero.")

    ref = f"TRF-{uuid.uuid4().hex[:8].upper()}"
    out_move = stock_out(
        store_id=source_store_id,
        product_id=product_id,
        quantity=quantity,
        user=user,
        movement_type="transfer_out",
        reference=ref,
        notes=notes or f"Transfer to store #{dest_store_id}",
    )
    in_move = stock_in(
        store_id=dest_store_id,
        product_id=product_id,
        quantity=quantity,
        user=user,
        movement_type="transfer_in",
        reference=ref,
        notes=notes or f"Transfer from store #{source_store_id}",
    )
    return out_move, in_move


def receive_purchase_order(po: PurchaseOrder, user: User, notes: str = "") -> None:
    """Receive all items of a purchase order into store inventory and update shipment status."""
    if po.status == "received":
        raise InventoryServiceError(f"Purchase order {po.po_number} has already been received.")
    if po.status == "cancelled":
        raise InventoryServiceError(f"Cancelled purchase order {po.po_number} cannot be received.")
    if not po.items:
        raise InventoryServiceError(f"Purchase order {po.po_number} has no line items.")

    for line in po.items:
        qty_to_receive = line.quantity_ordered - line.quantity_received
        if qty_to_receive <= 0:
            continue
        stock_in(
            store_id=po.store_id,
            product_id=line.product_id,
            quantity=qty_to_receive,
            user=user,
            movement_type="stock_in",
            reference=po.po_number,
            notes=notes or f"Received via {po.po_number}",
        )
        line.quantity_received = line.quantity_ordered

    po.status = "received"
    po.received_at = utcnow()

    for shipment in po.shipments:
        if shipment.status != "delivered":
            shipment.status = "delivered"
            shipment.delivered_at = utcnow()

    record_audit(
        action="po_received",
        entity_type="PurchaseOrder",
        entity_id=po.id,
        details=f"Received {po.po_number} into store #{po.store_id}",
        user=user,
    )


def record_sale(
    store_id: int,
    cashier: User,
    line_items: list[tuple[int, int]],
    customer_name: str = "Walk-in Customer",
    payment_method: str = "Card",
    notes: str = "",
) -> Sale:
    """Record a multi-line retail sale, deduct inventory, and trigger low-stock checks."""
    if not line_items:
        raise InventoryServiceError("Add at least one product to record a sale.")

    store = db.session.get(Store, store_id)
    if store is None:
        raise InventoryServiceError("Selected store does not exist.")

    # Aggregate quantities per product to validate cumulative stock accurately
    aggregated: dict[int, int] = {}
    for product_id, qty in line_items:
        if qty <= 0:
            raise InventoryServiceError("Sale line quantity must be greater than zero.")
        aggregated[product_id] = aggregated.get(product_id, 0) + qty

    invoice_num = f"INV-{utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    sale = Sale(
        invoice_number=invoice_num,
        store_id=store_id,
        cashier_id=cashier.id if cashier else None,
        customer_name=(customer_name or "Walk-in Customer").strip()[:120],
        payment_method=(payment_method or "Card").strip()[:32],
        notes=(notes or "").strip()[:255],
    )
    db.session.add(sale)
    db.session.flush()

    total_amount = Decimal("0.00")
    total_cost = Decimal("0.00")

    for product_id, qty in aggregated.items():
        product = db.session.get(Product, product_id)
        if product is None or not product.is_active:
            raise InventoryServiceError(f"Product #{product_id} is unavailable.")

        stock_out(
            store_id=store_id,
            product_id=product_id,
            quantity=qty,
            user=cashier,
            movement_type="sale",
            reference=invoice_num,
            notes=f"Sale to {sale.customer_name}",
        )
        sale.items.append(
            SaleItem(
                product_id=product.id,
                quantity=qty,
                unit_price=product.selling_price,
                unit_cost=product.cost_price,
            )
        )
        total_amount += product.selling_price * qty
        total_cost += product.cost_price * qty

    sale.total_amount = total_amount
    sale.total_cost = total_cost

    record_audit(
        action="sale_recorded",
        entity_type="Sale",
        entity_id=sale.id,
        details=f"Recorded sale {invoice_num} at {store.code} total=${total_amount:.2f}",
        user=cashier,
    )
    return sale
