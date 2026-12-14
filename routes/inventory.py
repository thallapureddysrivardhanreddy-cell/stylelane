from __future__ import annotations

from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from extensions import db
from models import (
    Category,
    InventoryItem,
    Product,
    PurchaseOrderItem,
    ROLE_ADMIN,
    ROLE_MANAGER,
    SaleItem,
    Store,
    Supplier,
)
from routes.common import enforce_store_access, parse_decimal, parse_int, roles_required
from services import get_or_create_inventory_item, record_audit, stock_in, sync_low_stock_alert

inventory_bp = Blueprint("inventory", __name__, url_prefix="/inventory")


@inventory_bp.route("/products")
@login_required
def products():
    q = (request.args.get("q") or "").strip()
    category_id = parse_int(request.args.get("category_id"))
    supplier_id = parse_int(request.args.get("supplier_id"))
    store_id = parse_int(request.args.get("store_id"))
    stock_filter = (request.args.get("stock_status") or "").strip()

    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())
    categories = list(db.session.scalars(select(Category).order_by(Category.name)).all())
    suppliers = list(db.session.scalars(select(Supplier).where(Supplier.is_active.is_(True)).order_by(Supplier.name)).all())

    query = (
        select(Product)
        .options(
            joinedload(Product.category),
            joinedload(Product.supplier),
            joinedload(Product.inventory_items).joinedload(InventoryItem.store),
        )
        .order_by(Product.name.asc())
    )
    if q:
        pattern = f"%{q}%"
        query = query.where(or_(Product.sku.ilike(pattern), Product.name.ilike(pattern), Product.barcode.ilike(pattern)))
    if category_id:
        query = query.where(Product.category_id == category_id)
    if supplier_id:
        query = query.where(Product.supplier_id == supplier_id)

    product_list = list(db.session.scalars(query).unique().all())

    rows = []
    for prod in product_list:
        scoped_items = [
            it for it in prod.inventory_items if (store_id is None or it.store_id == store_id)
        ]
        total_qty = sum(it.quantity for it in scoped_items)
        min_reorder = (
            min((it.reorder_level for it in scoped_items), default=prod.default_reorder_level)
        )
        if total_qty <= 0:
            status = "out_of_stock"
        elif any(it.quantity <= it.reorder_level for it in scoped_items) or total_qty <= min_reorder:
            status = "low_stock"
        else:
            status = "in_stock"

        if stock_filter and status != stock_filter:
            continue

        rows.append(
            {
                "product": prod,
                "total_qty": total_qty,
                "status": status,
                "store_items": sorted(scoped_items, key=lambda x: x.store.code if x.store else ""),
            }
        )

    return render_template(
        "inventory/products.html",
        rows=rows,
        stores=stores,
        categories=categories,
        suppliers=suppliers,
        filters={
            "q": q,
            "category_id": category_id,
            "supplier_id": supplier_id,
            "store_id": store_id,
            "stock_status": stock_filter,
        },
    )


@inventory_bp.route("/products/new", methods=["GET", "POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def product_create():
    categories = list(db.session.scalars(select(Category).order_by(Category.name)).all())
    suppliers = list(db.session.scalars(select(Supplier).where(Supplier.is_active.is_(True)).order_by(Supplier.name)).all())
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())

    if request.method == "POST":
        sku = (request.form.get("sku") or "").strip().upper()
        barcode = (request.form.get("barcode") or "").strip()
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()
        category_id = parse_int(request.form.get("category_id"))
        supplier_id = parse_int(request.form.get("supplier_id"))
        cost_price = parse_decimal(request.form.get("cost_price"), Decimal("0.00"))
        selling_price = parse_decimal(request.form.get("selling_price"), Decimal("0.00"))
        unit = (request.form.get("unit") or "pcs").strip()[:24]
        reorder_level = parse_int(request.form.get("default_reorder_level"), 10)
        initial_store_id = parse_int(request.form.get("initial_store_id"))
        initial_qty = parse_int(request.form.get("initial_qty"), 0)

        if not sku or not name or not category_id:
            flash("SKU, Product Name, and Category are required.", "danger")
            return render_template(
                "inventory/product_form.html",
                product=None,
                categories=categories,
                suppliers=suppliers,
                stores=stores,
            )

        if cost_price is None or selling_price is None or cost_price < 0 or selling_price < 0:
            flash("Cost price and selling price must be valid non-negative numbers.", "danger")
            return render_template(
                "inventory/product_form.html",
                product=None,
                categories=categories,
                suppliers=suppliers,
                stores=stores,
            )

        if db.session.scalar(select(Product).where(Product.sku == sku)):
            flash(f"A product with SKU '{sku}' already exists.", "danger")
            return render_template(
                "inventory/product_form.html",
                product=None,
                categories=categories,
                suppliers=suppliers,
                stores=stores,
            )

        product = Product(
            sku=sku,
            barcode=barcode,
            name=name,
            description=description,
            category_id=category_id,
            supplier_id=supplier_id,
            cost_price=cost_price,
            selling_price=selling_price,
            unit=unit or "pcs",
            default_reorder_level=max(0, reorder_level or 0),
            is_active=True,
        )
        db.session.add(product)
        db.session.flush()

        # Initialize inventory row across active stores
        for st in stores:
            item = get_or_create_inventory_item(st.id, product.id, product.default_reorder_level)
            if initial_store_id == st.id and initial_qty and initial_qty > 0:
                enforce_store_access(st.id)
                stock_in(
                    store_id=st.id,
                    product_id=product.id,
                    quantity=initial_qty,
                    user=current_user,
                    reference="INIT-STOCK",
                    notes=f"Initial stock on product creation ({product.sku})",
                    trigger_sns=False,
                )
            else:
                sync_low_stock_alert(item, trigger_sns=False)

        record_audit(
            action="product_created",
            entity_type="Product",
            entity_id=product.id,
            details=f"Created product {product.sku} ({product.name})",
        )
        db.session.commit()
        flash(f"Product {product.sku} created successfully.", "success")
        return redirect(url_for("inventory.products"))

    return render_template(
        "inventory/product_form.html",
        product=None,
        categories=categories,
        suppliers=suppliers,
        stores=stores,
    )


@inventory_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def product_edit(product_id: int):
    product = db.get_or_404(Product, product_id)
    categories = list(db.session.scalars(select(Category).order_by(Category.name)).all())
    suppliers = list(db.session.scalars(select(Supplier).order_by(Supplier.name)).all())
    stores = list(db.session.scalars(select(Store).where(Store.is_active.is_(True)).order_by(Store.code)).all())

    if request.method == "POST":
        sku = (request.form.get("sku") or "").strip().upper()
        name = (request.form.get("name") or "").strip()
        category_id = parse_int(request.form.get("category_id"))
        cost_price = parse_decimal(request.form.get("cost_price"), Decimal("0.00"))
        selling_price = parse_decimal(request.form.get("selling_price"), Decimal("0.00"))

        if not sku or not name or not category_id:
            flash("SKU, Product Name, and Category are required.", "danger")
            return redirect(url_for("inventory.product_edit", product_id=product.id))

        duplicate = db.session.scalar(select(Product).where(Product.sku == sku, Product.id != product.id))
        if duplicate:
            flash(f"SKU '{sku}' is already assigned to another product.", "danger")
            return redirect(url_for("inventory.product_edit", product_id=product.id))

        if cost_price is None or selling_price is None or cost_price < 0 or selling_price < 0:
            flash("Prices must be valid non-negative numbers.", "danger")
            return redirect(url_for("inventory.product_edit", product_id=product.id))

        product.sku = sku
        product.barcode = (request.form.get("barcode") or "").strip()
        product.name = name
        product.description = (request.form.get("description") or "").strip()
        product.category_id = category_id
        product.supplier_id = parse_int(request.form.get("supplier_id"))
        product.cost_price = cost_price
        product.selling_price = selling_price
        product.unit = (request.form.get("unit") or "pcs").strip()[:24]
        product.default_reorder_level = max(0, parse_int(request.form.get("default_reorder_level"), 10) or 0)

        # Update per-store reorder thresholds & aisle bins where permitted
        for st in stores:
            reorder_raw = request.form.get(f"reorder_store_{st.id}")
            bin_raw = request.form.get(f"bin_store_{st.id}")
            if reorder_raw is not None or bin_raw is not None:
                if current_user.can_access_store(st.id):
                    item = get_or_create_inventory_item(st.id, product.id, product.default_reorder_level)
                    if reorder_raw is not None:
                        parsed_r = parse_int(reorder_raw, item.reorder_level)
                        if parsed_r is not None and parsed_r >= 0:
                            item.reorder_level = parsed_r
                    if bin_raw is not None and bin_raw.strip():
                        item.aisle_bin = bin_raw.strip()[:40]
                    sync_low_stock_alert(item, trigger_sns=True)

        record_audit(
            action="product_updated",
            entity_type="Product",
            entity_id=product.id,
            details=f"Updated product {product.sku} ({product.name})",
        )
        db.session.commit()
        flash(f"Product {product.sku} updated.", "success")
        return redirect(url_for("inventory.products"))

    store_items = {it.store_id: it for it in product.inventory_items}
    return render_template(
        "inventory/product_form.html",
        product=product,
        categories=categories,
        suppliers=suppliers,
        stores=stores,
        store_items=store_items,
    )


@inventory_bp.route("/products/<int:product_id>/toggle", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def product_toggle(product_id: int):
    product = db.get_or_404(Product, product_id)
    product.is_active = not product.is_active
    record_audit(
        action="product_toggled",
        entity_type="Product",
        entity_id=product.id,
        details=f"{'Activated' if product.is_active else 'Archived'} product {product.sku}",
    )
    db.session.commit()
    flash(f"Product {product.sku} {'activated' if product.is_active else 'archived'}.", "info")
    return redirect(url_for("inventory.products"))


@inventory_bp.route("/products/<int:product_id>/delete", methods=["POST"])
@roles_required(ROLE_ADMIN)
def product_delete(product_id: int):
    product = db.get_or_404(Product, product_id)
    has_po = db.session.scalar(select(PurchaseOrderItem.id).where(PurchaseOrderItem.product_id == product.id).limit(1))
    has_sale = db.session.scalar(select(SaleItem.id).where(SaleItem.product_id == product.id).limit(1))
    if has_po or has_sale:
        flash(
            f"Cannot delete {product.sku} because it has purchase order or sales history. Archive it instead.",
            "warning",
        )
        return redirect(url_for("inventory.products"))

    sku = product.sku
    db.session.delete(product)
    record_audit(
        action="product_deleted",
        entity_type="Product",
        entity_id=product_id,
        details=f"Deleted product {sku}",
    )
    db.session.commit()
    flash(f"Product {sku} deleted.", "success")
    return redirect(url_for("inventory.products"))


@inventory_bp.route("/catalogs")
@login_required
def catalogs():
    categories = list(db.session.scalars(select(Category).order_by(Category.name)).all())
    suppliers = list(db.session.scalars(select(Supplier).order_by(Supplier.name)).all())
    return render_template("inventory/catalogs.html", categories=categories, suppliers=suppliers)


@inventory_bp.route("/categories/save", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def category_save():
    cat_id = parse_int(request.form.get("category_id"))
    name = (request.form.get("name") or "").strip()
    code = (request.form.get("code") or "").strip().upper()
    description = (request.form.get("description") or "").strip()

    if not name or not code:
        flash("Category name and code are required.", "danger")
        return redirect(url_for("inventory.catalogs"))

    if cat_id:
        cat = db.get_or_404(Category, cat_id)
        conflict = db.session.scalar(
            select(Category).where(or_(Category.name == name, Category.code == code), Category.id != cat.id)
        )
        if conflict:
            flash("Another category already uses that name or code.", "danger")
            return redirect(url_for("inventory.catalogs"))
        cat.name = name
        cat.code = code
        cat.description = description
        action = "category_updated"
    else:
        conflict = db.session.scalar(select(Category).where(or_(Category.name == name, Category.code == code)))
        if conflict:
            flash("Category name or code already exists.", "danger")
            return redirect(url_for("inventory.catalogs"))
        cat = Category(name=name, code=code, description=description)
        db.session.add(cat)
        db.session.flush()
        action = "category_created"

    record_audit(action=action, entity_type="Category", entity_id=cat.id, details=f"Category {cat.name} ({cat.code})")
    db.session.commit()
    flash(f"Category '{cat.name}' saved.", "success")
    return redirect(url_for("inventory.catalogs"))


@inventory_bp.route("/categories/<int:category_id>/delete", methods=["POST"])
@roles_required(ROLE_ADMIN)
def category_delete(category_id: int):
    cat = db.get_or_404(Category, category_id)
    if cat.products:
        flash(f"Cannot delete category '{cat.name}' while products are assigned to it.", "warning")
        return redirect(url_for("inventory.catalogs"))

    name = cat.name
    db.session.delete(cat)
    record_audit(action="category_deleted", entity_type="Category", entity_id=category_id, details=f"Deleted category {name}")
    db.session.commit()
    flash(f"Category '{name}' deleted.", "success")
    return redirect(url_for("inventory.catalogs"))


@inventory_bp.route("/suppliers/save", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def supplier_save():
    sup_id = parse_int(request.form.get("supplier_id"))
    name = (request.form.get("name") or "").strip()
    contact_name = (request.form.get("contact_name") or "").strip()
    email = (request.form.get("email") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    address = (request.form.get("address") or "").strip()
    lead_time = max(1, parse_int(request.form.get("lead_time_days"), 5) or 5)

    if not name:
        flash("Supplier name is required.", "danger")
        return redirect(url_for("inventory.catalogs"))

    if sup_id:
        sup = db.get_or_404(Supplier, sup_id)
        conflict = db.session.scalar(select(Supplier).where(Supplier.name == name, Supplier.id != sup.id))
        if conflict:
            flash("Another supplier already has that name.", "danger")
            return redirect(url_for("inventory.catalogs"))
        sup.name = name
        sup.contact_name = contact_name
        sup.email = email
        sup.phone = phone
        sup.address = address
        sup.lead_time_days = lead_time
        action = "supplier_updated"
    else:
        if db.session.scalar(select(Supplier).where(Supplier.name == name)):
            flash("A supplier with that name already exists.", "danger")
            return redirect(url_for("inventory.catalogs"))
        sup = Supplier(
            name=name,
            contact_name=contact_name,
            email=email,
            phone=phone,
            address=address,
            lead_time_days=lead_time,
        )
        db.session.add(sup)
        db.session.flush()
        action = "supplier_created"

    record_audit(action=action, entity_type="Supplier", entity_id=sup.id, details=f"Supplier {sup.name}")
    db.session.commit()
    flash(f"Supplier '{sup.name}' saved.", "success")
    return redirect(url_for("inventory.catalogs"))


@inventory_bp.route("/suppliers/<int:supplier_id>/toggle", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_MANAGER)
def supplier_toggle(supplier_id: int):
    sup = db.get_or_404(Supplier, supplier_id)
    sup.is_active = not sup.is_active
    record_audit(
        action="supplier_toggled",
        entity_type="Supplier",
        entity_id=sup.id,
        details=f"{'Activated' if sup.is_active else 'Deactivated'} supplier {sup.name}",
    )
    db.session.commit()
    flash(f"Supplier '{sup.name}' {'activated' if sup.is_active else 'deactivated'}.", "info")
    return redirect(url_for("inventory.catalogs"))
