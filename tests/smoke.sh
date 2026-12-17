#!/usr/bin/env bash
# Smoke-test the built images (the ones compose.yaml names) as a user would run them.
#   ./tests/smoke.sh            app only
#   ./tests/smoke.sh --browser  app + browser
# Needs Docker Compose; build first with: docker compose --profile browser build
set -euo pipefail
cd "$(dirname "$0")/.."

dc=(docker compose -p penny-smoke -f compose.yaml -f tests/smoke.compose.yaml)
[[ ${1-} == --browser ]] && dc+=(--profile browser)

cleanup() {
  status=$?
  if ((status)); then "${dc[@]}" ps -a; "${dc[@]}" logs; fi
  "${dc[@]}" down -v
  exit $status
}
trap cleanup EXIT

# --wait blocks until every container's HEALTHCHECK passes (the app's /healthz queries the database).
"${dc[@]}" up -d --no-build --wait --wait-timeout 240

code=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/)
[[ $code == 401 ]] || { echo "FAIL: / without a password gave $code, expected 401"; exit 1; }

# The product list reads the tables, so this also proves the migrations ran.
curl -fsS -u x:smoke http://localhost:8080/ | grep -q 'Penny Raccoon' || { echo "FAIL: product list"; exit 1; }
echo "ok: app"

if [[ ${1-} == --browser ]]; then
  # The app asks the browser to load one of the app's own pages: real Firefox, compose network, no internet.
  # By IP: Firefox's HTTPS-First upgrades http://app:8000 to https, but leaves private addresses alone.
  "${dc[@]}" exec -T app python -c '
import json, socket, urllib.request
ip = socket.gethostbyname("app")
url = f"http://{ip}:8000/healthz"
r = json.load(urllib.request.urlopen(f"http://browser:3000/fetch?url={url}", timeout=90))
assert r["status"] == 200, r
'
  echo "ok: browser"
fi
