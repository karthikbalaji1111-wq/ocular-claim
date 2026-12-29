"""Create generated laptop evidence for offline model and workflow development."""

import argparse
import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from claimreview.config import load_rules
from claimreview.evidence import assess
from claimreview.models import explanation_prompt, extraction_prompt


SIZE = (480, 336)
SCENARIOS = {
    "crack": ("SUPPORTED", ("device_overview", "screen_closeup")),
    "intact": ("MANUAL_REVIEW", ("device_overview", "screen_closeup")),
    "missing_closeup": ("MORE_EVIDENCE_REQUIRED", ("device_overview",)),
    "unrecognized_view": ("MORE_EVIDENCE_REQUIRED", ("device_overview", "unknown")),
    "unsupported_water": ("MANUAL_REVIEW", ("device_overview", "screen_closeup")),
    "no_reported_damage": ("MANUAL_REVIEW", ("device_overview", "screen_closeup")),
}
CRACK_REPORTS = {
    "train": ("The laptop screen cracked after it slipped off the desk.",
              "My laptop display has a crack across the glass after a fall.",
              "I dropped the laptop and the screen shattered."),
    "validation": ("The laptop fell out of my bag and the display is now cracked.",),
    "test": ("My laptop hit the floor and now there is a long crack in the display.",),
}
WATER_REPORTS = {
    "train": ("Liquid spilled onto the laptop and the keyboard stopped responding.",
              "I spilled water on the laptop. The screen no longer turns on."),
    "validation": ("I spilled a drink across my laptop and it stopped working.",),
    "test": ("My laptop stopped working after I knocked a glass of water over it.",),
}
NEGATED_REPORTS = {
    "train": ("There are no cracks in my laptop screen.", "The glass on my laptop did not crack."),
    "validation": ("I checked my laptop display and it is intact.",),
    "test": ("The screen on my laptop has no fractures or visible damage.",),
}


def crack_mask(rng, bounds):
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    center = (rng.randint(left + width // 4, right - width // 4),
              rng.randint(top + height // 4, bottom - height // 4))
    mask = Image.new("L", SIZE)
    draw = ImageDraw.Draw(mask)
    angle = rng.uniform(0, math.tau)
    for _ in range(rng.randint(4, 7)):
        points = [center]
        angle += rng.uniform(0.65, 1.25)
        for _ in range(rng.randint(3, 6)):
            distance = rng.randint(10, 30)
            bearing = angle + rng.uniform(-0.40, 0.40)
            x, y = points[-1]
            points.append((min(right - 5, max(left + 5, round(x + distance * math.cos(bearing)))),
                           min(bottom - 5, max(top + 5, round(y + distance * math.sin(bearing))))))
        draw.line(points, fill=255, width=rng.randint(1, 3))
    return mask


def render_photo(rng, view, bezel, screen, damaged):
    texture = Image.frombytes("L", (240, 168), rng.randbytes(240 * 168)).resize(SIZE, Image.Resampling.BILINEAR)
    image = ImageOps.colorize(texture, (54, 45, 41), (171, 158, 147))
    draw = ImageDraw.Draw(image)
    if view == "unknown":
        draw.ellipse((112, 55, 340, 268), fill=(192, 189, 182), outline=(68, 62, 60), width=3)
        draw.rounded_rectangle((182, 112, 272, 196), radius=16, fill=(120, 127, 135))
        return image, []

    if view == "device_overview":
        bounds = (rng.randint(65, 95), rng.randint(33, 52), rng.randint(377, 415), rng.randint(201, 230))
    else:
        bounds = (rng.randint(15, 40), rng.randint(14, 40), rng.randint(437, 463), rng.randint(292, 320))
    left, top, right, bottom = bounds
    draw.rounded_rectangle((left - 8, top - 8, right + 8, bottom + 8), radius=12, fill=bezel)
    glass = Image.new("RGB", (right - left + 1, bottom - top + 1), screen)
    reflection = ImageDraw.Draw(glass)
    for offset in range(-160, glass.width, 31):
        tint = 15 + rng.randint(0, 25)
        highlight = tuple(min(255, channel + tint) for channel in screen)
        reflection.line((offset, 0, offset + 130, glass.height - 1), fill=highlight, width=8)
    image.paste(glass, (left, top))
    if view == "device_overview":
        draw.polygon(((left - 9, bottom + 3), (right + 9, bottom + 3),
                      (right + 28, bottom + 81), (left - 28, bottom + 81)), fill=bezel)
        for y in range(bottom + 16, bottom + 56, 11):
            for x in range(left + 7, right - 10, 19):
                draw.rectangle((x, y, x + 14, y + 7), fill=(48, 49, 51))
        return image, []

    # Choose the annotation from the actual rendered pixels, with exclusive right and bottom bounds.
    if damaged:
        mask = crack_mask(rng, bounds)
        image.paste((218, 221, 222), mask=mask)
        return image, [{"damage_class": "screen_crack", "bbox": list(mask.getbbox())}]
    return image, []


def conversation_example(rng, group, scenario):
    if scenario == "unsupported_water":
        reports, damage, cause = WATER_REPORTS, "unsupported_damage", "spill"
    elif scenario == "no_reported_damage":
        reports, damage, cause = NEGATED_REPORTS, None, None
    else:
        reports, damage, cause = CRACK_REPORTS, "screen_crack", "drop"
    return {"id": "m-01", "role": "claimant", "text": rng.choice(reports[group])}, {
        "item": "laptop", "damage": damage, "cause": cause,
    }


def generate(output, seed, train_per_scenario, holdout_per_scenario):
    if min(train_per_scenario, holdout_per_scenario) < 1:
        raise ValueError("Each split needs at least one example per scenario")
    output.mkdir(parents=True, exist_ok=False)
    (output / "images").mkdir()
    rng = random.Random(seed)
    counts = {"train": train_per_scenario, "validation": holdout_per_scenario, "test": holdout_per_scenario}
    rules = load_rules(Path(__file__).resolve().parents[1] / "config/rules.json")
    classes = sorted(rules["damage"])
    split = {}
    index = 0
    with (output / "photos.jsonl").open("x", encoding="utf-8") as detector, \
            (output / "workflow.jsonl").open("x", encoding="utf-8") as workflow, \
            (output / "text_examples.jsonl").open("x", encoding="utf-8") as text_examples:
        for group, count in counts.items():
            schedule = list(SCENARIOS) * count
            rng.shuffle(schedule)
            split[group] = []
            for scenario in schedule:
                index += 1
                claim_id = f"SYN-{index:05d}"
                split[group].append(claim_id)
                label, views = SCENARIOS[scenario]
                bezel = tuple(rng.randint(55, 90) for _ in range(3))
                screen = (rng.randint(0, 95), rng.randint(20, 125), rng.randint(42, 145))
                photos, observations, detections = [], [], []
                for view in views:
                    filename = f"images/{claim_id}-{view}.png"
                    image, boxes = render_photo(rng, view, bezel, screen, damaged=scenario == "crack")
                    image.save(output / filename, format="PNG")
                    photo = {"image": filename, "view": view, "source": "synthetic"}
                    detector.write(json.dumps({**photo, "claim_id": claim_id, "boxes": boxes}) + "\n")
                    photo_id = "p-" + view
                    photos.append({**photo, "id": photo_id, "media_type": "image/png"})
                    observations.append({"photo_id": photo_id, "view": view, "usable": view != "unknown"})
                    detections.extend({**box, "photo_id": photo_id, "confidence": 1.0} for box in boxes)
                message, target = conversation_example(rng, group, scenario)
                assessment = assess(rules, "laptop", {**target, "message_ids": [message["id"]]}, observations, detections)
                if assessment["status"] != label:
                    raise ValueError(f"Synthetic scenario {scenario} does not match the configured evidence rules")
                workflow.write(json.dumps({"claim_id": claim_id, "source": "synthetic", "scenario": scenario,
                                           "item_type": "laptop", "photos": photos, "adjudicated_label": label,
                                           "messages": [message]}) + "\n")
                example = {"claim_id": claim_id, "source": "synthetic"}
                text_examples.write(json.dumps({**example, "task": "extract", "prompt": extraction_prompt(message["text"], classes),
                                                "target": target}) + "\n")
                text_examples.write(json.dumps({**example, "task": "explain", "prompt": explanation_prompt(assessment["reasons"]),
                                                "target": assessment["reasons"][0]}) + "\n")
    (output / "split.json").write_text(json.dumps(split, indent=2) + "\n", encoding="utf-8")
    (output / "provenance.json").write_text(json.dumps({"schema_version": 2, "source": "synthetic", "seed": seed,
                                                       "claims_per_scenario_by_split": counts, "image_size": SIZE},
                                                      indent=2) + "\n", encoding="utf-8")
    return split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--seed", type=int, default=1042)
    parser.add_argument("--train-per-scenario", type=int, default=12)
    parser.add_argument("--holdout-per-scenario", type=int, default=3)
    args = parser.parse_args()
    try:
        split = generate(args.output, args.seed, args.train_per_scenario, args.holdout_per_scenario)
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))
    print(json.dumps({"source": "synthetic", "claims": {group: len(ids) for group, ids in split.items()}}))


if __name__ == "__main__":
    main()
