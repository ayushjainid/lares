#!/bin/zsh
# Try Lares end to end with your REAL local model (Ollama) on FAKE data.
# The data is a synthetic copy in ~/lares-demo/data (or the folder you pass), separate from both the
# repo's test fixtures and your real data folder; edit it freely. Ctrl-C stops everything.
#   scripts/demo-up.sh                 # create the demo data on first run, then start
#   scripts/demo-up.sh --reset         # throw the demo data away and start fresh
set -u
cd "$(dirname "$0")/.." || exit 1
DEMO="$HOME/lares-demo"
if [[ "${1:-}" == "--reset" ]]; then rm -rf "$DEMO"; fi
export LARES_DATA_DIR="$DEMO/data"
export LARES_SECRET_BACKEND=env
export LARES_SECRET_APPROVAL_TOTP_SECRET=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP  # demo-only code seed
export LARES_SECRET_PAPERLESS_API_TOKEN=dev-paperless-token
export LARES_SECRET_READWISE_API_TOKEN=dev-readwise-token
export LARES_TODAY="${LARES_TODAY:-2026-12-13}"   # the fake data ends on this day
MODEL="${LARES_DEMO_MODEL:-lares-qwen}"

if ! curl -s -m 3 http://127.0.0.1:11434/api/tags | grep -q "\"$MODEL"; then
  echo "Ollama isn't running on this Mac, or has no model named $MODEL (see docs/SETUP.md section 3)." >&2
  exit 1
fi
busy=()
for port in 8797 8796 8711 8710 8701 8702 8703 8704 8705 8707 5001; do  # guard:allow (port numbers)
  lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1 && busy+=$port
done
if (( ${#busy} )); then
  echo "Ports already in use: ${busy[*]}. Stop what's running there first (e.g. 'lares services uninstall')." >&2
  exit 1
fi

if [[ ! -f "$LARES_DATA_DIR/config.toml" ]]; then
  uv run --quiet lares dev gen-fixtures --out "$DEMO" --force || exit 1
  # Point the copy at the real local model and the manual split flow.
  uv run --quiet python - "$LARES_DATA_DIR/config.toml" "$MODEL" <<'PY'
import re, sys
p, model = sys.argv[1], sys.argv[2]
s = open(p).read()
s = re.sub(r'(?m)^mode = "api".*$', 'mode = "manual"', s)
s = re.sub(r'(?m)^ollama_url = "http://127.0.0.1:11435"', 'ollama_url = "http://127.0.0.1:11434"', s)
s = s.replace("[chat]\n", f'[chat]\ndefault_model = "{model}"\n', 1)
open(p, "w").write(s)
PY
  for who in "Alex Tran" "Sam Rivera"; do uv run --quiet lares splits add-friend "$who" >/dev/null; done
  echo "Demo data created in $LARES_DATA_DIR"
fi
export LARES_SECRET_VAULT_AGE_IDENTITY="$(cat "$LARES_DATA_DIR/documents/dev-identity.txt")"

trap 'kill 0' INT TERM EXIT
uv run --quiet lares dev fake-paperless >/dev/null 2>&1 &
uv run --quiet lares dev fake-readwise >/dev/null 2>&1 &
uv run --quiet lares broker serve &
uv run --quiet lares chat serve &
uv run --quiet lares mcp memory --http 127.0.0.1:8707 >/dev/null 2>&1 &
uv run --quiet lares mcp finance --http 127.0.0.1:8701 >/dev/null 2>&1 &
uv run --quiet lares mcp splitwise --http 127.0.0.1:8702 >/dev/null 2>&1 &
uv run --quiet lares mcp health --http 127.0.0.1:8703 >/dev/null 2>&1 &
uv run --quiet lares mcp documents --http 127.0.0.1:8704 >/dev/null 2>&1 &
uv run --quiet lares mcp lifestyle --http 127.0.0.1:8705 >/dev/null 2>&1 &
uv run --quiet fava -H 127.0.0.1 -p 5001 "$LARES_DATA_DIR/finance/main.beancount" >/dev/null 2>&1 &
sleep 5
uv run --quiet lares readwise sync >/dev/null 2>&1 || true
uv run --quiet lares report weekly >/dev/null 2>&1 || true
cat <<MSG

  Lares demo on FAKE data, answered by your local model ($MODEL)
  Today page   http://127.0.0.1:8710
  Chat         http://127.0.0.1:8711
  Finance      http://127.0.0.1:8710/finance
  Fava         http://127.0.0.1:5001
  Demo data    $LARES_DATA_DIR   (edit freely; --reset starts over)
  Demo approval code: uv run python -c "import pyotp;print(pyotp.TOTP('$LARES_SECRET_APPROVAL_TOTP_SECRET').now())"

  Ctrl-C stops everything.
MSG
wait
