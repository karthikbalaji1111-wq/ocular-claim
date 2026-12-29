import pytest
from PIL import Image

from scripts.import_coco import convert
from scripts.model_data import read_dataset


def fixture(images):
    images.mkdir()
    Image.new("RGB", (40, 32), "black").save(images / "cracked.png")
    Image.new("RGB", (40, 32), "white").save(images / "intact.png")
    return {
        "images": [{"id": 1, "file_name": "cracked.png", "width": 40, "height": 32},
                   {"id": 2, "file_name": "intact.png", "width": 40, "height": 32}],
        "categories": [{"id": 10, "name": "crack"}, {"id": 11, "name": "screen"}],
        "annotations": [{"image_id": 1, "category_id": 10, "bbox": [5, 7, 10, 4]},
                        {"image_id": 2, "category_id": 11, "bbox": [1, 1, 38, 30]}],
    }


def test_import_coco_converts_coordinates_and_preserves_explicit_groups(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    coco = fixture(source)
    groups = {"cracked.png": "case-a", "intact.png": "case-b"}
    assert convert(coco, source, groups, {"crack": "screen_crack"}, "test-source", output) == 2
    first, second = read_dataset(output / "photos.jsonl")
    assert first["claim_id"] == "case-a" and first["source"] == "test-source"
    assert first["boxes"] == [{"damage_class": "screen_crack", "bbox": [5, 7, 15, 11]}]
    assert second["claim_id"] == "case-b" and second["boxes"] == []


def test_invalid_box_or_missing_group_leaves_no_output(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    coco = fixture(source)
    groups = {"cracked.png": "case-a", "intact.png": "case-b"}
    with pytest.raises(ValueError, match="verified claim or device group"):
        convert(coco, source, {"cracked.png": "case-a"}, {"crack": "screen_crack"}, "test-source", output)
    coco["annotations"][0]["bbox"] = [5, 7, 100, 4]
    with pytest.raises(ValueError, match="outside its image"):
        convert(coco, source, groups, {"crack": "screen_crack"}, "test-source", output)
    assert not output.exists()
