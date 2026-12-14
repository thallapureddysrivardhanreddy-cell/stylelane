from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from flask import Flask
from sqlalchemy import event, select, text

from extensions import db
from models import (
    AuditLog,
    Category,
    InventoryItem,
    LowStockAlert,
    NotificationLog,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    ROLE_ADMIN,
    ROLE_MANAGER,
    ROLE_STAFF,
    Sale,
    SaleItem,
    Shipment,
    StockMovement,
    Store,
    Supplier,
    User,
)
from timeutils import utcnow


def configure_database_events(app: Flask) -> None:
    """Attach engine-level hooks such as SQLite foreign key enforcement."""
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if uri.startswith("sqlite"):
        with app.app_context():
            @event.listens_for(db.engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, _connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()


def get_database_backend(app: Flask) -> str:
    """Return a human-readable database backend label without credentials."""
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if uri.startswith("postgresql"):
        return "Amazon RDS PostgreSQL"
    if uri.startswith("sqlite"):
        return "SQLite (Local)"
    return "SQL Database"


def check_database_health() -> tuple[bool, str]:
    """Run a lightweight connectivity probe for Elastic Beanstalk /health checks."""
    try:
        db.session.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:  # pragma: no cover - defensive runtime check
        return False, str(exc)


def init_db(app: Flask, seed: bool | None = None) -> None:
    """Initialize schema and optionally populate demo retail data."""
    configure_database_events(app)
    with app.app_context():
        db.create_all()
        should_seed = app.config.get("SEED_DEMO_DATA", True) if seed is None else seed
        if should_seed:
            seed_demo_data()


def seed_demo_data() -> bool:
    """Seed initial multi-store retail data when the users table is empty.

    Returns True if data was seeded, False if existing data was preserved.
    """
    existing_user = db.session.scalar(select(User.id).limit(1))
    if existing_user is not None:
        return False

    now = utcnow()

    # 1. Stores
    stores = [
        Store(
            code="NYC-01",
            name="Manhattan Flagship",
            city="New York",
            state="NY",
            address="350 5th Ave, Suite 100",
            phone="+1-212-555-0101",
            manager_email="nyc.manager@retailpulse.example",
            is_active=True,
        ),
        Store(
            code="LA-02",
            name="Beverly Retail Hub",
            city="Los Angeles",
            state="CA",
            address="8400 Sunset Blvd",
            phone="+1-310-555-0142",
            manager_email="la.manager@retailpulse.example",
            is_active=True,
        ),
        Store(
            code="CHI-03",
            name="Chicago Loop Express",
            city="Chicago",
            state="IL",
            address="210 N Michigan Ave",
            phone="+1-312-555-0188",
            manager_email="chi.manager@retailpulse.example",
            is_active=True,
        ),
    ]
    db.session.add_all(stores)
    db.session.flush()

    # 2. Users (RBAC roles)
    admin = User(
        username="admin",
        full_name="Avery Carter",
        email="admin@retailpulse.example",
        phone="+12125550100",
        role=ROLE_ADMIN,
        store_id=None,
        is_active=True,
    )
    admin.set_password("Admin@123")

    manager = User(
        username="manager",
        full_name="Jordan Reyes",
        email="manager@retailpulse.example",
        phone="+12125550101",
        role=ROLE_MANAGER,
        store_id=stores[0].id,
        is_active=True,
    )
    manager.set_password("Manager@123")

    staff = User(
        username="staff",
        full_name="Taylor Brooks",
        email="staff@retailpulse.example",
        phone="+12125550102",
        role=ROLE_STAFF,
        store_id=stores[0].id,
        is_active=True,
    )
    staff.set_password("Staff@123")

    la_manager = User(
        username="la_manager",
        full_name="Morgan Chen",
        email="la.manager@retailpulse.example",
        phone="+13105550142",
        role=ROLE_MANAGER,
        store_id=stores[1].id,
        is_active=True,
    )
    la_manager.set_password("Manager@123")

    db.session.add_all([admin, manager, staff, la_manager])
    db.session.flush()

    # 3. Categories
    categories = [
        Category(name="Electronics", code="ELEC", description="Audio, wearables, and smart accessories"),
        Category(name="Apparel", code="APPR", description="Seasonal jackets, tees, and outerwear"),
        Category(name="Footwear", code="FOOT", description="Running sneakers and everyday shoes"),
        Category(name="Home & Kitchen", code="HOME", description="Espresso, cookware, and smart home"),
        Category(name="Accessories", code="ACCS", description="Backpacks, bottles, and travel gear"),
    ]
    db.session.add_all(categories)
    db.session.flush()

    # 4. Suppliers
    suppliers = [
        Supplier(
            name="Apex Consumer Tech",
            contact_name="Elena Vance",
            email="orders@apextech.example",
            phone="+1-415-555-0210",
            address="700 Howard St, San Francisco, CA",
            lead_time_days=4,
        ),
        Supplier(
            name="UrbanThread Apparel",
            contact_name="Marcus Cole",
            email="supply@urbanthread.example",
            phone="+1-212-555-0340",
            address="420 Broadway, New York, NY",
            lead_time_days=6,
        ),
        Supplier(
            name="Velocity Footwear Co.",
            contact_name="Nadia Patel",
            email="fulfillment@velocityfoot.example",
            phone="+1-503-555-0412",
            address="1200 NW Couch St, Portland, OR",
            lead_time_days=5,
        ),
        Supplier(
            name="Harbor Home Goods",
            contact_name="Liam O'Connor",
            email="b2b@harborhome.example",
            phone="+1-617-555-0505",
            address="88 Seaport Blvd, Boston, MA",
            lead_time_days=7,
        ),
    ]
    db.session.add_all(suppliers)
    db.session.flush()

    # 5. Products
    products = [
        Product(
            sku="EL-1001",
            barcode="890100100101",
            name="Pulse ANC Wireless Headphones",
            description="Active noise-canceling over-ear Bluetooth 5.3 headphones.",
            category_id=categories[0].id,
            supplier_id=suppliers[0].id,
            cost_price=Decimal("72.00"),
            selling_price=Decimal("149.99"),
            unit="pcs",
            default_reorder_level=12,
        ),
        Product(
            sku="EL-1002",
            barcode="890100100102",
            name="Nova Smart Fitness Watch",
            description="AMOLED GPS fitness tracker with 10-day battery.",
            category_id=categories[0].id,
            supplier_id=suppliers[0].id,
            cost_price=Decimal("95.00"),
            selling_price=Decimal("199.00"),
            unit="pcs",
            default_reorder_level=10,
        ),
        Product(
            sku="AP-2001",
            barcode="890100100201",
            name="Metro Merino Wool Hoodie",
            description="Lightweight breathable merino zip hoodie.",
            category_id=categories[1].id,
            supplier_id=suppliers[1].id,
            cost_price=Decimal("34.00"),
            selling_price=Decimal("78.00"),
            unit="pcs",
            default_reorder_level=15,
        ),
        Product(
            sku="AP-2002",
            barcode="890100100202",
            name="All-Weather Utility Jacket",
            description="Water-resistant breathable shell jacket.",
            category_id=categories[1].id,
            supplier_id=suppliers[1].id,
            cost_price=Decimal("52.00"),
            selling_price=Decimal("129.00"),
            unit="pcs",
            default_reorder_level=10,
        ),
        Product(
            sku="FT-3001",
            barcode="890100100301",
            name="AeroStride Running Sneakers",
            description="Carbon-infused cushioned road running shoes.",
            category_id=categories[2].id,
            supplier_id=suppliers[2].id,
            cost_price=Decimal("48.00"),
            selling_price=Decimal("115.00"),
            unit="pair",
            default_reorder_level=14,
        ),
        Product(
            sku="HM-4001",
            barcode="890100100401",
            name="Barista Pro Pour-Over Kettle",
            description="Precision gooseneck electric kettle with PID temp control.",
            category_id=categories[3].id,
            supplier_id=suppliers[3].id,
            cost_price=Decimal("41.00"),
            selling_price=Decimal("89.50"),
            unit="pcs",
            default_reorder_level=8,
        ),
        Product(
            sku="HM-4002",
            barcode="890100100402",
            name="Ceramic Thermal Travel Mug",
            description="Double-wall insulated 16oz ceramic-lined mug.",
            category_id=categories[3].id,
            supplier_id=suppliers[3].id,
            cost_price=Decimal("11.50"),
            selling_price=Decimal("28.00"),
            unit="pcs",
            default_reorder_level=20,
        ),
        Product(
            sku="AC-5001",
            barcode="890100100501",
            name="Commuter Tech Backpack 24L",
            description="Weatherproof 16-inch laptop daypack with USB pass-through.",
            category_id=categories[4].id,
            supplier_id=suppliers[1].id,
            cost_price=Decimal("31.00"),
            selling_price=Decimal("69.00"),
            unit="pcs",
            default_reorder_level=10,
        ),
    ]
    db.session.add_all(products)
    db.session.flush()

    # 6. Multi-store Inventory (includes intentional low-stock & out-of-stock for demo visibility)
    qty_matrix = {
        stores[0].id: [34, 8, 42, 6, 28, 19, 55, 9],     # NYC-01: EL-1002(8<=10), AP-2002(6<=10), AC-5001(9<=10) low
        stores[1].id: [22, 18, 11, 24, 0, 14, 38, 25],   # LA-02: AP-2001(11<=15) low, FT-3001(0) out
        stores[2].id: [15, 14, 29, 17, 19, 6, 40, 18],   # CHI-03: HM-4001(6<=8) low
    }
    aisles = ["A-01", "A-02", "B-04", "B-07", "C-01", "D-03", "D-05", "E-02"]

    alerts_to_add: list[LowStockAlert] = []
    movements_to_add: list[StockMovement] = []

    for store in stores:
        for idx, product in enumerate(products):
            qty = qty_matrix[store.id][idx]
            reorder = product.default_reorder_level
            item = InventoryItem(
                store_id=store.id,
                product_id=product.id,
                quantity=qty,
                reorder_level=reorder,
                aisle_bin=aisles[idx],
            )
            db.session.add(item)

            movements_to_add.append(
                StockMovement(
                    store_id=store.id,
                    product_id=product.id,
                    user_id=admin.id,
                    movement_type="stock_in",
                    quantity_delta=max(qty, 10),
                    quantity_after=qty,
                    reference="INIT-SEED",
                    notes="Initial store inventory baseline",
                    created_at=now - timedelta(days=6),
                )
            )
            if qty <= reorder:
                alerts_to_add.append(
                    LowStockAlert(
                        store_id=store.id,
                        product_id=product.id,
                        current_quantity=qty,
                        reorder_level=reorder,
                        status="open",
                        sns_notified=False,
                        created_at=now - timedelta(hours=6),
                    )
                )

    db.session.add_all(movements_to_add)
    db.session.add_all(alerts_to_add)

    # 7. Purchase Orders & Shipments
    po1 = PurchaseOrder(
        po_number="PO-2026-1001",
        store_id=stores[0].id,
        supplier_id=suppliers[0].id,
        created_by_id=manager.id,
        status="in_transit",
        expected_date=(now + timedelta(days=2)).date(),
        notes="Urgent replenishment for Nova Smart Fitness Watch & ANC Headphones",
        created_at=now - timedelta(days=2),
    )
    po1.items = [
        PurchaseOrderItem(product_id=products[1].id, quantity_ordered=25, unit_cost=Decimal("95.00")),
        PurchaseOrderItem(product_id=products[0].id, quantity_ordered=15, unit_cost=Decimal("72.00")),
    ]
    po1.recalculate_total()

    po2 = PurchaseOrder(
        po_number="PO-2026-1002",
        store_id=stores[1].id,
        supplier_id=suppliers[2].id,
        created_by_id=admin.id,
        status="ordered",
        expected_date=(now + timedelta(days=4)).date(),
        notes="Restock AeroStride sneakers after weekend sellout",
        created_at=now - timedelta(days=1),
    )
    po2.items = [
        PurchaseOrderItem(product_id=products[4].id, quantity_ordered=40, unit_cost=Decimal("48.00")),
    ]
    po2.recalculate_total()

    po3 = PurchaseOrder(
        po_number="PO-2026-0998",
        store_id=stores[0].id,
        supplier_id=suppliers[3].id,
        created_by_id=manager.id,
        status="received",
        expected_date=(now - timedelta(days=3)).date(),
        received_at=now - timedelta(days=3),
        notes="Completed seasonal kitchen restock",
        created_at=now - timedelta(days=7),
    )
    po3.items = [
        PurchaseOrderItem(
            product_id=products[6].id, quantity_ordered=30, quantity_received=30, unit_cost=Decimal("11.50")
        ),
    ]
    po3.recalculate_total()

    db.session.add_all([po1, po2, po3])
    db.session.flush()

    shipments = [
        Shipment(
            tracking_number="TRK-UPS-884120",
            carrier="UPS Ground Freight",
            purchase_order_id=po1.id,
            destination_store_id=stores[0].id,
            origin_location="San Francisco Hub, CA",
            status="in_transit",
            estimated_arrival=(now + timedelta(days=2)).date(),
            shipped_at=now - timedelta(days=1, hours=8),
            notes="Cleared Newark regional sort facility",
        ),
        Shipment(
            tracking_number="TRK-FDX-551903",
            carrier="FedEx Express",
            purchase_order_id=po2.id,
            destination_store_id=stores[1].id,
            origin_location="Portland Depot, OR",
            status="dispatched",
            estimated_arrival=(now + timedelta(days=4)).date(),
            shipped_at=now - timedelta(hours=10),
            notes="Awaiting carrier departure scan",
        ),
        Shipment(
            tracking_number="TRK-DHL-330411",
            carrier="DHL Supply Chain",
            purchase_order_id=po3.id,
            destination_store_id=stores[0].id,
            origin_location="Boston Seaport, MA",
            status="delivered",
            estimated_arrival=(now - timedelta(days=3)).date(),
            shipped_at=now - timedelta(days=5),
            delivered_at=now - timedelta(days=3),
            notes="Signed by Jordan Reyes at loading dock B",
        ),
    ]
    db.session.add_all(shipments)

    # 8. Recent Sales (past 6 days for rich dashboard & report analytics)
    sample_sales_specs = [
        (0, stores[0], staff, "Elena Rostova", "Card", [(0, 2), (6, 3)], 5),
        (1, stores[1], la_manager, "Devon Park", "Apple Pay", [(2, 3), (4, 2)], 4),
        (2, stores[0], manager, "Corporate Gift Order", "Invoice", [(1, 2), (7, 4)], 3),
        (3, stores[2], admin, "Walk-in Customer", "Cash", [(5, 2), (6, 4)], 2),
        (4, stores[0], staff, "Maya Lin", "Card", [(0, 1), (3, 1), (6, 2)], 1),
        (5, stores[1], la_manager, "Chris Bennett", "Card", [(1, 1), (7, 2)], 0),
    ]
    for idx, st, cashier, customer, pay_method, line_specs, days_ago in sample_sales_specs:
        sale_time = now - timedelta(days=days_ago, hours=2)
        sale = Sale(
            invoice_number=f"INV-2026-{2001 + idx}",
            store_id=st.id,
            cashier_id=cashier.id,
            customer_name=customer,
            payment_method=pay_method,
            created_at=sale_time,
        )
        total_amt = Decimal("0.00")
        total_cst = Decimal("0.00")
        for prod_idx, qty in line_specs:
            prod = products[prod_idx]
            sale.items.append(
                SaleItem(
                    product_id=prod.id,
                    quantity=qty,
                    unit_price=prod.selling_price,
                    unit_cost=prod.cost_price,
                )
            )
            total_amt += prod.selling_price * qty
            total_cst += prod.cost_price * qty
        sale.total_amount = total_amt
        sale.total_cost = total_cst
        db.session.add(sale)

    # 9. Initial Notification & Audit Log entries
    db.session.add(
        NotificationLog(
            channel="system",
            recipient="SNS Topic (local simulation)",
            subject="Low-Stock Alert Summary: 5 SKUs below reorder threshold",
            message="Initial catalog health check detected low stock across NYC-01, LA-02, and CHI-03.",
            status="simulated",
            created_at=now - timedelta(hours=5),
        )
    )
    db.session.add(
        AuditLog(
            user_id=admin.id,
            username=admin.username,
            action="system_seed",
            entity_type="System",
            entity_id="seed",
            details="Initialized multi-store demo catalog, RBAC accounts, POs, shipments, and sales.",
            ip_address="127.0.0.1",
            created_at=now - timedelta(hours=6),
        )
    )

    db.session.commit()
    return True
