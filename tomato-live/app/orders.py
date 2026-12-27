import hashlib
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from app.models import Actor, Order, Offer, DispatchJob, uid
from app.auth import role
from app.errors import fail
from app.config import now, flag
from app.dispatch import lock_order, lock_rider
from app.dispatch_policy import rider_plan
from app.location import position, estimate

TRANSITIONS = {"PLACED": "ACCEPTED", "ACCEPTED": "READY", "READY": "PICKED_UP", "PICKED_UP": "DELIVERED"}
TERMINAL = {"CANCELLED", "DELIVERED"}

def serialize(order):
    return {"id": order.id, "status": order.status, "total": float(order.total),
            "customer_id": order.customer_id, "restaurant_id": order.restaurant_id,
            "rider_id": order.rider_id, "paid": order.paid, "payment_status": "PAID" if order.paid else "PENDING",
            "pickup_location": {"lat": order.pickup_lat, "lng": order.pickup_lng},
            "delivery_location": {"lat": order.delivery_lat, "lng": order.delivery_lng} if order.delivery_lat is not None else None,
            "created_at": order.created_at.isoformat(), "updated_at": order.updated_at.isoformat()}

def snapshot(order, session=None):
    pos = position(order.rider_id)
    eta = estimate(order, pos)
    if (session is not None and flag("ENABLE_ROUTE_BATCHING") and eta is not None
            and order.status in ("READY", "PICKED_UP")):
        route = rider_plan(session, order.rider_id, pos)
        if route.get("batched"):
            eta = route["eta_minutes_by_order"].get(order.id, eta)
    return dict(serialize(order), rider_location=pos, eta_minutes=eta)

def create_order(s, actor, data, key):
    role(actor, "customer", "admin")
    customer_id = data.customer_id if actor.role == "admin" else actor.id
    if not customer_id or (actor.role == "customer" and data.customer_id not in (None, actor.id)):
        fail(403, "FORBIDDEN", "Invalid customer")
    customer = s.get(Actor, customer_id)
    restaurant = s.get(Actor, data.restaurant_id)
    if not customer or customer.role != "customer" or not restaurant or restaurant.role != "restaurant":
        fail(404, "NOT_FOUND", "Customer or restaurant does not exist")
    if restaurant.lat is None or restaurant.lng is None:
        fail(409, "RESTAURANT_LOCATION", "Restaurant location is missing")
    digest = hashlib.sha256(data.model_dump_json(exclude={"customer_id"}).encode()).hexdigest()
    at = now()
    p = data.delivery_location
    stmt = insert(Order).values(id=uid(),customer_id=customer_id,restaurant_id=restaurant.id,
        total=data.total, paid=False, status="PLACED", pickup_lat=restaurant.lat, pickup_lng=restaurant.lng,
        delivery_lat=p.lat if p else None, delivery_lng=p.lng if p else None, created_at=at, updated_at=at,
        idempotency_key=key, request_hash=digest).on_conflict_do_nothing(index_elements=["customer_id", "idempotency_key"]).returning(Order.id)
    created_id = s.scalar(stmt)
    order = s.get(Order, created_id) if created_id else s.scalar(select(Order).where(Order.customer_id==customer_id, Order.idempotency_key==key))
    if order.request_hash != digest:
        fail(409, "IDEMPOTENCY_CONFLICT", "Key was already used with a different payload")
    return order, bool(created_id)

def transition(s, actor, order_id, target):
    order = lock_order(s, order_id)
    admin = actor.role == "admin"
    restaurant = actor.role == "restaurant" and actor.id == order.restaurant_id
    customer = actor.role == "customer" and actor.id == order.customer_id
    rider = actor.role == "rider" and actor.id == order.rider_id
    if target == "CANCELLED":
        if not (admin or restaurant or customer):
            fail(403, "FORBIDDEN", "Cannot cancel this order")
        if order.status == target:
            return order
        if order.status not in ("PLACED", "ACCEPTED", "READY"):
            fail(409, "ILLEGAL_TRANSITION", "Cannot cancel after pickup")
        if order.rider_id:
            lock_rider(s, order.rider_id)
        pending = s.scalar(select(Offer).where(Offer.order_id == order.id, Offer.status=="PENDING"))
        if pending:
            lock_rider(s, pending.rider_id)
            pending.status = "CANCELLED"
    else:
        if target in ("ACCEPTED", "READY"):
            if not (restaurant or admin):
                fail(403, "FORBIDDEN", "Only the restaurant/admin can accept or mark ready")
        elif target in ("PICKED_UP", "DELIVERED"):
            if not (rider or admin):
                fail(403, "FORBIDDEN", "Only assigned rider/admin can update delivery")
        else:
            fail(409, "ILLEGAL_TRANSITION", "Cannot return to PLACED")
        if order.status == target:
            return order
        if TRANSITIONS.get(order.status) != target:
            fail(409, "ILLEGAL_TRANSITION", f"Cannot transition from {order.status} to {target}")
        if target == "ACCEPTED" and not order.paid:
            fail(409, "PAYMENT_REQUIRED", "Order must be paid before acceptance")
        if target in ("PICKED_UP", "DELIVERED"):
            if not order.rider_id:
                fail(409, "NO_RIDER", "Order has no assigned rider")
            lock_rider(s, order.rider_id)
        if target == "READY":
            order.ready_at = now()
            s.add(DispatchJob(order_id=order.id, run_at=now()))
    order.status = target
    order.updated_at = now()
    return order
