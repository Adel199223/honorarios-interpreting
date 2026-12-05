#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${LEGALPDF_HONORARIOS_CLOUD_VENV:-${REPO_ROOT}/.venv-cloud}"

choose_python() {
  for candidate in python3.11 python3 python; do
    if command -v "${candidate}" >/dev/null 2>&1; then
      if "${candidate}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
        command -v "${candidate}"
        return 0
      fi
    fi
  done
  return 1
}

PYTHON_BIN="$(choose_python || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
  echo "ERROR: Python >=3.11 is required for LegalPDF Honorários cloud setup." >&2
  exit 1
fi

if [[ ! -d "${VENV_DIR}" ]]; then
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

VENV_PY="${VENV_DIR}/bin/python"
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "${VENV_PY}" --quiet -e "${REPO_ROOT}"
else
  "${VENV_PY}" -m pip install --quiet --upgrade pip
  "${VENV_PY}" -m pip install --quiet -e "${REPO_ROOT}"
fi

if command -v apt-get >/dev/null 2>&1 && ! command -v pdftoppm >/dev/null 2>&1; then
  if [[ "$(id -u)" -eq 0 ]]; then
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq poppler-utils >/dev/null || true
  elif command -v sudo >/dev/null 2>&1; then
    sudo -n apt-get update -qq >/dev/null 2>&1 && sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y -qq poppler-utils >/dev/null 2>&1 || true
  fi
fi

"${VENV_PY}" -c "
import reportlab, pypdf, fastapi, uvicorn, httpx, PIL, openai, tzdata
import honorarios_app.cloud_cli, scripts.generate_pdf
assert scripts.generate_pdf.CANONICAL_TEMPLATE_VERSION == 'interprete_canonical_v1'
print('Honorarios cloud environment ready:', honorarios_app.cloud_cli.__name__)
"
