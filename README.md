# Caddy Daddy — VPS edge and legacy Fly configuration

## VPS migration operations

The ops checkout owns the VPS Compose configuration (`compose/edge/compose.yaml`) and operator instructions (`docs/deploy.md`, `docs/cutover-checklist.md`). Its public edge binds ports 80/443; Valkey is private. `ops/dhimora deploy` switches backend and Echo only and does not deploy Caddy.

Before production startup, review the actual edge environment: `CADDY_IMAGE`, `ASK_ENDPOINT`, `UPSTREAM_URL`, `UPSTREAM_HOST`, and certificate/cache settings. During overlap, production must retain the shared Fly certificate store; the isolated rehearsal uses separate file storage and local certificates. Do not reuse rehearsal settings for public traffic.

Fly is read-only during the migration. The Fly deployment and DNS commands below are historical instructions, not steps to run for the VPS cutover. Keep current DNS records until the production stack has passed checks and cutover is explicitly approved.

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
