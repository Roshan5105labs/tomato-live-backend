import hashlib
import hmac
import secrets
from datetime import timedelta
import jwt
from fastapi import Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app.config import now, secret
from app.db import Session
from app.models import Actor
from app.errors import fail

def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    return f"{salt}:{digest}"

def check_password(password, stored):
    if not stored:
        return False
    salt, digest = stored.split(":")
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    return hmac.compare_digest(digest, actual)

def token(actor):
    return jwt.encode({"sub": actor.id, "role": actor.role, "iat": now(),
                       "exp": now() + timedelta(days=2)}, secret("JWT_SECRET"), algorithm="HS256")

bearer = HTTPBearer(auto_error=False)

def current_actor(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not credentials or credentials.scheme.lower() != "bearer":
        fail(401, "UNAUTHORIZED", "Bearer token required")
    try:
        data = jwt.decode(credentials.credentials, secret("JWT_SECRET"), algorithms=["HS256"], options={"require": ["exp", "sub", "role"]})
    except jwt.InvalidTokenError:
        fail(401, "UNAUTHORIZED", "Invalid or expired token")
    with Session() as s:
        actor = s.get(Actor, data["sub"])
        if not actor or actor.role != data["role"]:
            fail(401, "UNAUTHORIZED", "Unknown actor")
        return actor

def role(actor, *allowed):
    if actor.role not in allowed:
        fail(403, "FORBIDDEN", "Role not permitted")

def own_rider(actor, rider_id):
    if actor.role != "admin" and (actor.role != "rider" or actor.id != rider_id):
        fail(403, "FORBIDDEN", "Not your rider account")

def order_access(actor, order):
    if actor.role == "admin" or actor.id in (order.customer_id, order.restaurant_id, order.rider_id):
        return
    fail(403, "FORBIDDEN", "Not associated with this order")
