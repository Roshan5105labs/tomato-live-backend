import json
import os
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import limits
from app.dispatch import process_one
from app.location import SEEN, redis
from app.main import app
from test_integration import headers, pay, ready, status


pytestmark = pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires isolated services")


def seed_at(client, lat, lng):
    response = client.post("/api/eval/actors", json={
        "riders": 1, "restaurants": 1, "customers": 1,
        "near": {"lat": lat, "lng": lng}, "rider_capacity": 1,
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_json_aliases_and_order_response_contract(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with TestClient(app) as client:
        actors = seed_at(client, 20, 72)
        customer, restaurant, rider = (actors[key][0] for key in ("customers", "restaurants", "riders"))
        request_headers = {**headers(customer), "Idempotency-Key": str(uuid.uuid4())}
        body = {"restaurant_id": restaurant["id"], "total": 100}
        first = client.post("/api/orders", headers=request_headers, content=json.dumps({
            **body, "delivery_location": {"lat": 20.01, "lng": 72},
        }))
        assert first.status_code == 201, first.text
        oid = first.json()["id"]
        for alias in ("dropoff", "destination", "customer_location", "delivery"):
            same = client.post("/api/orders", headers=request_headers, json={
                **body, alias: {"latitude": 20.01, "longitude": 72},
            })
            assert same.status_code == 200, same.text
            assert same.json()["id"] == oid
        changed = client.post("/api/orders", headers=request_headers, json={**body, "total": 101})
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        assert status(client, restaurant, oid, "READY").json()["error"]["code"] == "ILLEGAL_TRANSITION"
        assert pay(client, oid).status_code == 200
        assert client.post(f"/api/orders/{oid}/status", headers=headers(restaurant),
                           json={"new_status": "ACCEPTED"}).status_code == 200
        assert client.post(f"/api/riders/{rider['id']}/location", headers=headers(rider),
                           json={"latitude": 20, "lon": 72}).status_code == 200
        support = client.post("/api/support/ask", headers=headers(customer),
                              json={"order_id": oid, "message": "Why is it late?"})
        assert support.status_code == 200, support.text
        assert support.json()["delay_reason"] == "RESTAURANT_PENDING"


@pytest.mark.parametrize(("path", "size"), [
    ("/api/eval/actors", 16 * 1024), ("/api/payments/webhook", 64 * 1024),
])
def test_body_limit_across_chunks(path, size):
    chunks = iter((b" " * size, b" "))
    with TestClient(app) as client:
        response = client.post(path, headers={"Content-Type": "application/json"}, content=chunks)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "BODY_TOO_LARGE"


def test_eval_request_limit_is_per_client(monkeypatch):
    ip = "192.0.2.42"
    body = {"riders": 0, "restaurants": 0, "customers": 0, "near": {"lat": 0, "lng": 0}}
    # Fix the limiter's clock without changing the application-wide time module.
    monkeypatch.setattr(limits, "time", SimpleNamespace(time=lambda: 6005))
    key = f"tomato:limit:eval-requests:{ip}:100"
    try:
        with TestClient(app, client=(ip, 12345)) as client:
            limits.redis.set(key, 19, ex=70)
            assert client.post("/api/eval/actors", json=body).status_code == 200
            response = client.post("/api/eval/actors", json=body)
            assert response.status_code == 429
            assert response.json()["error"]["code"] == "RATE_LIMITED"
            assert response.headers["Retry-After"] == "55"
        with TestClient(app, client=("192.0.2.43", 12345)) as client:
            assert client.post("/api/eval/actors", json=body).status_code == 200
    finally:
        limits.redis.delete(key, "tomato:limit:eval-requests:192.0.2.43:100")


@pytest.mark.parametrize(("subject", "bucket", "budget", "retry"), [
    ("192.0.2.42", 100, 3000, "55"),
    ("global", 1, 12000, "1195"),
])
def test_eval_actor_budgets_reject_provisioning(monkeypatch, subject, bucket, budget, retry):
    from sqlalchemy import func, select

    from app.db import Session
    from app.models import Actor

    ip = "192.0.2.42"
    monkeypatch.setattr(limits, "time", SimpleNamespace(time=lambda: 6005))
    requests_key = f"tomato:limit:eval-requests:{ip}:100"
    client_key = f"tomato:limit:eval-actors:{ip}:100"
    key = f"tomato:limit:eval-actors:{subject}:{bucket}"
    count_actors = select(func.count()).select_from(Actor)
    try:
        with TestClient(app, client=(ip, 12345)) as client:
            limits.redis.set(key, budget, ex=70)
            with Session() as session:
                before = session.scalar(count_actors)
            response = client.post("/api/eval/actors", json={
                "riders": 1, "restaurants": 0, "customers": 0, "near": {"lat": 0, "lng": 0},
            })
            assert response.status_code == 429
            assert response.headers["Retry-After"] == retry
            with Session() as session:
                assert session.scalar(count_actors) == before
    finally:
        limits.redis.delete(key, client_key, requests_key)


def wait_for_offer(client, rider, order_id):
    url = f"/api/riders/{rider['id']}/offers"
    for _ in range(30):
        process_one()
        response = client.get(url, headers=headers(rider))
        assert response.status_code == 200, response.text
        for offer in response.json()["offers"]:
            if offer["order_id"] == order_id:
                return f"{url}/{offer['offer_id']}/accept"
    pytest.fail("No offer arrived for the order")


def test_offline_accept_and_concurrent_cancellation_release_capacity():
    with TestClient(app) as client:
        actors = seed_at(client, 30, 65)
        rider = actors["riders"][0]
        customer = actors["customers"][0]
        oid = ready(client, actors)
        offer_url = wait_for_offer(client, rider, oid)

        redis.zadd(SEEN, {rider["id"]: time.time() - 61})
        offline = client.post(offer_url, headers=headers(rider))
        assert offline.status_code == 409
        assert offline.json()["error"]["code"] == "RIDER_OFFLINE"
        assert client.post(f"/api/riders/{rider['id']}/location", headers=headers(rider),
                           json={"lat": 30, "lng": 65}).status_code == 200

        with ThreadPoolExecutor(max_workers=2) as pool:
            accept = pool.submit(client.post, offer_url, headers=headers(rider))
            cancel = pool.submit(status, client, customer, oid, "CANCELLED")
            assert cancel.result(timeout=10).status_code == 200
            assert accept.result(timeout=10).status_code in (200, 409)
        result = client.get(f"/api/orders/{oid}", headers=headers(customer))
        assert result.json()["status"] == "CANCELLED"
        next_oid = ready(client, actors)
        next_offer = wait_for_offer(client, rider, next_oid)
        accepted = client.post(next_offer, headers=headers(rider))
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["id"] == next_oid


def test_live_sse_tracks_movement_and_closes_on_delivery():
    with TestClient(app) as client:
        actors = seed_at(client, 25, 70)
        rider = actors["riders"][0]
        oid = ready(client, actors)
        rid = rider["id"]
        assert client.post(wait_for_offer(client, rider, oid), headers=headers(rider)).status_code == 200

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            server = uvicorn.Server(uvicorn.Config(app, ws="none", log_level="warning", timeout_graceful_shutdown=2))
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert server.started
                with httpx.Client(base_url=f"http://{host}:{port}", timeout=5, trust_env=False) as http:
                    url = f"/api/orders/{oid}/track"
                    assert http.get(url).status_code == 401
                    with http.stream("GET", url, headers=headers(actors["customers"][0])) as stream:
                        assert stream.status_code == 200
                        assert stream.headers["content-type"].startswith("text/event-stream")
                        lines = stream.iter_lines()
                        assert next(lines) == "event: tracking"
                        initial = json.loads(next(lines).removeprefix("data: "))
                        assert initial["status"] == "READY"
                        assert initial["eta_minutes"] > 0
                        assert next(lines) == ""
                        assert next(lines) == ": heartbeat"
                        assert next(lines) == ""
                        assert client.post(f"/api/riders/{rid}/location", headers=headers(rider),
                                           json={"lat": 25.01, "lng": 70}).status_code == 200
                        assert next(lines) == "event: tracking"
                        moved = json.loads(next(lines).removeprefix("data: "))
                        assert moved["rider_location"]["lat"] == pytest.approx(25.01)
                        assert status(client, rider, oid, "PICKED_UP").status_code == 200
                        assert status(client, rider, oid, "DELIVERED").status_code == 200
                        states = [json.loads(line.removeprefix("data: ")) for line in lines if line.startswith("data: ")]
                        assert states[-1]["status"] == "DELIVERED"
                        assert states[-1]["eta_minutes"] == 0
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                assert not thread.is_alive()
