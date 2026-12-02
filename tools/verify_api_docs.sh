#!/usr/bin/env bash
set -eu

for relative in \
  F01_Public_Security/docs/F01前端接口说明.md \
  F02_Public_Security/docs/F02前端接口说明.md \
  F03_Public_Security/docs/F03前端接口说明.md \
  F04_Public_Security/docs/F04前端接口说明.md; do
  printf '%s ' "$relative"
  if [ -s "/opt/Public_Security/$relative" ]; then
    echo OK
  else
    echo MISSING
  fi
done

for scenario in F01 F02 F03; do
  printf 'service %s ' "$scenario"
  systemctl is-active "public-security@${scenario}"
done
