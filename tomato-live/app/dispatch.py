from datetime import timedelta
from sqlalchemy import select, func
from app.config import now, OFFER_SECONDS
from app.db import Session
from app.models import Actor, Order, Offer, DispatchJob
from app.location import nearby, online
from app.errors import fail

ACTIVE = ("READY", "PICKED_UP")

def lock_order(s, order_id):
    order = s.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if not order:
        fail(404, "NOT_FOUND", "Order not found")
    return order

def lock_rider(s, rider_id, skip_locked=False):
    return s.scalar(select(Actor).where(Actor.id == rider_id, Actor.role == "rider").with_for_update(skip_locked=skip_locked))

def load(s, rider_id, at, exclude_offer=None):
    assigned = s.scalar(select(func.count()).select_from(Order).where(Order.rider_id == rider_id, Order.status.in_(ACTIVE)))
    q = select(func.count()).select_from(Offer).where(Offer.rider_id == rider_id, Offer.status == "PENDING", Offer.expires_at > at)
    if exclude_offer:
        q = q.where(Offer.id != exclude_offer)
    return assigned + s.scalar(q)

def process_one():
    with Session.begin() as s:
        job = s.scalar(select(DispatchJob).where(DispatchJob.completed.is_(False), DispatchJob.run_at <= now())
                       .order_by(DispatchJob.run_at).limit(1).with_for_update(skip_locked=True))
        if not job:
            return False
        order = lock_order(s, job.order_id)
        if order.status != "READY" or order.rider_id:
            job.completed = True
            return True
        pending = s.scalar(select(Offer).where(Offer.order_id == order.id, Offer.status == "PENDING"))
        if pending:
            if pending.expires_at > now():
                job.run_at = pending.expires_at
                return True
            pending.status = "EXPIRED"
            s.flush()
        attempted = set(s.scalars(select(Offer.rider_id).where(Offer.order_id == order.id, Offer.status == "EXPIRED")))
        candidates = nearby(order.pickup_lat, order.pickup_lng)
        # Prefer riders who have not already timed out. Retry previous riders only
        # when no untried eligible rider remains (including capacity checks).
        for rider_id in sorted(candidates, key=lambda r: r in attempted):
            rider = lock_rider(s, rider_id, skip_locked=True)
            if not rider or not online(rider.id):
                continue
            at = now()
            if load(s, rider.id, at) >= rider.capacity:
                continue
            expiry = at + timedelta(seconds=OFFER_SECONDS)
            s.add(Offer(order_id=order.id, rider_id=rider.id, expires_at=expiry))
            job.run_at = expiry
            return True
        job.run_at = now() + timedelta(seconds=2)
        return True

def accept_offer(s, rider_id, offer_id):
    meta = s.get(Offer, offer_id)
    if not meta or meta.rider_id != rider_id:
        fail(404, "NOT_FOUND", "Offer not found")
    order = lock_order(s, meta.order_id)
    rider = lock_rider(s, rider_id)
    if not rider:
        fail(404, "NOT_FOUND", "Rider not found")
    # Refresh after acquiring locks: another transaction may have changed the offer.
    s.refresh(meta)
    if meta.status == "ACCEPTED" and order.rider_id == rider_id:
        return order
    at = now()
    if meta.status != "PENDING" or meta.expires_at <= at:
        fail(409, "OFFER_EXPIRED", "Offer is no longer available")
    if order.status != "READY" or order.rider_id:
        fail(409, "ORDER_UNAVAILABLE", "Order is no longer available")
    if not online(rider_id):
        fail(409, "RIDER_OFFLINE", "Send a fresh location before accepting")
    if load(s, rider_id, at, exclude_offer=offer_id) >= rider.capacity:
        fail(409, "CAPACITY", "Rider has reached capacity")
    meta.status = "ACCEPTED"
    order.rider_id = rider_id
    order.updated_at = at
    return order
