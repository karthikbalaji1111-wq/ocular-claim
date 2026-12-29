import json
from pathlib import Path

import pytest
from PIL import Image

from scripts.evaluate_workflow import pipeline_claim, sample_rows
from scripts.model_data import partition, read_dataset, source_counts
from scripts.synthetic_dataset import SCENARIOS, generate
from scripts.text_model import read_examples


def test_generated_dataset_reuses_one_balanced_claim_split(tmp_path):
    output = tmp_path / "synthetic"
    split = generate(output, seed=1042, train_per_scenario=1, holdout_per_scenario=1)
    detector = partition(read_dataset(output / "photos.jsonl"), split)
    workflow = sample_rows(output / "workflow.jsonl", output / "split.json")
    transcripts = [{case["messages"][0]["text"] for case in cases} for cases in workflow.values()]
    assert len(set.union(*transcripts)) == sum(map(len, transcripts))

    for group, cases in workflow.items():
        assert {case["scenario"] for case in cases} == set(SCENARIOS)
        assert {case["claim_id"] for case in cases} == set(split[group])
        assert source_counts(cases) == {"synthetic": len(cases)}
        assert {photo["view"] for photo in detector[group]} == {"device_overview", "screen_closeup", "unknown"}
        positives = [photo for photo in detector[group] if photo["boxes"]]
        assert len(positives) == 1 and positives[0]["view"] == "screen_closeup"
        positive = positives[0]
        with Image.open(output / positive["image"]) as image:
            left, top, right, bottom = positive["boxes"][0]["bbox"]
            assert 0 <= left < right <= image.width
            assert 0 <= top < bottom <= image.height

        for case in cases:
            assert case["source"] == "synthetic"
            assert case["adjudicated_label"] == SCENARIOS[case["scenario"]][0]
            _, photos, objects = pipeline_claim(case)
            assert len(photos) == len(objects) == len(case["photos"])

    examples = [json.loads(line) for line in (output / "text_examples.jsonl").read_text().splitlines()]
    assert len(examples) == 2 * sum(map(len, split.values()))
    text_splits = read_examples(output / "text_examples.jsonl", output / "split.json")
    for group, rows in text_splits.items():
        assert {row["claim_id"] for row in rows} == set(split[group])
    assert {row["target"]["damage"] for row in examples if row["task"] == "extract"} == {
        "screen_crack", "unsupported_damage", None,
    }
    assert all(row["target"]["message_ids"] == ["m-01"] for row in examples if row["task"] == "explain")


def test_generation_is_repeatable_and_preserves_existing_outputs(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for destination in (first, second):
        generate(destination, seed=1042, train_per_scenario=1, holdout_per_scenario=1)
    file_names = {path.relative_to(first) for path in first.rglob("*") if path.is_file()}
    assert Path("provenance.json") in file_names
    for name in file_names:
        assert (first / name).read_bytes() == (second / name).read_bytes()
    with pytest.raises(FileExistsError):
        generate(first, seed=1042, train_per_scenario=1, holdout_per_scenario=1)
