"""Measure a candidate support threshold on the sealed validation partition."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from claimreview.artifacts import sha256_file, validate_manifest
from claimreview.config import Settings, load_rules
from claimreview.evidence import analyze, assess
from claimreview.models import load_models
from scripts.evaluate_workflow import pipeline_claim, sample_rows
from scripts.model_data import source_counts
from scripts.pilot import decision_metrics


def measure(cases, rules, damage, threshold):
    rules["damage"][damage]["support_score"] = threshold
    outcomes = []
    for row, finding in cases:
        revised = assess(rules, row["item_type"], finding["conversation"], finding["photos"], finding["detections"],
                         text_complete=finding["text_extraction_status"] == "available")
        outcomes.append({"claim_id": row["claim_id"], "adjudicated_label": row["adjudicated_label"],
                         "predicted_label": revised["status"]})
    return {"support_score": threshold, **decision_metrics(outcomes)}


def compare_thresholds(cases, rules, damage, false_support_limit):
    operating_point = rules["damage"][damage]
    baseline = operating_point["support_score"]
    scores = {box["confidence"] for _, finding in cases for box in finding["detections"]
              if box["damage_class"] == damage and box["confidence"] > operating_point["uncertain_score"]}
    working_rules = deepcopy(rules)
    results = [measure(cases, working_rules, damage, threshold) for threshold in sorted(scores | {baseline, 1.0})]
    eligible = [point for point in results if point["false_support_rate"] <= false_support_limit
                and point["supported_recall"] > 0]
    candidate = max(eligible, default=None,
                    key=lambda point: (point["supported_recall"], point["decision_accuracy"], point["support_score"]))
    return next(point for point in results if point["support_score"] == baseline), candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--damage", required=True)
    parser.add_argument("--max-false-support-rate", type=float, default=0.0)
    parser.add_argument("--candidate-rules", type=Path, help="Write a new rules file for separate holdout evaluation")
    args = parser.parse_args()
    if not 0 <= args.max_false_support_rate <= 1:
        parser.error("The false support rate must be between 0 and 1")
    settings = Settings()
    if settings.mode != "real":
        parser.error("Use APP_MODE=real with the model bundle being calibrated")
    rules = load_rules(settings.rules_path)
    if args.damage not in rules["damage"]:
        parser.error("The requested damage class is outside the supplied rules")
    settings.check_artifacts()
    validate_manifest(settings, verify_files=True)
    rows = sample_rows(args.manifest, args.split)["validation"]
    positives = sum(row["adjudicated_label"] == "SUPPORTED" for row in rows)
    if not 0 < positives < len(rows):
        parser.error("Validation requires both supported and other adjudicated claims")
    models = load_models(settings, rules)
    cases = []
    for row in rows:
        claim, photos, store = pipeline_claim(row)
        cases.append((row, analyze(claim, photos, store, models, rules, settings)))

    baseline, candidate = compare_thresholds(cases, rules, args.damage, args.max_false_support_rate)
    if candidate and args.candidate_rules:
        output = json.loads(Path(settings.rules_path).read_text())
        output["damage"][args.damage]["support_score"] = candidate["support_score"]
        output["version"] += "-calibration-candidate"
        with args.candidate_rules.open("x") as file:
            json.dump(output, file, indent=2)
            file.write("\n")

    print(json.dumps({"partition": "validation", "damage": args.damage, "claims": len(rows), "supported_claims": positives,
                      "declared_claim_sources": source_counts(rows), "model_bundle": settings.bundle(rules),
                      "claim_manifest_sha256": sha256_file(args.manifest), "split_sha256": sha256_file(args.split),
                      "max_false_support_rate": args.max_false_support_rate,
                      "baseline": baseline, "candidate": candidate}, indent=2))


if __name__ == "__main__":
    main()
