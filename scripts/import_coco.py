"""Convert a local, grouped COCO export to the detector training manifest."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from PIL import Image

from claimreview.config import load_rules
from scripts.model_data import read_dataset


def box_coordinates(box, width, height):
    if len(box) != 4 or not all(type(value) in {int, float} and math.isfinite(value) for value in box):
        raise ValueError("COCO boxes must contain four finite numbers")
    left, top, box_width, box_height = box
    right, bottom = left + box_width, top + box_height
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise ValueError("A mapped COCO box extends outside its image or has no area")
    return [left, top, right, bottom]


def image_annotations(coco, mapping):
    categories = {row["id"]: row["name"] for row in coco["categories"]}
    unknown_labels = set(mapping) - set(categories.values())
    if unknown_labels:
        raise ValueError(f"Category map contains labels absent from the export: {', '.join(sorted(unknown_labels))}")
    image_ids = {row["id"] for row in coco["images"]}
    if len(image_ids) != len(coco["images"]):
        raise ValueError("COCO image IDs must be unique")
    grouped = defaultdict(list)
    for row in coco["annotations"]:
        image_id, category_id = row["image_id"], row["category_id"]
        if image_id not in image_ids or category_id not in categories:
            raise ValueError("A COCO annotation refers to an unknown image or category")
        damage = mapping.get(categories[category_id])
        if damage:
            if row.get("iscrowd"):
                raise ValueError("Resolve crowd annotations for mapped damage before importing")
            grouped[image_id].append((damage, row["bbox"]))
    return grouped


def convert(coco, images, groups, mapping, source, output):
    if output.exists():
        raise FileExistsError(output)
    filenames = {row["file_name"] for row in coco["images"]}
    if (not filenames or len(filenames) != len(coco["images"]) or filenames != set(groups)
            or any(not isinstance(group, str) or not group.strip() for group in groups.values())):
        raise ValueError("Supply one verified claim or device group for each unique COCO image filename")
    annotations = image_annotations(coco, mapping)
    root = images.resolve(strict=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".coco-import-", dir=output.parent) as temporary:
        staging = Path(temporary) / "dataset"
        (staging / "images").mkdir(parents=True)
        manifest = staging / "photos.jsonl"
        with manifest.open("x", encoding="utf-8") as writable:
            for index, row in enumerate(coco["images"], 1):
                name = row["file_name"]
                photo_path = (root / name).resolve(strict=True)
                if not photo_path.is_relative_to(root) or not photo_path.is_file():
                    raise ValueError(f"Image must stay within the supplied image directory: {name}")
                with Image.open(photo_path) as image:
                    width, height = image.size
                    if (width, height) != (row["width"], row["height"]) or image.getexif().get(274, 1) != 1:
                        raise ValueError(f"Normalize {name} and remap its boxes before importing")
                    extension = {"JPEG": "jpg", "PNG": "png"}.get(image.format)
                    if extension is None or getattr(image, "n_frames", 1) != 1:
                        raise ValueError(f"Use single-image JPEG or PNG inputs: {name}")
                boxes = [{"damage_class": label, "bbox": box_coordinates(box, width, height)}
                         for label, box in annotations[row["id"]]]
                relative = f"images/{index:06d}.{extension}"
                copyfile(photo_path, staging / relative)
                payload = {"claim_id": groups[name], "image": relative, "boxes": boxes,
                           "source": source, "source_image": name}
                writable.write(json.dumps(payload) + "\n")
        read_dataset(manifest)
        staging.rename(output)
    return len(filenames)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--annotations", required=True, type=Path)
    parser.add_argument("--images", required=True, type=Path)
    parser.add_argument("--groups", required=True, type=Path, help="JSON object mapping image filenames to claim or device groups")
    parser.add_argument("--categories", required=True, type=Path, help="JSON object mapping COCO categories to configured damage classes")
    parser.add_argument("--source", required=True, help="Provenance label for this local dataset")
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--rules", default=Path("config/rules.json"), type=Path)
    args = parser.parse_args()
    try:
        mapping = json.loads(args.categories.read_text())
        groups = json.loads(args.groups.read_text())
        classes = load_rules(args.rules)["damage"]
        if (not isinstance(mapping, dict) or not isinstance(groups, dict) or not mapping or not args.source.strip()
                or not all(isinstance(target, str) and target in classes for target in mapping.values())):
            raise ValueError("Use explicit group and damage mappings and a nonempty source label")
        count = convert(json.loads(args.annotations.read_text()), args.images, groups, mapping, args.source, args.output)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"images": count, "source": args.source, "manifest": str(args.output / "photos.jsonl")}))


if __name__ == "__main__":
    main()
