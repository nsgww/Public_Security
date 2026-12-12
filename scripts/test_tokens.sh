#!/bin/bash
for tok in demo-duty-token demo-admin-token demo-config-token demo-traffic-token; do
  code=$(curl -s -o /tmp/resp.json -w "%{http_code}" -H "X-Token: ${tok}" "http://127.0.0.1:18102/api/events?limit=1")
  echo "token=${tok} http=${code} body=$(head -c 120 /tmp/resp.json)"
done
echo "--- auth.py on board ---"
grep -n "invalid_token\|_role_by_token" /opt/Public_Security/F02_Public_Security/src/k3edge/platform/auth.py | head -5
echo "--- tokens in loaded site.yaml ---"
grep -n -A6 "^tokens:" /opt/Public_Security/F02_Public_Security/config/site.yaml
