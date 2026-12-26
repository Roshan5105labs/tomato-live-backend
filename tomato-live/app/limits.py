import time
from app.location import redis
from app.errors import fail

def limit(actor_id, endpoint, requests_per_minute):
    # Atomic counter and expiration, using a per-actor fixed time window.
    key = f"tomato:limit:{endpoint}:{actor_id}:{int(time.time()//60)}"
    n = redis.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],70) end; return n",1,key)
    if n > requests_per_minute:
        fail(429,"RATE_LIMITED","Too many requests; retry next minute")
