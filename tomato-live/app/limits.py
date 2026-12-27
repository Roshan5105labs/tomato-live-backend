import time
from app.location import redis
from app.errors import fail

def _consume(endpoint, subject, quota, window, cost, timestamp, message):
    bucket, elapsed = divmod(timestamp, window)
    key = f"tomato:limit:{endpoint}:{subject}:{bucket}"
    allowed = redis.eval(
        """
        local used = tonumber(redis.call('GET', KEYS[1]) or '0')
        local cost = tonumber(ARGV[1])
        if used + cost > tonumber(ARGV[2]) then return 0 end
        if used == 0 then
            redis.call('SET', KEYS[1], cost, 'EX', ARGV[3])
        else
            redis.call('INCRBY', KEYS[1], cost)
        end
        return 1
        """,
        1, key, cost, quota, window + 10,
    )
    if not allowed:
        fail(429, "RATE_LIMITED", message, headers={"Retry-After": str(window - elapsed)})


def limit(actor_id, endpoint, requests_per_minute):
    _consume(endpoint, actor_id, requests_per_minute, 60, 1, int(time.time()),
             "Too many requests; retry next minute")


def limit_eval(client_ip, actor_count):
    timestamp = int(time.time())
    _consume("eval-requests", client_ip, 20, 60, 1, timestamp,
             "Too many evaluation requests; retry next minute")
    if actor_count:
        _consume("eval-actors", client_ip, 3000, 60, actor_count, timestamp,
                 "Evaluation actor quota reached; retry next minute")
        _consume("eval-actors", "global", 12000, 3600, actor_count, timestamp,
                 "Global evaluation actor quota reached; retry next hour")
