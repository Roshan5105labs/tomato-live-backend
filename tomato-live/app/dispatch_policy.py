"""Optional dispatch policies; no writes or locks on other riders' orders."""
import time
import logging
from collections import defaultdict
from datetime import timedelta
from sqlalchemy import case, select
from app.config import flag, now
from app.models import DispatchJob, Order
from app.location import nearby, position
from app.routing import plan_route, surge_priority

ACTIVE = ("READY", "PICKED_UP")
# Process-local advisory cache: the queue stays authoritative in PostgreSQL.
_cache = (0., ())


def due_job(s):
    global _cache
    at = now()
    query = select(DispatchJob).where(DispatchJob.completed.is_(False), DispatchJob.run_at <= at)
    priority = ()
    if flag("ENABLE_SURGE_DISPATCH"):
        tick = time.monotonic()
        if tick >= _cache[0]:
            sample = s.execute(select(DispatchJob.order_id, Order.pickup_lat, Order.pickup_lng)
                .join(Order, Order.id == DispatchJob.order_id)
                .where(DispatchJob.completed.is_(False), DispatchJob.run_at <= at,
                       Order.status == "READY", Order.rider_id.is_(None))
                .order_by(DispatchJob.run_at, DispatchJob.order_id).limit(32)).all()
            zones, centers = defaultdict(list), {}
            for oid, lat, lng in sample:
                zone = (round(lat / .02), round(lng / .02))
                zones[zone].append(oid)
                centers.setdefault(zone, (lat, lng))
            # Query only sizable clusters, at most four GEO lookups per second.
            hot = sorted((z for z in zones if len(zones[z]) >= 3), key=lambda z: -len(zones[z]))[:4]
            supplies = {z: len(nearby(*centers[z])) for z in hot}
            ids = surge_priority(zones, supplies)
            if ids and not _cache[1]:
                logging.getLogger(__name__).info("Surge priority active: %s due jobs", len(ids))
            _cache = (tick + 1., ids)
        priority = _cache[1]
    if priority:
        # Old due jobs (including retries/expired offers) retain FIFO precedence.
        query = query.order_by(case((DispatchJob.run_at <= at - timedelta(seconds=5), 0),
                                    (DispatchJob.order_id.in_(priority), 1), else_=2))
    return s.scalar(query.order_by(DispatchJob.run_at, DispatchJob.order_id).limit(1)
                    .with_for_update(skip_locked=True))


def assigned_orders(s, rider_id):
    return list(s.scalars(select(Order).where(Order.rider_id == rider_id, Order.status.in_(ACTIVE))))


def rider_plan(s, rider_id, pos=None):
    pos = pos if pos is not None else position(rider_id)
    if not pos or not pos["online"]:
        return {"batched": False, "stops": [], "reason": "RIDER_OFFLINE"}
    orders = assigned_orders(s, rider_id)
    if not orders:
        return {"batched": False, "stops": [], "reason": "NO_ACTIVE_ORDERS"}
    plan = plan_route(orders, (pos["lat"], pos["lng"]))
    return plan or {"batched": False, "stops": [], "reason": "NO_COMPATIBLE_ROUTE"}
