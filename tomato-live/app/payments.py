import hashlib
import hmac
import time
import re
from sqlalchemy.dialects.postgresql import insert
from app.config import secret
from app.errors import fail
from app.dispatch import lock_order
from app.models import PaymentEvent

def verify(raw, signature, *, at=None):
    try:
        parts = dict(part.strip().split("=", 1) for part in signature.split(","))
        stamp = int(parts["t"])
        digest = parts["v1"]
    except (ValueError, KeyError, AttributeError):
        fail(401, "INVALID_SIGNATURE", "Malformed webhook signature")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        fail(401, "INVALID_SIGNATURE", "Invalid signature encoding")
    if abs((time.time() if at is None else at) - stamp) > 300:
        fail(401, "STALE_SIGNATURE", "Webhook timestamp outside five-minute window")
    expected = hmac.new(secret("WEBHOOK_SECRET").encode(), str(stamp).encode()+b"."+raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, digest):
        fail(401, "INVALID_SIGNATURE", "Webhook signature does not match")

def apply_payment(s, event):
    order = lock_order(s, event.data.order_id)
    if order.total != event.data.amount:
        fail(422, "AMOUNT_MISMATCH", "Payment amount does not match order total")
    inserted = s.scalar(insert(PaymentEvent).values(id=event.id, order_id=order.id)
                        .on_conflict_do_nothing(index_elements=["id"]).returning(PaymentEvent.id))
    if not inserted:
        fail(409, "REPLAYED_EVENT", "Payment event has already been processed")
    if order.status == "CANCELLED":
        fail(409, "ORDER_CANCELLED", "Cannot pay a cancelled order")
    order.paid = True
    from app.config import now
    order.updated_at = now()
    return order
