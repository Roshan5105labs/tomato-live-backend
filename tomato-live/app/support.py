import os
import httpx
from app.config import now

def get_order_status(data):
    return {key: data[key] for key in ("id", "status", "paid", "rider_id", "rider_location", "eta_minutes")}

def classify_delay_reason(data, order):
    state = data["status"]
    if state in ("DELIVERED", "CANCELLED"):
        return {"code": "TERMINAL", "explanation": "Delivery is no longer in progress."}
    if not data["paid"]:
        return {"code": "PAYMENT_PENDING", "explanation": "Payment has not been confirmed."}
    if state in ("PLACED", "ACCEPTED"):
        return {"code": "RESTAURANT_PENDING", "explanation": "The restaurant has not marked the order ready."}
    if not data["rider_id"]:
        return {"code": "AWAITING_RIDER", "explanation": "The order is ready and dispatch is looking for a rider."}
    if not data["rider_location"] or not data["rider_location"]["online"]:
        return {"code": "RIDER_LOCATION_STALE", "explanation": "The rider has not sent a recent location; current movement is unknown."}
    return {"code": "IN_PROGRESS", "explanation": "Delivery is in progress; no specific delay is confirmed from available data."}

TOOL_NAMES = ("get_order_status", "classify_delay_reason")

def choose_tools(question):
    base, model, key = (os.getenv(k) for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"))
    if base and model and key:
        tools = [{"type": "function", "function": {"name": name,
                "description": "Read authorized order status" if name == TOOL_NAMES[0] else "Classify delay from verified order data",
                "parameters": {"type":"object","properties":{},"additionalProperties":False}}} for name in TOOL_NAMES]
        try:
            response = httpx.post(base.rstrip("/")+"/chat/completions", headers={"Authorization":f"Bearer {key}"},
                json={"model":model,"messages":[{"role":"system","content":"Choose the tools needed to answer the delivery question. Never guess order facts."},
                      {"role":"user","content":question}],"tools":tools,"tool_choice":"required"},timeout=8)
            response.raise_for_status()
            calls = response.json()["choices"][0]["message"]["tool_calls"]
            names = [c["function"]["name"] for c in calls if c["function"]["name"] in TOOL_NAMES]
            if names:
                return list(dict.fromkeys([*names, *TOOL_NAMES])), "llm_tool_selection"
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            pass
    return list(TOOL_NAMES), "tool_fallback"

def answer(question, data, order):
    selected, mode = choose_tools(question)
    results = {}
    for name in selected:
        results[name] = get_order_status(data) if name == "get_order_status" else classify_delay_reason(data, order)
    status = results["get_order_status"]
    delay = results["classify_delay_reason"]
    eta = status["eta_minutes"]
    intent = question.lower()
    order_status = status["status"].lower().replace("_", " ")

    if any(word in intent for word in
        ("why", "late", "delay", "long", "slow")):

        reply = f"Current delivery situation: {delay['explanation']}"

    else:
        reply = f"Your order is currently {order_status}."

        if status["status"] == "READY":
            if status["rider_id"] is None:
                reply += " Your food is awaiting rider assignment."
            else:
                reply += " A rider has been assigned."

    if eta is not None:
        reply += f" Estimated time remaining: {eta} minutes."

    elif status["status"] not in ("DELIVERED", "CANCELLED"):
        reply += " A reliable ETA is not available yet."
    return {"answer":reply,"order_id":data["id"],"status":status["status"],"delay_reason":delay["code"],
            "eta_minutes":eta,"mode":mode,"tool_calls":[{"name":name,"result":results[name]} for name in selected]}
