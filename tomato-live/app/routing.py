"""Small, deterministic, dependency-free route and surge heuristics."""
from itertools import permutations
from math import asin, ceil, cos, radians, sin, sqrt


def distance_km(a, b):
    phi1, phi2 = map(radians, (a[0], b[0]))
    h = sin((phi2 - phi1) / 2) ** 2 + cos(phi1) * cos(phi2) * sin(radians(b[1] - a[1]) / 2) ** 2
    return 6371 * 2 * asin(sqrt(min(1, max(0, h))))


def plan_route(orders, origin):
    """Enumerate at most 4! stops; only feasible pickup-before-drop routes survive.

    For two orders, each customer may incur at most max(1.5km, 35% of its
    direct remaining distance) of additional travel. A batch must not drive
    farther than the sum of the independent trips from the current location.
    """
    orders = sorted(orders, key=lambda order: order.id)
    if not orders or len(orders) > 2 or origin is None:
        return None
    stops, direct = [], {}
    for order in orders:
        if order.status not in ("READY", "PICKED_UP"):
            return None
        drop = (order.delivery_lat, order.delivery_lng)
        if None in drop:
            return None
        if order.status == "READY":
            pickup = (order.pickup_lat, order.pickup_lng)
            stops.append((order.id, "PICKUP", pickup))
            direct[order.id] = distance_km(origin, pickup) + distance_km(pickup, drop)
        else:
            direct[order.id] = distance_km(origin, drop)
        stops.append((order.id, "DELIVERY", drop))
    best = None
    for sequence in permutations(stops):
        picked = {order.id for order in orders if order.status == "PICKED_UP"}
        current, km, pickups, eta, traveled, output = origin, 0., 0, {}, {}, []
        for oid, kind, point in sequence:
            if kind == "DELIVERY" and (oid not in picked or (len(orders) == 2 and len(picked) != 2)):
                break
            km += distance_km(current, point)
            current = point
            if kind == "PICKUP":
                pickups += 1
                picked.add(oid)
            else:
                traveled[oid] = km
                eta[oid] = max(1, ceil(km * 1.25 / 22 * 60 + 2 * pickups))
            output.append({"order_id": oid, "type": kind, "lat": point[0], "lng": point[1]})
        else:
            if len(orders) == 2 and (km > sum(direct.values()) + 1e-8 or any(
                traveled[oid] - direct[oid] > max(1.5, .35 * direct[oid]) + 1e-8 for oid in direct
            )):
                continue
            score = (km, sum(eta.values()))
            if best is None or score < best[0]:
                best = (score, {"batched": len(orders) == 2, "stops": output,
                    "distance_km": round(km, 3), "eta_minutes_by_order": eta})
    return best[1] if best else None


def surge_priority(zones, supply):
    """Return IDs from serviceable zones with at least 3 jobs and >=2 jobs/rider.

    `zones` is a bounded sample of due work, not a citywide demand estimate.
    Keep original FIFO order within each zone. Zero-supply zones retry normally.
    """
    ranked = []
    for zone, ids in zones.items():
        online = supply.get(zone, 0)
        if online and len(ids) >= 3 and len(ids) >= 2 * online:
            ranked.append((len(ids) / online, tuple(ids)))
    return tuple(oid for _, ids in sorted(ranked, key=lambda item: -item[0]) for oid in ids)
