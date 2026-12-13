#!/usr/bin/env bash
# Deploy the Symlink Data API MCP server to the VPS. Runs entirely as the
# unprivileged `symlink` user — the one-time root work is provision_root.sh.
#
# Three rules this exists to enforce, each learned the hard way on this box:
#   - the venv is built ON THE VPS with the VPS python. A macOS-built venv rsynced
#     over caused a 3-minute zonewatch outage.
#   - after any restart, prove the service came back before walking away.
#   - prove /mcp, not just /healthz. The streamable-HTTP transport answers 421 to a
#     Host header it does not like, and /healthz is a plain route that never sees
#     that check — so a loopback 200 on /healthz can sit next to a server that
#     refuses every real tool call.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(dirname "$HERE")"
VPS="${VPS_HOST:-178.104.191.79}"
KEY="${VPS_KEY:-$PROJECT/../../.secrets/vps-deploy-key}"
SSH="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
REMOTE=symlink@$VPS
DEST=/home/symlink/mcp
PORT=8063
HOSTNAME_PUBLIC=mcp.symlink.online
# Twelve data tools plus request_api_key, the tool that hands out a free key.
# tests/test_discovery.py reads this same line, so the number a deploy refuses to
# finish without and the number the suite demands cannot drift apart.
EXPECTED_TOOLS=13

[ -f "$KEY" ] || { echo "!! deploy key not found at $KEY"; exit 1; }

echo "==> rsync app/ and deploy/ (never the venv, data or secrets)"
$SSH "$REMOTE" "mkdir -p $DEST/secrets"
rsync -az --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude '.git' \
  --exclude 'data' --exclude 'secrets' --exclude 'tests' --exclude '.pytest_cache' \
  -e "ssh -i $KEY -o IdentitiesOnly=yes" \
  "$PROJECT/app/" "$REMOTE:$DEST/app/"
# provision_root.sh copies the unit from $DEST/deploy/, so deploy/ has to be on the
# box. Without it the operator's very next step fails on a missing file.
rsync -az --delete -e "ssh -i $KEY -o IdentitiesOnly=yes" \
  "$PROJECT/deploy/" "$REMOTE:$DEST/deploy/"
# server.json is the manifest the discovery routes build the server card from —
# app/discovery.py reads it at request time — so it has to be on the box. Without it
# /.well-known/mcp/server-card.json answers 503 while /mcp carries on perfectly, which
# is precisely the half-broken state a /healthz check would never notice.
[ -f "$PROJECT/server.json" ] || { echo "!! $PROJECT/server.json is missing; the discovery routes need it"; exit 1; }
rsync -az -e "ssh -i $KEY -o IdentitiesOnly=yes" \
  "$PROJECT/server.json" "$REMOTE:$DEST/server.json"

echo "==> venv (built on the VPS, with its own python)"
rsync -az -e "ssh -i $KEY -o IdentitiesOnly=yes" \
  "$PROJECT/requirements.txt" "$REMOTE:$DEST/requirements.txt"
if ! $SSH "$REMOTE" "test -x $DEST/.venv/bin/uvicorn"; then
  echo "    creating .venv on the VPS"
  $SSH "$REMOTE" "cd $DEST && python3 -m venv .venv && .venv/bin/pip install --quiet --upgrade pip"
fi
# Always install, not only when the venv is missing: a requirements.txt bump against
# an existing venv is exactly the change a create-only check would silently skip.
$SSH "$REMOTE" "cd $DEST && .venv/bin/pip install --quiet -r requirements.txt"

echo "==> an empty env file, so the unit's EnvironmentFile always resolves"
$SSH "$REMOTE" "test -f $DEST/secrets/mcp.env || printf '# put SYMLINK_ALLOWED_HOSTS / SYMLINK_UPSTREAM overrides here\n' > $DEST/secrets/mcp.env"

echo "==> restart and prove it came back"
# "Is the unit installed?" must not be asked with `systemctl cat`. provision_root.sh
# installs /etc/systemd/system/mcp.service as root-owned 0600, so `cat` fails for the
# unprivileged `symlink` user even while the unit is loaded and running — and this
# branch then pkills whatever holds the port. On Dec 12 2026 that misread meant every
# deploy killed the live mcp.service and smoke-tested a manual instance instead;
# systemd's Restart=always brought it back within 2s, which is the only reason the
# outage was invisible. LoadState is the question actually being asked, and it needs
# no read access to the unit file.
if [ "$($SSH "$REMOTE" "systemctl show mcp -p LoadState --value 2>/dev/null")" != "loaded" ]; then
  # The unit is installed by provision_root.sh, which needs root, so on a fresh box
  # it is not there yet. Prove what CAN be proved without root — that the venv
  # built on this box actually starts the app and answers — and say plainly that
  # provisioning is still pending, rather than failing or pretending.
  echo "    mcp.service is not installed yet (that is provision_root.sh, as root)."
  echo "    smoke-testing the VPS-built venv directly instead:"
  # Two rules learned the hard way, both about this smoke test:
  #   - `;` before nohup, not `&&`. `cd X && nohup cmd &` backgrounds the whole list,
  #     so $! is the subshell; killing that orphans uvicorn holding the port, which
  #     then makes the operator's `systemctl start` fail with address-in-use. An
  #     orphan from the first version of this script had to be killed by hand.
  #   - the port-clearing pkill must be its OWN ssh call. In one command line, the
  #     bracket trick on the pattern is not enough: the same line also contains the
  #     literal `uvicorn app.main:app ...` from the nohup, which the pattern matches,
  #     so pkill kills its own shell and ssh dies with 255 and no output at all.
  # Never take over a port something already owns. This branch exists for a box where
  # the unit has never been installed, so a bound port means that assumption is wrong
  # and the pkill below would evict a live service to smoke-test a copy of it.
  if $SSH "$REMOTE" "ss -ltn 2>/dev/null | grep -q ':$PORT '"; then
    echo "!! mcp.service is not loaded, but port $PORT is already bound."
    echo "   Refusing to kill whatever owns it. Find it first:"
    $SSH "$REMOTE" "ss -ltnp 2>/dev/null | grep ':$PORT '" || true
    exit 1
  fi
  $SSH "$REMOTE" "pkill -f 'uvicorn app[.]main:app --host 127.0.0.1 --port $PORT' 2>/dev/null; sleep 1; true"
  SMOKE=$($SSH "$REMOTE" "cd $DEST; nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port $PORT --proxy-headers >/tmp/mcp-smoke.log 2>&1 & echo \$! >/tmp/mcp-smoke.pid; sleep 6; curl -s -o /dev/null -w '%{http_code}\\n' http://127.0.0.1:$PORT/healthz; curl -s -m 20 -X POST http://127.0.0.1:$PORT/mcp -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H 'Host: $HOSTNAME_PUBLIC' -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}' | .venv/bin/python -c 'import json,sys; print(len(json.load(sys.stdin)[\"result\"][\"tools\"]))'; kill \$(cat /tmp/mcp-smoke.pid) 2>/dev/null; sleep 2; ss -ltn 2>/dev/null | grep -q \":$PORT \" && echo ORPHAN || echo CLEAN; rm -f /tmp/mcp-smoke.pid /tmp/mcp-smoke.log")
  CODE=$(printf '%s\n' "$SMOKE" | sed -n '1p')
  COUNT=$(printf '%s\n' "$SMOKE" | sed -n '2p')
  TAIL=$(printf '%s\n' "$SMOKE" | tail -1)
  echo "    loopback /healthz (manual run): $CODE"
  echo "    tools advertised (public Host header): $COUNT"
  echo "    smoke process cleanup: $TAIL"
  [ "$COUNT" = "$EXPECTED_TOOLS" ] || { echo "!! expected $EXPECTED_TOOLS tools, got $COUNT"; exit 1; }
  if [ "$CODE" != "200" ]; then
    echo "!! the VPS venv cannot serve the app. Last lines:"
    $SSH "$REMOTE" "tail -30 /tmp/mcp-smoke.log" || true
    $SSH "$REMOTE" "rm -f /tmp/mcp-smoke.log" || true
    exit 1
  fi
  $SSH "$REMOTE" "rm -f /tmp/mcp-smoke.log" 2>/dev/null || true
  [ "$TAIL" = "CLEAN" ] || echo "!! a smoke process survived on port $PORT — kill it by hand before installing the unit"
  echo "==> app and VPS-built venv are in place and working."
  echo "    STILL TO DO, as root: deploy/provision_root.sh (unit + Caddy block),"
  echo "    then the Cloudflare A record — once, proxied, only after the Caddy block."
  exit 0
fi

# No sudo on this box covers `systemctl restart mcp`, so fall back to killing
# MainPID: the process runs as symlink, so symlink may signal it, and
# Restart=always brings it straight back.
# MainPID is 0 when the unit is not running, and `kill 0` means "signal this whole
# process group" — it would take the ssh session down and hide the real reason the
# unit is not up. Only kill a PID that exists.
$SSH "$REMOTE" 'systemctl restart mcp 2>/dev/null || { PID=$(systemctl show mcp -p MainPID --value); if [ -n "$PID" ] && [ "$PID" != 0 ]; then kill "$PID"; fi; }' || true
sleep 3
STATE=$($SSH "$REMOTE" "systemctl is-active mcp || true")
echo "    mcp.service: $STATE"
if [ "$STATE" != "active" ]; then
  echo "!! not active — last log lines:"
  $SSH "$REMOTE" "journalctl -u mcp -n 30 --no-pager || true"
  exit 1
fi

CODE=$($SSH "$REMOTE" "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:$PORT/healthz")
echo "    loopback /healthz: $CODE"
[ "$CODE" = "200" ] || { echo "!! app is not answering on $PORT"; $SSH "$REMOTE" "journalctl -u mcp -n 30 --no-pager || true"; exit 1; }

echo "==> prove /mcp answers a real MCP request, with the public Host header"
MCP_PROBE=$($SSH "$REMOTE" "curl -s -m 20 -o - -w '\n%{http_code}' -X POST http://127.0.0.1:$PORT/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'Host: $HOSTNAME_PUBLIC' \
  -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}'")
MCP_CODE=$(printf '%s\n' "$MCP_PROBE" | tail -1)
echo "    POST /mcp tools/list (Host: $HOSTNAME_PUBLIC): $MCP_CODE"
if [ "$MCP_CODE" != "200" ]; then
  echo "!! /mcp refused a request carrying the public Host header — a 421 here means"
  echo "   DNS rebinding protection is on with the wrong allow list. /healthz passing"
  echo "   does NOT mean the server works. See the SECURITY block in app/main.py."
  $SSH "$REMOTE" "journalctl -u mcp -n 30 --no-pager || true"
  exit 1
fi
# Counted on the VPS, where the body already is, so no portability games with
# BSD head on the laptop this runs from.
# $DEST/.venv, not .venv: this remote command has no `cd`, unlike the smoke test's,
# so a relative path looked for a venv in symlink's home directory and the whole step
# died with "No such file or directory" — hidden until Dec 12 2026, because the
# LoadState bug above meant this branch was never reached on a provisioned box.
COUNT=$($SSH "$REMOTE" "curl -s -m 20 -X POST http://127.0.0.1:$PORT/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'Host: $HOSTNAME_PUBLIC' \
  -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}' \
  | $DEST/.venv/bin/python -c 'import json,sys; print(len(json.load(sys.stdin)[\"result\"][\"tools\"]))'")
echo "    tools advertised: $COUNT"
# The one number this script measures that means anything about the app's shape, so
# compare it: a tool whose signature pydantic rejects fails to register while
# /healthz and /mcp both still answer 200.
[ "$COUNT" = "$EXPECTED_TOOLS" ] || { echo "!! expected $EXPECTED_TOOLS tools, got $COUNT"; exit 1; }
echo "==> deployed"
