#!/usr/bin/env python3
"""Exercise the actual production Caddy routes against isolated local services.

Requires Docker, Node 20+, and the existing custom Caddy image (EDGE_IMAGE).
No Fly access, shared Redis database, or TLS certificate issuance is involved.
"""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

ROOT = Path(__file__).resolve().parent.parent
IMAGE = os.environ.get("EDGE_IMAGE", "dhimora-egress-caddy-test:latest")
CADDYFILE = Path(os.environ.get("EDGE_CONFIG", ROOT / "Caddyfile")).resolve()
PORTS = {"edge": 18137, "http": 18138, "admin": 12137, "purge": 19000, "ask": 19001,
         "redis": 16387, "production": 19387, "preprod": 19388, "backend": 19389}
# Store domains the stub backend knows: one bare custom domain, one registered with its www.
STORE_DOMAINS = {"bare.example", "www.wwwstore.example"}


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def request(port, path, method="GET", headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, headers={"Host": "guard.edge.test", **(headers or {})})
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


def wait_ready(port, path):
    for _ in range(80):
        try:
            if request(port, path)[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"listener {port} did not become ready")


def assert_safe(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS {message}", flush=True)


def local_config(config):
    """Change infrastructure only; leave adapted matchers, cache and proxy routes intact."""
    config.pop("storage")  # Certificate storage is irrelevant without TLS in this harness.
    config["apps"].pop("tls")
    config["admin"]["listen"] = f"127.0.0.1:{PORTS['admin']}"
    config["admin"]["origins"] = [f"localhost:{PORTS['admin']}", f"127.0.0.1:{PORTS['admin']}"]
    for server in config["apps"]["http"]["servers"].values():
        ports = {":443": PORTS["edge"], ":80": PORTS["http"], ":9000": PORTS["purge"], ":9001": PORTS["ask"]}
        server["listen"] = [f"127.0.0.1:{ports[address]}" for address in server["listen"]]
        server.pop("tls_connection_policies", None)
        server["automatic_https"] = {"disable": True}
    # Use the same URL parser as production, with a disposable Redis instance.
    assert config["apps"]["cache"]["redis"]["url"] == f"127.0.0.1:{PORTS['redis']}"

    def remap_admin(value):
        if isinstance(value, dict):
            return {key: remap_admin(item) for key, item in value.items()}
        if isinstance(value, list):
            return [remap_admin(item) for item in value]
        return {"127.0.0.1:2019": f"127.0.0.1:{PORTS['admin']}",
                "localhost:2019": f"localhost:{PORTS['admin']}"}.get(value, value) if isinstance(value, str) else value

    return remap_admin(config)


def extra_checks():
    edge = PORTS["edge"]
    for port in (PORTS["http"], edge):
        for path in ("/__cache", "/__cache/souin/", "/__cache/souin/surrogate_keys"):
            for method in ("GET", "PURGE", "POST"):
                status, _, _ = request(port, path, method, {"X-Forwarded-For": "127.0.0.1"})
                assert_safe(status == 403, f"public :{port} rejects {method} {path}")
    for path in ("/config/", "/load", "/stop", "/metrics"):
        status, _, _ = request(PORTS["purge"], path)
        assert_safe(status == 404, f"private purge listener rejects admin path {path}")
    status, _, _ = request(PORTS["purge"], "/__cache/souin/")
    assert_safe(status == 200, "private purge listener forwards the Souin API")
    status, headers, _ = request(PORTS["http"], "/category/shoes?x=1")
    assert_safe(status == 301 and headers.get("location") == "https://guard.edge.test/category/shoes?x=1",
                "public HTTP still redirects storefront requests to HTTPS")
    assert_safe(request(PORTS["http"], "/health")[2] == b"ok", "public HTTP health check still works")

    for host, expected in (("prod.edge.test", "sin-01"),):
        _, _, _ = request(edge, "/category/shoes", headers={"Host": host})
        _, warm_headers, _ = request(edge, "/category/shoes", headers={"Host": host})
        assert_safe("; hit;" in warm_headers.get("cache-status", ""), f"{host} has a warm page")
        assert_safe(warm_headers.get("x-dhimora-edge") == expected, f"{host} uses its own upstream route")
        assert_safe("edge-safe-v1-" in warm_headers.get("cache-status", ""), "cache key has the new policy namespace")
        status, _, body = request(edge, "/category/shoes", "HEAD", {"Host": host})
        assert_safe(status == 200 and body == b"", "HEAD returns headers without a body")
        _, headers, body = request(edge, "/category/shoes", headers={"Host": host})
        assert_safe("; hit;" in headers.get("cache-status", "") and len(body) > 0, "HEAD cannot replace the cached GET body")
        for accept in ("text/markdown", "text/markdown, text/html;q=0.9"):
            _, headers, body = request(edge, "/category/shoes", headers={"Host": host, "Accept": accept})
            assert_safe("cache-status" not in headers and len(body) > 0, f"{host} sends Accept: {accept} past the page cache")
        _, headers, _ = request(edge, "/category/shoes", headers={"Host": host, "Accept": "text/html,*/*;q=0.8"})
        assert_safe("; hit;" in headers.get("cache-status", ""), f"{host} still serves browsers the cached page")
        _, headers, _ = request(edge, "/category/shoes", "POST", {"Host": host})
        assert_safe("cache-status" not in headers, "POST bypasses the page cache")
        # Only the sign-in session (and Authorization) personalizes a page: those requests bypass shared storage
        for header in (
            {"Cookie": "__drk__session_token=visitor"},
            {"Cookie": "__drk__session_token.0=visitor; __drk__session_token.1=secret"},
            {"Cookie": "_ga=GA1.1.1; __Secure-next-auth.session-token.0=visitor"},
            {"Authorization": "Bearer visitor"},
        ):
            _, headers, body = request(edge, "/category/shoes", headers={"Host": host, **header})
            assert_safe("hit" not in headers.get("cache-status", "") and b"visitor" in body,
                        f"{host} preserves and bypasses {next(iter(header.values())).split('=')[0]}")
            assert_safe("no-store" in headers.get("cache-control", ""), "personalized response is no-store downstream")
        _, headers, body = request(edge, "/category/shoes", headers={"Host": host})
        assert_safe("; hit;" in headers.get("cache-status", "") and b"visitor" not in body,
                    "personalized requests leave the public entry unchanged")
        # Analytics, chat and unknown cookies do not personalize a storefront page (the storefront never reads
        # them while rendering): the shared page is served, and the cookies are stripped before the origin, so a
        # cold render can never store a visitor's value either
        for header in (
            {"Cookie": "_ga=GA1.3.visitor"},
            {"Cookie": "__drk_session_id=visitor"},
            {"Cookie": "unknown-personalization=visitor; wp-settings-1=visitor"},
        ):
            name = next(iter(header.values())).split("=")[0]
            _, headers, body = request(edge, "/category/shoes", headers={"Host": host, **header})
            assert_safe("; hit;" in headers.get("cache-status", "") and b"visitor" not in body,
                        f"{host} serves the shared page to a visitor carrying {name}")
            assert_safe("no-store" not in headers.get("cache-control", ""), f"{name} leaves the page cacheable downstream")
            _, headers, body = request(edge, "/", headers={"Host": host, **header})
            assert_safe(b"visitor" not in body, f"{host} never sends {name} to the origin for a cached page")
        for path in ("/private-leak", "/error-404", "/error-504", "/partial-content", "/redirect-page"):
            responses = [request(edge, path, headers={"Host": host}) for _ in range(2)]
            assert_safe(all("no-store" in h.get("cache-control", "") and "hit" not in h.get("cache-status", "")
                            for _, h, _ in responses), f"{host} does not store {path}")
        for path in ("/api", "/auth", "/account", "/checkout", "/api/cart"):
            _, headers, _ = request(edge, path, headers={"Host": host})
            assert_safe("cache-status" not in headers, f"sensitive route {path} bypasses cache entirely")
    _, headers, _ = request(edge, "/category/shoes", headers={"Host": "store.test.dhimora.com"})
    assert_safe(headers.get("x-dhimora-edge") == "sin-01-test", "store.test.dhimora.com uses its own upstream route")
    for host, port in (("prod.edge.test", PORTS["production"]), ("store.test.dhimora.com", PORTS["preprod"])):
        _, _, body = request(port, "/__control/state")
        state = json.loads(body)
        assert_safe(any(key.startswith(host + " ") for key in state["renders"]), f"{host} reached the correct stub")
    # Prove the private proxy can actually invalidate, not just list, entries.
    request(edge, "/", headers={"Host": "purge.edge.test"})
    request(edge, "/", headers={"Host": "purge.edge.test"})
    status, _, _ = request(PORTS["purge"], "/__cache/souin/", "PURGE", {"Surrogate-Key": "store:purge.edge.test"})
    _, headers, _ = request(edge, "/", headers={"Host": "purge.edge.test"})
    assert_safe(status == 204 and "fwd=uri-miss" in headers.get("cache-status", ""), "private tag purge evicts the page")



def preprod_checks():
    """Pre-production (*.test.dhimora.com) is served through this edge but never cached: the Fly test app cannot
    reach the private purge listener, so a cached test page would stay stale after an edit."""
    edge, host, path = PORTS["edge"], "nocache.test.dhimora.com", "/category/shoes"

    def renders():
        state = json.loads(request(PORTS["preprod"], "/__control/state")[2])
        return sum(count for key, count in state["renders"].items() if key.startswith(host + " "))

    before = renders()
    responses = [request(edge, path, headers={"Host": host}) for _ in range(3)]
    for status, headers, _ in responses:
        assert_safe(status == 200 and "hit" not in headers.get("cache-status", ""), f"{host} is never served from cache")
        assert_safe(headers.get("x-dhimora-edge") == "sin-01-test", f"{host} still goes to the pre-production upstream")
    assert_safe(renders() - before == 3, f"every request for {host} reaches the test app")
    _, _, body = request(edge, path, headers={"Host": host, "Cookie": "_ga=GA1.3.visitor"})
    assert_safe(b"visitor" in body, f"{host} passes cookies to the test app untouched")
    status, _, _ = request(edge, "/__cache/souin/", "PURGE", {"Host": host, "X-Forwarded-For": "127.0.0.1"})
    assert_safe(status == 403, f"{host} still cannot reach the cache API")


class StubBackend(BaseHTTPRequestHandler):
    """Store lookup by exact domain, as the backend does it."""

    def do_GET(self):
        url = urlsplit(self.path)
        domain = parse_qs(url.query).get("domain", [""])[0]
        # Like the backend, any name whose label before the platform suffix is a store slug counts as that store.
        platform = domain.removesuffix(".dhimora.com").removesuffix(".test").split(".")[-1] == "shop"
        known = url.path == "/v2/store/lookup" and (domain in STORE_DOMAINS or platform)
        self.send_response(200 if known else 404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def www_checks():
    for domain, expected in (("bare.example", 200), ("www.bare.example", 200), ("www.wwwstore.example", 200),
                             ("www.unknown.example", 404), ("www.dhimora.com", 404), ("www.shop.dhimora.com", 404)):
        status, _, _ = request(PORTS["ask"], f"/v2/store/lookup?domain={domain}", headers={"Host": "127.0.0.1"})
        assert_safe(status == expected, f"TLS ask for {domain} answers {expected}")
    edge = PORTS["edge"]
    for method in ("GET", "GET", "HEAD", "POST"):
        status, headers, _ = request(edge, "/category/shoes?x=1", method, {"Host": "www.bare.example"})
        assert_safe(status == 301 and headers.get("location") == "https://bare.example/category/shoes?x=1",
                    f"{method} www.bare.example redirects to the bare domain with path and query")
        assert_safe("hit" not in headers.get("cache-status", ""), "www redirect is not stored in the cache")
    for host in ("bare.example", "www.wwwstore.example"):
        status, headers, body = request(edge, "/category/shoes", headers={"Host": host})
        assert_safe(status == 200 and len(body) > 0 and headers.get("x-dhimora-edge") == "sin-01",
                    f"{host} is served, not redirected")
        _, headers, _ = request(edge, "/category/shoes", headers={"Host": host})
        assert_safe("; hit;" in headers.get("cache-status", ""), f"{host} pages are still cached")


def junk_host_checks():
    """Bots prefix store names with invented labels. Each name that passes the ask costs one certificate."""
    for domain, expected in (("shop.dhimora.com", 200), ("shop.test.dhimora.com", 200), ("unknown.test.dhimora.com", 404),
                             ("www.www.shop.dhimora.com", 404), ("www.shop.test.dhimora.com", 404),
                             ("www.www.www.shop.test.dhimora.com", 404), ("notexistswww.www.shop.test.dhimora.com", 404),
                             ("a.test.dhimora.com.shop.dhimora.com", 404)):
        status, _, _ = request(PORTS["ask"], f"/v2/store/lookup?domain={domain}", headers={"Host": "127.0.0.1"})
        assert_safe(status == expected, f"TLS ask for {domain} answers {expected}")
    for host, expected in (("shop.dhimora.com", 200), ("shop.test.dhimora.com", 200), ("www.shop.dhimora.com", 404),
                           ("www.www.shop.dhimora.com", 404), ("www.shop.test.dhimora.com", 404),
                           ("www.www.shop.test.dhimora.com", 404)):
        status, _, _ = request(PORTS["edge"], "/category/shoes", headers={"Host": host})
        assert_safe(status == expected, f"a page request for {host} answers {expected}")


def main():
    # Fail before starting anything if a fixed loopback port belongs to another local stack.
    for port in PORTS.values():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    name = "caddy-review-" + uuid.uuid4().hex[:10]
    processes, containers = [], []
    backend = ThreadingHTTPServer(("127.0.0.1", PORTS["backend"]), StubBackend)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="caddy-review-") as directory:
        directory = Path(directory)
        try:
            env_args = []
            for key, value in {
                "REDIS_HOST": f"127.0.0.1:{PORTS['redis']}",
                "REDIS_URL": f"127.0.0.1:{PORTS['redis']}",
                "UPSTREAM_URL": f"http://127.0.0.1:{PORTS['production']}",
                "UPSTREAM_HOST": f"127.0.0.1:{PORTS['production']}",
                "BACKEND_URL": f"http://127.0.0.1:{PORTS['backend']}",
                "PREPROD_UPSTREAM_URL": f"http://127.0.0.1:{PORTS['preprod']}",
                "PREPROD_UPSTREAM_HOST": f"127.0.0.1:{PORTS['preprod']}",
            }.items():
                env_args.extend(["-e", f"{key}={value}"])
            adapted = run("docker", "run", "--rm", *env_args, "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile:ro",
                          IMAGE, "caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", capture_output=True)
            config = local_config(json.loads(adapted.stdout))
            (directory / "caddy.json").write_text(json.dumps(config))
            containers.append(name + "-redis")
            run("docker", "run", "-d", "--name", containers[-1], "--network", "host", "redis:8-alpine", "redis-server",
                "--bind", "127.0.0.1", "--port", str(PORTS["redis"]), "--save", "", "--appendonly", "no", capture_output=True)
            for label in ("production", "preprod"):
                log = (directory / f"{label}.log").open("w")
                process = subprocess.Popen(["node", str(ROOT / "scripts/stub-upstream.mjs")],
                                           env={**os.environ, "STUB_PORT": str(PORTS[label])}, stdout=log, stderr=log)
                log.close()
                processes.append(process)
                wait_ready(PORTS[label], "/__control/state")
            containers.append(name + "-edge")
            run("docker", "run", "-d", "--name", containers[-1], "--network", "host", "-v",
                f"{directory / 'caddy.json'}:/etc/caddy/test.json:ro", IMAGE, "caddy", "run", "--config", "/etc/caddy/test.json", capture_output=True)
            wait_ready(PORTS["edge"], "/health")
            # Existing branch suite now runs the actual production routes, not a divergent Caddyfile.local.
            # Pre-production is never cached (preprod_checks), so the page/cache suite runs for production only.
            for label, suffix in (("production", "edge.test"),):
                run("node", str(ROOT / "scripts/edge-check.mjs"), env={**os.environ,
                    "EDGE_TEST_HOST_SUFFIX": suffix,
                    "EDGE_URL": f"http://127.0.0.1:{PORTS['edge']}",
                    "EDGE_ADMIN_URL": f"http://127.0.0.1:{PORTS['admin']}",
                    "STUB_URL": f"http://127.0.0.1:{PORTS[label]}"})
            extra_checks()
            preprod_checks()
            www_checks()
            junk_host_checks()
            print("Production edge regression checks passed.", flush=True)
        except Exception:
            if len(containers) > 1:
                subprocess.run(["docker", "logs", "--tail", "35", containers[-1]], check=False)
            raise
        finally:
            backend.shutdown()
            for container in reversed(containers):
                subprocess.run(["docker", "rm", "-f", container], capture_output=True)
            for process in processes:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
