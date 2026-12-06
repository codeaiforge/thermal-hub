#!/usr/bin/env bash
# Builds ./wheelhouse with wheels of every runtime dependency for each Python 3.10–3.14 found on
# PATH, so packages install offline. Pure-Python sdists (docopt, crcmod) are built into wheels.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf wheelhouse && mkdir -p wheelhouse
found=0
for v in 3.10 3.11 3.12 3.13 3.14; do
  py="$(command -v "python$v" || true)"
  [ -n "$py" ] || continue
  "$py" -m pip --version >/dev/null 2>&1 || { echo "skip python$v (no pip)"; continue; }
  echo "==> python$v"
  "$py" -m pip wheel -q --disable-pip-version-check -w wheelhouse -r requirements.txt
  found=$((found + 1))
done
[ "$found" -gt 0 ] || { echo "no Python 3.10–3.14 interpreter with pip found"; exit 1; }
find wheelhouse -name "*.whl" -printf "%f\n" | sort
