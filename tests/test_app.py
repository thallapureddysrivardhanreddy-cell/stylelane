from __future__ import annotations

import os
import re
import unittest
from unittest.mock import MagicMock, patch

os.environ["TESTING"] = "1"

from app import create_app
from config import ProductionConfig, TestingConfig, build_database_uri
from database import seed_demo_data
from extensions import db
from models import InventoryItem, LowStockAlert, NotificationLog, Product, PurchaseOrder, Sale, Shipment, Store, User


class RetailInventoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.app = create_app(TestingConfig)
        self.client = self.app.test_client()
        with self.app.app_context():
            seed_demo_data()

    def tearDown(self) -> None:
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _get_csrf(self, path: str = "/login") -> str:
        resp = self.client.get(path)
        html = resp.get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match, f"CSRF token not found on {path}")
        return match.group(1)

    def _login(self, username: str, password: str):
        token = self._get_csrf("/login")
        return self.client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": token},
            follow_redirects=True,
        )

    def test_database_uri_builder_rds_and_sqlite(self) -> None:
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "postgres://u:p@rds.example.com:5432/retail?sslmode=require"},
            clear=False,
        ):
            self.assertEqual(
                build_database_uri(),
                "postgresql+psycopg://u:p@rds.example.com:5432/retail?sslmode=require",
            )

        with patch.dict(
            os.environ,
            {
                "DATABASE_URL": "",
                "RDS_HOSTNAME": "db.internal.rds.amazonaws.com",
                "RDS_PORT": "5432",
                "RDS_DB_NAME": "retail_prod",
                "RDS_USERNAME": "dbadmin",
                "RDS_PASSWORD": "p@ss/word",
                "RDS_SSLMODE": "require",
            },
            clear=False,
        ):
            uri = build_database_uri()
            self.assertIn("postgresql+psycopg://dbadmin:p%40ss%2Fword@db.internal.rds.amazonaws.com:5432/retail_prod", uri)

    def test_production_requires_secret_and_initial_admin_can_be_created(self) -> None:
        self.assertFalse(ProductionConfig.SEED_DEMO_DATA)
        self.assertTrue(ProductionConfig.SESSION_COOKIE_SECURE)
        with patch.object(ProductionConfig, "SECRET_KEY", ""):
            with self.assertRaisesRegex(RuntimeError, "Production requires a SECRET_KEY"):
                create_app(ProductionConfig)

        cli_app = create_app(TestingConfig)
        result = cli_app.test_cli_runner().invoke(
            args=[
                "create-admin",
                "--username",
                "first_admin",
                "--full-name",
                "First Admin",
                "--email",
                "first.admin@example.test",
                "--password",
                "StrongPassword@123",
            ]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        with cli_app.app_context():
            user = db.session.query(User).filter_by(username="first_admin").one()
            self.assertEqual(user.role, "Admin")
            self.assertTrue(user.check_password("StrongPassword@123"))
            db.session.remove()
            db.drop_all()

    def test_health_and_csrf_protection(self) -> None:
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "healthy")

        # Missing CSRF token must be rejected with 400
        no_csrf = self.client.post("/login", data={"username": "admin", "password": "Admin@123"})
        self.assertEqual(no_csrf.status_code, 400)

        # Unauthenticated dashboard redirects to login
        dash = self.client.get("/dashboard")
        self.assertEqual(dash.status_code, 302)
        self.assertIn("/login", dash.location)

    def test_rbac_and_store_scoping(self) -> None:
        # Staff login
        resp = self._login("staff", "Staff@123")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Operations Dashboard", resp.data)

        # Staff cannot access admin routes or product creation
        self.assertEqual(self.client.get("/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/admin/stores").status_code, 403)
        self.assertEqual(self.client.get("/admin/audit").status_code, 403)
        self.assertEqual(self.client.get("/inventory/products/new").status_code, 403)

        # Logout and login as NYC-01 Store Manager
        token = self._get_csrf("/dashboard")
        self.client.post("/logout", data={"csrf_token": token}, follow_redirects=True)

        resp = self._login("manager", "Manager@123")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.client.get("/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/inventory/products/new").status_code, 200)

        # Store Manager assigned to NYC-01 cannot mutate LA-02 stock
        with self.app.app_context():
            la_store = db.session.query(Store).filter_by(code="LA-02").one()
            prod = db.session.query(Product).first()
            la_id, prod_id = la_store.id, prod.id

        token = self._get_csrf("/operations/stock")
        forbidden_move = self.client.post(
            "/operations/stock/move",
            data={
                "csrf_token": token,
                "store_id": str(la_id),
                "product_id": str(prod_id),
                "action_type": "stock_in",
                "quantity": "5",
            },
        )
        self.assertEqual(forbidden_move.status_code, 403)

    def test_product_crud_and_search(self) -> None:
        self._login("manager", "Manager@123")
        token = self._get_csrf("/inventory/products/new")

        with self.app.app_context():
            nyc = db.session.query(Store).filter_by(code="NYC-01").one()
            cat_id = db.session.query(Product).first().category_id
            sup_id = db.session.query(Product).first().supplier_id
            nyc_id = nyc.id

        resp = self.client.post(
            "/inventory/products/new",
            data={
                "csrf_token": token,
                "sku": "EL-9901",
                "barcode": "999888777666",
                "name": "Studio Condenser Mic",
                "category_id": str(cat_id),
                "supplier_id": str(sup_id),
                "cost_price": "45.00",
                "selling_price": "99.00",
                "unit": "pcs",
                "default_reorder_level": "10",
                "initial_store_id": str(nyc_id),
                "initial_qty": "25",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"EL-9901", resp.data)

        search_resp = self.client.get("/inventory/products?q=Condenser")
        self.assertEqual(search_resp.status_code, 200)
        self.assertIn(b"Studio Condenser Mic", search_resp.data)

    @patch("services.notifications.boto3.client")
    def test_stock_out_low_stock_sns_and_transfer(self, mock_boto_client: MagicMock) -> None:
        mock_sns = MagicMock()
        mock_sns.publish.return_value = {"MessageId": "sns-msg-12345"}
        mock_boto_client.return_value = mock_sns

        self.app.config["SNS_ENABLED"] = True
        self.app.config["SNS_TOPIC_ARN"] = "arn:aws:sns:us-east-1:123456789012:retail-alerts"
        self.app.config["SNS_DEFAULT_SMS"] = "+12125550199"

        self._login("admin", "Admin@123")

        with self.app.app_context():
            nyc = db.session.query(Store).filter_by(code="NYC-01").one()
            la = db.session.query(Store).filter_by(code="LA-02").one()
            headphones = db.session.query(Product).filter_by(sku="EL-1001").one()
            nyc_id, la_id, prod_id = nyc.id, la.id, headphones.id
            # EL-1001 in NYC-01 starts at qty=34, reorder=12

        # Attempt negative stock-out (requesting 100 when only 34 exist)
        token = self._get_csrf("/operations/stock")
        bad_out = self.client.post(
            "/operations/stock/move",
            data={
                "csrf_token": token,
                "store_id": str(nyc_id),
                "product_id": str(prod_id),
                "action_type": "stock_out",
                "quantity": "100",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Insufficient stock", bad_out.data)

        # Valid stock-out of 25 units -> drops NYC-01 qty to 9 (<= 12 reorder), triggering SNS
        token = self._get_csrf("/operations/stock")
        good_out = self.client.post(
            "/operations/stock/move",
            data={
                "csrf_token": token,
                "store_id": str(nyc_id),
                "product_id": str(prod_id),
                "action_type": "stock_out",
                "quantity": "25",
                "reference": "BULK-01",
            },
            follow_redirects=True,
        )
        self.assertEqual(good_out.status_code, 200)
        self.assertEqual(mock_sns.publish.call_count, 2)  # Topic + SMS

        with self.app.app_context():
            item = db.session.query(InventoryItem).filter_by(store_id=nyc_id, product_id=prod_id).one()
            self.assertEqual(item.quantity, 9)
            alert = db.session.query(LowStockAlert).filter_by(store_id=nyc_id, product_id=prod_id, status="open").one()
            self.assertTrue(alert.sns_notified)
            sent_logs = db.session.query(NotificationLog).filter_by(status="sent", aws_message_id="sns-msg-12345").all()
            self.assertEqual(len(sent_logs), 2)

        # Inter-store transfer: 4 units from NYC-01 -> LA-02
        token = self._get_csrf("/operations/stock")
        trf_resp = self.client.post(
            "/operations/stock/transfer",
            data={
                "csrf_token": token,
                "source_store_id": str(nyc_id),
                "dest_store_id": str(la_id),
                "product_id": str(prod_id),
                "quantity": "4",
                "notes": "Rebalance",
            },
            follow_redirects=True,
        )
        self.assertEqual(trf_resp.status_code, 200)
        with self.app.app_context():
            nyc_item = db.session.query(InventoryItem).filter_by(store_id=nyc_id, product_id=prod_id).one()
            la_item = db.session.query(InventoryItem).filter_by(store_id=la_id, product_id=prod_id).one()
            self.assertEqual(nyc_item.quantity, 5)
            self.assertEqual(la_item.quantity, 26)

    def test_sales_pos_purchase_order_shipment_and_reports(self) -> None:
        self._login("admin", "Admin@123")

        with self.app.app_context():
            nyc = db.session.query(Store).filter_by(code="NYC-01").one()
            hoodie = db.session.query(Product).filter_by(sku="AP-2001").one()
            watch = db.session.query(Product).filter_by(sku="EL-1002").one()  # starts at 8 (low stock)
            nyc_id, hoodie_id, watch_id = nyc.id, hoodie.id, watch.id
            sup_id = watch.supplier_id

        # 1. Record a POS sale
        token = self._get_csrf("/operations/sales")
        sale_resp = self.client.post(
            "/operations/sales/create",
            data={
                "csrf_token": token,
                "store_id": str(nyc_id),
                "customer_name": "Alex Mercer",
                "payment_method": "Card",
                "product_id[]": [str(hoodie_id)],
                "quantity[]": ["2"],
            },
            follow_redirects=True,
        )
        self.assertEqual(sale_resp.status_code, 200)
        with self.app.app_context():
            sale = db.session.query(Sale).filter_by(customer_name="Alex Mercer").one()
            self.assertEqual(float(sale.total_amount), 156.0)
            nyc_hoodie = db.session.query(InventoryItem).filter_by(store_id=nyc_id, product_id=hoodie_id).one()
            self.assertEqual(nyc_hoodie.quantity, 40)

        # 2. Create PO for EL-1002 (20 units), attach shipment, then receive PO -> resolves low-stock alert!
        token = self._get_csrf("/operations/purchase-orders")
        po_resp = self.client.post(
            "/operations/purchase-orders/create",
            data={
                "csrf_token": token,
                "store_id": str(nyc_id),
                "supplier_id": str(sup_id),
                "product_id[]": [str(watch_id)],
                "quantity[]": ["20"],
                "unit_cost[]": ["95.00"],
                "notes": "Watch restock",
            },
            follow_redirects=True,
        )
        self.assertEqual(po_resp.status_code, 200)

        with self.app.app_context():
            po = db.session.query(PurchaseOrder).filter_by(notes="Watch restock").one()
            po_id = po.id

        token = self._get_csrf("/operations/shipments")
        ship_resp = self.client.post(
            "/operations/shipments/create",
            data={
                "csrf_token": token,
                "tracking_number": "TRK-TEST-777",
                "carrier": "FedEx Priority",
                "destination_store_id": str(nyc_id),
                "purchase_order_id": str(po_id),
            },
            follow_redirects=True,
        )
        self.assertEqual(ship_resp.status_code, 200)

        token = self._get_csrf("/operations/purchase-orders")
        rec_resp = self.client.post(
            f"/operations/purchase-orders/{po_id}/receive",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertEqual(rec_resp.status_code, 200)

        with self.app.app_context():
            watch_inv = db.session.query(InventoryItem).filter_by(store_id=nyc_id, product_id=watch_id).one()
            self.assertEqual(watch_inv.quantity, 28)
            resolved_alert = db.session.query(LowStockAlert).filter_by(store_id=nyc_id, product_id=watch_id).first()
            self.assertIsNotNone(resolved_alert)
            self.assertEqual(resolved_alert.status, "resolved")
            ship = db.session.query(Shipment).filter_by(tracking_number="TRK-TEST-777").one()
            self.assertEqual(ship.status, "delivered")

        # 3. Reports & CSV exports
        for endpoint in [
            "/reports",
            "/reports/export/inventory",
            "/reports/export/sales",
            "/reports/export/low_stock",
        ]:
            r = self.client.get(endpoint)
            self.assertEqual(r.status_code, 200)

    def test_admin_users_stores_and_audit_logs(self) -> None:
        self._login("admin", "Admin@123")

        token = self._get_csrf("/admin/stores")
        st_resp = self.client.post(
            "/admin/stores/save",
            data={
                "csrf_token": token,
                "code": "SEA-04",
                "name": "Seattle Waterfront",
                "city": "Seattle",
                "state": "WA",
            },
            follow_redirects=True,
        )
        self.assertIn(b"SEA-04", st_resp.data)

        with self.app.app_context():
            sea = db.session.query(Store).filter_by(code="SEA-04").one()
            sea_id = sea.id

        token = self._get_csrf("/admin/users")
        usr_resp = self.client.post(
            "/admin/users/save",
            data={
                "csrf_token": token,
                "username": "sea_mgr",
                "full_name": "Samira Noor",
                "email": "sea_mgr@retailpulse.example",
                "role": "Store Manager",
                "store_id": str(sea_id),
                "password": "Password@123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"@sea_mgr", usr_resp.data)

        audit_resp = self.client.get("/admin/audit")
        self.assertEqual(audit_resp.status_code, 200)
        self.assertIn(b"store_created", audit_resp.data)
        self.assertIn(b"user_created", audit_resp.data)

    @patch("services.notifications.boto3.client")
    def test_all_pages_catalogs_notifications_and_password_change(self, mock_boto_client: MagicMock) -> None:
        mock_sns = MagicMock()
        mock_sns.publish.return_value = {"MessageId": "test-msg-001"}
        mock_sns.subscribe.return_value = {"SubscriptionArn": "pending confirmation"}
        mock_boto_client.return_value = mock_sns

        self.app.config["SNS_ENABLED"] = True
        self.app.config["SNS_TOPIC_ARN"] = "arn:aws:sns:us-east-1:123456789012:retail-alerts"

        self._login("admin", "Admin@123")

        with self.app.app_context():
            first_prod = db.session.query(Product).first()
            prod_id = first_prod.id

        # Render all GET routes to confirm zero template/Jinja errors
        for route in [
            "/dashboard",
            "/inventory/products",
            "/inventory/products/new",
            f"/inventory/products/{prod_id}/edit",
            "/inventory/catalogs",
            "/operations/stock",
            "/operations/sales",
            "/operations/purchase-orders",
            "/operations/shipments",
            "/operations/notifications",
            "/reports",
            "/admin/stores",
            "/admin/users",
            "/admin/audit",
        ]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Failed rendering {route}")

        # 404 handler check
        self.assertEqual(self.client.get("/nonexistent-page-check").status_code, 404)

        # Create Category & Supplier
        token = self._get_csrf("/inventory/catalogs")
        cat_resp = self.client.post(
            "/inventory/categories/save",
            data={"csrf_token": token, "code": "SPRT", "name": "Sports Gear", "description": "Outdoor gear"},
            follow_redirects=True,
        )
        self.assertIn(b"Sports Gear", cat_resp.data)

        token = self._get_csrf("/inventory/catalogs")
        sup_resp = self.client.post(
            "/inventory/suppliers/save",
            data={"csrf_token": token, "name": "Summit Supply Co", "lead_time_days": "3", "email": "ops@summit.example"},
            follow_redirects=True,
        )
        self.assertIn(b"Summit Supply Co", sup_resp.data)

        # SNS test & subscribe
        token = self._get_csrf("/operations/notifications")
        test_sns = self.client.post(
            "/operations/notifications/test",
            data={"csrf_token": token, "subject": "Health Check", "message": "Testing SNS"},
            follow_redirects=True,
        )
        self.assertIn(b"published successfully", test_sns.data)

        token = self._get_csrf("/operations/notifications")
        sub_sns = self.client.post(
            "/operations/notifications/subscribe",
            data={"csrf_token": token, "protocol": "email", "endpoint": "alerts@retailpulse.example"},
            follow_redirects=True,
        )
        self.assertIn(b"Subscription initiated", sub_sns.data)


if __name__ == "__main__":
    unittest.main()
