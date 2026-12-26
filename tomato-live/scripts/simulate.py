"""Exercise the running HTTP API: creates paid orders, moves riders, accepts and delivers."""
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import time
import uuid
import httpx

def auth(a):
    return {"Authorization":"Bearer "+a["token"]}

async def main(args):
    secret=os.environ["WEBHOOK_SECRET"]
    started=time.monotonic()
    recovered_retries=0
    async with httpx.AsyncClient(base_url=args.url,timeout=15,limits=httpx.Limits(max_connections=60,max_keepalive_connections=60),trust_env=not args.url.startswith(("http://localhost:","http://127.0.0.1:"))) as c:
        async def send(method,path,actor=None,**kwargs):
            headers=kwargs.pop("headers",{})
            if actor:
                headers.update(auth(actor))
            nonlocal recovered_retries
            safe_retry = method == "GET" or path.endswith(("/location","/status","/accept")) or path in ("/api/orders","/api/payments/webhook")
            for attempt in range(3):
                try:
                    r=await c.request(method,path,headers=headers,**kwargs)
                    if attempt:
                        recovered_retries += attempt
                    break
                except httpx.TransportError:
                    if not safe_retry or attempt == 2:
                        raise
                    await asyncio.sleep(.2*(attempt+1))
            if path == "/api/payments/webhook" and attempt and r.status_code == 409 and r.json().get("error",{}).get("code") == "REPLAYED_EVENT":
                return {"replayed":True}
            if r.is_error:
                raise RuntimeError(f"{method} {path}: {r.status_code} {r.text}")
            return r.json()
        a=await send("POST","/api/eval/actors",json={"riders":args.riders,"restaurants":10,"customers":min(args.orders,500),
            "near":{"lat":13.0827,"lng":80.2707},"rider_capacity":2})
        accepted=set()
        completed=set()
        stop=asyncio.Event()
        order_ids=set()
        failures=[]
        lat,lng=13.0827,80.2707
        async def rider_loop(r):
            rid=r["id"]
            last=0
            await asyncio.sleep(random.random()*.5)
            while not stop.is_set():
                try:
                    if time.monotonic()-last>=5:
                        await send("POST",f"/api/riders/{rid}/location",r,json={"lat":lat+random.uniform(-.01,.01),"lng":lng+random.uniform(-.01,.01)})
                        last=time.monotonic()
                    result=await send("GET",f"/api/riders/{rid}/offers",r)
                    for o in result["offers"]:
                        oid=o["order_id"]
                        if oid not in order_ids:
                            continue
                        order=await send("POST",f"/api/riders/{rid}/offers/{o['offer_id']}/accept",r)
                        if oid in accepted:
                            failures.append(f"Duplicate accept {oid}")
                        accepted.add(oid)
                        if order["rider_id"]!=rid:
                            failures.append(f"Unexpected rider {oid}")
                        await send("POST",f"/api/orders/{oid}/status",r,json={"status":"PICKED_UP"})
                        await asyncio.sleep(.1)
                        await send("POST",f"/api/orders/{oid}/status",r,json={"status":"DELIVERED"})
                        completed.add(oid)
                except Exception as e:
                    failures.append(f"{type(e).__name__}: {e}")
                await asyncio.sleep(1+random.random()*.3)
        tasks=[asyncio.create_task(rider_loop(r)) for r in a["riders"]]
        sem=asyncio.Semaphore(20)
        async def make(i):
            async with sem:
                customer=a["customers"][i%len(a["customers"])]
                restaurant=a["restaurants"][i%len(a["restaurants"])]
                order=await send("POST","/api/orders",customer,headers={"Idempotency-Key":str(uuid.uuid4())},json={"restaurant_id":restaurant["id"],"total":100,"delivery_location":{"lat":lat+.01,"lng":lng+.01}})
                oid=order["id"]
                order_ids.add(oid)
                raw=json.dumps({"id":str(uuid.uuid4()),"type":"payment.succeeded","data":{"order_id":oid,"amount":100}}).encode()
                t=int(time.time())
                sig=hmac.new(secret.encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
                await send("POST","/api/payments/webhook",content=raw,headers={"X-Signature":f"t={t},v1={sig}","Content-Type":"application/json"})
                for status in ("ACCEPTED","READY"):
                    await send("POST",f"/api/orders/{oid}/status",restaurant,json={"status":status})
        try:
            results=await asyncio.gather(*(make(i) for i in range(args.orders)),return_exceptions=True)
            failures.extend(str(x) for x in results if isinstance(x,Exception))
            while len(completed)<args.orders and time.monotonic()-started<args.seconds:
                await asyncio.sleep(.3)
        finally:
            stop.set()
            await asyncio.gather(*tasks)
        report={"created":len(order_ids),"assigned":len(accepted),"delivered":len(completed),"elapsed_seconds":round(time.monotonic()-started,2),"errors":len(failures),"recovered_transport_retries":recovered_retries,"error_examples":failures[:10]}
        print(json.dumps(report,indent=2))
        if len(completed)!=args.orders or failures:
            raise SystemExit(1)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://localhost:8000")
    p.add_argument("--orders",type=int,default=200)
    p.add_argument("--riders",type=int,default=100)
    p.add_argument("--seconds",type=int,default=120)
    asyncio.run(main(p.parse_args()))
