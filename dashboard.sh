#!/bin/sh
# Dashboard'u başlatır: http://127.0.0.1:8765
# Sunucuda dışarıdan erişim: FUTGG_PASSWORD=... ./dashboard.sh --host 0.0.0.0
cd "$(dirname "$0")" || exit 1
export PYTHONIOENCODING=utf-8
exec "${PYTHON:-python3}" server.py "$@"
