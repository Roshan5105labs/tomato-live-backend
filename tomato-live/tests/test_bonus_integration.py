"""Run against disposable PostgreSQL/Redis only. Never target the live database."""
import os
import uuid
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.config import now
from app.db import Session
from app.models import Order, DispatchJob
from app.dispatch import process_one
from app import dispatch_policy
from app.main import app
from test_integration import headers, status, pay

pytestmark = pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires real PostgreSQL and Redis")


def actors(c, lat, lng, riders=1):
    r = c.post("/api/eval/actors", json={"riders":riders,"restaurants":1,"customers":1,"near":{"lat":lat,"lng":lng},"rider_capacity":2})
    assert r.status_code == 200, r.text
    return r.json()


def ready(c, a, lat, lng):
    h = dict(headers(a["customers"][0]), **{"Idempotency-Key":str(uuid.uuid4())})
    r = c.post("/api/orders", headers=h, json={"restaurant_id":a["restaurants"][0]["id"],"total":100,"delivery_location":{"lat":lat,"lng":lng}})
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    assert pay(c,oid).status_code == 200
    for state in ("ACCEPTED","READY"):
        assert status(c,a["restaurants"][0],oid,state).status_code == 200
    return oid


def test_bonus_batch_honors_capacity_and_route(monkeypatch):
    monkeypatch.setenv("ENABLE_ROUTE_BATCHING","true")
    monkeypatch.setenv("ENABLE_SURGE_DISPATCH","false")
    with TestClient(app) as c:
        a = actors(c,8.,74.)
        r = a["riders"][0]
        ids = [ready(c,a,8.01+i*.001,74.) for i in range(3)]
        endpoint = f"/api/riders/{r['id']}/offers"
        for _ in range(25):
            process_one()
            offers = c.get(endpoint,headers=headers(r)).json()["offers"]
            if len(offers) == 2:
                break
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: process_one(),range(6)))
        offers = c.get(endpoint,headers=headers(r)).json()["offers"]
        assert len(offers) == 2
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda o: c.post(f"{endpoint}/{o['offer_id']}/accept", headers=headers(r)),offers))
        assert all(x.status_code == 200 for x in results)
        with Session() as s:
            assert len(list(s.scalars(select(Order).where(Order.rider_id==r['id'],Order.status=='READY')))) == 2
        url=f"/api/riders/{r['id']}/route"
        assert c.get(url,headers=headers(a['customers'][0])).status_code == 403
        route=c.get(url,headers=headers(r)).json()
        assert route['batched'] and len(route['stops']) == 4
        assert [x['type'] for x in route['stops']] == ['PICKUP','PICKUP','DELIVERY','DELIVERY']
        for stop in route['stops']:
            assert status(c,r,stop['order_id'],'PICKED_UP' if stop['type']=='PICKUP' else 'DELIVERED').status_code == 200
        for oid in set(ids)-{x['order_id'] for x in offers}:
            assert status(c,a['customers'][0],oid,'CANCELLED').status_code == 200
        with Session.begin() as s:
            for oid in ids:
                s.get(DispatchJob,oid).completed = True


def test_bonus_surge_priority_and_age_guard(monkeypatch):
    monkeypatch.setenv("ENABLE_SURGE_DISPATCH","true")
    monkeypatch.setattr(dispatch_policy,"_cache",(0.,()))
    with TestClient(app) as c:
        low = actors(c,9.,75.,riders=3)
        hot = actors(c,10.,77.)
        older = ready(c,low,9.01,75.)
        hot_ids = [ready(c,hot,10.01,77.) for _ in range(3)]
        with Session.begin() as s:
            # Give the normal zone a small FIFO head start, inside the age guard.
            s.get(DispatchJob,older).run_at=now()-timedelta(seconds=1)
            for oid in hot_ids:
                s.get(DispatchJob,oid).run_at=now()-timedelta(milliseconds=200)
            s.flush()
            # A real DB/Redis-backed pressure calculation changes the queue order.
            chosen=dispatch_policy.due_job(s)
            assert chosen.order_id in hot_ids
            s.get(DispatchJob,older).run_at=now()-timedelta(seconds=6)
            s.flush()
            assert dispatch_policy.due_job(s).order_id==older
        for a,ids in ((low,[older]),(hot,hot_ids)):
            for oid in ids:
                assert status(c,a['customers'][0],oid,'CANCELLED').status_code==200
        with Session.begin() as s:
            for oid in [older]+hot_ids:
                s.get(DispatchJob,oid).completed=True


def test_location_rate_limit_isolated_per_rider():
    import time
    from app.location import redis
    with TestClient(app) as c:
        a=actors(c,7.,73.,riders=2)
        first,second=a['riders']
        minute=int(time.time()//60)
        keys=[f"tomato:limit:location:{first['id']}:{m}" for m in (minute,minute+1)]
        try:
            for key in keys:
                redis.set(key,120,ex=70)
            body={"lat":7.,"lng":73.}
            refused=c.post(f"/api/riders/{first['id']}/location",json=body,headers=headers(first))
            assert refused.status_code==429 and refused.json()['error']['code']=='RATE_LIMITED'
            assert c.post(f"/api/riders/{second['id']}/location",json=body,headers=headers(second)).status_code==200
        finally:
            redis.delete(*keys)
