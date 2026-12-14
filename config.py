from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    """Parse boolean environment variables safely."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def build_database_uri(base_dir: Path = BASE_DIR) -> str:
    """Resolve SQLAlchemy database URI for Amazon RDS PostgreSQL or local SQLite.

    Priority:
    1. DATABASE_URL (normalizes postgres:// and postgresql:// to postgresql+psycopg://)
    2. Discrete RDS_* environment variables (RDS_HOSTNAME, RDS_PORT, RDS_DB_NAME, etc.)
    3. Local SQLite database under instance/retail_inventory.db (or SQLITE_DB_PATH)
    """
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        if database_url.startswith("postgres://"):
            return database_url.replace("postgres://", "postgresql+psycopg://", 1)
        if database_url.startswith("postgresql://"):
            return database_url.replace("postgresql://", "postgresql+psycopg://", 1)
        return database_url

    rds_host = os.getenv("RDS_HOSTNAME", "").strip()
    if rds_host:
        rds_port = os.getenv("RDS_PORT", "5432").strip() or "5432"
        rds_db = os.getenv("RDS_DB_NAME", "retail_inventory").strip() or "retail_inventory"
        rds_user = quote_plus(os.getenv("RDS_USERNAME", "").strip())
        rds_pass = quote_plus(os.getenv("RDS_PASSWORD", "").strip())
        rds_ssl = os.getenv("RDS_SSLMODE", "require").strip() or "require"
        auth = f"{rds_user}:{rds_pass}@" if rds_user or rds_pass else ""
        return f"postgresql+psycopg://{auth}{rds_host}:{rds_port}/{rds_db}?sslmode={rds_ssl}"

    sqlite_path_raw = os.getenv("SQLITE_DB_PATH", "").strip()
    if sqlite_path_raw:
        sqlite_path = Path(sqlite_path_raw)
        if not sqlite_path.is_absolute():
            sqlite_path = base_dir / sqlite_path
    else:
        sqlite_path = base_dir / "instance" / "retail_inventory.db"

    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{sqlite_path.resolve().as_posix()}"


class Config:
    """Base application configuration."""

    APP_NAME = os.getenv("APP_NAME", "RetailPulse Inventory").strip() or "RetailPulse Inventory"
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-insecure-key-change-in-production")
    REQUIRE_SECRET_KEY = False

    SQLALCHEMY_DATABASE_URI = build_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {
            "pool_pre_ping": True,
            "pool_recycle": 300,
        }
        if SQLALCHEMY_DATABASE_URI.startswith("postgresql")
        else {}
    )

    # Session & CSRF security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = int(os.getenv("WTF_CSRF_TIME_LIMIT", "3600"))

    # AWS SNS settings (credentials always come from IAM role / standard AWS SDK chain)
    AWS_REGION = os.getenv("AWS_REGION", "us-east-1").strip() or "us-east-1"
    SNS_ENABLED = env_bool("SNS_ENABLED", False)
    SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()
    SNS_DEFAULT_SMS = os.getenv("SNS_DEFAULT_SMS", "").strip()

    # Demo seeding
    SEED_DEMO_DATA = env_bool("SEED_DEMO_DATA", True)


class ProductionConfig(Config):
    """Production configuration for AWS Elastic Beanstalk + Amazon RDS."""

    SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
    REQUIRE_SECRET_KEY = True
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    SEED_DEMO_DATA = env_bool("SEED_DEMO_DATA", False)


class DevelopmentConfig(Config):
    """Local Windows/macOS/Linux development configuration."""

    DEBUG = True


class TestingConfig(Config):
    """Isolated automated test configuration."""

    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SEED_DEMO_DATA = False
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = True
