"""Evaluate adjudicated evidence decisions and paired active adjuster review times."""
import argparse
import csv
import json
import math
from statistics import median

LABELS = {"SUPPORTED", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW"}


def decision_metrics(rows):
    if not rows or len({row["claim_id"] for row in rows}) != len(rows):
        raise ValueError("Decision cohort must contain one row per claim")
    confusion = {actual: dict.fromkeys(sorted(LABELS), 0) for actual in sorted(LABELS)}
    for row in rows:
        actual, predicted = row["adjudicated_label"], row["predicted_label"]
        if not row["claim_id"] or actual not in LABELS or predicted not in LABELS:
            raise ValueError("Unknown claim or decision label")
        confusion[actual][predicted] += 1
    actual_totals = {label: sum(counts.values()) for label, counts in confusion.items()}
    actual_supported = actual_totals["SUPPORTED"]
    predicted_supported = sum(counts["SUPPORTED"] for counts in confusion.values())
    correct_supported = confusion["SUPPORTED"]["SUPPORTED"]
    actual_not_supported = len(rows) - actual_supported
    return {
        "claims": len(rows),
        "decision_accuracy": sum(confusion[label][label] for label in LABELS) / len(rows),
        "majority_baseline_accuracy": max(actual_totals.values()) / len(rows),
        "manual_review_rate": sum(counts["MANUAL_REVIEW"] for counts in confusion.values()) / len(rows),
        "supported_precision": correct_supported / predicted_supported if predicted_supported else None,
        "supported_recall": correct_supported / actual_supported if actual_supported else None,
        "false_support_rate": (predicted_supported - correct_supported) / actual_not_supported if actual_not_supported else None,
        "confusion_matrix": confusion,
    }


def time_metrics(rows):
    if not rows or len({row["pair_id"] for row in rows}) != len(rows):
        raise ValueError("Pilot timings must contain one row per matched pair")
    without, with_tool = [], []
    for row in rows:
        baseline = float(row["without_tool_active_seconds"])
        aided = float(row["with_tool_active_seconds"])
        if not row["pair_id"] or not all(math.isfinite(value) and value > 0 for value in (baseline, aided)):
            raise ValueError("Pilot durations must be finite positive active time")
        without.append(baseline)
        with_tool.append(aided)
    baseline_median, aided_median = median(without), median(with_tool)
    return {"pairs": len(rows), "without_tool_median_seconds": baseline_median,
            "with_tool_median_seconds": aided_median, "median_reduction": 1 - aided_median / baseline_median}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--decisions", required=True)
    parser.add_argument("--times")
    args = parser.parse_args()
    with open(args.decisions, newline="") as source:
        report = decision_metrics(list(csv.DictReader(source)))
    if args.times:
        with open(args.times, newline="") as source:
            report["pilot"] = time_metrics(list(csv.DictReader(source)))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
