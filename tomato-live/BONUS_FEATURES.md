# Tomato Live — Bonus Features

## Overview

The application implements three additional capabilities: two-order shared-route planning, demand-aware dispatch queue prioritization and rate limiting. These enhancements preserve the required API contracts and the existing transactional assignment, capacity, payment, idempotency and offer-expiry checks.

| Enhancement | Implementation | Verification |
|---|---|---|
| Two-order batching | Opportunistic route planning for two compatible orders assigned to one rider | Unit and integration tests; successful AWS route demonstration |
| Surge-aware assignment | Demand-sensitive priority for eligible dispatch jobs | PostgreSQL/Redis integration tests; live surge activation not independently recorded |
| Rate limiting | Atomic per-actor request counters and evaluator provisioning quotas | Integration tests and isolated HTTPS proxy quota checks |

The two optional dispatch enhancements are disabled by default and can be enabled independently. Both are enabled in the final challenge deployment. Rate limiting is not controlled by these two flags.

```dotenv
ENABLE_ROUTE_BATCHING=true
ENABLE_SURGE_DISPATCH=true
```

No additional schema migration, dependency or change to a mandatory endpoint is required to enable the optional dispatch enhancements.

## 1. Two-order shared-route planning

### Design objective

Reduce redundant travel when a rider already holds two compatible accepted orders, while preserving pickup precedence and limiting the additional journey distance experienced by each customer.

The underlying dispatch algorithm continues to select the nearest eligible rider subject to capacity and location freshness. The route planner does not reassign orders, reserve extra slots or deliberately delay an order while waiting for a batch.

### Route selection algorithm

1. Retrieve the rider's current location and the two compatible active orders assigned to that rider.
2. Construct the remaining pickup and delivery stops. An already-picked-up order does not require a repeated pickup.
3. Enumerate candidate visit sequences, with at most four remaining stops and therefore at most `4! = 24` permutations.
4. Enforce pickup-before-delivery precedence. When both orders still require pickup, both pickups must occur before either delivery.
5. Reject sequences that exceed the combined independent-trip distance or exceed either customer's allowed additional travel distance.
6. Select a feasible route with minimum geometric distance and calculate the remaining ETA for each order.
7. If no compatible shared route is available, retain ordinary individual-order tracking and ETA behavior.

The allowed additional distance for an order is the greater of 1.5 km and 35% of its direct remaining distance. These are chosen heuristic bounds in the routing policy, not guarantees of actual travel time.

The search is small because the batch size is deliberately capped at two orders. Enumerating the remaining stop sequences provides an exact minimum over the feasible permutations considered, not a global vehicle-routing or joint assignment optimum.

### Route and ETA API

`GET /api/riders/{id}/route`

Access is limited to that rider or an admin using JWT authorization.

| Field | Description |
|---|---|
| `batched` | Whether a compatible shared route exists |
| `stops` | Ordered pickup/delivery stops, associated order IDs and coordinates |
| `distance_km` | Estimated geometric route distance |
| `eta_minutes_by_order` | ETA estimate for each order |

Distances use Haversine geometry. The ETA model assumes a 1.25 road-distance factor, travel speed of 22 km/h and two minutes for each remaining pickup. The route is recalculated from current location and order state and is advisory, rather than a persisted route with enforced navigation. When a compatible batch exists, ordinary order tracking uses its route-aware ETA.

### Cloud demonstration

The shared-route demonstration passed on the AWS deployment before and after the engineering-hardening update.

```text
Rider → Pickup A → Pickup B → Delivery A → Delivery B
```

The order labels above represent the two synthetic orders, not fixed IDs or a predetermined delivery sequence.

| Observation | Result |
|---|---|
| Distinct orders | 2 |
| Assigned rider | 1 |
| Route sequence | Pickup, pickup, delivery, delivery |
| Geometric route distance | 1.223 km |
| Per-order ETAs | 8 and 9 minutes |
| Final outcome | Both orders delivered |

Recorded output:

```text
PASS: shared route, two unique orders, both delivered
```

Unit and integration tests additionally cover pickup precedence, incompatible route rejection, already-picked-up handling, missing coordinates and capacity preservation. The demonstration establishes a feasible shared route; it does not establish measured travel-time reductions or globally optimal assignment.

## 2. Surge-aware dispatch scheduling

### Design objective

Prioritize recently queued work in pickup areas with high demand relative to nearby online riders, while ensuring that older due jobs are not indefinitely postponed.

This feature changes the selection priority of eligible dispatch jobs. It does not replace the underlying nearest-eligible-rider search, introduce surge pricing, or relax assignment safety checks.

### Priority calculation

The worker performs a bounded demand analysis:

| Policy parameter | Value |
|---|---|
| Due-job sample | Up to 32 earliest due jobs |
| Spatial grouping | 0.02-degree pickup-coordinate grid |
| Regions evaluated per sample | Up to 4 crowded regions |
| Minimum sampled jobs per region | 3 |
| Surge qualification | At least 2 sampled jobs per nearby online rider, with a serviceable region |
| Age guard | Due for at least 5 seconds |
| Pressure-cache refresh | At most once per second per worker |

Pickup locations are grouped into approximate spatial cells. Nearby rider availability is estimated using the existing Redis GEO lookup and location freshness filtering.

A region with sufficient sampled demand relative to its nearby online rider count is eligible for elevated priority. Qualified regions receive preference over ordinary recent due jobs; this is a coarse hot-zone classification, not a complete ranking by continuous regional pressure. Jobs that have already been due for at least five seconds retain oldest-first precedence, reducing the risk of starvation.

The selected database job is still claimed with `FOR UPDATE SKIP LOCKED`. After claiming a job, the original order and rider locking protocol, capacity-reservation checks and offer expiration behavior remain in effect.

### Engineering trade-offs and evidence

Bounding the sample and number of regions avoids examining the entire order backlog for every dispatch decision. The short per-worker cache reduces repetitive demand calculations. Online rider count is a coarse supply estimate rather than a count of available capacity slots; approximate cells and sampling may miss demand outside the sampled jobs.

Integration tests verified pressure calculation, preferential selection and the age guard for overdue work. Worker logs indicate surge activity. Specific activation during the deployed cloud workload was not separately observed; no live surge-specific performance improvement is claimed.

## 3. Rate limiting

### Design objective

Protect high-frequency rider location ingestion, model-backed support and the intentionally public evaluator actor-provisioning hook from excessive requests, without relying on per-process in-memory state.

Redis counters with expiration provide shared rate-limit state. Per-actor quotas scope protected calls to the authenticated actor, so one rider's request budget does not consume another rider's budget.

| Endpoint or budget | Configured limit |
|---|---|
| Rider location ingestion | 120 requests/minute per actor |
| AI support | 30 requests/minute per actor |
| Eval actor provisioning — request quota | 20 requests/minute per client IP |
| Eval actor provisioning — actor quota | 3,000 actors/minute per client IP |
| Eval actor provisioning — global actor quota | 12,000 actors/hour |

The location limit permits normal five-second pings (12 per minute) while bounding excessive updates. Evaluator quota violations return HTTP 429 with `Retry-After`. The evaluator hook also enforces a 16 KiB request-body limit.

Rate-limit counters are updated atomically. Fixed-window limits are intentionally simple but can permit bursts around window boundaries. In a public production system, gateway-level limits and stronger registration or evaluator access controls would complement these application-level safeguards.

Client-IP quotas depend on the verified reverse proxy peer. Nginx replaces incoming forwarded-for headers with the observed remote address, while Uvicorn is configured to trust only its actual proxy peer. See [deployment](DEPLOYMENT.md) for the deployment-specific address and configuration.

Integration tests verified per-rider isolation and evaluator quotas. An isolated Nginx HTTPS test verified separate client budgets with the trusted proxy peer configured. The final AWS peer configuration was applied, but external client-IP quota separation on the live server was not independently recorded.

## 4. Regression and workload verification

The optional feature flags were tested both enabled and disabled using separate disposable PostgreSQL and Redis services.

| Test / environment | Result |
|---|---|
| Original regression suite, both flags disabled | 17 passed |
| Original regression suite, both flags enabled | 17 passed |
| Windows regression run before hardening | 17 passed; 8 warnings |
| Final regression suite, both flags disabled | 28 passed; no warnings; 10.65 s |
| Final regression suite, both flags enabled | 28 passed; no warnings; 10.59 s |
| Shared-route demonstration on AWS | Passed |
| Bonus-enabled local workload, 300 orders and 100 riders | 300 delivered in 43.64 s; 0 errors and 0 recovered transport retries |
| Initial bonus-enabled AWS HTTPS workload | 300 delivered in 60.95 s; 0 errors and 0 recovered transport retries |
| Final hardened AWS HTTPS workload | **300 delivered in 54.05 s; 0 errors and 0 recovered transport retries** |

The final cloud benchmark met the 120-second challenge target with both dispatch enhancements enabled. These independent runs do not isolate the performance effect of batching or surge scheduling. Dedicated concurrent tests cover capacity and duplicate acceptance separately from the simulator's aggregate counts.

See [test results](TEST_RESULTS.md) for the complete benchmark history, methodology and limitations.

## 5. Reproduce the verification

Use the [disposable Compose test configuration](../README.md#tests-and-simulator) with both optional dispatch flags enabled. Run tests with both flags disabled as a separate regression check.

To demonstrate a shared route, run the following against an authorized challenge or local test instance from the application directory:

```bash
python scripts/bonus_demo.py --url https://YOUR_PUBLIC_IP
```

Supply the evaluator-provided webhook secret privately through the simulator's process environment. The demo provisions synthetic actors and two orders, verifies the shared route and delivers both in route order. It attempts to clean up unfinished synthetic orders. Use a separate geographic cluster and avoid concurrent demos or other load tests against the same cluster.

The documented 300-order/100-rider simulator can be used for overall dispatch regression testing. Do not infer AWS performance solely from local measurements.

## 6. Feature rollback

If necessary, disable either optional enhancement independently in the deployment's private `.env`. To return both dispatch features to baseline behavior:

```dotenv
ENABLE_ROUTE_BATCHING=false
ENABLE_SURGE_DISPATCH=false
```

Recreate the API and worker to apply the configuration:

```bash
sudo docker compose up -d --force-recreate api worker
```

This restores the baseline dispatch policy and ETA behavior without deleting orders, riders or payment records. Rate limiting remains enabled. Do not run `docker compose down -v` on the live deployment.

The final challenge configuration retains both optional dispatch flags enabled. No rollback or additional deployment action is required for documentation updates alone.
