import unittest
from types import SimpleNamespace
from app.routing import plan_route, surge_priority


def order(oid, pickup=(13., 80.), drop=(13.01, 80.), status="READY"):
    return SimpleNamespace(id=oid, pickup_lat=pickup[0], pickup_lng=pickup[1],
                           delivery_lat=drop[0], delivery_lng=drop[1], status=status)


class TestBonusRouting(unittest.TestCase):
    def test_shared_route_pickups_before_delivery(self):
        plan = plan_route([order("a"), order("b", drop=(13.011, 80.))], (13., 80.))
        self.assertTrue(plan["batched"])
        self.assertEqual([s["type"] for s in plan["stops"]], ["PICKUP", "PICKUP", "DELIVERY", "DELIVERY"])
        self.assertLess(plan["distance_km"], 1.3)
        self.assertEqual(set(plan["eta_minutes_by_order"]), {"a", "b"})

    def test_opposite_routes_rejected(self):
        self.assertIsNone(plan_route([order("a", drop=(13.05,80.)), order("b", drop=(12.95,80.))], (13.,80.)))

    def test_picked_up_order_not_picked_twice(self):
        p = plan_route([order("a", status="PICKED_UP"), order("b", drop=(13.011,80.))], (13.,80.))
        self.assertTrue(p["batched"])
        self.assertEqual(len(p["stops"]), 3)
        self.assertFalse(any(s["order_id"] == "a" and s["type"] == "PICKUP" for s in p["stops"]))

    def test_single_and_missing_data(self):
        self.assertFalse(plan_route([order("a")], (13., 80.))["batched"])
        self.assertIsNone(plan_route([order("a", drop=(None,None))], (13.,80.)))
        self.assertIsNone(plan_route([order("a"), order("b"), order("c")], (13.,80.)))

    def test_surge_requires_real_supply_and_pressure(self):
        zones = {"hot": ["a","b","c","d"], "cold": ["e","f","g"], "offline": ["h","i","j"], "hotter": ["k","l","m"]}
        self.assertEqual(surge_priority(zones,{"hot":2,"cold":3,"offline":0,"hotter":1}), ("k","l","m","a","b","c","d"))
        self.assertEqual(surge_priority(zones, {}), ())
