# Caddy Daddy (Reverse Proxy on Fly.io $\rightarrow$ Fly.io Upstream)

Production-ready Caddy v2 reverse proxy deployed on **Fly.io** with persistent storage, proxying traffic to your **Fly.io** backend and storefront.

Handles **custom tenant domains** with automated On-Demand TLS as well as **wildcard subdomains** (`*.dhimora.com`).

For the local branch review, cache safety policy, and regression command, see
[EDGE-REVIEW.md](EDGE-REVIEW.md).

---

## 🏗 Architecture

```
[Custom Domains & Subdomains] 
(tenant.com / *.dhimora.com)
            │
            ▼ (Raw TCP: 80, 443)
┌──────────────────────────────────────────────┐
│ Fly.io Gateway (Caddy)                       │
│                                              │
│  - Port 80: HTTP->HTTPS & ACME Challenges   │
│  - Port 443: On-Demand TLS Handshake         │
│  - Storage: Persistent Volume (/data)        │
└──────┬───────────────────────────────┬───────┘
       │                               │
       │ 1. Validate domain (?domain=) │ 2. Proxy request with Host header
       ▼                               ▼
┌──────────────────────────────┐ ┌─────────────────────────────────────────┐
│ Fly Backend              │ │ Fly Storefront                      │
│ dhimora-backend-production...│ │ production-storefront-production...     │
│ /v2/store/lookup             │ │ (Receives X-Forwarded-Host: tenant.com) │
└──────────────────────────────┘ └─────────────────────────────────────────┘
```

---

## 🚀 Fly.io Quickstart & Deployment

### 1. Authenticate with Fly.io
```bash
fly auth login
```

### 2. Launch or Create the Fly App
```bash
# If launching for the first time:
fly launch --no-deploy
```
*(Choose your app name, e.g. `caddy-daddy`, and select your primary region, e.g. `sin` for Singapore).*

### 3. Create the Persistent Volume for Certificates
> **CRITICAL**: The `/data` volume ensures Let's Encrypt / ZeroSSL certificates survive redeployments, preventing ACME rate limits.

```bash
fly volumes create caddy_data --region sin --size 1
```

### 4. Allocate Dedicated Public IP Addresses
Fly.io provides dedicated IPs for your reverse proxy:
```bash
# Allocate dedicated IPv4 (essential for root A records)
fly ips allocate-v4

# Allocate dedicated IPv6 (for AAAA records)
fly ips allocate-v6
```
*(Run `fly ips list` to view your assigned IP addresses).*

### 5. Deploy to Fly.io
```bash
fly deploy
```

---

## ⚙️ Configuration & Environment Variables

These are pre-configured in `fly.toml` under `[env]`, but can also be updated via `fly secrets set` or `fly.toml`:

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `UPSTREAM_URL` | `https://dhimora-echo-ecommerce.fly.dev` | Target Fly.io storefront URL |
| `UPSTREAM_HOST` | `dhimora-echo-ecommerce.fly.dev` | Host header sent to Fly Edge router |
| `ASK_ENDPOINT` | `https://dhimora-backend.fly.dev/v2/store/lookup` | Backend validation endpoint |

---

## 🌐 DNS Setup for Tenants

### Tenant Custom Domains (`clientstore.com`)
Direct tenants to add either:
- **A Record**: `@` $\rightarrow$ `<Fly-Allocated-IPv4>`
- **AAAA Record**: `@` $\rightarrow$ `<Fly-Allocated-IPv6>`
- **CNAME Record**: `www` or `shop` $\rightarrow$ `your-app-name.fly.dev`

### Wildcard Subdomain (`*.dhimora.com`)
In your DNS provider (e.g. Cloudflare / Route53):
- **A Record**: `*.dhimora.com` $\rightarrow$ `<Fly-Allocated-IPv4>`
- **AAAA Record**: `*.dhimora.com` $\rightarrow$ `<Fly-Allocated-IPv6>`

---

## 🔒 The Domain Validation Endpoint (`ask`)

When a client hits Caddy on port 443 with a domain name, Caddy triggers:
```http
GET /v2/store/lookup?domain=clientstore.com HTTP/1.1
Host: dhimora-backend.fly.dev
```
- **HTTP 200 OK**: Backend confirms domain exists $\rightarrow$ Caddy issues/loads certificate.
- **HTTP 404 / 403**: Backend rejects domain $\rightarrow$ Caddy drops TLS handshake (prevents certificate spoofing and abuse).

---

## 🩺 Healthcheck

Fly.io automatically performs TCP checks on ports 80 and 443.
You can also verify Caddy directly:
```bash
curl -i http://<your-fly-app>.fly.dev/health
# Returns HTTP 200 OK with "ok"
```

---

## Local edge rig (no cloud)

`scripts/local-edge.py` builds and runs the real edge (Caddy + Souin + Redis) on this machine so cache behaviour and
purges can be tested without Fly:

```bash
python3 scripts/local-edge.py build     # docker build of the Dockerfile -> dhimora-edge-local:latest (first time, a few minutes)
python3 scripts/local-edge.py up        # Redis + edge; fronts the local Echo on :3000 as teamconsult.dhimora.localhost
curl -si -H 'Host: teamconsult.dhimora.localhost' http://127.0.0.1:18080/ | grep -i cache-status
python3 scripts/local-edge.py purge 'store:<store-id>'   # PURGE /__cache/souin with Surrogate-Key on the private port
python3 scripts/local-edge.py warm teamconsult.dhimora.localhost / /about   # re-render pages right after a purge
python3 scripts/local-edge.py down
```

Edge HTTP is `127.0.0.1:18080`, private purge `127.0.0.1:19001`, Souin API `127.0.0.1:12019`, Redis `127.0.0.1:16379`.
Use `LOCAL_UPSTREAM_URL`/`LOCAL_UPSTREAM_HOST` to point at another upstream (for example
`STUB_PORT=13937 node scripts/stub-upstream.mjs`), and `LOCAL_CADDYFILE` to compare another Caddyfile. A dev-mode Echo
sends `Cache-Control: no-store` for pages, so page caching is best checked against a production build or the stub; the
hashed CMS stylesheet is cacheable against dev Echo. Full regression: `python3 scripts/check-production-edge.py`
(wait about a minute between runs: it refuses ports still in TIME_WAIT).

### What the edge stores under `/api` and `/_next/static`

Only content-hashed, immutable public assets are cached when they match a narrow path pattern: `/_next/static/...` and
`/api/cms/<tenant>/<store>/css/<64-hex>[.<64-hex>...].css`. Cookies do not bypass the cache or make the browser copy
`private, no-store` for these paths (the bytes never depend on the visitor); Authorization still does. Every other
`/api/*` path is never stored. Purge never leaves a stale copy: the entry (including the 24 h storage window) is deleted.
