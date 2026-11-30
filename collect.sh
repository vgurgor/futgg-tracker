#!/bin/sh
# Bir toplama turu çalıştırır. Sürekli mod için: ./collect.sh --loop   Log: data/collect.log
cd "$(dirname "$0")" || exit 1
export PYTHONIOENCODING=utf-8
exec "${PYTHON:-python3}" collect.py "$@"
