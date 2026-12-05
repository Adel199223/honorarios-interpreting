#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${LEGALPDF_CLOUD_VENV:-${LEGALPDF_HONORARIOS_CLOUD_VENV:-${HOME}/.venv-cloud}}"

if [[ -x "${VENV_DIR}/bin/python" ]]; then
  if ! "${VENV_DIR}/bin/python" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 11) else 1)" 2>/dev/null; then
    rm -rf "${VENV_DIR}"
  fi
fi

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  if command -v uv >/dev/null 2>&1; then
    uv --no-config venv --python 3.11.9 --seed "${VENV_DIR}" || uv --no-config venv --python 3.11 --seed "${VENV_DIR}"
  elif command -v python3.11 >/dev/null 2>&1; then
    python3.11 -m venv "${VENV_DIR}"
  else
    python3 -m venv "${VENV_DIR}"
  fi
fi

if [[ ! -e "${REPO_ROOT}/.venv-cloud" ]]; then
  ln -s "${VENV_DIR}" "${REPO_ROOT}/.venv-cloud" || true
fi

VENV_PY="${VENV_DIR}/bin/python"
HONORARIOS_DEPS=(
  "reportlab==4.5.0"
  "pypdf==6.10.2"
  "fastapi==0.136.1"
  "uvicorn==0.46.0"
  "httpx==0.28.1"
  "pillow==12.2.0"
  "jinja2==3.1.6"
  "python-multipart==0.0.28"
  "openai==2.36.0"
  "tzdata==2026.4"
)

if command -v uv >/dev/null 2>&1; then
  uv --no-config pip install --python "${VENV_PY}" --quiet "${HONORARIOS_DEPS[@]}"
  uv --no-config pip install --python "${VENV_PY}" --quiet --no-deps -e "${REPO_ROOT}"
else
  "${VENV_PY}" -m pip install --quiet --upgrade pip
  "${VENV_PY}" -m pip install --quiet "${HONORARIOS_DEPS[@]}"
  "${VENV_PY}" -m pip install --quiet --no-deps -e "${REPO_ROOT}"
fi

if command -v apt-get >/dev/null 2>&1 && ! command -v pdftoppm >/dev/null 2>&1; then
  if [[ "$(id -u)" -eq 0 ]]; then
    apt-get update -qq >/dev/null 2>&1 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends poppler-utils >/dev/null 2>&1 || true
  elif command -v sudo >/dev/null 2>&1; then
    sudo -n apt-get update -qq >/dev/null 2>&1 && sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends poppler-utils >/dev/null 2>&1 || true
  fi
fi

"${VENV_PY}" -c "
import sys, reportlab, pypdf, fastapi, uvicorn, httpx, PIL, openai, tzdata
import honorarios_app.cloud_cli, scripts.generate_pdf
assert scripts.generate_pdf.CANONICAL_TEMPLATE_VERSION == 'interprete_canonical_v1'
print('Honorarios cloud environment ready:', sys.version.split()[0], honorarios_app.cloud_cli.__name__)
"
