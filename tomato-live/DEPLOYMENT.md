# Tomato Live — Deployment and Operations

## 1. Deployment overview

| Resource | Configuration |
|---|---|
| Public API | https://13.236.227.51/ |
| Interactive API documentation | https://13.236.227.51/docs |
| Health endpoint | https://13.236.227.51/health |
| Hosting | AWS Lightsail |
| Operating system | Ubuntu 24.04 LTS |
| Instance resources | 2 vCPUs, approximately 2 GiB RAM, 60 GB SSD |
| Instance bundle | Selected $12/month plan |
| Network | Static public IPv4, Nginx reverse proxy and HTTPS |
| Application | Docker Compose: API and independent dispatch worker |
| Data stores | PostgreSQL 16, Redis 7; persistent named volumes |
| Support model | Gemini 3.1 Flash-Lite |

The challenge instance is intended to remain available through 31 January 2027. This is an operational target, not a guaranteed uptime SLA. Actual cloud billing, credit balance and model usage are monitored separately.

## 2. Reproduce the deployment

These instructions are for a fresh dedicated Linux server. Do not overwrite the environment file or delete data volumes on an existing installation.

### Instance and network setup

Create a Lightsail Ubuntu instance and attach a static public IPv4 address.

| Port | Access |
|---|---|
| TCP 80 | Public; HTTP redirect and ACME certificate validation |
| TCP 443 | Public; HTTPS API and SSE tracking |
| TCP 22 | Administrative SSH; restrict source addresses where practical |
| TCP 8000 | Localhost only; never exposed publicly |
| TCP 5432 / 6379 | Private Docker networking for PostgreSQL and Redis |

Install the required packages and enable the host services:

```bash
sudo apt update
sudo apt install -y git docker.io docker-compose-v2 nginx
sudo systemctl enable --now docker nginx
git clone https://github.com/Roshan5105labs/tomato-live-backend.git
cd tomato-live-backend/tomato-live
umask 077
test -e .env || cp .env.example .env
chmod 600 .env
```

### Environment configuration

Configure `.env` privately on the server, using the published example file as a starting point.

| Variable | Deployment configuration |
|---|---|
| `JWT_SECRET` | Independent, randomly generated secret |
| `POSTGRES_PASSWORD` | Random hexadecimal database password |
| `WEBHOOK_SECRET` | Exact evaluator-provided signing secret from the challenge brief |
| `ENABLE_EVAL` | `true` for challenge evaluation |
| `ENABLE_DEMO` | `false` |
| `DEMO_PASSWORD` | Empty on the challenge instance |
| `ENABLE_ROUTE_BATCHING` | `true` |
| `ENABLE_SURGE_DISPATCH` | `true` |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` |
| `LLM_MODEL` | `gemini-3.1-flash-lite` |
| `LLM_API_KEY` | Private Gemini API key |
| `FORWARDED_ALLOW_IPS` | Actual trusted Nginx peer address observed by Uvicorn; verify after startup |

Generate the JWT secret and database password independently, for example with two invocations of `openssl rand -hex 32`. Keep all real credentials outside version control. The development database fallback password is not suitable for a public deployment.

An already initialized PostgreSQL volume must retain its existing role password unless the role itself is explicitly rotated. Changing only `POSTGRES_PASSWORD` in the environment does not change the existing PostgreSQL password. Be careful with Compose interpolation syntax: use a valid named environment variable, not a substituted secret enclosed in `${...}`.

### Build and start

```bash
sudo docker compose config --quiet
sudo docker compose up --build -d
sudo docker compose ps
curl -fsS http://127.0.0.1:8000/health
```

The API and worker use the application build configuration with independent startup commands. Database and Redis services use named data volumes and private networking. Restart policies are configured for the services, and the API is published on the host loopback address.

Check startup logs before configuring public access:

```bash
sudo docker compose logs --tail 30 api worker
```

The health endpoint should report the API, PostgreSQL and Redis as healthy. Check that the dispatch worker has started separately from the API.

## 3. Reverse proxy and HTTPS

The deployed Nginx proxy forwards public HTTPS requests to `127.0.0.1:8000` and streams SSE events without response buffering. HTTP is reserved for ACME validation and redirects. The public IP certificate was issued using Certbot 5.12.1 with Let's Encrypt's short-lived certificate profile.

### Initial certificate issuance

For a fresh server, prepare the ACME webroot and install Certbot:

```bash
sudo mkdir -p /var/www/letsencrypt
sudo snap install --classic certbot
```

Before requesting a certificate, enable an HTTP Nginx site for the static public IP containing the following location. Replace `PUBLIC_IP` with the assigned address.

```nginx
server {
    listen 80 default_server;
    server_name PUBLIC_IP;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/letsencrypt;
        try_files $uri =404;
    }

    location / {
        return 404;
    }
}
```

On a dedicated instance, replace the default Nginx site with the new site, validate the configuration using `sudo nginx -t` and reload Nginx. Ensure public port 80 is accessible before issuance.

Set shell variables for the static public IP and the certificate registration email, then request the certificate:

```bash
IP="YOUR_STATIC_PUBLIC_IP"
EMAIL="YOUR_CERTIFICATE_EMAIL"

sudo /snap/bin/certbot certonly \
  --webroot --webroot-path /var/www/letsencrypt \
  --preferred-profile shortlived \
  --ip-address "$IP" --cert-name tomato-live \
  --email "$EMAIL" --agree-tos --non-interactive
```

### Final Nginx configuration

After certificate issuance, use the following site configuration. Replace `PUBLIC_IP` with the static public IP.

```nginx
server {
    listen 80 default_server;
    server_name PUBLIC_IP;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/letsencrypt;
        try_files $uri =404;
    }

    location / {
        return 301 https://PUBLIC_IP$request_uri;
    }
}

server {
    listen 443 ssl default_server;
    server_name PUBLIC_IP;

    ssl_certificate /etc/letsencrypt/live/tomato-live/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tomato-live/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

Validate and reload:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

Buffering is disabled so tracking events can be forwarded to clients promptly. Do not transmit JWTs or customer data over plaintext HTTP.

### Certificate renewal

The short-lived IP certificate renews on a much shorter schedule than traditional certificates. Configure an executable deploy hook at `/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh` so a successful renewal causes Nginx to load the replacement certificate:

```sh
#!/bin/sh
systemctl reload nginx
```

Ensure the hook is executable and verify renewal configuration:

```bash
sudo /snap/bin/certbot renew --dry-run
sudo systemctl list-timers --all | grep certbot
sudo /snap/bin/certbot certificates
```

The automatic renewal timer was observed, and the simulated certificate renewal succeeded on 27 December 2026. This confirms the renewal validation path at that time, not that every future renewal or deployment hook execution is guaranteed. Monitor the served certificate and public HTTPS availability throughout the evaluation period.

Certificate setup reference: [Let's Encrypt — IP certificates with Certbot](https://letsencrypt.org/2026/03/11/shorter-certs-certbot).

## 4. Trusted proxy configuration and evaluator quotas

The evaluator provisions test actors through an intentionally enabled API hook. Client-specific quotas depend on the client address seen by Uvicorn.

When Nginx proxies to Docker's published localhost port, the API may see the Docker network gateway as the connection peer. Identify the gateway and check the actual API connection source:

```bash
sudo docker inspect "$(sudo docker compose ps -q api)" \
  --format '{{range .NetworkSettings.Networks}}{{println .Gateway}}{{end}}'

sudo docker compose logs --tail 10 api
```

For the final Lightsail deployment, the API peer was observed as `172.18.0.1`. The production environment was consequently configured with:

```dotenv
FORWARDED_ALLOW_IPS=172.18.0.1
```

This address is deployment-specific and must be rechecked if Docker networking changes. Trust only the verified proxy peer rather than arbitrary forwarded headers or every source address. Nginx replaces the incoming `X-Forwarded-For` header with the observed remote address, and the API remains bound to localhost.

The isolated HTTPS proxy test verified separate client quotas when the correct trusted peer was configured. The final cloud application is configured to use its observed peer; independent external-client quota testing on AWS was not separately recorded.

After changing the environment, recreate the API container and verify its configuration and public health:

```bash
sudo docker compose up -d --no-deps --force-recreate api
sudo docker compose exec -T api printenv FORWARDED_ALLOW_IPS
curl -fsS https://13.236.227.51/health
```

## 5. AI support configuration and recovery

Gemini 3.1 Flash-Lite is the final deployed model, selected after direct provider tests showed HTTP 503 and timeout failures with Gemini Helium and a timeout with Gemini 3.8 Flash. Flash-Lite returned a successful tool call within the existing application timeout.

Model or API-key configuration can be changed without rebuilding images or modifying the database. Edit the private `.env` file, recreate only the API service and verify the model identifier:

```bash
sudo docker compose up -d --no-deps --force-recreate api
sudo docker compose exec -T api printenv LLM_MODEL
curl -fsS https://13.236.227.51/health
```

Never print or commit the API key. A successful model call reports `llm_tool_selection`; an unavailable model triggers the labeled deterministic `tool_fallback` mode using real order data.

The final deployment passed six repeated LLM tool-selection checks and both authenticated end-to-end support queries. See [test results](TEST_RESULTS.md) for response timings and historical diagnostics.

## 6. Deployment validation

The final pre-submission deployment was checked on 27 December 2026.

| Check | Recorded result |
|---|---|
| API and worker startup | Running |
| PostgreSQL and Redis | Healthy |
| Public API documentation | Reachable |
| Public HTTPS workload | 300/300 deliveries in 54.05 seconds |
| Unrecovered errors / recovered transport retries | 0 / 0 |
| Shared-route demonstration | Two orders delivered on one shared route |
| LLM tool selection | 6/6 successful |
| End-to-end AI support | 2/2 passed |
| HTTPS certificate renewal | Dry run succeeded |
| GitHub Actions | Passed |

The workload was executed against the public HTTPS endpoint. AI support smoke tests on the deployed instance used the API's internal HTTP address; they were not separate external HTTPS smoke tests.

For evaluator access, review the public [Swagger UI](https://13.236.227.51/docs) and [health response](https://13.236.227.51/health) in an incognito browser. Demo login is disabled; evaluator provisioning is enabled, as required by the challenge.

## 7. Operational runbook

### Routine health and resource checks

```bash
cd ~/tomato-live-backend/tomato-live
curl -fsS https://13.236.227.51/health
sudo docker compose ps
sudo docker compose logs --tail 30 api worker
sudo docker stats --no-stream
free -h
df -h
sudo /snap/bin/certbot certificates
```

An earlier post-workload snapshot showed approximately 1.2 GiB available host memory. This is not a peak resource measurement. Monitor resource usage and available disk capacity over the evaluation period, along with cloud credits, service logs, external model availability and certificate expiration.

### Application updates

For a necessary application-level update, review the local working tree before pulling changes:

```bash
cd ~/tomato-live-backend/tomato-live
git status --short
git pull --ff-only origin main
sudo docker compose config --quiet
sudo docker compose up --build -d api worker
sudo docker compose ps
sudo docker compose logs --tail 30 api worker
curl -fsS https://13.236.227.51/health
```

If the pull encounters a local configuration conflict, resolve it explicitly instead of forcing a reset. Revalidate the public endpoints and affected application behavior after deployment. A documentation-only commit does not require an application rebuild or service restart.

Optional dispatch flags can be disabled in the private environment if necessary, followed by recreation of the API and worker:

```bash
sudo docker compose up -d --force-recreate api worker
```

### Availability and data safeguards

- Keep the Lightsail instance and static public IP active through 31 January 2027.
- Monitor the public endpoint independently of internal container health.
- Preserve persistent PostgreSQL and Redis volumes. Never run `docker compose down -v` against the live challenge deployment.
- Run integration tests with the isolated test Compose file, never against the deployed database or Redis.
- Maintain database backups and a recovery procedure before using the system for durable production data.
- Keep the evaluator hook enabled only for the challenge or controlled test environments.
- Do not use the mock payment provider with real payments or customer data.

The current deployment is intentionally single-host. High-availability failover, sustained production SLA monitoring and a tested disaster-recovery process are outside the established validation scope.

See [README](../README.md) for application setup and the API contract, and [architecture](../ARCHITECTURE.md) for design decisions.
