#!/usr/bin/env bash
# ONE-TIME root provisioning for mcp.symlink.online. The deploy user on this box
# has no root (sudoers covers `systemctl restart symlink-store` and nothing else),
# so this file exists to be run by whoever does. It is the same three root actions
# zonewatch and unsent needed, nothing more.
#
# Order matters. Run deploy/deploy.sh FIRST — it puts the app, the venv and the env
# file in place as the unprivileged user. Then run this as root. Then, and only
# then, create the DNS record.
#
# About that last step: do NOT create the Cloudflare A record before the Caddy block
# below exists, and create it exactly ONCE, proxied. Recreating a proxied name
# causes a multi-hour NXDOMAIN tombstone (the zonewatch lesson, LOG cycle 209).
# This script deliberately does not touch DNS — that is done from the Mac with the
# Cloudflare token in .secrets/cloudflare.env, against zone
# 40c097028bf6563262e534feebd78af3, one time only.
set -euo pipefail

DEST=/home/symlink/mcp

# 1. systemd unit
cp "$DEST/deploy/mcp.service" /etc/systemd/system/mcp.service
systemctl daemon-reload
systemctl enable --now mcp
systemctl --no-pager --full status mcp | head -8

# 2. Caddy site block — back up, append, validate, reload (never restart)
BAK=/etc/caddy/Caddyfile.bak-$(date +%Y-%m-%d-%H%M)-pre-mcp
cp -a /etc/caddy/Caddyfile "$BAK"
echo "backed up Caddyfile to $BAK"

cat >> /etc/caddy/Caddyfile <<'CADDY'

mcp.symlink.online {
	encode gzip
	reverse_proxy 127.0.0.1:8063
}
CADDY

runuser -u caddy -- caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl reload caddy
systemctl is-active caddy

# 3. Prove it, loopback, before anyone points a name at it.
sleep 2
systemctl is-active mcp
curl -s -o /dev/null -w 'loopback /healthz: %{http_code}\n' http://127.0.0.1:8063/healthz
curl -s -o /dev/null -w 'loopback /mcp (public Host): %{http_code}\n' \
  -X POST http://127.0.0.1:8063/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'Host: mcp.symlink.online' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

echo
echo "Now create the DNS record from the Mac — one proxied A record for"
echo "mcp.symlink.online, created exactly once. Caddy will fetch the certificate"
echo "by itself the moment the name resolves."
