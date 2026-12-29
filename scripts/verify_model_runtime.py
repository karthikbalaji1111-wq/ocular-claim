"""Run real Torch and Transformers adapters against disposable, randomly initialized artifacts."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from claimreview.artifacts import validate_manifest, write_manifest
from claimreview.config import Settings, load_rules
from claimreview.models import load_models


def write_fixtures(root, rules):
    import torch
    from tokenizers import Tokenizer, models, pre_tokenizers
    from torchvision.models.detection import fasterrcnn_resnet50_fpn_v2
    from transformers import (PreTrainedTokenizerFast, T5Config, T5ForConditionalGeneration,
                              ViTConfig, ViTForImageClassification, ViTImageProcessor)

    torch.manual_seed(1042)
    torch.set_num_threads(2)
    classes = sorted(rules["damage"])
    detector = fasterrcnn_resnet50_fpn_v2(weights=None, weights_backbone=None, num_classes=len(classes) + 1)
    torch.save({"classes": classes, "state_dict": detector.state_dict(),
                "input_resize": {"min_size": 128, "max_size": 256}}, root / "detector.pt")
    del detector

    labels = [*rules["views"], "unknown"]
    view = ViTConfig(image_size=32, patch_size=8, hidden_size=32, num_hidden_layers=1,
                     num_attention_heads=2, intermediate_size=64, num_labels=len(labels),
                     id2label=dict(enumerate(labels)))
    ViTForImageClassification(view).save_pretrained(root / "view", safe_serialization=True)
    ViTImageProcessor(size={"height": 32, "width": 32}).save_pretrained(root / "view")

    vocabulary = {"[PAD]": 0, "</s>": 1, "[UNK]": 2, "test": 3}
    base = Tokenizer(models.WordLevel(vocabulary, unk_token="[UNK]"))
    base.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=base, pad_token="[PAD]", eos_token="</s>",
                                          unk_token="[UNK]")
    tokenizer.save_pretrained(root / "text")
    text = T5Config(vocab_size=len(vocabulary), d_model=32, d_ff=64, num_layers=1, num_decoder_layers=1,
                   num_heads=2, decoder_start_token_id=0, pad_token_id=0, eos_token_id=1)
    T5ForConditionalGeneration(text).save_pretrained(root / "text", safe_serialization=True)
    return write_manifest(root)


def main():
    from PIL import Image

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write verified synthetic fixtures into a new directory")
    args = parser.parse_args()
    rules = load_rules("config/rules.json")
    with TemporaryDirectory(prefix="claimreview-runtime-smoke-") as directory:
        root = args.output if args.output else Path(directory)
        if args.output:
            root.mkdir()
        fingerprint = write_fixtures(root, rules)
        classes = sorted(rules["damage"])
        labels = [*rules["views"], "unknown"]
        config = Settings(mode="real", database_url="postgresql://unused/claims", model_version="runtime-smoke",
                          text_version="runtime-smoke", view_version="runtime-smoke",
                          detector=str(root / "detector.pt"), view_model=str(root / "view"),
                          transformer=str(root / "text"), model_manifest=str(root / "manifest.json"),
                          model_manifest_sha256=fingerprint)
        config.check_models()
        validate_manifest(config, verify_files=True)
        runtime = load_models(config, rules)
        assert runtime.detector.transform.min_size == (128,)
        assert runtime.detector.transform.max_size == 256
        image = Image.new("RGB", (160, 128))
        assert runtime.view(image) in {None, *labels}
        for damage, box, confidence in runtime.detect(image):
            assert damage in classes and len(box) == 4 and 0 <= confidence <= 1
        row, ok = runtime.extract([{"role": "claimant", "id": "m1", "text": "test"}], classes)
        assert "message_ids" in row and isinstance(ok, bool)
    print("Real model adapters loaded and executed with synthetic random checkpoints. No quality score was measured.")


if __name__ == "__main__":
    main()
