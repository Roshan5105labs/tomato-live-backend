# Tomato Live — System Architecture

## 1. Design objectives

The application separates order-facing HTTP operations from asynchronous dispatch while maintaining transactional consistency for assignment, capacity and payment. PostgreSQL is the authoritative store for orders and reservations; Redis handles frequently updated rider locations and rate-limit counters.

The design targets the challenge workload of 100 simulated riders and 300 orders within 120 seconds. The architecture prioritizes correctness, recoverability and operational simplicity over introducing independent services for every responsibility.

## 2. System overview

```mermaid
flowchart LR
    C["Customer / Restaurant / Rider"] -->|HTTPS and JWT| N["Nginx"]
    P["Mock payment provider"] -->|Signed webhook| N
    subgraph AWS["AWS Lightsail — single instance"]
        subgraph DC["Docker Compose private network"]
            API["FastAPI API"] -->|Order transactions| DB[("PostgreSQL")]
            API -->|Location updates and queries| R[("Redis")]
            W["Dispatch worker"] -->|Claim scheduled jobs and reserve offers| DB
            W -->|Geospatial search and freshness| R
            API --> S["Grounded support functions"]
        end
        N -->|127.0.0.1:8000| API
    end
    API -->|SSE tracking stream| N
    N -->|Unbuffered SSE| C
    S <-->|Model-assisted tool selection| L["Gemini API"]
```

| Component | Responsibility |
|---|---|
| Nginx | HTTPS termination, reverse proxy and unbuffered tracking streams |
| FastAPI | Authentication, ownership checks, request validation, orders, payments, location ingestion, offers, tracking and support |
| PostgreSQL | Durable business state, order idempotency, dispatch jobs, offers and payment event deduplication |
| Redis | Geospatial rider discovery, location freshness and request rate limiting |
| Dispatch worker | Scheduled queue processing, candidate selection, capacity-aware offers and expiry retries |
| Gemini | Optional tool selection for support requests; never the authority for order state |

AWS Lightsail hosts the API, worker, PostgreSQL and Redis as separate Docker Compose services. Nginx terminates TLS on the host, redirects HTTP to HTTPS except for ACME validation, and proxies requests to the API published on localhost. PostgreSQL and Redis remain on private Docker networking with named persistent volumes. Container restart policies and certificate renewal are configured. The host remains a single failure domain.

## 3. Data model

### PostgreSQL

| Table | Key fields and constraints |
|---|---|
| `actors` | UUID identifier, role, unique optional email, password hash, rider capacity, restaurant coordinates |
| `orders` | UUID identifier, customer/restaurant foreign keys, nullable rider foreign key, status, decimal total, paid flag, pickup/drop-off coordinates, timestamps; unique customer and idempotency-key pair; request hash |
| `offers` | UUID identifier, order and rider foreign keys, status, expiration; partial unique index on order ID for rows with PENDING status |
| `dispatch_jobs` | Order ID as primary key, scheduled execution time (`run_at`), completion flag; index on scheduled execution time |
| `payment_events` | Unique provider event ID, order foreign key and receipt timestamp |

### Redis

| Structure | Purpose |
|---|---|
| GEO index | Rider IDs and current longitude/latitude, supporting radius-based nearest-rider queries |
| Sorted set | Rider IDs scored by the last location update timestamp |
| Counters with TTL | Per-actor operation limits and evaluator provisioning quotas |

PostgreSQL owns assignment and capacity decisions. Redis supplies candidate locations and freshness, not authoritative reservation counts. Location updates do not write to the order database.

## 4. Order lifecycle and idempotency

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: Restaurant accepts after payment
    ACCEPTED --> READY: Restaurant marks ready
    READY --> PICKED_UP: Assigned rider confirms pickup
    PICKED_UP --> DELIVERED: Delivery confirmed
    PLACED --> CANCELLED
    ACCEPTED --> CANCELLED
    READY --> CANCELLED
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Order creation is scoped to a customer and idempotency key. A unique database constraint handles concurrent submissions of the same key, and a normalized request fingerprint distinguishes an equivalent retry from a conflicting payload. Conflicting reuse returns HTTP 409.

The payment flag must be set before the transition to ACCEPTED. Offering an order and accepting an offer leave its status as READY; PICKED_UP requires an explicit delivery lifecycle update. Ownership and role checks govern transitions. Cancellation before pickup is permitted for the associated customer, restaurant or admin; cancellation invalidates pending reservations and releases active capacity.

## 5. Asynchronous dispatch

A READY transition and dispatch-job insertion share a single PostgreSQL transaction. The HTTP request does not execute matching or wait for rider acceptance.

```mermaid
sequenceDiagram
    participant R as Restaurant
    participant A as API
    participant D as PostgreSQL
    participant W as Dispatch worker
    participant G as Redis GEO
    participant B as Rider
    R->>A: Mark order READY
    A->>D: Commit READY + scheduled job
    A-->>R: Order response
    W->>D: Claim due job with SKIP LOCKED
    W->>G: Query nearby fresh riders
    W->>D: Lock rider, check load, reserve offer
    W->>D: Commit offer + next processing time
    B->>A: Poll available offers
    A-->>B: Offer with expiration
    B->>A: Accept offer
    A->>D: Lock order and rider; revalidate
    A->>D: Commit assignment and accepted offer
    A-->>B: Assigned order
```

### Dispatch procedure

1. Claim a due, incomplete queue row using `FOR UPDATE SKIP LOCKED`.
2. Lock the order. Complete the job if the order is no longer eligible for assignment.
3. If an existing offer is valid, schedule the next check at expiration. Otherwise mark it expired.
4. Query nearby riders from Redis, preferring untried candidates in distance order before retrying previously expired candidates.
5. Attempt to lock each candidate rider, recheck location freshness and evaluate capacity.
6. Insert a pending offer with a 30-second expiration and schedule the next queue check at that expiration, in the same transaction.
7. If no eligible candidate is available, schedule a retry instead of blocking the worker.

Acceptance is a separate API transaction. It revalidates the offer, order and rider after locking. Expired offers cannot be accepted, and repeat acceptance of an already successful offer returns the existing assignment without reserving another slot.

### Why a PostgreSQL queue?

The order's READY state and scheduled job must be committed together. A SQL-backed queue avoids a dual-write gap between the order database and a separate message broker. Scheduled execution also eliminates the need to hold a worker while an offer expires.

The trade-off is database polling and accumulated job history. Multiple workers can claim jobs with SKIP LOCKED, but larger deployments would need queue-index tuning, job retention and measurement of database contention. A broker with a transactional outbox is a potential later alternative, rather than an additional dependency required by the current workload.

## 6. Concurrency and correctness

### Assignment invariants

| Invariant | Enforcement |
|---|---|
| An order has at most one assigned rider | Lock the order before mutation; one nullable rider ID; recheck assignment before commit |
| At most one pending offer exists per order | Partial unique database index, supported by the order-lock protocol |
| Rider load cannot exceed capacity through supported mutation paths | Serialize reservation creation, acceptance and capacity-releasing transitions using the rider row lock |
| An offer cannot assign an order after expiration | Check its expiration and status inside the locked acceptance transaction |
| Payment precedes restaurant acceptance | Validate the paid flag in the order transition transaction |
| A duplicate payment or creation retry does not repeat side effects | Unique event or idempotency key and transactional validation |

For a rider, the effective load is:

```text
load = assigned READY or PICKED_UP orders
       + unexpired PENDING offers
```

An acceptance excludes its own pending reservation from the capacity check, then converts that reservation into an assignment atomically. No independent mutable capacity counter needs synchronization with order state.

### Lock ordering

```text
Dispatch worker: job → order → rider
API acceptance / capacity-releasing update: order → rider
```

The worker claims queue rows with SKIP LOCKED and also skips contested candidate rider rows rather than waiting on them. API mutation paths do not acquire an existing queue-row lock while holding an order lock. Consistent lock ordering reduces deadlock risk, while the serialization point on the rider row prevents concurrent check-and-insert operations from overbooking its capacity. Redis calls use bounded network timeouts; the external language model is not part of dispatch transactions.

### Example: two competing orders, one rider with capacity one

| Step | Worker A | Worker B |
|---|---|---|
| 1 | Locks job A and order A | Locks job B and order B |
| 2 | Locks rider R and observes load zero | Attempts to lock R |
| 3 | Creates pending reservation for A | Skips locked R and considers another eligible rider or retries |
| 4 | Commits reservation | On a subsequent successful lock, sees R at capacity |
| 5 | Rider accepts A; reservation becomes assignment | Cannot create another reservation until capacity is available |

Delivery or eligible cancellation releases the slot. The same order-lock protocol ensures that a late acceptance cannot overwrite a newer assignment. A previously assigned rider becoming offline remains assigned, avoiding automatic duplicate delivery; support reports stale location instead.

## 7. Geospatial location and live tracking

Riders submit a location every five seconds. At the evaluation load, 100 riders produce approximately 20 location updates per second.

Each location update uses a Redis transactional pipeline to update the GEO index and sorted-set timestamp together. Updating the same rider ID replaces its existing position rather than appending a GPS history record. GEOSEARCH returns candidates within a configurable radius, ordered by distance; freshness filtering excludes riders without a recent ping. A rider is considered offline after 60 seconds without an update, and freshness is checked again before an offer is reserved or accepted.

The implementation logically excludes stale entries without physically pruning them. Long-term operation would require retention and cleanup.

### Tracking

The SSE endpoint first reads an authoritative snapshot, then checks for changed state at approximately one-second intervals. Changes are emitted as tracking events; heartbeat comments keep idle streams active. Terminal states close the stream. Reconnection retrieves a current snapshot, avoiding reliance on in-memory subscriber history.

SSE is appropriate for one-way customer updates and avoids bidirectional WebSocket complexity. Snapshot polling is intentionally simple but consumes database and Redis reads per subscriber. A scaled deployment could publish changes through an outbox and broker, with shared snapshots and event-driven fan-out.

### ETA estimation

The baseline uses Haversine distance, a 1.25 route-distance factor and an assumed travel speed of 22 km/h.

- Before pickup: estimate rider-to-restaurant plus restaurant-to-customer distance, with a two-minute pickup buffer.
- After pickup: estimate the remaining distance to the customer.
- Delivered: return zero minutes.
- Missing destination, stale rider location or unavailable tracking state: return null.
- With eligible shared routes: use the route planner's per-order estimate.

The estimator is an interpretable geometric approximation, not road-network routing or a traffic prediction model. A calibrated travel-time model can be introduced later when reliable labeled data is available.

## 8. Payments and security

The API verifies JWT signature and expiration, actor identity, role and resource ownership. Local demo account passwords use salted PBKDF2 hashes. Environment-specific secrets are injected at runtime rather than stored in the repository.

Payment webhooks use HMAC-SHA256 over the timestamp and exact raw request body, constant-time signature comparison and a 300-second replay window. A unique provider event ID prevents duplicate effects, and the expected order and amount are checked before recording payment. The payment operation is transactional. The webhook body is capped at 64 KiB.

Location and support requests have per-actor limits of 120 and 30 per minute, respectively. The evaluation hook additionally enforces request and actor quotas and a 16 KiB body limit. Fixed-window rate limits can admit bursts around window boundaries. Nginx overwrites forwarded client IP headers, and the API must trust only the actual proxy peer; see [deployment guidance](tomato-live/DEPLOYMENT.md).

Public evaluator provisioning is intentionally enabled for challenge testing. It is not a production onboarding mechanism. A real deployment would need stronger provisioner access controls, broader request limits, network-level abuse protection and operational monitoring.

## 9. Grounded AI support

```mermaid
flowchart TD
    Q["Authenticated question"] --> O["Authorized order and tracking snapshot"]
    O --> M["Attempt Gemini tool selection"]
    M -->|Success| T["Execute allowlisted backend tools"]
    M -->|Unavailable or invalid response| F["Deterministic tool fallback"]
    F --> T
    T --> A["Intent-aware response composition"]
    A --> R["Verified status, delay reason, ETA and mode"]
```

The support endpoint scopes requests to an authorized order and executes the allowlisted `get_order_status` and `classify_delay_reason` functions. Gemini assists in choosing tools, but both functions are included to return a complete factual snapshot. The final response is assembled by backend logic, not unconstrained model-generated prose.

The classifier distinguishes payment pending, restaurant preparation, awaiting rider assignment, stale location, terminal states and delivery in progress. Status questions prioritize the current order state; delay questions prioritize the verified classification. Traffic or other causes are not inferred without supporting data.

The deployed configuration uses `gemini-3.1-flash-lite` through the OpenAI-compatible interface. Model requests have an eight-second timeout. Successful tool selection reports `llm_tool_selection`; an unavailable or unconfigured model reports `tool_fallback` and executes the same trusted backend functions. The final Lightsail validation recorded six successful model-selection calls and two successful end-to-end support requests (0.55 and 0.74 seconds). A small successful sample does not guarantee future model availability.

## 10. Optional dispatch enhancements

**Shared-route planning.** For two compatible active orders already accepted by one rider, the planner enumerates at most 4! pickup/drop-off permutations. It enforces pickup-before-delivery precedence, individual detour bounds (the greater of 1.5 km and 35% of direct remaining distance), and a shared distance no greater than the sum of independent routes. It selects a feasible route with minimum geometric distance. Picked-up orders require no repeat pickup. This is advisory route planning and per-order ETA refinement, not a joint assignment optimizer or a mechanism for holding orders until a batch forms.

**Surge-aware scheduling.** The worker samples up to 32 earliest due jobs and groups pickup coordinates in 0.02-degree cells. It examines at most four crowded regions. A region with at least three sampled jobs and a ratio of at least two jobs per nearby online rider qualifies for preferential processing. A five-second age guard prioritizes overdue work and reduces starvation risk. Pressure estimates are cached for up to one second per worker. The estimate is a coarse hot-zone signal, not exact available-slot accounting or demand-based pricing.

Both features are independently configurable with `ENABLE_ROUTE_BATCHING` and `ENABLE_SURGE_DISPATCH`. Neither changes the acceptance lock protocol or requires a schema migration. See [bonus features](tomato-live/BONUS_FEATURES.md) for evidence and detailed trade-offs.

## 11. Failure handling and recovery

| Scenario | Behavior |
|---|---|
| Worker crashes before committing an offer | Transaction rolls back; due job remains available for retry |
| Worker crashes after committing an offer | Reservation and next processing time persist together |
| Offer expires before worker marks it expired | Acceptance still rejects it using the stored expiration time |
| Duplicate acceptance request | Returns the existing successful assignment when applicable |
| Concurrent cancellation and acceptance | Serialized by the order and rider locks; pending reservations are invalidated on cancellation |
| Redis unavailable | Dispatch transaction can roll back and retry; durable SQL state survives; missing freshness cannot authorize a new assignment |
| Rider loses connectivity after assignment | Assignment is retained and location is reported stale |
| SSE client reconnects | Receives a fresh snapshot |
| LLM fails or times out | Labeled deterministic fallback returns verified order facts |
| Lightsail instance fails | All same-host services are affected; there is no high-availability failover |

## 12. Workload validation and scaling considerations

The challenge workload requires 300 orders in 120 seconds, equivalent to 2.5 orders per second over that window. The city-wide scenario of 50,000 orders per day corresponds to approximately 0.58 orders per second averaged over 24 hours; that mean does not describe peak traffic or concurrent tracking demand.

The final AWS HTTPS benchmark delivered all 300 simulated orders using 100 riders in 54.05 seconds, without reported errors or transport retries. The integration suite passed 28 tests in each bonus configuration and provides separate checks for concurrency and capacity invariants. The synthetic test accelerates travel and does not establish a production SLA or sustained daily volume.

Possible scaling steps, subject to measurement:

- Increase API and dispatch-worker replicas while retaining shared transactional coordination.
- Monitor queue delay, database contention, Redis latency and SSE subscriber read load.
- Introduce event-driven tracking fan-out and city-based location partitioning when justified.
- Archive completed jobs and prune stale location entries.
- Add versioned database migrations, backups, metrics and distributed tracing.
- Separate data services from the application host and establish multi-host failover.

See [test results](tomato-live/TEST_RESULTS.md) for measured outcomes, [deployment](tomato-live/DEPLOYMENT.md) for operational configuration and [README](README.md) for the API contract and setup.
