# Tomato Live — Test Results and Performance Evaluation

**Evaluation date:** 27 December 2026

## 1. Validation summary

| Validation | Result |
|---|---|
| Isolated regression suite, optional dispatch flags enabled | 28 passed in 10.59 s; no warnings |
| Isolated regression suite, optional dispatch flags disabled | 28 passed in 10.65 s; no warnings |
| GitHub Actions | Passed |
| Dependency vulnerability audit | No known vulnerabilities reported in the runtime or test dependency sets at the time of audit |
| Final AWS HTTPS workload, 100 riders | 300/300 orders created, assigned and delivered |
| Final AWS workload duration | **54.05 seconds** against a 120-second target |
| Unrecovered errors / recovered transport retries | 0 / 0 |
| Cloud shared-route demonstration | Two unique orders delivered by one rider |
| Gemini tool-selection verification | 6/6 successful |
| End-to-end AI support | 2/2 passed (0.55 s and 0.74 s) |
| HTTPS certificate renewal dry run | Passed |

The following sections retain the chronological test evidence, including unsuccessful trials, to distinguish measured improvements from implementation assumptions.

## 2. Automated regression tests

### Test progression

| Environment | Configuration | Passed | Warnings | Duration (s) |
|---|---|---:|---:|---:|
| Initial development (PostgreSQL 16.2; Redis 6.2) | Original implementation | 9 | — | 3.88 |
| Updated development | Both dispatch bonus flags disabled | 17 | — | 3.84 |
| Updated development | Both dispatch bonus flags enabled | 17 | — | 2.65 |
| Windows Docker Desktop, PostgreSQL 16 and Redis 7 | Both dispatch bonus flags enabled | 17 | 8 | 8.01 |
| Final hardened implementation, isolated PostgreSQL 16 and Redis 7 | Both dispatch bonus flags enabled | **28** | **0** | **10.59** |
| Final hardened implementation, isolated PostgreSQL 16 and Redis 7 | Both dispatch bonus flags disabled | **28** | **0** | **10.65** |

The eight warnings in the historical Windows run involved dependency alias metadata and pytest cache permissions. The final regression runs completed without warnings after the pre-submission engineering fixes.

### Coverage

| Area | Scenarios covered |
|---|---|
| Authentication and authorization | Role and ownership restrictions, validated HTTP inputs and aliases |
| Order lifecycle | Creation idempotency, conflicting idempotency keys, legal transitions and concurrent cancellation |
| Payments | Signature validation, replay handling, payment gating and request-body limits |
| Dispatch correctness | Duplicate acceptance, capacity enforcement, offline acceptance, offer expiry and nearest fresh rider fallback |
| Tracking | ETA, live SSE movement, heartbeats and stream closure |
| AI support | Grounded order status and delay classification |
| Optional dispatch enhancements | Route feasibility, pickup-before-delivery precedence, surge priority and age guard |
| Abuse protection | Per-rider rate-limit isolation and evaluator provisioning quotas |
| Test safety | Rejection of non-disposable database and Redis settings |

The final regression checks used separate disposable PostgreSQL and Redis instances for each feature-flag configuration. The root GitHub Actions workflow uses the same isolated Compose definition and passed following the code push.

The final production image also passed a local smoke test using Uvicorn and an independent dispatch worker. The shared-route demo completed two deliveries on the isolated test network.

Runtime and test dependencies were reviewed with pip-audit following the dependency upgrades. No known vulnerabilities were reported at that time; this does not establish that the application is free of all security defects or that dependencies will remain vulnerability-free.

## 3. Dispatch workload benchmark

### Methodology

- 100 simulated moving riders and 300 synthetic orders.
- Rider capacity of two; one API process and one independent dispatch worker.
- Accelerated pickup, movement and delivery rather than real-world travel.
- Elapsed time includes actor provisioning and HTTP operations.
- Local development and isolated HTTPS runs are distinguished from AWS tests.
- AWS runs target the public HTTPS endpoint from Windows Docker.

### Historical results

| Environment / attempt | Created | Assigned | Delivered | Duration (s) | Unrecovered errors | Recovered transport retries |
|---|---:|---:|---:|---:|---:|---:|
| Initial local | 300 | 300 | 300 | 89.83 | 3 | — |
| Local pooling / polling change | 300 | 300 | 299 | 121.87 | 1 | — |
| Original final local | 300 | 300 | 300 | 64.01 | 0 | 17 |
| Bonus-enabled local | 300 | 300 | 300 | 43.64 | 0 | 0 |
| Initial AWS HTTPS deployment | 300 | 300 | 300 | 60.95 | 0 | 0 |
| Hardened production image, local Nginx HTTPS | 300 | 300 | 300 | 42.76 | 0 | 0 |
| **Final hardened AWS HTTPS deployment** | **300** | **300** | **300** | **54.05** | **0** | **0** |

A dash indicates that the metric was not recorded in the supplied results. The pooling and polling trial exceeded the time target and left one order undelivered. It is retained as an unsuccessful measurement rather than omitted.

### Final AWS simulator output

```json
{
  "created": 300,
  "assigned": 300,
  "delivered": 300,
  "elapsed_seconds": 54.05,
  "errors": 0,
  "recovered_transport_retries": 0,
  "error_examples": []
}
```

Source: final simulator terminal output from the public HTTPS run on 27 December 2026.

| Derived metric | Value |
|---|---:|
| Delivery completion rate | 100% (300/300) |
| Measured average completion throughput | 5.55 orders/s |
| Time remaining against challenge target | 65.95 s |
| Time below 120-second target | 55.0% |
| Elapsed time reduction relative to earlier AWS run | 11.3% (60.95 s to 54.05 s) |

The final workload met the synthetic challenge target. Independent runs can differ because of network conditions, environment, scheduling and workload execution; the measured time reduction is not a controlled estimate of the effect of any particular code change.

Aggregate simulator counts alone do not prove that duplicate assignment or overcapacity is impossible. Dedicated concurrent integration tests assert those invariants within the tested paths. No sustained 50,000-order/day throughput or production availability SLA is claimed.

## 4. Shared-route and surge validation

The deployed API completed the two-order demonstration in `scripts/bonus_demo.py` before and after the engineering-hardening update.

| Shared-route observation | Result |
|---|---|
| Orders | 2 distinct orders |
| Rider assignment | One rider |
| Stop sequence | Two pickups followed by two deliveries |
| Geometric route distance | 1.223 km |
| Estimated delivery times | 8 and 9 minutes |
| Final delivery status | Both delivered |

```text
PASS: shared route, two unique orders, both delivered
```

The route is advisory for compatible orders already assigned to the same rider. This demonstration verifies shared-route feasibility and delivery, not globally optimal joint order assignment.

Surge-aware queue priority and the age guard passed integration tests against PostgreSQL and Redis. Specific surge activation in the deployed workload was not separately observed. Per-actor rate-limit isolation and evaluator quotas were tested in the isolated integration environment.

## 5. AI support validation and model selection

### Provider diagnostic and model comparison

The original Gemini Helium configuration occasionally returned the labeled deterministic fallback. A new API key did not resolve the issue. Direct requests from the running Lightsail API container bypassed application fallback to isolate provider behavior.

| Model | Diagnostic request | Outcome | Duration (s) |
|---|---|---|---:|
| Gemini Helium | Basic text request | HTTP 503 | 2.42 |
| Gemini Helium | Order-status tool call | HTTP 503 | 3.48 |
| Gemini Helium | Delay-classification tool call | ReadTimeout | 30.12 |
| Gemini 3.1 Flash-Lite | Order-status tool call | HTTP 200; tool call returned | 1.15 |
| Gemini 3.8 Flash | Order-status tool call | ReadTimeout | 15.12 |

Failures also occurred in direct requests outside the application support flow, indicating an external service-availability or latency issue rather than an isolated failure of the support implementation. The exact cause within the provider was not independently established.

Gemini 3.1 Flash-Lite was selected based on successful tool calling within the existing eight-second application timeout. The production change was limited to the model configuration and recreation of the API container; no dispatch, payment or database logic was modified.

### Repeated tool-selection checks

The application-level `choose_tools` function was called inside the deployed API container using both support questions.

| Question | Attempt | Mode | Duration (s) |
|---|---:|---|---:|
| Where is my order? | 1 | llm_tool_selection | 0.71 |
| Where is my order? | 2 | llm_tool_selection | 0.86 |
| Where is my order? | 3 | llm_tool_selection | 0.83 |
| Why is my order late? | 1 | llm_tool_selection | 2.19 |
| Why is my order late? | 2 | llm_tool_selection | 0.61 |
| Why is my order late? | 3 | llm_tool_selection | Not recorded |

All six checks reported successful LLM tool selection without fallback. The mean of the five recorded durations was 1.04 seconds. The sixth result was visible in the terminal evidence, but its duration was not.

### End-to-end support smoke test

An authenticated test customer created an unpaid order on the deployed API. Each question was sent through the actual support endpoint at the API container's internal HTTP address, with order ID, status, delay classification and response mode checked against the expected values.

| Question | Verified order state | Delay classification | Response mode | Duration (s) | Result |
|---|---|---|---|---:|---|
| Where is my order? | PLACED | PAYMENT_PENDING | llm_tool_selection | 0.55 | PASS |
| Why is my order late? | PLACED | PAYMENT_PENDING | llm_tool_selection | 0.74 | PASS |

The status response identified the current order state; the delay response explained that payment had not been confirmed. Both correctly returned an unavailable ETA rather than inventing one. The test order was cancelled afterward (HTTP 200).

**Result: 2/2 passed, with a mean response time of 0.645 seconds.**

The internal smoke test validates the deployed support path and live Gemini integration, not the external HTTPS proxy path for that specific endpoint. External HTTPS was independently exercised by the workload benchmark. These small, point-in-time samples are not a model availability SLA or a latency percentile measurement.

The previously observed fallback remained functional during provider failures, returning factual order information from the same allowlisted backend functions. The service does not depend on successful LLM calls to report actual order state.

## 6. Deployment and operational checks

| Check | Recorded evidence |
|---|---|
| Service startup | API and worker running; PostgreSQL and Redis healthy |
| Health endpoint | API, PostgreSQL and Redis reported healthy |
| Public HTTPS | Working during both AWS workload runs |
| TLS renewal | Automatic renewal timer observed; Certbot renewal dry run succeeded |
| Hosted CI | GitHub Actions passed after the hardening changes were pushed |
| Evaluation rate-limit proxy behavior | Isolated Nginx test verified separate client quotas after configuring the trusted proxy peer; final AWS proxy configuration applied |

The AWS Docker network gateway was identified as `172.18.0.1` for the deployed API. The proxy trust configuration was updated accordingly. The supplied evidence does not separately establish distinct external client quota behavior on the final cloud deployment.

### Resource snapshot

The Lightsail plan provides two vCPUs and approximately 2 GiB RAM. An earlier post-benchmark resource snapshot recorded the following container memory usage:

| Service | Memory (MiB) |
|---|---:|
| API | 73.54 |
| Dispatch worker | 44.56 |
| PostgreSQL | 55.74 |
| Redis | 5.24 |
| Approximate container total | 179.08 |

At that snapshot, the host reported 1.9 GiB total RAM, 706 MiB used and 1.2 GiB available. These are point-in-time observations **after an earlier workload**, not peak consumption during the final benchmark or guarantees of future resource requirements.

## 7. Validation boundaries and follow-up

The challenge workload, regression suite, shared-route demonstration and AI support smoke test passed as described above. Remaining operational checks and evaluation boundaries are:

- Monitor the public API and short-lived TLS certificate renewal through 31 January 2027.
- Independently confirm final cloud client-IP separation and evaluator quota behavior if needed.
- Observe surge activation under a specifically designed live workload.
- Measure CPU and memory peaks, latency distributions, sustained throughput and concurrent tracking load in longer-duration experiments.
- External evaluator results, production-scale reliability and future model availability remain unverified.

Reproduction instructions are available in [README](../README.md), infrastructure details in [deployment guidance](DEPLOYMENT.md), and concurrency/design guarantees in [architecture](../ARCHITECTURE.md).
