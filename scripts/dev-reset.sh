#!/bin/zsh
# Put the synthetic fixtures back to their committed state and drop runtime state.
cd "$(dirname "$0")/.." || exit 1
uv run --quiet lares dev gen-fixtures --force
rm -rf fixtures/data/broker fixtures/data/audit fixtures/data/reports fixtures/data/logs fixtures/data/.backup-staging
echo "Fixtures reset."
