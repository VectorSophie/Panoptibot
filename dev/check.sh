#!/usr/bin/env bash
# Everything a change must pass: tests, compile, entry-point imports, package build, doc links, privacy.
# Usage: dev/check.sh   (from anywhere; exits non-zero on the first failure)
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== tests";        uv run python -m unittest discover -s tests
echo "== compile";      uv run python -m compileall -q panoptibot scripts
echo "== entry points"
uv run python - <<'PY'
import importlib, tomllib
scripts = tomllib.load(open("pyproject.toml", "rb"))["project"]["scripts"]
for name, target in scripts.items():
    module, func = target.split(":")
    getattr(importlib.import_module(module), func)
    print(f"ok {name} -> {target}")
PY
echo "== build"
out="$(mktemp -d)"; trap 'rm -rf "$out"' EXIT
uv build -q -o "$out"
if tar tzf "$out"/*.tar.gz | grep -E '/(\.claude|\.env|logs|models|catboost_info)(/|$)'; then
  echo "sdist contains local state"; exit 1
fi
echo "ok $(ls "$out" | tr '\n' ' ')"
echo "== links";        python3 dev/check-links.py
echo "== privacy";      python3 dev/privacy_check.py --tree
