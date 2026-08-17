#!/usr/bin/env bash
# Оркестратор D&D-пайплайна. Обёртка над pipeline.py с активацией venv.
#
# Использование:
#   ./scripts/pipeline.sh 27_06_26
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"

if [ -d "$REPO_ROOT/.venv" ]; then
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.venv/bin/activate"
fi

exec python "$SCRIPT_DIR/pipeline.py" "$@"
