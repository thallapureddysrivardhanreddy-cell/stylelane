# RetailPulse Cloud Retail Inventory Management System

A full-stack, cloud-ready **Retail Inventory Management System** built with **Python Flask, SQLAlchemy, Bootstrap 5, Chart.js, SQLite / Amazon RDS PostgreSQL**, and **AWS SNS** (via `boto3` and IAM roles), prepared for **AWS Elastic Beanstalk** deployment and local **Windows 11** development.

---

## Key Features

- **Role-Based Access Control (RBAC)**:
  - **Admin**: Global multi-store visibility, store & user provisioning, audit log inspection, product/category deletion, SNS topic subscriptions.
  - **Store Manager**: Product & catalog CRUD, purchase orders, shipment creation/updates, stock-in/out/cycle-count adjustments, inter-store transfers, sales, alerts, and reports for their assigned store.
  - **Staff**: Store dashboard, product lookup, stock-in/stock-out, POS sales recording, shipment status updates, PO receiving, and alert acknowledgement for their assigned store.
- **Multi-Store Inventory Tracking**: Real-time stock quantities, per-store reorder thresholds, aisle/bin tracking, and atomic inter-store stock transfers.
- **Product, Category & Supplier Management**: Searchable catalog by SKU, name, barcode, category, supplier, store, and stock health (`In Stock`, `Low Stock`, `Out of Stock`).
- **Purchase Orders & Shipment Tracking**: End-to-end replenishment workflow (`Draft` -> `Ordered` -> `In Transit` -> `Received`), carrier tracking checkpoints, and automatic inventory increment on receipt.
- **Retail Sales (POS)**: Multi-line sales checkout with live total estimation, gross profit calculation, automatic stock deduction, and invoice modals.
- **Automated Low-Stock Alerts & AWS SNS**:
  - Automatically opens/updates `LowStockAlert` records when inventory drops at or below `reorder_level`, and resolves them when replenished.
  - Dispatches Email/Topic and SMS alerts via `boto3` using IAM instance profile credentials (never hardcoded keys).
  - Supports local simulation mode (`SNS_ENABLED=false`) for offline development on Windows 11.
- **Reports & CSV Exports**: Inventory valuation, sales revenue & margin analytics, top-performing SKUs, and downloadable CSV reports.
- **Security**: Werkzeug PBKDF2 password hashing, Flask-WTF CSRF protection on all POST routes, secure session cookies, input validation, and immutable `AuditLog` tracking.

---

## Project Structure

```text
project/
├── app.py                          # Flask app factory, WSGI entrypoint, error & security handlers
├── config.py                       # Local SQLite & Amazon RDS PostgreSQL configuration
├── database.py                     # Schema initialization, SQLite FK pragma, demo data seeding
├── extensions.py                   # SQLAlchemy, LoginManager, CSRFProtect instances
├── timeutils.py                    # UTC datetime helpers
├── Procfile                        # Gunicorn process definition for AWS Elastic Beanstalk
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment configuration template
├── .ebextensions/
│   ├── 01_python.config            # Elastic Beanstalk WSGI, static files, /health check
│   └── 02_database.config          # RDS PostgreSQL & AWS SNS environment settings
├── models/
│   ├── __init__.py                 # Re-exports all models & role constants
│   ├── user.py                     # Store & User models + password hashing
│   ├── inventory.py                # Category, Supplier, Product, InventoryItem, StockMovement
│   ├── operations.py               # PurchaseOrder, Shipment, Sale, LowStockAlert, NotificationLog
│   └── audit.py                    # AuditLog model
├── services/
│   ├── __init__.py
│   ├── audit.py                    # Audit trail helper
│   ├── inventory.py                # Atomic stock movements, transfers, PO receiving, sales
│   ├── notifications.py            # IAM-role AWS SNS Email/SMS service
│   └── reports.py                  # KPIs, Chart.js datasets, valuation/sales reports, CSV exports
├── routes/
│   ├── __init__.py
│   ├── common.py                   # RBAC decorators, store-scope guards, input parsers
│   ├── auth.py                     # Login, logout, password change
│   ├── main.py                     # Dashboard, reports, CSV export, /health
│   ├── inventory.py                # Product CRUD, categories, suppliers
│   ├── operations.py               # Stock movements, sales, POs, shipments, alerts & SNS
│   └── admin.py                    # Store management, user management, audit logs
├── static/
│   ├── css/app.css                 # Responsive SaaS retail styling
│   └── js/app.js                   # Charts, dynamic line items, modal autofill, mobile drawer
├── templates/                      # Bootstrap 5 Jinja2 templates
└── tests/
    ├── __init__.py
    └── test_app.py                 # Automated unit & integration test suite
```

---

## Running Locally on Windows 11

1. **Create and activate a virtual environment (PowerShell)**:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Create `.env` from `.env.example`**:
   ```powershell
   Copy-Item .env.example .env
   ```
   *(Update `SECRET_KEY` in `.env` before deploying.)*

3. **Run the application**:
   ```powershell
   python app.py
   ```
   Open `http://127.0.0.1:5000` in your browser.

### Local Demo Accounts (Seeded automatically on first run)

| Role | Username | Password | Scope |
|---|---|---|---|
| **Admin** | `admin` | `Admin@123` | All stores (Global) |
| **Store Manager** | `manager` | `Manager@123` | Manhattan Flagship (`NYC-01`) |
| **Staff** | `staff` | `Staff@123` | Manhattan Flagship (`NYC-01`) |

Demo users are enabled by default for local development only. Production defaults to
`SEED_DEMO_DATA=false` so known demo passwords are never created on an AWS deployment.
Set a strong production secret before startup (generate one locally with
`python -c "import secrets; print(secrets.token_hex(32))"`), and create the first
production administrator in a shell with the deployment's database environment:

```powershell
flask --app app create-admin
```

The command prompts for account details and a confirmed password (minimum 12 characters).
It refuses to create another administrator once one exists.

---

## Running the Automated Test Suite

```powershell
python -m unittest discover -s tests -v
```

---

## Deploying to AWS Elastic Beanstalk (with RDS & SNS)

1. **Create an AWS SNS Topic**:
   - In AWS Console -> **Simple Notification Service (SNS)** -> Create Standard Topic (e.g. `retailpulse-low-stock-alerts`).
   - Copy the Topic ARN (e.g. `arn:aws:sns:us-east-1:123456789012:retailpulse-low-stock-alerts`).

2. **Attach SNS Permissions to the Elastic Beanstalk EC2 IAM Role**:
   - Locate your EB instance profile role (default: `aws-elasticbeanstalk-ec2-role`).
   - Attach an inline/managed policy allowing `sns:Publish` and `sns:Subscribe` on your Topic ARN (and `sns:Publish` for SMS if sending direct SMS). **Never hardcode AWS keys.**

3. **Provision Amazon RDS PostgreSQL**:
   - Create a PostgreSQL RDS instance in the same VPC as Elastic Beanstalk (or attach RDS inside EB).
   - Set `RDS_HOSTNAME`, `RDS_PORT=5432`, `RDS_DB_NAME`, `RDS_USERNAME`, `RDS_PASSWORD`, `RDS_SSLMODE=require` (or `DATABASE_URL`).

4. **Deploy with EB CLI**:
   ```powershell
   eb init -p python-3.12 retailpulse-inventory --region us-east-1
   $secret = python -c "import secrets; print(secrets.token_hex(32))"
   eb create retailpulse-prod --envvars "SECRET_KEY=$secret,FLASK_ENV=production,SEED_DEMO_DATA=false,SESSION_COOKIE_SECURE=true"
   eb setenv SNS_ENABLED="true" SNS_TOPIC_ARN="arn:aws:sns:us-east-1:123456789012:retailpulse-low-stock-alerts"
   eb deploy
   ```
   `eb create` deploys the current application, so pass the generated secret when creating
   the environment; production refuses to start without a sufficiently strong key.
   Configure HTTPS on the load balancer before sending production traffic; production
   session and remember-me cookies are always marked `Secure`.

5. **Verify Health Endpoint**:
   - Visit `https://<your-eb-domain>/health` to confirm HTTP `200`, `Amazon RDS PostgreSQL` connectivity, and `sns_enabled: true`.
#   s t y l e l a n e  
 