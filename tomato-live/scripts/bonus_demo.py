"""Demonstrate real two-order shared routing via public API, then finish test orders."""
import argparse
import hashlib
import hmac
import json
import os
import time
import uuid
import httpx


def main(url):
    secret = os.environ['WEBHOOK_SECRET']
    lat, lng = 8.5, 76.5  # Synthetic cluster, far from the main Chennai simulator.
    with httpx.Client(base_url=url, timeout=15, trust_env=not url.startswith(("http://localhost:", "http://127.0.0.1:"))) as c:
        def send(method, path, actor=None, **kwargs):
            headers = kwargs.pop('headers', {})
            if actor:
                headers['Authorization'] = 'Bearer ' + actor['token']
            r = c.request(method, path, headers=headers, **kwargs)
            r.raise_for_status()
            return r.json()
        a = send('POST', '/api/eval/actors', json={'riders':1,'restaurants':1,'customers':1,'near':{'lat':lat,'lng':lng},'rider_capacity':2})
        rider, customer, restaurant = (a[k][0] for k in ('riders','customers','restaurants'))
        rid = rider['id']
        orders = []
        def transition(oid, status, actor):
            return send('POST',f'/api/orders/{oid}/status',actor,json={'status':status})
        try:
            send('POST',f'/api/riders/{rid}/location',rider,json={'lat':lat,'lng':lng})
            for step in (0.01,0.011):
                o = send('POST','/api/orders',customer,headers={'Idempotency-Key':str(uuid.uuid4())},json={'restaurant_id':restaurant['id'],'total':100,'delivery_location':{'lat':lat+step,'lng':lng}})
                oid = o['id']; orders.append(oid)
                raw=json.dumps({'id':str(uuid.uuid4()),'type':'payment.succeeded','data':{'order_id':oid,'amount':100}}).encode()
                t=int(time.time()); sig=hmac.new(secret.encode(),str(t).encode()+b'.'+raw,hashlib.sha256).hexdigest()
                send('POST','/api/payments/webhook',content=raw,headers={'Content-Type':'application/json','X-Signature':f't={t},v1={sig}'})
                transition(oid,'ACCEPTED',restaurant)
                transition(oid,'READY',restaurant)
            accepted=set(); deadline=time.monotonic()+20
            while len(accepted)<2 and time.monotonic()<deadline:
                for offer in send('GET',f'/api/riders/{rid}/offers',rider)['offers']:
                    if offer['order_id'] in orders and offer['order_id'] not in accepted:
                        order=send('POST',f'/api/riders/{rid}/offers/{offer["offer_id"]}/accept',rider)
                        assert order['rider_id']==rid
                        accepted.add(order['id'])
                time.sleep(.3)
            assert accepted==set(orders), 'Both orders were not accepted by the demo rider'
            plan=send('GET',f'/api/riders/{rid}/route',rider)
            assert plan['batched'] and len(plan['stops'])==4, plan
            assert [s['type'] for s in plan['stops']]==['PICKUP','PICKUP','DELIVERY','DELIVERY'], plan
            print(json.dumps(plan,indent=2))
            for stop in plan['stops']:
                transition(stop['order_id'],'PICKED_UP' if stop['type']=='PICKUP' else 'DELIVERED',rider)
            print('PASS: shared route, two unique orders, both delivered')
        finally:
            # Best-effort cleanup of unfinished synthetic orders only.
            for oid in orders:
                try:
                    state=send('GET',f'/api/orders/{oid}',customer)['status']
                    if state=='PICKED_UP':
                        transition(oid,'DELIVERED',rider)
                    elif state in ('PLACED','ACCEPTED','READY'):
                        transition(oid,'CANCELLED',customer)
                except Exception as e:
                    print(f'Cleanup warning for synthetic order {oid}: {type(e).__name__}')


if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--url',required=True); args=p.parse_args(); main(args.url)
