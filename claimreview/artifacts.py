import hashlib
import json
from pathlib import Path


def sha256_file(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def inventory(root, manifest):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Model artifact symlinks are unsupported")
        if path.is_file() and path != manifest:
            result[path.relative_to(root).as_posix()] = sha256_file(path)
    if not result:
        raise ValueError("Model artifact directory is empty")
    return result


def validate_manifest(config, verify_files=False):
    manifest = Path(config.model_manifest).resolve(strict=True)
    root = manifest.parent
    if sha256_file(manifest) != config.model_manifest_sha256:
        raise ValueError("Model manifest digest does not match deployment configuration")
    paths = [Path(value).resolve(strict=True) for value in (config.detector, config.view_model, config.transformer)]
    if any(not path.is_relative_to(root) for path in paths):
        raise ValueError("Model path lies outside the approved artifact directory")
    if verify_files:
        catalog = json.loads(manifest.read_text())
        if catalog != {"schema_version": 1, "files": inventory(root, manifest)}:
            raise ValueError("Model artifacts differ from the approved manifest")


def write_manifest(root):
    root = root.resolve(strict=True)
    path = root / "manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "files": inventory(root, path)}, sort_keys=True, indent=2) + "\n")
    return sha256_file(path)
