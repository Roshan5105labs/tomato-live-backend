import os

import pytest


def pytest_configure():
    if os.getenv("RUN_INTEGRATION") != "1":
        return

    # Run before test modules import app.db or app.location, which cache URLs.
    disposable_environment = {
        "TOMATO_DISPOSABLE_TESTS": "1",
        "DATABASE_URL": "postgresql+psycopg://tomato_test:disposable-test-only@test-db:5432/tomato_test",
        "REDIS_URL": "redis://test-redis:6379/15",
    }
    if any(os.getenv(name) != value for name, value in disposable_environment.items()):
        raise pytest.UsageError(
            "Integration tests require the isolated services in compose.test.yaml."
        )
