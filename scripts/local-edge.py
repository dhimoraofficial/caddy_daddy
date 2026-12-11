#!/usr/bin/env python3
"""Local test rig for the Dhimora edge (Caddy + Souin cache + Redis). No Fly, no cloud, no TLS issuance.

    python3 scripts/local-edge.py build            # docker build the real Dockerfile -> dhimora-edge-local:latest
    python3 scripts/local-edge.py up               # start Redis + the edge (uses the repo Caddyfile, unmodified routes)
    python3 scripts/local-edge.py status
    python3 scripts/local-edge.py purge 'store:<store-id>'     # PURGE /__cache/souin with Surrogate-Key (private port)
    python3 scripts/local-edge.py warm <host> <path>...         # GET pages through the edge (use right after a purge)
    python3 scripts/local-edge.py logs
    python3 scripts/local-edge.py down

The rig reads the production Caddyfile through `caddy adapt`, then changes only infrastructure (plain HTTP listeners,
no certificate storage, local ports, local admin origin) - the same transformation check-production-edge.py applies.
Run `up` again after editing the Caddyfile (it recreates the edge container; Redis is flushed so the cache starts cold).

Ports (all 127.0.0.1):  edge http 18080 (the "https" site)   plain-http site 18081   private purge 19001
                        admin/Souin API 12019                Redis 16379
Upstream (env overrides):
    LOCAL_UPSTREAM_URL   default http://127.0.0.1:3000            the local Echo (or: node scripts/stub-upstream.mjs)
    LOCAL_UPSTREAM_HOST  default teamconsult.dhimora.localhost:3000   Host header sent to the upstream
    LOCAL_CADDYFILE      default ./Caddyfile (point at another file to compare behaviour)
    EDGE_IMAGE           default dhimora-edge-local:latest (falls back to dhimora-egress-caddy-test:latest)

Try it:  curl -si -H 'Host: teamconsult.dhimora.localhost' http://127.0.0.1:18080/ | grep -i cache-status
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".local-edge"
EDGE, HTTP, PURGE, ADMIN, REDIS = 18080, 18081, 19001, 12019, 16379
C_EDGE, C_REDIS = "dhimora-edge-local", "dhimora-edge-local-redis"
CADDYFILE = Path(os.environ.get("LOCAL_CADDYFILE", ROOT / "Caddyfile")).resolve()  # e.g. a copy of an older Caddyfile
UPSTREAM = os.environ.get("LOCAL_UPSTREAM_URL", "http://127.0.0.1:3000")
UPSTREAM_HOST = os.environ.get("LOCAL_UPSTREAM_HOST", "teamconsult.dhimora.localhost:3000")


def sh(*args, check=True, **kw):
    return subprocess.run(args, check=check, text=True, **kw)


def image():
    if os.environ.get("EDGE_IMAGE"):
        return os.environ["EDGE_IMAGE"]
    for name in ("dhimora-edge-local:latest", "dhimora-egress-caddy-test:latest"):
        if sh("docker", "image", "inspect", name, check=False, capture_output=True).returncode == 0:
            return name
    sys.exit("no edge image: run `python3 scripts/local-edge.py build`")


def build_config(img):
    spec = importlib.util.spec_from_file_location("cpe", ROOT / "scripts" / "check-production-edge.py")
    cpe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cpe)
    cpe.PORTS.update({"edge": EDGE, "http": HTTP, "admin": ADMIN, "purge": PURGE, "redis": REDIS})
    env = {"REDIS_HOST": f"127.0.0.1:{REDIS}", "REDIS_URL": f"127.0.0.1:{REDIS}",
           "UPSTREAM_URL": UPSTREAM, "UPSTREAM_HOST": UPSTREAM_HOST,
           "PREPROD_UPSTREAM_URL": UPSTREAM, "PREPROD_UPSTREAM_HOST": UPSTREAM_HOST}
    args = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    out = sh("docker", "run", "--rm", *args, "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile:ro", img, "caddy", "adapt",
             "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", capture_output=True)
    STATE.mkdir(exist_ok=True)
    (STATE / "caddy.json").write_text(json.dumps(cpe.local_config(json.loads(out.stdout))))


def wait(url, host="x.local"):
    import time
    for _ in range(100):
        try:
            req = urllib.request.Request(url, headers={"Host": host})
            if urllib.request.urlopen(req, timeout=2).status == 200:
                return
        except Exception:
            time.sleep(0.2)
    sys.exit(f"{url} did not become ready; see `logs`")


def up():
    img = image()
    down(quiet=True)
    build_config(img)
    sh("docker", "run", "-d", "--name", C_REDIS, "--network", "host", "redis:8-alpine", "redis-server", "--bind", "127.0.0.1",
       "--port", str(REDIS), "--save", "", "--appendonly", "no", capture_output=True)
    sh("docker", "run", "-d", "--name", C_EDGE, "--network", "host", "-v", f"{STATE / 'caddy.json'}:/etc/caddy/test.json:ro",
       img, "caddy", "run", "--config", "/etc/caddy/test.json", capture_output=True)
    wait(f"http://127.0.0.1:{EDGE}/health")
    print(f"edge up (image {img}): http://127.0.0.1:{EDGE}  purge: 127.0.0.1:{PURGE}  upstream: {UPSTREAM} as Host {UPSTREAM_HOST}")


def down(quiet=False):
    for c in (C_EDGE, C_REDIS):
        sh("docker", "rm", "-f", c, check=False, capture_output=True)
    if not quiet:
        print("stopped")


def purge(tags):
    req = urllib.request.Request(f"http://127.0.0.1:{PURGE}/__cache/souin/", method="PURGE", headers={"Surrogate-Key": tags})
    print(urllib.request.urlopen(req, timeout=5).status)


def warm(host, paths):
    for path in paths:
        req = urllib.request.Request(f"http://127.0.0.1:{EDGE}{path}", headers={"Host": host})
        with urllib.request.urlopen(req, timeout=30) as r:
            print(path, r.status, r.headers.get("Cache-Status", "")[:60])


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "build":
        sh("docker", "build", "-t", "dhimora-edge-local:latest", str(ROOT))
    elif cmd == "up":
        up()
    elif cmd == "down":
        down()
    elif cmd == "status":
        sh("docker", "ps", "--filter", "name=dhimora-edge-local", "--format", "{{.Names}} {{.Status}}")
    elif cmd == "logs":
        sh("docker", "logs", "--tail", "60", C_EDGE)
    elif cmd == "purge" and len(sys.argv) > 2:
        purge(sys.argv[2])
    elif cmd == "warm" and len(sys.argv) > 3:
        warm(sys.argv[2], sys.argv[3:])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
