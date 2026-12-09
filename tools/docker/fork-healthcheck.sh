#!/bin/sh
# Health check of the fork image: GET /v1/models answers 200 once the model is loaded. The key is sent when one is set
# (API_KEY as the container was started, or STRATA_API_KEY). Exit 1 while the server is still downloading, packing or
# loading: Docker shows "starting" during the start period, "unhealthy" after it.
port="${PORT:-8080}"
key="${API_KEY:-${STRATA_API_KEY:-}}"
if [ -n "$key" ]; then
  exec curl -fsS --max-time 6 -H "Authorization: Bearer $key" "http://127.0.0.1:$port/v1/models" >/dev/null 2>&1
fi
exec curl -fsS --max-time 6 "http://127.0.0.1:$port/v1/models" >/dev/null 2>&1
