# Tomato Live

Tomato Live is an API-first backend for food delivery, covering order management, asynchronous rider dispatch, payment verification, live tracking and grounded AI customer support. It uses PostgreSQL for transactional consistency, Redis for geospatial rider discovery and a separate dispatch worker to process orders outside the HTTP request lifecycle.

## Live deployment

| Resource | URL |
|---|---|
| API | https://13.236.227.51/ |
| Interactive API documentation | https://13.236.227.51/docs |
| Health endpoint | https://13.236.227.51/health |
| Source repository | https://github.com/Roshan5105labs/tomato-live-backend |

The application runs on AWS Lightsail (Ubuntu, 2 vCPUs and approximately 2 GiB RAM), using Docker Compose and Nginx for HTTPS termination. The API, dispatch worker, PostgreSQL and Redis run as separate containers.

### Validation summary

| Check | Result |
|---|---|
| Regression suite, bonus flags enabled and disabled | 28 tests passed in each configuration, without warnings |
| GitHub Actions | Passed |
| AWS HTTPS workload, 100 riders | 300/300 orders created, assigned and delivered |
| Workload completion time | **54.05 seconds** (120-second challenge target) |
| Unrecovered errors / recovered transport retries | 0 / 0 |
| Shared-route demonstration | Two orders delivered by one rider |
| Gemini tool-selection checks on Lightsail | 6/6 successful |
| End-to-end AI support checks on Lightsail | 2/2 passed; 0.55 s and 0.74 s |
| Certificate renewal dry run | Passed |

Results were recorded on 27 December 2026. The workload benchmark was executed against the public HTTPS endpoint from a Windows Docker environment using accelerated simulated travel and pickup. The AI support checks used the deployed API internally on Lightsail. See [test results](tomato-live/TEST_RESULTS.md) for methodology, historical results and limitations.

The benchmark demonstrates the specified challenge workload, not sustained throughput at 50,000 orders per day or a production availability guarantee.

## Technology stack

| Component | Technology |
|---|---|
| API and authentication | Python, FastAPI, JWT |
| Transactional storage and dispatch queue | PostgreSQL, SQLAlchemy |
| Location indexing and rate limiting | Redis GEO, sorted sets, Redis counters |
| Dispatch processing | Independent Python worker |
| Live tracking | Server-Sent Events (SSE) |
| AI support | Gemini 3.1 Flash-Lite, OpenAI-compatible function calling |
| Infrastructure | Docker Compose, AWS Lightsail, Nginx, Let's Encrypt |
| Testing and CI | pytest, GitHub Actions |

## Local setup

### Prerequisites

Git and Docker with the Docker Compose plugin. On Windows, use Docker Desktop with WSL2 enabled. The following setup commands use PowerShell; they can also be adapted to Linux or Git Bash.

Clone the repository:

```powershell
git clone https://github.com/Roshan5105labs/tomato-live-backend.git
cd tomato-live-backend/tomato-live
Copy-Item .env.example .env
```

Configure the local `.env`:

| Variable | Configuration |
|---|---|
| `JWT_SECRET` | Long random secret |
| `POSTGRES_PASSWORD` | Random hexadecimal password for a fresh database |
| `WEBHOOK_SECRET` | Challenge-provided signing secret for evaluation |
| `ENABLE_DEMO` | Enable only when local demo accounts are needed |
| `DEMO_PASSWORD` | Privately chosen password for demo accounts |
| `ENABLE_EVAL` | Enable for evaluator provisioning and simulator runs |
| `ENABLE_ROUTE_BATCHING` | Set to `true` to enable shared-route planning |
| `ENABLE_SURGE_DISPATCH` | Set to `true` to enable demand-aware queue priority |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | Configure to enable model-assisted support (see below) |

Generate a random secret using `python -c "import secrets; print(secrets.token_hex(32))"` if Python is installed locally. Retain the existing PostgreSQL password when reusing a database volume. An empty PostgreSQL password setting uses the development-only default; never use that default for a public deployment. Never commit `.env` or real credentials.

Start the services:

```powershell
docker compose up --build -d
docker compose ps
docker compose logs -f api worker
```

- API: http://localhost:8000/
- Swagger UI: http://localhost:8000/docs
- Health: http://localhost:8000/health

Stop the services using `docker compose down`; persistent data is retained. Use `docker compose down -v` only when intentionally deleting disposable local data.

### Authentication and test accounts

With `ENABLE_DEMO=true` and a configured `DEMO_PASSWORD`, obtain a JWT using `POST /api/auth/login` with an email and password.

| Role | Local demo email |
|---|---|
| Customer | demo-customer@example.test |
| Restaurant | demo-restaurant@example.test |
| Rider | demo-rider@example.test |
| Admin | demo-admin@example.test |

All four accounts use the locally configured demo password. Paste the returned token into Swagger's **Authorize** dialog without the `Bearer` prefix. Existing demo password hashes do not automatically change when the environment variable changes; use a fresh local database or explicitly update the hashes.

Demo login is disabled on the deployed challenge instance. Reviewers and the automated evaluator can provision test actors and obtain their JWTs using `POST /api/eval/actors`. Tokens expire after 48 hours.

The actor hook is intentionally unauthenticated when `ENABLE_EVAL=true`. It accepts bodies up to 16 KiB and applies quotas of 20 requests and 3,000 actors per minute per client IP, with a global budget of 12,000 actors per hour. Quota violations return HTTP 429 with `Retry-After`. See [deployment notes](tomato-live/DEPLOYMENT.md) for proxy configuration. Disable evaluator provisioning and demo access outside challenge or controlled test environments.

## API workflow

Protected endpoints require `Authorization: Bearer TOKEN`. Coordinates use decimal degrees; payment amounts use decimal currency units rather than paise.

| Method and endpoint | Input / authorized actor |
|---|---|
| `POST /api/eval/actors` | `{"riders":2,"restaurants":1,"customers":1,"near":{"lat":13.08,"lng":80.27},"rider_capacity":2}` |
| `POST /api/orders` | Customer token, `Idempotency-Key` header and `{"restaurant_id":"ID","total":100,"delivery_location":{"lat":13.09,"lng":80.28}}` |
| `POST /api/payments/webhook` | Signed raw JSON; see payment contract below |
| `POST /api/orders/{id}/status` | Restaurant: `{"status":"ACCEPTED"}`, then `{"status":"READY"}` |
| `POST /api/riders/{id}/location` | Own rider: `{"lat":13.08,"lng":80.27}` every five seconds |
| `GET /api/riders/{id}/offers` | Own rider; poll while online |
| `POST /api/riders/{id}/offers/{offerId}/accept` | Own rider; empty body |
| `GET /api/riders/{id}/route` | Own rider or admin; optional shared route when enabled |
| `POST /api/orders/{id}/status` | Assigned rider: `{"status":"PICKED_UP"}`, then `{"status":"DELIVERED"}` |
| `GET /api/orders/{id}` | Associated actors or admin |
| `GET /api/orders/{id}/track` | SSE; associated actors or admin |
| `POST /api/support/ask` | Authorized order access; `{"order_id":"ID","question":"Why is my order late?"}` |

### Order lifecycle

```text
PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED
   │         │       │
   └─────────┴───────┴──→ CANCELLED
```

- Payment must succeed before the restaurant accepts an order.
- Reusing an idempotency key with the same customer and normalized request returns the original order (HTTP 200); a conflicting payload returns HTTP 409.
- Restaurant pickup coordinates are obtained from the actor record. Delivery coordinates are optional; the API also accepts documented aliases, including `delivery_lat` and `delivery_lng`. If a drop-off is missing, the ETA is unknown.
- A rider offer and its acceptance do not change the order from READY to PICKED_UP. Pickup requires explicit confirmation by the assigned rider.
- Customers, restaurants and admins can cancel eligible orders before pickup. Cancellation releases reserved capacity; refunds are outside the mock-payment scope.

Errors follow a consistent format:

```json
{"error":{"code":"ERROR_CODE","message":"Description"}}
```

### Payment webhook

The mock payment provider submits the following event:

```json
{
  "id": "evt_unique",
  "type": "payment.succeeded",
  "data": {
    "order_id": "ORDER_ID",
    "amount": 100
  }
}
```

Header: `X-Signature: t=UNIX_SECONDS,v1=HMAC_HEX`

Compute the HMAC-SHA256 digest using `WEBHOOK_SECRET` over the timestamp, a period, and the exact raw UTF-8 request body. Do not reserialize the JSON before verification. The webhook enforces a 300-second timestamp tolerance, constant-time signature comparison and a unique event ID. Replays return HTTP 409 without repeating side effects; amount mismatches return HTTP 422. The simulator includes a runnable signing example.

### Real-time tracking

Subscribe to the order's SSE stream using a customer token:

```powershell
curl.exe -N -H "Authorization: Bearer CUSTOMER_TOKEN" http://localhost:8000/api/orders/ORDER_ID/track
```

The stream sends an initial snapshot, named `tracking` events when changes are detected (approximately once per second), and heartbeat comments otherwise. Tracking data includes order status, assigned rider, rider location and freshness, and ETA in minutes or null. The stream closes for terminal order states, and reconnecting retrieves a fresh snapshot. Browser clients can use authenticated fetch streaming.

### AI support

The support endpoint retrieves authorized order facts and classifies the current delivery situation using two allowlisted backend functions: `get_order_status` and `classify_delay_reason`.

Gemini assists with tool selection through an OpenAI-compatible interface. The backend executes both functions to provide a complete factual snapshot and composes the answer deterministically according to the user's question. Missing ETAs and unconfirmed delays are reported explicitly rather than inferred.

To enable the same model used in the final deployment, configure:

```dotenv
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_MODEL=gemini-3.1-flash-lite
LLM_API_KEY=<api_key>
```

A successful model-assisted request reports `mode=llm_tool_selection`. If the model is unconfigured or unavailable, the service executes the same trusted backend tools and reports `mode=tool_fallback`. Model availability is an external dependency, not a requirement for retrieving accurate order facts.

## Tests and simulator

Run integration tests from `tomato-live/` using an isolated Compose project with disposable PostgreSQL and Redis services:

```powershell
$testProject = "tomato-test-" + ([guid]::NewGuid().ToString("N").Substring(0, 12))
docker compose --env-file .env.example -f compose.test.yaml -p $testProject run --rm --build tests
docker compose --env-file .env.example -f compose.test.yaml -p $testProject down -v
```

Both optional dispatch flags default to enabled in the test project. To test baseline dispatch behavior separately, pass `-e ENABLE_ROUTE_BATCHING=false -e ENABLE_SURGE_DISPATCH=false` before the `tests` service name, using a fresh project name. GitHub Actions uses the same isolated test configuration for both flag combinations.

Start the local API and worker before running the simulator with synthetic actors:

```bash
docker compose exec -T api python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 200
docker compose exec -T api python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 300 --seconds 120
```

For a public HTTPS benchmark, target the deployed URL and supply the challenge webhook secret privately to the simulator's process environment. Wait at least 60 seconds between runs so the previous simulated riders become offline.

The simulator accelerates travel, pickup and delivery. Its aggregate counts are supplemented by dedicated concurrent tests for duplicate acceptance and rider capacity. Full measurements are documented in [test results](tomato-live/TEST_RESULTS.md).

## Feature coverage

| Challenge requirement | Implementation |
|---|---|
| M1 — Authentication | JWT roles, resource ownership, validated inputs and consistent errors |
| M2 — Orders | Transactional state transitions, cancellation and idempotent creation |
| M3 — Rider locations | Redis GEO, sorted-set freshness tracking and 60-second offline detection |
| M4 — Dispatch | Durable PostgreSQL queue, independent worker, 30-second offers and transactional capacity checks that include pending reservations |
| M5 — Live tracking | SSE snapshots and distance-based ETA, with shared-route estimates when enabled |
| M6 — Payments | Raw-body HMAC, replay and amount validation, payment-gated acceptance |
| M7 — AI support | Authorized backend tools, Gemini tool selection, intent-aware grounded responses and labeled fallback |
| G1 — Integration tests | Dispatch race, expiry, cancellation, capacity and tracking coverage |
| G2 — Simulator | Configurable moving-rider and order workloads |
| Bonus | Atomic per-actor rate limits, two-order shared-route planning and surge-aware queue prioritization |

The shared-route planner creates advisory routes for compatible orders already assigned to the same rider; it is not a joint assignment optimizer. Surge-aware scheduling uses sampled order demand relative to nearby online riders and an age guard, rather than dynamic pricing or an exact forecast of available capacity. Both dispatch enhancements are optional and preserve the nearest-eligible-rider rule and transactional acceptance checks.

The cloud route demonstration delivered two unique orders on one shared route (1.223 km geometric distance; estimated delivery times of 8 and 9 minutes). Surge prioritization and rate-limit isolation were verified in integration tests.

## Design trade-offs and limitations

- The deployment uses one host and does not provide high availability.
- ETA is a geometric distance approximation rather than a road-network or live-traffic prediction.
- Stale rider locations are excluded logically; Redis GEO entries are not physically pruned.
- SSE uses snapshot polling rather than broker-based event fan-out.
- Payment processing is mocked; refunds are outside scope.
- Public actor provisioning is intended for challenge evaluation, not a production registration model.
- External model availability can vary; deterministic support remains available when model calls fail.
- Neither sustained throughput of 50,000 orders per day nor a production SLA has been established.

## Technical documentation

- [Architecture and design decisions](ARCHITECTURE.md)
- [Deployment and operational guidance](tomato-live/DEPLOYMENT.md)
- [Test results and benchmark methodology](tomato-live/TEST_RESULTS.md)
- [Bonus features and trade-offs](tomato-live/BONUS_FEATURES.md)
- [AI assistance disclosure](tomato-live/AI_USAGE.md)
