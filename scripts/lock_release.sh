#!/bin/sh
set -eu

# Resolve the production linux/amd64 image inputs. Existing approved locks should be reused on rebuild.
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT HUP INT TERM
sed -nE 's/^(torch|torchvision)==([0-9.]+)$/\1==\2+cpu/p' requirements-ml.txt > "$scratch/cpu.txt"
test "$(wc -l < "$scratch/cpu.txt" | tr -d '[:space:]')" -eq 2
platform=x86_64-unknown-linux-gnu
uv pip compile requirements.txt --python-version 3.11 --python-platform "$platform" \
    --generate-hashes --only-binary :all: --no-header -o "$scratch/runtime.txt"
uv pip compile requirements-ml.txt --constraint "$scratch/runtime.txt" --constraint "$scratch/cpu.txt" \
    --python-version 3.11 --python-platform "$platform" --extra-index-url https://download.pytorch.org/whl/cpu \
    --generate-hashes --only-binary :all: --no-header -o "$scratch/worker.txt"
mkdir "$scratch/web"
cp web/package.json "$scratch/web/package.json"
if [ -f web/package-lock.json ]; then
    cp web/package-lock.json "$scratch/web/package-lock.json"
fi
npm --prefix "$scratch/web" install --package-lock-only --ignore-scripts --no-audit --no-fund
cp "$scratch/runtime.txt" requirements-runtime.lock.txt
cp "$scratch/worker.txt" requirements-worker.lock.txt
cp "$scratch/web/package-lock.json" web/package-lock.json
