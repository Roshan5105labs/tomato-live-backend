import hashlib
import hmac
import os
import subprocess
import sys
import time
from types import SimpleNamespace
import pytest
from app.errors import APIError
from app.location import distance_km, estimate
from app.payments import verify
from app.schemas import Point, CreateOrder
from app.support import answer

def test_distance_and_eta():
    assert distance_km(13,80,13,80) == 0
    assert 110 < distance_km(0,0,1,0) < 112
    o = SimpleNamespace(status="PICKED_UP", delivery_lat=13.01, delivery_lng=80)
    assert estimate(o,{"lat":13,"lng":80,"online":True}) > 0
    assert estimate(o,{"lat":13,"lng":80,"online":False}) is None

def test_webhook_signature(monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET","unit-test-only")
    raw = b'{"type":"payment.succeeded"}'
    t = int(time.time())
    digest = hmac.new(b"unit-test-only",str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
    sig = f"t={t},v1={digest}"
    verify(raw,sig,at=t)
    for body,stamp in [(raw+b" ",t),(raw,t+301)]:
        with pytest.raises(APIError):
            verify(body,sig,at=stamp)

def test_location_validation():
    assert Point(latitude=13,longitude=80).lng == 80
    with pytest.raises(ValueError):
        Point(lat=100,lng=80)
    data = CreateOrder(restaurant_id="r",total=120,delivery_lat=13,delivery_lng=80)
    assert data.delivery_location.lat == 13

def test_grounded_support(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL",raising=False)
    state={"id":"x","status":"READY","paid":True,"rider_id":None,"rider_location":None,"eta_minutes":None}
    reply=answer("why late?",state,None)
    assert reply["delay_reason"]=="AWAITING_RIDER"
    assert reply["status"]=="READY"
    assert reply["mode"]=="tool_fallback"
    assert len(reply["tool_calls"])==2

def test_openapi_contract():
    from app.main import app
    paths=app.openapi()["paths"]
    for path in ("/api/orders","/api/orders/{id}/status","/api/riders/{id}/location","/api/riders/{id}/offers/{offerId}/accept","/api/orders/{id}","/api/orders/{id}/track","/api/eval/actors","/api/payments/webhook","/api/support/ask"):
        assert path in paths


@pytest.mark.parametrize(
    "override",
    [
        {"TOMATO_DISPOSABLE_TESTS": ""},
        {"DATABASE_URL": "postgresql+psycopg://test@outside.invalid/tomato"},
        {"REDIS_URL": "redis://outside.invalid:6379/15"},
    ],
)
def test_integration_guard_refuses_unsafe_settings(override):
    env = {
        **os.environ,
        "RUN_INTEGRATION": "1",
        "TOMATO_DISPOSABLE_TESTS": "1",
        "DATABASE_URL": "postgresql+psycopg://tomato_test:disposable-test-only@test-db:5432/tomato_test",
        "REDIS_URL": "redis://test-redis:6379/15",
        **override,
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-p", "no:cacheprovider", "tests/test_unit.py"],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 4
    assert "Integration tests require the isolated services" in result.stderr
