#!/usr/bin/env bash
set -eu
root="$(cd -- "$(dirname -- "$0")" && pwd)"
exec python3 -IB "$root/tools/stage.py" start
