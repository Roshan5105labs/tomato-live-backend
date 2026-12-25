import os
from datetime import datetime, timezone

def now():
    return datetime.now(timezone.utc)

def flag(name):
    return os.getenv(name, "false").lower() in {"1", "true", "yes"}

def secret(name):
    value = os.getenv(name)
    if not value or value.startswith("replace_with_"):
        raise RuntimeError(f"{name} must be configured")
    return value

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://tomato:tomato@localhost:5432/tomato")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
RADIUS_KM = float(os.getenv("DISPATCH_RADIUS_KM", "10"))
OFFER_SECONDS = 30
OFFLINE_SECONDS = 60
