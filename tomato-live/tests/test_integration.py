"""Run only against dedicated local services with RUN_INTEGRATION=1."""
import os
import time
import json
import uuid
import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import now
from app.db import Session
from app.models import Offer, Order, DispatchJob
from app.dispatch import process_one
from app.main import app

pytestmark = pytest.mark.skipif(os.getenv("RUN_INTEGRATION")!="1",reason="requires real PostgreSQL and Redis")

def headers(a):
    return {"Authorization":"Bearer "+a["token"]}

def create(c, actors, key=None):
    h=dict(headers(actors["customers"][0]), **{"Idempotency-Key":key or str(uuid.uuid4())})
    body={"restaurant_id":actors["restaurants"][0]["id"],"total":100,"delivery_location":{"lat":13.09,"lng":80.28}}
    return c.post("/api/orders",json=body,headers=h)

def status(c,a,oid,state):
    return c.post(f"/api/orders/{oid}/status",json={"status":state},headers=headers(a))

def pay(c,oid,event_id=None):
    raw=json.dumps({"id":event_id or str(uuid.uuid4()),"type":"payment.succeeded","data":{"order_id":oid,"amount":100}}).encode()
    t=int(time.time())
    digest=hmac.new(os.environ["WEBHOOK_SECRET"].encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
    return c.post("/api/payments/webhook",content=raw,headers={"X-Signature":f"t={t},v1={digest}","Content-Type":"application/json"})

def seed(c,n=1,capacity=1):
    r=c.post("/api/eval/actors",json={"riders":n,"restaurants":1,"customers":1,"near":{"lat":13.08,"lng":80.27},"rider_capacity":capacity})
    assert r.status_code==200,r.text
    return r.json()

def ready(c,a):
    r=create(c,a)
    assert r.status_code==201,r.text
    oid=r.json()["id"]
    assert status(c,a["restaurants"][0],oid,"ACCEPTED").status_code==409
    assert pay(c,oid).status_code==200
    for state in ("ACCEPTED","READY"):
        assert status(c,a["restaurants"][0],oid,state).status_code==200
    return oid

def test_payment_idempotency_and_permissions():
    with TestClient(app) as c:
        a=seed(c,0)
        key=str(uuid.uuid4())
        with ThreadPoolExecutor(max_workers=5) as ex:
            responses=list(ex.map(lambda _:create(c,a,key),range(5)))
        assert sorted(x.status_code for x in responses)==[200,200,200,200,201]
        oid=responses[0].json()["id"]
        assert len({x.json()["id"] for x in responses})==1
        assert status(c,a["customers"][0],oid,"ACCEPTED").status_code==403
        assert status(c,a["restaurants"][0],oid,"ACCEPTED").status_code==409
        assert c.post("/api/payments/webhook",json={},headers={"X-Signature":"t=1,v1=fake"}).status_code==401
        event=str(uuid.uuid4())
        assert pay(c,oid,event).status_code==200
        assert pay(c,oid,event).status_code==409
        assert status(c,a["restaurants"][0],oid,"ACCEPTED").status_code==200

def test_capacity_parallel_and_duplicate_accept():
    with TestClient(app) as c:
        # Isolate coordinates from previous tests.
        a=seed(c,1,1)
        oid1,oid2=ready(c,a),ready(c,a)
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(lambda _:process_one(),range(8)))
        rid=a["riders"][0]["id"]
        h=headers(a["riders"][0])
        offers=c.get(f"/api/riders/{rid}/offers",headers=h).json()["offers"]
        assert len(offers)==1
        offer=offers[0]
        url=f"/api/riders/{rid}/offers/{offer['offer_id']}/accept"
        with ThreadPoolExecutor(max_workers=6) as ex:
            results=list(ex.map(lambda _:c.post(url,headers=h),range(6)))
        assert all(r.status_code==200 for r in results),[r.text for r in results]
        with Session() as s:
            count=s.scalar(select(func.count()).select_from(Order).where(Order.rider_id==rid,Order.status.in_(("READY","PICKED_UP"))))
            assert count==1
        oid=offer["order_id"]
        assert status(c,a["riders"][0],oid,"PICKED_UP").status_code==200
        assert status(c,a["riders"][0],oid,"DELIVERED").status_code==200

def test_late_accept():
    with TestClient(app) as c:
        a=seed(c,1,2)
        oid=ready(c,a)
        # Simulate a timed-out offer directly, avoiding a 30-second test delay.
        rid=a["riders"][0]["id"]
        with Session.begin() as s:
            offer=Offer(order_id=oid,rider_id=rid,status="PENDING",expires_at=now()-timedelta(seconds=1))
            s.add(offer);s.flush();offer_id=offer.id
        r=c.post(f"/api/riders/{rid}/offers/{offer_id}/accept",headers=headers(a["riders"][0]))
        assert r.status_code==409,r.text
        assert r.json()["error"]["code"]=="OFFER_EXPIRED"

def test_nearest_expiry_fallback_and_tracking():
    from app.location import redis, SEEN
    with TestClient(app) as c:
        # Far from the other tests, in a fresh geographic cluster.
        a=c.post("/api/eval/actors",json={"riders":3,"restaurants":1,"customers":1,
            "near":{"lat":11.0,"lng":77.0},"rider_capacity":2}).json()
        nearest,second,stale=a["riders"]
        for r,lat in [(nearest,11.001),(second,11.01),(stale,11.0)]:
            assert c.post(f"/api/riders/{r['id']}/location",json={"lat":lat,"lng":77},headers=headers(r)).status_code==200
        redis.zadd(SEEN,{stale["id"]:time.time()-61})
        oid=ready(c,a)
        # Earlier due jobs can still be in this test DB, so process until this offer exists.
        for _ in range(15):
            process_one()
            with Session() as s:
                pending=s.scalar(select(Offer).where(Offer.order_id==oid,Offer.status=="PENDING"))
                if pending:
                    break
        assert pending.rider_id==nearest["id"]
        old_id=pending.id
        with Session.begin() as s:
            o=s.get(Offer,old_id)
            o.expires_at=now()-timedelta(seconds=1)
            s.get(DispatchJob,oid).run_at=now()-timedelta(seconds=1)
        for _ in range(15):
            process_one()
            with Session() as s:
                pending=s.scalar(select(Offer).where(Offer.order_id==oid,Offer.status=="PENDING"))
                if pending and pending.id!=old_id:
                    break
        assert pending.rider_id==second["id"]
        assert c.post(f"/api/riders/{nearest['id']}/offers/{old_id}/accept",headers=headers(nearest)).status_code==409
        assert c.post(f"/api/riders/{second['id']}/offers/{pending.id}/accept",headers=headers(second)).status_code==200
        snapshot=c.get(f"/api/orders/{oid}",headers=headers(a["customers"][0])).json()
        assert snapshot["rider_location"]["online"] and snapshot["eta_minutes"]>0
        support=c.post("/api/support/ask",headers=headers(a["customers"][0]),json={"order_id":oid,"question":"Where is my order?"}).json()
        assert support["status"]=="READY" and support["tool_calls"]
        assert status(c,second,oid,"PICKED_UP").status_code==200
        assert status(c,second,oid,"DELIVERED").status_code==200
        stream=c.get(f"/api/orders/{oid}/track",headers=headers(a["customers"][0]))
        assert stream.status_code==200 and "event: tracking" in stream.text and '"status": "DELIVERED"' in stream.text
