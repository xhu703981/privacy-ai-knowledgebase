#!/bin/sh
# The browser only needs the local vault address. The Chutes key is typed by the user.
set -eu
cat > /usr/share/nginx/html/config.json <<EOF
{
  "vaultUrl": "${VAULT_PUBLIC_URL:-http://127.0.0.1:8642}"
}
EOF
exec nginx -g "daemon off;"
