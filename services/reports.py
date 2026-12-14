from __future__ import annotations

import csv
import io
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from extensions import db
from models import (
    Category,
    InventoryItem,
    LowStockAlert,
    Product,
    PurchaseOrder,
    Sale,
    SaleItem,
    Shipment,
    StockMovement,
    Store,
)
from timeutils import ensure_utc, utcnow


def get_dashboard_metrics(store_id: int | None = None) -> dict[str, Any]:
    """Build KPI cards, chart series, and operational feeds for the main dashboard."""
    now = utcnow()
    seven_days_ago = now - timedelta(days=6)
    thirty_days_ago = now - timedelta(days=30)

    inv_query = select(InventoryItem).options(
        joinedload(InventoryItem.product).joinedload(Product.category),
        joinedload(InventoryItem.store),
    )
    if store_id:
        inv_query = inv_query.where(InventoryItem.store_id == store_id)
    inventory_rows = list(db.session.scalars(inv_query).all())

    total_products = db.session.query(Product).filter(Product.is_active.is_(True)).count()
    total_units = sum(item.quantity for item in inventory_rows)
    stock_cost_value = sum(Decimal(item.quantity) * item.product.cost_price for item in inventory_rows)
    stock_retail_value = sum(Decimal(item.quantity) * item.product.selling_price for item in inventory_rows)
    low_stock_items = [item for item in inventory_rows if 0 < item.quantity <= item.reorder_level]
    out_of_stock_items = [item for item in inventory_rows if item.quantity <= 0]

    # Open alerts count
    alert_query = select(LowStockAlert).options(
        joinedload(LowStockAlert.product),
        joinedload(LowStockAlert.store),
    ).where(LowStockAlert.status.in_(["open", "acknowledged"]))
    if store_id:
        alert_query = alert_query.where(LowStockAlert.store_id == store_id)
    open_alerts = list(db.session.scalars(alert_query.order_by(LowStockAlert.created_at.desc())).all())

    # Pending POs & active shipments
    po_query = select(PurchaseOrder).where(PurchaseOrder.status.in_(["draft", "ordered", "in_transit"]))
    if store_id:
        po_query = po_query.where(PurchaseOrder.store_id == store_id)
    pending_pos = len(list(db.session.scalars(po_query).all()))

    ship_query = select(Shipment).where(Shipment.status.in_(["pending", "dispatched", "in_transit", "out_for_delivery", "delayed"]))
    if store_id:
        ship_query = ship_query.where(Shipment.destination_store_id == store_id)
    active_shipments = len(list(db.session.scalars(ship_query).all()))

    # Sales 30d + 7-day trend
    sales_query = select(Sale).where(Sale.created_at >= thirty_days_ago)
    if store_id:
        sales_query = sales_query.where(Sale.store_id == store_id)
    recent_sales = list(db.session.scalars(sales_query).all())
    revenue_30d = sum((s.total_amount for s in recent_sales), Decimal("0.00"))
    profit_30d = sum((s.gross_profit for s in recent_sales), Decimal("0.00"))

    # 7-day daily sales & movement chart
    day_labels: list[str] = []
    sales_by_day: dict[str, float] = {}
    stock_in_by_day: dict[str, int] = {}
    stock_out_by_day: dict[str, int] = {}

    for offset in range(6, -1, -1):
        d = (now - timedelta(days=offset)).date()
        key = d.isoformat()
        day_labels.append(d.strftime("%b %d"))
        sales_by_day[key] = 0.0
        stock_in_by_day[key] = 0
        stock_out_by_day[key] = 0

    for sale in recent_sales:
        dt = ensure_utc(sale.created_at)
        if dt and dt >= seven_days_ago.replace(hour=0, minute=0, second=0, microsecond=0):
            key = dt.date().isoformat()
            if key in sales_by_day:
                sales_by_day[key] += float(sale.total_amount)

    move_query = select(StockMovement).where(StockMovement.created_at >= seven_days_ago.replace(hour=0, minute=0, second=0, microsecond=0))
    if store_id:
        move_query = move_query.where(StockMovement.store_id == store_id)
    recent_movements_7d = list(db.session.scalars(move_query).all())
    for mv in recent_movements_7d:
        dt = ensure_utc(mv.created_at)
        if dt:
            key = dt.date().isoformat()
            if key in stock_in_by_day:
                if mv.quantity_delta > 0:
                    stock_in_by_day[key] += mv.quantity_delta
                elif mv.quantity_delta < 0:
                    stock_out_by_day[key] += abs(mv.quantity_delta)

    ordered_keys = [(now - timedelta(days=offset)).date().isoformat() for offset in range(6, -1, -1)]

    # Category valuation breakdown
    category_totals: dict[str, float] = {}
    for item in inventory_rows:
        cat_name = item.product.category.name if item.product and item.product.category else "Uncategorized"
        category_totals[cat_name] = category_totals.get(cat_name, 0.0) + float(
            Decimal(item.quantity) * item.product.selling_price
        )

    # Recent movements feed
    latest_mv_query = (
        select(StockMovement)
        .options(joinedload(StockMovement.product), joinedload(StockMovement.store), joinedload(StockMovement.user))
        .order_by(StockMovement.created_at.desc())
        .limit(8)
    )
    if store_id:
        latest_mv_query = latest_mv_query.where(StockMovement.store_id == store_id)
    latest_movements = list(db.session.scalars(latest_mv_query).all())

    return {
        "kpis": {
            "total_products": total_products,
            "total_units": total_units,
            "stock_cost_value": float(stock_cost_value),
            "stock_retail_value": float(stock_retail_value),
            "low_stock_count": len(low_stock_items),
            "out_of_stock_count": len(out_of_stock_items),
            "open_alerts_count": len(open_alerts),
            "pending_pos": pending_pos,
            "active_shipments": active_shipments,
            "revenue_30d": float(revenue_30d),
            "profit_30d": float(profit_30d),
        },
        "charts": {
            "day_labels": day_labels,
            "sales_series": [round(sales_by_day[k], 2) for k in ordered_keys],
            "stock_in_series": [stock_in_by_day[k] for k in ordered_keys],
            "stock_out_series": [stock_out_by_day[k] for k in ordered_keys],
            "category_labels": list(category_totals.keys()),
            "category_values": [round(v, 2) for v in category_totals.values()],
        },
        "open_alerts": open_alerts[:6],
        "latest_movements": latest_movements,
    }


def get_inventory_report(store_id: int | None = None, category_id: int | None = None) -> dict[str, Any]:
    """Generate store-level and category-level inventory valuation report."""
    query = (
        select(InventoryItem)
        .join(InventoryItem.product)
        .join(InventoryItem.store)
        .options(
            joinedload(InventoryItem.product).joinedload(Product.category),
            joinedload(InventoryItem.product).joinedload(Product.supplier),
            joinedload(InventoryItem.store),
        )
        .order_by(Store.code.asc(), Product.sku.asc())
    )
    if store_id:
        query = query.where(InventoryItem.store_id == store_id)
    if category_id:
        query = query.where(Product.category_id == category_id)

    items = list(db.session.scalars(query).all())
    rows = []
    total_units = 0
    total_cost = Decimal("0.00")
    total_retail = Decimal("0.00")
    low_stock_count = 0
    out_of_stock_count = 0

    for item in items:
        cost_val = Decimal(item.quantity) * item.product.cost_price
        retail_val = Decimal(item.quantity) * item.product.selling_price
        total_units += item.quantity
        total_cost += cost_val
        total_retail += retail_val
        if item.quantity <= 0:
            out_of_stock_count += 1
        elif item.quantity <= item.reorder_level:
            low_stock_count += 1

        rows.append(
            {
                "store_code": item.store.code,
                "store_name": item.store.name,
                "sku": item.product.sku,
                "product_name": item.product.name,
                "category": item.product.category.name if item.product.category else "-",
                "supplier": item.product.supplier.name if item.product.supplier else "-",
                "quantity": item.quantity,
                "reorder_level": item.reorder_level,
                "status": item.stock_status,
                "cost_price": float(item.product.cost_price),
                "selling_price": float(item.product.selling_price),
                "cost_value": float(cost_val),
                "retail_value": float(retail_val),
            }
        )

    return {
        "rows": rows,
        "summary": {
            "sku_store_rows": len(rows),
            "total_units": total_units,
            "total_cost": float(total_cost),
            "total_retail": float(total_retail),
            "potential_profit": float(total_retail - total_cost),
            "low_stock_count": low_stock_count,
            "out_of_stock_count": out_of_stock_count,
        },
    }


def get_sales_report(
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
) -> dict[str, Any]:
    """Generate sales performance, gross margin, and top-SKU breakdown."""
    query = (
        select(Sale)
        .options(joinedload(Sale.store), joinedload(Sale.cashier), joinedload(Sale.items).joinedload(SaleItem.product))
        .order_by(Sale.created_at.desc())
    )
    if store_id:
        query = query.where(Sale.store_id == store_id)
    if start_date:
        start_dt = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
        query = query.where(Sale.created_at >= start_dt)
    if end_date:
        end_dt = datetime.combine(end_date, time.max, tzinfo=timezone.utc)
        query = query.where(Sale.created_at <= end_dt)

    sales = list(db.session.scalars(query).unique().all())
    total_revenue = sum((s.total_amount for s in sales), Decimal("0.00"))
    total_cost = sum((s.total_cost for s in sales), Decimal("0.00"))
    total_profit = total_revenue - total_cost
    margin_pct = float((total_profit / total_revenue * Decimal("100")) if total_revenue > 0 else 0)

    units_sold = 0
    product_perf: dict[str, dict[str, Any]] = {}
    payment_totals: dict[str, float] = {}

    for sale in sales:
        payment_totals[sale.payment_method] = payment_totals.get(sale.payment_method, 0.0) + float(sale.total_amount)
        for line in sale.items:
            units_sold += line.quantity
            sku = line.product.sku if line.product else str(line.product_id)
            if sku not in product_perf:
                product_perf[sku] = {
                    "sku": sku,
                    "name": line.product.name if line.product else "Unknown",
                    "units": 0,
                    "revenue": 0.0,
                    "profit": 0.0,
                }
            line_rev = float(line.unit_price * line.quantity)
            line_prof = float((line.unit_price - line.unit_cost) * line.quantity)
            product_perf[sku]["units"] += line.quantity
            product_perf[sku]["revenue"] += line_rev
            product_perf[sku]["profit"] += line_prof

    top_products = sorted(product_perf.values(), key=lambda x: x["revenue"], reverse=True)[:10]

    return {
        "sales": sales,
        "summary": {
            "order_count": len(sales),
            "units_sold": units_sold,
            "total_revenue": float(total_revenue),
            "total_cost": float(total_cost),
            "total_profit": float(total_profit),
            "margin_pct": round(margin_pct, 1),
        },
        "top_products": top_products,
        "payment_totals": payment_totals,
    }


def export_inventory_csv(store_id: int | None = None, category_id: int | None = None) -> str:
    """Serialize inventory valuation report to CSV."""
    report = get_inventory_report(store_id=store_id, category_id=category_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Store Code",
            "Store Name",
            "SKU",
            "Product",
            "Category",
            "Supplier",
            "Quantity",
            "Reorder Level",
            "Status",
            "Cost Price",
            "Selling Price",
            "Cost Value",
            "Retail Value",
        ]
    )
    for row in report["rows"]:
        writer.writerow(
            [
                row["store_code"],
                row["store_name"],
                row["sku"],
                row["product_name"],
                row["category"],
                row["supplier"],
                row["quantity"],
                row["reorder_level"],
                row["status"],
                f"{row['cost_price']:.2f}",
                f"{row['selling_price']:.2f}",
                f"{row['cost_value']:.2f}",
                f"{row['retail_value']:.2f}",
            ]
        )
    return buf.getvalue()


def export_sales_csv(
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
) -> str:
    """Serialize sales report to CSV."""
    report = get_sales_report(start_date=start_date, end_date=end_date, store_id=store_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Invoice", "Date (UTC)", "Store", "Customer", "Payment Method", "Items", "Total Amount", "Gross Profit"])
    for sale in report["sales"]:
        dt = ensure_utc(sale.created_at)
        writer.writerow(
            [
                sale.invoice_number,
                dt.strftime("%Y-%m-%d %H:%M") if dt else "",
                f"{sale.store.code} - {sale.store.name}",
                sale.customer_name,
                sale.payment_method,
                sum(i.quantity for i in sale.items),
                f"{float(sale.total_amount):.2f}",
                f"{float(sale.gross_profit):.2f}",
            ]
        )
    return buf.getvalue()


def export_low_stock_csv(store_id: int | None = None) -> str:
    """Serialize low-stock and out-of-stock replenishment list to CSV."""
    report = get_inventory_report(store_id=store_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Store Code", "Store Name", "SKU", "Product", "Supplier", "Current Qty", "Reorder Level", "Status"])
    for row in report["rows"]:
        if row["status"] in {"low_stock", "out_of_stock"}:
            writer.writerow(
                [
                    row["store_code"],
                    row["store_name"],
                    row["sku"],
                    row["product_name"],
                    row["supplier"],
                    row["quantity"],
                    row["reorder_level"],
                    row["status"],
                ]
            )
    return buf.getvalue()
