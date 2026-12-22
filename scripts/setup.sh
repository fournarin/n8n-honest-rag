#!/usr/bin/env bash
# Puts the Gemini key into n8n as a credential, imports both workflows,
# publishes them and loads the sample documents. Safe to run again.
#
#   GEMINI_API_KEY=... bash scripts/setup.sh        (or put the key in .env)
#
# COMPOSE overrides the compose command, e.g. for CI:
#   COMPOSE="docker compose -f docker-compose.yml -f docker-compose.ci.yml"
set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE=${COMPOSE:-docker compose}
N8N_URL=${N8N_URL:-http://localhost:5678}

if [[ -f .env ]]; then set -a; source .env; set +a; fi
: "${GEMINI_API_KEY:?Set GEMINI_API_KEY in .env (free key: https://aistudio.google.com/apikey)}"
GEMINI_HOST=${GEMINI_HOST:-https://generativelanguage.googleapis.com}

wait_healthy() {
  for _ in $(seq 1 60); do
    curl -fsS "$N8N_URL/healthz" >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "n8n did not come up at $N8N_URL" >&2
  exit 1
}

echo "Starting n8n"
$COMPOSE up -d --wait
wait_healthy

echo "Adding the Gemini credential"
# Piped in, so the key never lands in a file on this machine. The id matches the
# one the workflows reference, so the nodes find it without any clicking.
python3 -c 'import json,os; print(json.dumps([{"id": "gemini-api", "name": "Gemini API", "type": "googlePalmApi",
  "data": {"host": os.environ["GEMINI_HOST"], "apiKey": os.environ["GEMINI_API_KEY"]}}]))' \
  | GEMINI_HOST="$GEMINI_HOST" $COMPOSE exec -T n8n sh -c 'cat > /tmp/cred.json && n8n import:credentials --input=/tmp/cred.json; status=$?; rm -f /tmp/cred.json; exit $status'

echo "Importing and publishing the workflows"
$COMPOSE exec -T n8n n8n import:workflow --separate --input=/workflows
$COMPOSE exec -T n8n n8n publish:workflow --id=honestRagAsk0001
$COMPOSE exec -T n8n n8n publish:workflow --id=naiveRagBaseline1

# Webhooks are registered when n8n starts, so a restart puts the published ones live.
$COMPOSE restart n8n
wait_healthy

echo "Loading the sample documents"
# The published webhooks take a few seconds to register after the restart.
for _ in $(seq 1 30); do
  if curl -fsS -X POST "$N8N_URL/webhook/honest-rag/ingest" 2>/dev/null; then echo; break; fi
  sleep 2
done
echo "Ready. Try:"
echo "  curl -s -X POST $N8N_URL/webhook/honest-rag/ask -H 'Content-Type: application/json' -d '{\"question\": \"How many sick days do I get?\"}'"
