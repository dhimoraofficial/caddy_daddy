# Caddy Daddy: the Dhimora edge

The Caddy image that serves every Dhimora store: HTTPS certificates, page caching, rate limits, redirects and routing to the storefront and the backend. It runs on the VPS behind HAProxy.

This repo holds Caddy's rules (`Caddyfile`) and its image (`Dockerfile`). How it runs and how it is deployed is in the `ops` repo.

## What changed on 22 December 2026

All of this is live, from version `04d16b4`:

- **Caddy runs behind HAProxy** in two slots, so a deploy no longer interrupts visitors. HAProxy sends the visitor's address in a PROXY protocol header, and the `servers` blocks in the `Caddyfile` read it. Without them every visitor would share one rate limit.
- **Certificates are stored on disk,** in `/certs`, a volume both slots share. They used to be in Valkey, which deletes entries when it is full.
- **Invented test addresses are refused.** Bots asked for names such as `www.www.<store>.test.dhimora.com`, and each one cost a certificate.
- **`www.<custom domain>` redirects** to the bare domain, unless the `www` name is itself the registered store domain.
- **HTTP/3 is off,** because HAProxy passes TCP only.

## How it fits together

```text
visitors -> HAProxy (80, 443) -> Caddy (this repo) -> storefront (echo) or backend
                                   |          |
                                   |          +-- /certs: certificates
                                   +-- Valkey: cached pages
```

| Address | Certificate | Goes to |
|---|---|---|
| `apis.dhimora.com` | yes | backend |
| `<store>.dhimora.com` | yes, if the backend knows the store | storefront, cached |
| custom domain | yes, if the backend knows it | storefront, cached |
| `www.<custom domain>` | yes, if the backend knows it or the bare domain | redirect to the bare domain, or the storefront if `www` is the registered name |
| `<store>.test.dhimora.com` | yes, if the backend knows the store | pre-production app on Fly, never cached |
| more names in front of `<store>.dhimora.com` or `<store>.test.dhimora.com` | **refused** | nothing |

Before Caddy requests a certificate, it asks the gate on `127.0.0.1:9001`, which refuses invented names and passes the rest to the backend's `/v2/store/lookup`. The storefront clears cached pages at `http://caddy:9000`; HAProxy answers to that name and forwards to the live slot.

Pages for signed-in users, `/api`, `/account` and `/checkout` are never stored. See [EDGE-REVIEW.md](EDGE-REVIEW.md) for the cache safety rules.

## Change and deploy

1. Work on a branch and test it. This needs Docker, Python 3 and Node 20 or later:

   ```sh
   docker build -t dhimora-caddy:dev .
   bash scripts/vps-config-check.sh dhimora-caddy:dev
   EDGE_IMAGE=dhimora-caddy:dev python3 scripts/check-production-edge.py
   ```

2. Merge into `prodVPS` and push. A deploy needs this checkout on `prodVPS` with nothing uncommitted. It does not check that the commit is on GitHub, so push first.

3. Deploy from the `ops` checkout next to this one:

   ```sh
   ./dhimora deploy-caddy --probe-host <store-host>
   ```

   It tests the new version before visitors reach it, and returns to the old one if a test fails. The `ops` README covers checks, rollback and logs.

## Take care with

- **`storage file_system /certs`.** `deploy-caddy` looks for this line to decide whether certificates must be copied. Moving them again needs a change in `ops` too.
- **The `proxy_protocol` blocks.** An image without them fails its test behind HAProxy, so versions before `4970aca` cannot be deployed or rolled back to.
- **New Caddy starts.** A certificate missing from `/certs` is requested again. Let's Encrypt allows about 50 new certificates a week for all `dhimora.com` names together.

## Known gaps

- Tracking parameters (`utm_source` and similar) are part of the cache key, so each new tracking link misses the cache once.

---

> **Everything below is history.** It describes the old Fly.io setup and is not how production runs. Do not follow it to deploy or to change DNS.

## Legacy Fly reference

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
