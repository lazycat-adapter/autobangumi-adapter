#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PYTHON_BIN=""
for candidate in python3 python /usr/local/bin/python3 /app/.venv/bin/python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        PYTHON_BIN="$(command -v "$candidate")"
        break
    elif [[ -x "$candidate" ]]; then
        PYTHON_BIN="$candidate"
        break
    fi
done

if [[ -z "$PYTHON_BIN" ]]; then
    echo "[pre-start] ERROR: Python 3 not found for pre-3.3 migration" >&2
    exit 1
fi

"$PYTHON_BIN" "$SCRIPT_DIR/migrate_pre_v33.py"

echo "开始查找配置是否存在"
if [[ -e /app/config/config.json ]]; then
    echo "配置存在，开始修改配置"
    sed -i '/http:/s/.qb.cloud.lazycat.app.autobangumi.lzcapp/qb/g' /app/config/config.json
elif [[ -e /lzcapp/var/config/config.json ]]; then
    echo "配置存在，开始修改配置"
    sed -i '/http:/s/.qb.cloud.lazycat.app.autobangumi.lzcapp/qb/g' /lzcapp/var/config/config.json
fi
