#!/usr/bin/env bash
# Checks a built Caddy edge image against the production contract.
#   (a) caddy version is v2.11.9
#   (b) the five plugin modules are present at their pinned versions
#   (c) the image's /etc/caddy/Caddyfile validates with dummy env values
#   (d) the adapted config binds the admin API to 127.0.0.1:2019 and has no debug logging
#   (e) the repo Dockerfile pins every --with plugin and every base image
# Usage: scripts/vps-config-check.sh <image-tag>
set -euo pipefail

IMAGE="${1:?usage: $0 <image-tag>}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCKERFILE="$ROOT/Dockerfile"
CADDY_VERSION="v2.11.9"
# list-modules prints Caddy module IDs, not Go paths: "<module ID>|<pinned version>|<Go module>".
MODULES=(
  "http.handlers.cache|v0.17.0|github.com/caddyserver/cache-handler"
  "storages.cache.badger|v0.0.23|github.com/darkweak/storages/badger/caddy"
  "storages.cache.redis|v0.0.23|github.com/darkweak/storages/redis/caddy"
  "caddy.storage.redis|v1.9.0|github.com/pberkel/caddy-storage-redis"
  "http.handlers.rate_limit|v0.1.0|github.com/mholt/caddy-ratelimit"
)
REDIS_CONTAINER="dhimora-vps-check-redis-$$"
declare -A DUMMY_ENV=(
  [REDIS_URL]="redis://valkey:6379"
  [REDIS_HOST]="127.0.0.1:6379"
  [REDIS_PASSWORD]="dummy"
  [ASK_ENDPOINT]="http://backend:2000/v2/store/lookup"
  [UPSTREAM_URL]="http://echo:3000"
  [UPSTREAM_HOST]="echo"
  [PREPROD_UPSTREAM_URL]="https://dhimora-echo-ecommerce-test.fly.dev"
  [PREPROD_UPSTREAM_HOST]="dhimora-echo-ecommerce-test.fly.dev"
)

failures=0
pass() { echo "PASS $*"; }
fail() { echo "FAIL $*"; failures=$((failures + 1)); }

check_version() {
  local out
  if ! out="$(docker run --rm --entrypoint caddy "$IMAGE" version)"; then
    fail "(a) caddy version did not run"
    return 0
  fi
  if [[ "${out%% *}" == "$CADDY_VERSION" ]]; then
    pass "(a) caddy version: $out"
  else
    fail "(a) caddy version: want $CADDY_VERSION, got: $out"
  fi
}

check_modules() {
  local listing expected id want gomod got bad=0
  if ! listing="$(docker run --rm --entrypoint caddy "$IMAGE" list-modules --versions)"; then
    fail "(b) caddy list-modules --versions did not run"
    return 0
  fi
  for expected in "${MODULES[@]}"; do
    IFS='|' read -r id want gomod <<<"$expected"
    got="$(awk -v id="$id" '$1 == id { print $2 }' <<<"$listing")"
    if [[ "$got" != "$want" ]]; then
      fail "(b) $gomod ($id): want $want, got '${got:-not listed}'"
      bad=1
    fi
  done
  if [[ $bad -eq 0 ]]; then
    pass "(b) ${#MODULES[@]} plugin modules at pinned versions"
  fi
}

check_config() {
  local names name out json listen
  local -a env_args=()
  if ! names="$(docker run --rm --entrypoint cat "$IMAGE" /etc/caddy/Caddyfile \
      | grep -oE '\{\$[A-Za-z_][A-Za-z0-9_]*' | sed 's/^{\$//' | sort -u)"; then
    fail "(c) could not read env placeholders from /etc/caddy/Caddyfile in the image"
    return 0
  fi
  for name in $names; do
    env_args+=(-e "$name=${DUMMY_ENV[$name]:-dummy}")
  done

  # validate provisions the redis storage module, which dials REDIS_HOST. Run validate in the network namespace
  # of a throwaway loopback Redis (no published ports) so 127.0.0.1:6379 answers.
  local redis_pw="${DUMMY_ENV[REDIS_PASSWORD]}" ready=0
  if ! docker run -d --name "$REDIS_CONTAINER" redis:8-alpine redis-server --requirepass "$redis_pw" \
      --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/dev/null; then
    fail "(c) could not start the throwaway Redis that validate needs"
    return 0
  fi
  for _ in $(seq 1 50); do
    if [[ "$(docker exec "$REDIS_CONTAINER" redis-cli -a "$redis_pw" --no-auth-warning ping 2>/dev/null || true)" == PONG ]]; then
      ready=1
      break
    fi
    sleep 0.2
  done
  if [[ $ready -eq 0 ]]; then
    fail "(c) throwaway Redis did not become ready"
    return 0
  fi

  if out="$(docker run --rm --network "container:$REDIS_CONTAINER" --entrypoint caddy "${env_args[@]}" "$IMAGE" \
      validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1)"; then
    pass "(c) caddy validate passes with dummy values for $(( ${#env_args[@]} / 2 )) env placeholders"
  else
    fail "(c) caddy validate failed: $out"
  fi

  if ! json="$(docker run --rm --entrypoint caddy "${env_args[@]}" "$IMAGE" \
      adapt --config /etc/caddy/Caddyfile --adapter caddyfile)"; then
    fail "(d) caddy adapt failed"
    return 0
  fi
  listen="$(jq -r '.admin.listen // empty' <<<"$json" 2>/dev/null || true)"
  if [[ "$listen" == "127.0.0.1:2019" ]]; then
    pass "(d) admin.listen is 127.0.0.1:2019"
  else
    fail "(d) admin.listen: want 127.0.0.1:2019, got '${listen:-unset}'"
  fi
  if grep -Eqi '"level"[[:space:]]*:[[:space:]]*"debug"' <<<"$json"; then
    fail "(d) adapted config enables debug logging"
  else
    pass "(d) no debug logging in adapted config"
  fi
}

check_dockerfile() {
  local tok line n_with=0 n_from=0 bad=0
  while IFS= read -r tok; do
    n_with=$((n_with + 1))
    if [[ ! "$tok" =~ ^[^@[:space:]]+@v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      fail "(e) unpinned --with in Dockerfile: $tok"
      bad=1
    fi
  done < <(grep -oE -- '--with[[:space:]]+[^[:space:]]+' "$DOCKERFILE" | awk '{ print $2 }')
  while IFS= read -r line; do
    n_from=$((n_from + 1))
    if [[ ! "$line" =~ ^FROM[[:space:]]+caddy:2\.11\.9-[A-Za-z0-9.-]+([[:space:]]+AS[[:space:]]+[A-Za-z0-9_-]+)?[[:space:]]*$ ]]; then
      fail "(e) floating or unpinned base image in Dockerfile: $line"
      bad=1
    fi
  done < <(sed -n 's/^[[:space:]]*//;/^FROM[[:space:]]/p' "$DOCKERFILE")
  if [[ $n_with -eq 0 || $n_from -eq 0 ]]; then
    fail "(e) Dockerfile has $n_with --with and $n_from FROM lines; expected both"
    return 0
  fi
  if [[ $bad -eq 0 ]]; then
    pass "(e) Dockerfile: $n_with --with plugins pinned, $n_from FROM lines on caddy:2.11.9"
  fi
}

main() {
  if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "FAIL image '$IMAGE' not found locally; build it first"
    exit 1
  fi
  trap 'docker rm -f "$REDIS_CONTAINER" >/dev/null 2>&1 || true' EXIT
  check_version
  check_modules
  check_config
  check_dockerfile
  if [[ $failures -gt 0 ]]; then
    echo "RESULT: $failures check(s) failed for $IMAGE"
    exit 1
  fi
  echo "RESULT: all checks passed for $IMAGE"
}

main
