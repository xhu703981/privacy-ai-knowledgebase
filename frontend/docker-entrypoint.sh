#!/bin/sh
# 运行时写入浏览器可见的服务地址。密钥种子和模型密钥不会进这个文件。
set -eu
cat > /usr/share/nginx/html/config.json <<EOF
{
  "routerUrl": "${ROUTER_PUBLIC_URL:-http://127.0.0.1:8640}",
  "teeUrl": "${TEE_PUBLIC_URL:-http://127.0.0.1:8641}",
  "demoApiKey": "${DEMO_API_KEY:-sk-demo-blind-router}"
}
EOF
exec nginx -g "daemon off;"
