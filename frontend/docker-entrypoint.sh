#!/bin/sh
# Write the browser-visible service URLs. Key seeds and model keys never enter this file.
set -eu
cat > /usr/share/nginx/html/config.json <<EOF
{
  "routerUrl": "${ROUTER_PUBLIC_URL:-http://127.0.0.1:8640}",
  "teeUrl": "${TEE_PUBLIC_URL:-http://127.0.0.1:8641}",
  "vaultUrl": "${VAULT_PUBLIC_URL:-http://127.0.0.1:8642}",
  "demoApiKey": "${DEMO_API_KEY:-sk-demo-blind-router}"
}
EOF
exec nginx -g "daemon off;"
