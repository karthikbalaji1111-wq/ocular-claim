import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path


def source_counts(rows):
    sources = [row.get("source", "unspecified") for row in rows]
    if any(not isinstance(source, str) or not source.strip() for source in sources):
        raise ValueError("Dataset source must be a nonempty string")
    return dict(sorted(Counter(sources).items()))


def read_dataset(manifest):
    manifest = Path(manifest)
    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    if not rows:
        raise ValueError("Empty dataset")
    seen_images = set()
    group_for_digest = {}
    for row in rows:
        group, filename = row["claim_id"], row["image"]
        if not group or not filename or filename in seen_images or not isinstance(row["boxes"], list):
            raise ValueError("Expected one row of annotations per image and a nonempty claim ID")
        seen_images.add(filename)
        checksum = hashlib.sha256((manifest.parent / filename).read_bytes()).hexdigest()
        previous = group_for_digest.setdefault(checksum, group)
        if previous != group:
            raise ValueError("Identical image bytes appear across claims. Deduplicate before splitting.")
        for annotation in row["boxes"]:
            box = annotation["bbox"]
            if (not annotation["damage_class"] or len(box) != 4 or
                    not all(isinstance(value, (int, float)) and math.isfinite(value) for value in box) or
                    not (0 <= box[0] < box[2] and 0 <= box[1] < box[3])):
                raise ValueError("Invalid annotation")
    return rows


def make_split(rows, seed):
    claims = sorted({row["claim_id"] for row in rows})
    if len(claims) < 3:
        raise ValueError("Need at least three separate claims")
    random.Random(seed).shuffle(claims)
    holdout = max(1, int(0.15 * len(claims)))
    return {"test": claims[:holdout], "validation": claims[holdout : 2 * holdout],
            "train": claims[2 * holdout :]}


def partition(rows, split):
    if set(split) != {"train", "validation", "test"} or not all(split.values()):
        raise ValueError("All three data splits are required")
    mapping = {}
    for group, claims in split.items():
        for claim in claims:
            if claim in mapping:
                raise ValueError("A claim appears in more than one split")
            mapping[claim] = group
    if set(mapping) != {row["claim_id"] for row in rows}:
        raise ValueError("Split does not match dataset manifest")
    groups = defaultdict(list)
    for row in rows:
        groups[mapping[row["claim_id"]]].append(row)
    return groups
