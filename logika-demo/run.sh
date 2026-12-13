#!/usr/bin/env bash
# One Open WebUI run against the instrumented Ollama, driven through one scenario, for `logika test`:
#   logika test "logika-demo/run.sh normal"
# Scenarios: normal | browser | settings_lost (#35607) | system_split (#35149) | files_unread (#33808)
#            | file_leak (fixed in 6d736d3c5) | json_mode (live)
set -euo pipefail

scenario=${1:-normal}
root=$(cd "$(dirname "$0")/.." && pwd)
ollama_root=${LOGIKA_OLLAMA_ROOT:-$root/../ollama}   # the instrumented Ollama, built (logika-labs/ollama-logika)
port=${LOGIKA_DEMO_PORT:-18080}
ollama_port=${LOGIKA_DEMO_OLLAMA_PORT:-11558}
pgvector=${LOGIKA_DEMO_PGVECTOR:-postgresql://owui:owui@127.0.0.1:55432/owui}
logs=${LOGIKA_DEMO_LOGS:-$root/logika-demo}
data=$(mktemp -d)

case $scenario in
  settings_lost | system_split | files_unread | file_leak) export LOGIKA_PLANT=$scenario ;;
  normal | browser | json_mode) ;;
  *) echo "unknown scenario: $scenario" >&2; exit 2 ;;
esac

# Under `logika test` the backend has the capture's placeholder key, and hands it to the page as a browser key.
if [ -n "${OTEL_EXPORTER_OTLP_HEADERS:-}" ]; then
  key=${OTEL_EXPORTER_OTLP_HEADERS#*Bearer}
  export LOGIKA_BROWSER_KEY=${key#%20}
  LOGIKA_BROWSER_KEY=${LOGIKA_BROWSER_KEY# }
fi

# Ollama reads its own ledger; Open WebUI reads the one at this repository's root. In a project holding both
# ledgers, Ollama sends with its own ledger's SDK key (LOGIKA_DEMO_OLLAMA_HEADERS); under `logika test`, with the
# capture's.
OLLAMA_HOST=127.0.0.1:$ollama_port LOGIKA_LEDGER=$ollama_root/logika.json \
  OTEL_EXPORTER_OTLP_HEADERS=${LOGIKA_DEMO_OLLAMA_HEADERS:-${OTEL_EXPORTER_OTLP_HEADERS:-}} \
  "$ollama_root/ollama" serve >"$logs/ollama.log" 2>&1 &
ollama=$!
(
  cd "$root/backend"
  export DATA_DIR=$data OLLAMA_BASE_URL=http://127.0.0.1:$ollama_port ENABLE_OPENAI_API=false
  export USE_SLIM_DOCKER=true VECTOR_DB=pgvector PGVECTOR_DB_URL=$pgvector
  export RAG_EMBEDDING_ENGINE=ollama RAG_EMBEDDING_MODEL=all-minilm DEFAULT_USER_ROLE=user BYPASS_MODEL_ACCESS_CONTROL=true
  export WEBUI_SECRET_KEY=logika-demo OFFLINE_MODE=true ENABLE_VERSION_UPDATE_CHECK=false
  exec "$root/.venv/bin/uvicorn" open_webui.main:app --host 127.0.0.1 --port "$port"
) >"$logs/open-webui.log" 2>&1 &
webui=$!
stop() {
  kill -TERM "$webui" "$ollama" 2>/dev/null || true
  wait "$webui" "$ollama" 2>/dev/null || true
  rm -rf "$data"
}
trap stop EXIT
for _ in $(seq 600); do curl -sf "http://127.0.0.1:$port/health" >/dev/null && break; sleep 0.5; done
curl -sf "http://127.0.0.1:$port/health" >/dev/null || { echo "Open WebUI did not start: $logs/open-webui.log" >&2; exit 1; }

if [ "$scenario" = browser ]; then
  "$root/.venv/bin/python" "$root/logika-demo/browser.py" "http://127.0.0.1:$port"
else
  "$root/.venv/bin/python" "$root/logika-demo/drive.py" "$scenario" "http://127.0.0.1:$port"
fi
