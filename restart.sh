#!/bin/sh
set -eu

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
exec python3 -IB "$SCRIPT_DIR/service/manage.py" restart "$SCRIPT_DIR"
