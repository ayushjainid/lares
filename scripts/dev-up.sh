#!/bin/zsh
# Start every Lares service against the SYNTHETIC fixtures (never your real data).
# Ctrl-C stops all of them.
set -u
cd "$(dirname "$0")/.." || exit 1
export LARES_DATA_DIR="$PWD/fixtures/data"
export LARES_SECRET_BACKEND=env
export LARES_SECRET_SPLITWISE_API_KEY=dev-fake-key
export LARES_SECRET_APPROVAL_TOTP_SECRET=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP
export LARES_SECRET_PAPERLESS_API_TOKEN=dev-paperless-token
export LARES_SECRET_READWISE_API_TOKEN=dev-readwise-token
export LARES_TODAY=2026-12-13

busy=()
for port in 8799 8797 8796 11435 8711 8710 8701 8702 8703 8704 8705 8707 5001; do  # guard:allow (port numbers)
  lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1 && busy+=$port
done
if (( ${#busy} )); then
  echo "Ports already in use: ${busy[*]}. Stop whatever is running there first (lsof -nP -iTCP:<port>)." >&2
  exit 1
fi

[[ -f fixtures/data/health/health.db && -f fixtures/data/documents/dev-identity.txt ]] || \
  uv run --quiet lares dev gen-fixtures --force
export LARES_SECRET_VAULT_AGE_IDENTITY="$(cat fixtures/data/documents/dev-identity.txt)"

trap 'kill 0' INT TERM EXIT
uv run --quiet lares dev fake-splitwise &
uv run --quiet lares dev fake-paperless >/dev/null 2>&1 &
uv run --quiet lares dev fake-readwise >/dev/null 2>&1 &
uv run --quiet lares dev fake-ollama >/dev/null 2>&1 &
uv run --quiet lares broker serve &
uv run --quiet lares chat serve &
uv run --quiet lares mcp memory --http 127.0.0.1:8707 >/dev/null 2>&1 &
uv run --quiet lares mcp finance --http 127.0.0.1:8701 >/dev/null 2>&1 &
uv run --quiet lares mcp splitwise --http 127.0.0.1:8702 >/dev/null 2>&1 &
uv run --quiet lares mcp health --http 127.0.0.1:8703 >/dev/null 2>&1 &
uv run --quiet lares mcp documents --http 127.0.0.1:8704 >/dev/null 2>&1 &
uv run --quiet lares mcp lifestyle --http 127.0.0.1:8705 >/dev/null 2>&1 &
uv run --quiet fava -H 127.0.0.1 -p 5001 fixtures/data/finance/main.beancount &
sleep 4
uv run --quiet lares broker sync-friends
uv run --quiet lares readwise sync || true
uv run --quiet lares report weekly
cat <<MSG

  Fava                 http://127.0.0.1:5001
  Approvals + reports  http://127.0.0.1:8710
  Lares chat          http://127.0.0.1:8711  (fake model; no real LLM)
  Finance MCP          http://127.0.0.1:8701/mcp
  Splitwise MCP        http://127.0.0.1:8702/mcp
  Health MCP           http://127.0.0.1:8703/mcp
  Documents MCP        http://127.0.0.1:8704/mcp
  Lifestyle MCP        http://127.0.0.1:8705/mcp
  Weekly check-in      http://127.0.0.1:8710/checkin
  Fake Splitwise log   http://127.0.0.1:8799/_dev/expenses
  Fake Paperless       http://127.0.0.1:8797/api/documents/
  Fake Readwise        http://127.0.0.1:8796/api/v2/export/ (token dev-readwise-token)
  Approval code        uv run python -c "import pyotp;print(pyotp.TOTP('$LARES_SECRET_APPROVAL_TOTP_SECRET').now())"

  Ctrl-C stops everything. Reset the fake data with: scripts/dev-reset.sh
MSG
wait
