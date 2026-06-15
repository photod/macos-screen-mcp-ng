#!/bin/bash
# Central entry point for macos-screen-mcp: setup / test / lint / run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${MACOS_SCREEN_VENV:-${HOME}/.venvs/macos-screen}"
PY="${VENV}/bin/python"

usage() {
    cat <<'EOF'
Usage: ./run.sh <command>

  setup     Create venv + install package (editable) with dev extras
  test      Run pytest with coverage
  lint      ruff check + format check
  fmt       ruff format (apply)
  types     mypy (strict)
  security  bandit scan
  check     lint + types + test (pre-commit gate)
  run       Launch the stdio MCP server (for manual/inspector debugging)
  config    Print resolved allowlist config path + status
EOF
}

ensure_py() {
    if [[ ! -x "${PY}" ]]; then
        echo "venv missing at ${VENV} — run: ./run.sh setup" >&2
        exit 1
    fi
}

cmd="${1:-}"
case "${cmd}" in
    setup)
        if [[ ! -x "${PY}" ]]; then
            /usr/local/opt/python@3.12/bin/python3.12 -m venv "${VENV}" \
                || python3.12 -m venv "${VENV}"
        fi
        "${PY}" -m pip install --upgrade pip
        "${PY}" -m pip install -e "${ROOT}[dev]"
        ;;
    test)
        ensure_py
        "${PY}" -m pytest "${ROOT}/tests" -v --cov=macos_screen_mcp --cov-report=term-missing
        ;;
    lint)
        ensure_py
        "${PY}" -m ruff check "${ROOT}/src" "${ROOT}/tests"
        ;;
    fmt)
        ensure_py
        "${PY}" -m ruff format "${ROOT}/src" "${ROOT}/tests"
        ;;
    types)
        ensure_py
        cd "${ROOT}" && "${PY}" -m mypy
        ;;
    security)
        ensure_py
        "${PY}" -m bandit -r "${ROOT}/src"
        ;;
    check)
        "${ROOT}/run.sh" lint
        "${ROOT}/run.sh" types
        "${ROOT}/run.sh" test
        ;;
    run)
        ensure_py
        exec "${PY}" -m macos_screen_mcp "${@:2}"
        ;;
    config)
        ensure_py
        "${PY}" - <<'PYEOF'
from macos_screen_mcp.allowlist import Allowlist
al = Allowlist.load()
print("config source :", al.source)
print("capture rules :", len(al.capture))
print("interact rules:", len(al.interact))
PYEOF
        ;;
    *)
        usage
        exit 1
        ;;
esac
