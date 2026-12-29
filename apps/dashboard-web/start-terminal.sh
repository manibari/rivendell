#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd -P)"
cd "$DIR/../dashboard-api"
exec .venv/bin/python -m terminal
