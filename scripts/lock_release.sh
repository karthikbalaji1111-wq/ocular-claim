#!/bin/sh
set -eu

# Resolve the production linux/amd64 image inputs. Existing approved locks should be reused on rebuild.
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT HUP INT TERM
platform=x86_64-unknown-linux-gnu
uv pip compile requirements.txt --python-version 3.11 --python-platform "$platform" \
    --generate-hashes --only-binary :all: --no-header --quiet -o "$scratch/runtime.txt"

# Restrict the CPU registry to the two PyTorch packages. Keep every transitive dependency on PyPI.
{
    printf '%s\n' '[project]' 'name = "claimreview-worker-release"' 'version = "0.0.0"' \
        'requires-python = "==3.11.*"' 'dependencies = ['
    awk '/^[[:alnum:]]/ {
        dependency = $0
        if (dependency ~ /^(torch|torchvision)==/) dependency = dependency "+cpu"
        printf "    \"%s\",\n", dependency
    }' requirements-ml.txt
    cat <<'TOML'
]

[tool.uv.sources]
torch = {index = "pytorch-cpu"}
torchvision = {index = "pytorch-cpu"}

[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true
TOML
} > "$scratch/pyproject.toml"
(
    cd "$scratch"
    uv pip compile pyproject.toml --constraint runtime.txt --python-version 3.11 --python-platform "$platform" \
        --generate-hashes --only-binary :all: --no-header --quiet -o worker-resolved.txt
)
# Keep the source restrictions in the pip-compatible lock by naming each approved wheel URL.
sed -E 's~^(torch|torchvision)==([0-9.]+)\+cpu~\1 @ https://download-r2.pytorch.org/whl/cpu/\1-\2%2Bcpu-cp311-cp311-manylinux_2_28_x86_64.whl~' \
    "$scratch/worker-resolved.txt" > "$scratch/worker.txt"
test "$(sed -nE '/^(torch|torchvision) @ /p' "$scratch/worker.txt" | wc -l | tr -d '[:space:]')" -eq 2
mkdir "$scratch/web"
cp web/package.json "$scratch/web/package.json"
if [ -f web/package-lock.json ]; then
    cp web/package-lock.json "$scratch/web/package-lock.json"
fi
(
    cd "$scratch/web"
    npm install --package-lock-only --ignore-scripts --no-audit --no-fund
)
cp "$scratch/runtime.txt" requirements-runtime.lock.txt
cp "$scratch/worker.txt" requirements-worker.lock.txt
cp "$scratch/web/package-lock.json" web/package-lock.json
