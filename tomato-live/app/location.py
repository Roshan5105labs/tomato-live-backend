import math
import time
from redis import Redis
from app.config import REDIS_URL, OFFLINE_SECONDS, RADIUS_KM

redis = Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)
GEO = "tomato:rider:geo"
SEEN = "tomato:rider:seen"

def ping(rider_id, lat, lng):
    timestamp = time.time()
    with redis.pipeline(transaction=True) as p:
        p.geoadd(GEO, (lng, lat, rider_id))
        p.zadd(SEEN, {rider_id: timestamp})
        p.execute()
    return timestamp

def online(rider_id):
    seen = redis.zscore(SEEN, rider_id)
    return seen is not None and time.time() - seen < OFFLINE_SECONDS

def nearby(lat, lng):
    ids = redis.geosearch(GEO, longitude=lng, latitude=lat, radius=RADIUS_KM, unit="km", sort="ASC")
    if not ids:
        return []
    timestamps = redis.zmscore(SEEN, ids)
    cutoff = time.time() - OFFLINE_SECONDS
    return [r for r, t in zip(ids, timestamps) if t is not None and t > cutoff]

def position(rider_id):
    if not rider_id:
        return None
    with redis.pipeline(transaction=True) as p:
        p.geopos(GEO, rider_id)
        p.zscore(SEEN, rider_id)
        pos, seen = p.execute()
    if not pos or not pos[0] or seen is None:
        return None
    lng, lat = pos[0]
    return {"lat": lat, "lng": lng, "last_seen": seen, "online": time.time() - seen < OFFLINE_SECONDS}

def distance_km(a, b, c, d):
    phi1, phi2 = math.radians(a), math.radians(c)
    x = math.sin((phi2-phi1)/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(math.radians(d-b)/2)**2
    return 6371 * 2 * math.asin(math.sqrt(min(1, x)))

def estimate(order, pos):
    if order.status == "DELIVERED":
        return 0
    if not pos or not pos["online"] or order.status not in ("READY", "PICKED_UP"):
        return None
    if order.delivery_lat is None:
        return None
    if order.status == "READY":
        km = distance_km(pos["lat"], pos["lng"], order.pickup_lat, order.pickup_lng)
        km += distance_km(order.pickup_lat, order.pickup_lng, order.delivery_lat, order.delivery_lng)
        return max(1, math.ceil(km * 1.25 / 22 * 60 + 2))
    km = distance_km(pos["lat"], pos["lng"], order.delivery_lat, order.delivery_lng)
    return max(1, math.ceil(km * 1.25 / 22 * 60))
