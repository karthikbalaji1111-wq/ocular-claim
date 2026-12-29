"""Run the real evidence pipeline on a sealed claim-level holdout."""
import argparse
import base64
import json
from collections import Counter
from pathlib import Path
from statistics import median
from time import monotonic

from claimreview.artifacts import sha256_file, validate_manifest
from claimreview.config import Settings, load_rules
from claimreview.evidence import analyze
from claimreview.models import load_models
from claimreview.schema import ClaimInput, Photo
from claimreview.storage import MAX_IMAGE_BYTES, prepare_photo
from scripts.model_data import partition, source_counts
from scripts.pilot import LABELS, decision_metrics


def sample_rows(manifest, split):
    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    identifiers = {row["claim_id"] for row in rows}
    if len(identifiers) != len(rows) or not identifiers or any(not key for key in identifiers):
        raise ValueError("Provide one labeled workflow record for every claim ID")
    parts = partition(rows, json.loads(split.read_text()))
    root = manifest.parent.resolve()
    fingerprints = {}
    for name, entries in parts.items():
        for row in entries:
            if row["adjudicated_label"] not in LABELS:
                raise ValueError("Every claim must contain an adjudicated evidence status")
            if len(row["photos"]) > 24:
                raise ValueError("A claim exceeds the cumulative workflow photo limit")
            for photo in row["photos"]:
                path = (root / photo["image"]).resolve(strict=True)
                if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
                    raise ValueError("A photo lies outside the approved dataset or exceeds the upload limit")
                checksum = sha256_file(path)
                if fingerprints.setdefault(checksum, name) != name:
                    raise ValueError("Duplicate source image bytes appear across evaluation splits")
                photo["resolved_path"] = path
    return parts


def pipeline_claim(row):
    base = ClaimInput.model_validate({"external_claim_id": "EVALUATION", "item_type": row["item_type"],
                                    "messages": row["messages"]})
    claim = {"item": base.item_type, "messages": [message.model_dump() for message in base.messages],
             "history_flags": []}
    photos, objects = [], {}
    for annotation in row["photos"]:
        photo = Photo.model_validate({
            "id": annotation["id"], "view": annotation["view"], "media_type": annotation["media_type"],
            "content_base64": base64.b64encode(annotation["resolved_path"].read_bytes()).decode("ascii"),
        })
        if photo.id in objects:
            raise ValueError("Duplicate photo IDs within one evaluation claim")
        objects[photo.id] = prepare_photo(photo)[0]
        photos.append({"storage_key": photo.id, "submitted_view": photo.view, "upload_id": photo.id})
    return claim, photos, objects


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", required=True, type=Path)
    parser.add_argument("--partition", choices=["test", "validation"], default="test")
    args = parser.parse_args()
    settings = Settings()
    if settings.mode != "real":
        parser.error("Use APP_MODE=real and approved local artifacts for this evaluation")
    settings.check_artifacts()
    rules = load_rules(settings.rules_path)
    validate_manifest(settings, verify_files=True)
    rows = sample_rows(args.manifest, args.split)[args.partition]
    artifacts = load_models(settings, rules)
    counters, records, latencies = Counter(), [], []
    for row in rows:
        claim, photos, store = pipeline_claim(row)
        started = monotonic()
        finding = analyze(claim, photos, store, artifacts, rules, settings)
        latencies.append(monotonic() - started)
        records.append({"claim_id": row["claim_id"], "adjudicated_label": row["adjudicated_label"],
                        "predicted_label": finding["status"]})
        counters["validated_explanation"] += finding["explanation_status"] == "validated"
        counters["available_text"] += finding["text_extraction_status"] == "available"
        counters["evidence_gaps"] += bool(finding["missing_views"])
    report = {
        **decision_metrics(records), "mode": "real", "partition": args.partition, "bundle": settings.bundle(rules),
        "declared_claim_sources": source_counts(rows),
        "claim_manifest_sha256": sha256_file(args.manifest), "split_sha256": sha256_file(args.split),
        "median_analysis_seconds": median(latencies),
        "validated_explanation_rate": counters["validated_explanation"] / len(rows),
        "text_extraction_available_rate": counters["available_text"] / len(rows),
        "claim_evidence_gap_rate": counters["evidence_gaps"] / len(rows),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
