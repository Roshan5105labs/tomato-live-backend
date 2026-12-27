import asyncio
import json
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from starlette.exceptions import HTTPException
from starlette.concurrency import run_in_threadpool
from pydantic import ValidationError
from app.db import Session, init_db
from app.models import Actor, Order, Offer, uid
from app.auth import current_actor, role, own_rider, order_access, token, hash_password, check_password
from app.config import flag, now, secret
from app.schemas import CreateOrder, StatusUpdate, Point, EvalActors, Login, SupportRequest, PaymentEventInput
from app.errors import APIError, fail
from app.location import redis, ping
from app.orders import create_order, transition, serialize, snapshot
from app.dispatch import accept_offer
from app.dispatch_policy import rider_plan
from app.payments import verify, apply_payment
from app.support import answer
from app.limits import limit, limit_eval

def seed_demo():
    password = os.getenv("DEMO_PASSWORD")
    if not flag("ENABLE_DEMO") or not password:
        return
    with Session.begin() as s:
        for kind in ("customer", "restaurant", "rider", "admin"):
            s.execute(insert(Actor).values(id=uid(), role=kind, email=f"demo-{kind}@example.test",
                password=hash_password(password), capacity=2 if kind == "rider" else 0,
                lat=13.0827, lng=80.2707).on_conflict_do_nothing(index_elements=["email"]))

@asynccontextmanager
async def lifespan(app):
    secret("JWT_SECRET")
    secret("WEBHOOK_SECRET")
    await run_in_threadpool(init_db)
    await run_in_threadpool(seed_demo)
    yield

app = FastAPI(
    title="Tomato Live",
    version="1.0.0",
    description="Transactional order dispatch and live delivery tracking.",
    lifespan=lifespan,
    strict_content_type=False,
)

def error(status, code, message, details=None, *, headers=None):
    body = {"error":{"code":code,"message":message}}
    if details:
        body["error"]["details"] = details
    return JSONResponse(status_code=status, content=body, headers=headers)

@app.exception_handler(APIError)
async def api_error(request, exc):
    return error(exc.status, exc.code, exc.message, headers=exc.headers)

@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return error(422, "VALIDATION_ERROR", "Invalid request", [{"field":".".join(map(str,e["loc"])),"message":e["msg"]} for e in exc.errors()])

@app.exception_handler(HTTPException)
async def http_error(request, exc):
    if exc.status_code == 413:
        return error(413, "BODY_TOO_LARGE", "Request body too large")
    return error(exc.status_code, "HTTP_ERROR", str(exc.detail))

@app.exception_handler(Exception)
async def unexpected(request, exc):
    import logging
    logging.getLogger(__name__).error("Unexpected error", exc_info=exc)
    return error(500, "INTERNAL_ERROR", "Unexpected server error")

@app.get("/")
def root():
    return {"service":"Tomato Live","docs":"/docs","health":"/health"}

@app.get("/health")
def health():
    with Session() as s:
        s.execute(text("SELECT 1"))
    redis.ping()
    return {"status":"ok","postgres":"ok","redis":"ok"}

@app.post("/api/auth/login")
def login(data: Login):
    with Session() as s:
        actor = s.scalar(select(Actor).where(Actor.email == data.email.lower()))
        if not actor or not check_password(data.password, actor.password):
            fail(401, "INVALID_CREDENTIALS", "Invalid email or password")
        return {"id":actor.id,"role":actor.role,"token":token(actor),"access_token":token(actor),"token_type":"bearer"}

@app.post("/api/eval/actors", max_body_size=16 * 1024)
def eval_actors(data: EvalActors, request: Request):
    if not flag("ENABLE_EVAL"):
        fail(404, "NOT_FOUND", "Evaluation hooks disabled")
    client_ip = request.client.host if request.client else "unknown"
    limit_eval(client_ip, data.riders + data.restaurants + data.customers)
    result = {"riders":[],"restaurants":[],"customers":[]}
    with Session.begin() as s:
        for kind, n in (("rider",data.riders),("restaurant",data.restaurants),("customer",data.customers)):
            for _ in range(n):
                a = Actor(id=uid(),role=kind,capacity=data.rider_capacity if kind=="rider" else 0,
                          lat=data.near.lat,lng=data.near.lng)
                s.add(a)
                entry = {"id":a.id,"token":token(a)}
                if kind == "rider":
                    entry["capacity"] = a.capacity
                result[kind+"s"].append(entry)
    for rider in result["riders"]:
        ping(rider["id"], data.near.lat, data.near.lng)
    return result

@app.post("/api/orders", status_code=201)
def place(data: CreateOrder, response: Response, actor=Depends(current_actor),
          idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200)):
    with Session.begin() as s:
        order, created = create_order(s, actor, data, idempotency_key)
        response.status_code = 201 if created else 200
        return serialize(order)

def read_order(order_id, actor, tracking=False):
    with Session() as s:
        order = s.get(Order, order_id)
        if not order:
            fail(404,"NOT_FOUND","Order not found")
        order_access(actor, order)
        return snapshot(order, s) if tracking else serialize(order)

@app.get("/api/orders/{id}")
def get_order(id: str, actor=Depends(current_actor)):
    return read_order(id, actor, True)

@app.post("/api/orders/{id}/status")
def update_status(id: str, data: StatusUpdate, actor=Depends(current_actor)):
    with Session.begin() as s:
        return serialize(transition(s,actor,id,data.status))

@app.post("/api/riders/{id}/location")
def update_location(id: str, data: Point, actor=Depends(current_actor)):
    own_rider(actor, id)
    limit(actor.id, "location", 120)
    with Session() as s:
        rider = s.get(Actor,id)
        if not rider or rider.role != "rider":
            fail(404,"NOT_FOUND","Rider not found")
    return {"id":id,"last_seen":ping(id,data.lat,data.lng),"online":True}

@app.get("/api/riders/{id}/offers")
def offers(id: str, actor=Depends(current_actor)):
    own_rider(actor,id)
    with Session() as s:
        pending = s.scalars(select(Offer).where(Offer.rider_id==id,Offer.status=="PENDING",Offer.expires_at>now()).order_by(Offer.created_at))
        return {"offers":[{"offer_id":o.id,"order_id":o.order_id,"expires_at":o.expires_at.isoformat()} for o in pending]}

@app.get("/api/riders/{id}/route")
def route(id: str, actor=Depends(current_actor)):
    own_rider(actor, id)
    with Session() as s:
        rider = s.get(Actor, id)
        if not rider or rider.role != "rider":
            fail(404, "NOT_FOUND", "Rider not found")
        if not flag("ENABLE_ROUTE_BATCHING"):
            fail(404, "NOT_FOUND", "Route batching is disabled")
        return rider_plan(s, id)

@app.post("/api/riders/{id}/offers/{offerId}/accept")
def accept(id: str, offerId: str, actor=Depends(current_actor)):
    own_rider(actor,id)
    with Session.begin() as s:
        return serialize(accept_offer(s,id,offerId))

@app.post("/api/payments/webhook")
async def webhook(request: Request, x_signature: str | None = Header(default=None)):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            fail(413, "BODY_TOO_LARGE", "Webhook too large")
        body.extend(chunk)
    raw = bytes(body)
    verify(raw,x_signature)
    try:
        event = PaymentEventInput.model_validate_json(raw)
    except ValidationError:
        fail(422,"VALIDATION_ERROR","Invalid payment event")
    def process():
        with Session.begin() as s:
            return serialize(apply_payment(s,event))
    return await run_in_threadpool(process)

@app.get("/api/orders/{id}/track")
async def track(id: str, request: Request, actor=Depends(current_actor)):
    initial = await run_in_threadpool(read_order,id,actor,True)
    async def stream():
        previous = None
        current = initial
        while not await request.is_disconnected():
            encoded = json.dumps(current,sort_keys=True)
            if encoded != previous:
                yield f"event: tracking\ndata: {encoded}\n\n"
                previous = encoded
            else:
                yield ": heartbeat\n\n"
            if current["status"] in ("DELIVERED","CANCELLED"):
                break
            await asyncio.sleep(1)
            try:
                current = await run_in_threadpool(read_order,id,actor,True)
            except APIError as exc:
                yield f"event: error\ndata: {json.dumps({'error':{'code':exc.code,'message':exc.message}})}\n\n"
                break
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control":"no-cache, no-transform","X-Accel-Buffering":"no"})

@app.post("/api/support/ask")
def support(data: SupportRequest, actor=Depends(current_actor)):
    limit(actor.id, "support", 30)
    with Session() as s:
        order = s.get(Order,data.order_id)
        if not order:
            fail(404,"NOT_FOUND","Order not found")
        order_access(actor,order)
        state = snapshot(order, s)
    return answer(data.question,state,order)
