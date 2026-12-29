import json
import re


def extraction_prompt(message, classes):
    return (
        "claim_extract_v1: Return JSON with item, damage, cause. Values are snake case "
        "or null. Report asserted damage only. Unknown damage is unsupported_damage. "
        "Supported labels: " + ", ".join(classes) + ". Input JSON: "
        + json.dumps({"message": message}, ensure_ascii=False)
    )


def explanation_prompt(reasons):
    return (
        "claim_explain_v1: Select the most relevant evidence reference. Copy a single object "
        "verbatim as JSON. Inputs: " + json.dumps(reasons)
    )


def merge_reports(rows):
    result = {}
    for key in ("item", "damage", "cause"):
        values = {row[key] for _, row in rows if row[key]}
        if not values:
            result[key] = None
        elif len(values) == 1:
            result[key] = next(iter(values))
        else:
            result[key] = "conflicting_reports"
    result["message_ids"] = [identifier for identifier, row in rows if any(row.values())]
    return result


class DemoModels:
    def view(self, image):
        marker = image.getpixel((8, 8))
        return {(0, 230, 255): "device_overview", (0, 245, 130): "screen_closeup"}.get(marker)

    def detect(self, image):
        from PIL import ImageChops, Image

        marker = Image.new("RGB", image.size, (255, 0, 200))
        channels = ImageChops.difference(image, marker).split()
        differing = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
        box = differing.point([255] + [0] * 255).getbbox()
        return [("screen_crack", list(box), 0.99)] if box else []

    def extract(self, messages, classes):
        rows = []
        for message in messages:
            if message["role"] != "claimant":
                continue
            text = message["text"].casefold()
            damage = None
            if re.search(r"water|liquid|spill", text):
                damage = "water_damage"
            elif re.search(r"crack|shatter", text):
                damage = "screen_crack"
            rows.append((message["id"], {
                "item": "laptop" if "laptop" in text else None,
                "damage": damage,
                "cause": "drop" if "drop" in text else "spill" if "spill" in text else None,
            }))
        return merge_reports(rows), True

    def explain(self, result):
        return result["reasons"][0]


class TorchModels:
    def __init__(self, settings, rules):
        import torch
        from torchvision.models.detection import fasterrcnn_resnet50_fpn_v2
        from torchvision.transforms.functional import to_tensor
        from transformers import (
            AutoImageProcessor, AutoModelForImageClassification, AutoModelForSeq2SeqLM, AutoTokenizer,
        )

        self.torch, self.to_tensor, self.device = torch, to_tensor, settings.device
        checkpoint = torch.load(settings.detector, weights_only=True, map_location="cpu")
        self.classes = checkpoint["classes"]
        if self.classes != sorted(rules["damage"]):
            raise ValueError("Checkpoint class map does not match configured detector classes")
        self.detector = fasterrcnn_resnet50_fpn_v2(weights=None, weights_backbone=None,
                                                  num_classes=len(self.classes) + 1,
                                                  **checkpoint.get("input_resize", {}))
        self.detector.load_state_dict(checkpoint["state_dict"])
        self.detector.to(self.device).eval()
        local = {"local_files_only": True, "trust_remote_code": False}
        self.processor = AutoImageProcessor.from_pretrained(settings.view_model, **local)
        self.classifier = AutoModelForImageClassification.from_pretrained(
            settings.view_model, use_safetensors=True, **local).to(self.device).eval()
        if not set(rules["views"]).union({"unknown"}) <= set(self.classifier.config.id2label.values()):
            raise ValueError("View classifier must include configured views and an unknown class")
        self.tokenizer = AutoTokenizer.from_pretrained(settings.transformer, **local)
        self.transformer = AutoModelForSeq2SeqLM.from_pretrained(
            settings.transformer, use_safetensors=True, **local).to(self.device).eval()

    def view(self, image):
        with self.torch.inference_mode():
            batch = self.processor(images=image, return_tensors="pt").to(self.device)
            score, label = self.classifier(**batch).logits[0].softmax(dim=-1).max(dim=-1)
        return self.classifier.config.id2label[label.item()] if score.item() >= 0.80 else None

    def detect(self, image):
        with self.torch.inference_mode():
            result = self.detector([self.to_tensor(image).to(self.device)])[0]
        return [(self.classes[label - 1], box, score)
                for label, box, score in zip(result["labels"].tolist(), result["boxes"].tolist(),
                                             result["scores"].tolist(), strict=True)]

    def generate(self, prompt):
        batch = self.tokenizer(prompt, return_tensors="pt", return_token_type_ids=False)
        if batch["input_ids"].shape[-1] > 1024:
            raise ValueError("Input exceeds configured transformer context")
        with self.torch.inference_mode():
            output = self.transformer.generate(**batch.to(self.device), max_new_tokens=160, do_sample=False)
        return json.loads(self.tokenizer.decode(output[0], skip_special_tokens=True))

    def extract(self, messages, classes):
        rows = []
        complete = True
        for message in messages:
            if message["role"] != "claimant":
                continue
            try:
                row = self.generate(extraction_prompt(message["text"], classes))
                if not isinstance(row, dict) or set(row) != {"item", "damage", "cause"} or any(
                    value is not None and (not isinstance(value, str) or not re.fullmatch(
                        r"[a-z][a-z0-9_]{0,63}", value)) for value in row.values()
                ):
                    raise ValueError("Invalid claim extraction")
                rows.append((message["id"], row))
            except RuntimeError:
                return merge_reports(rows), False
            except (ValueError, TypeError):
                complete = False
        return merge_reports(rows), complete

    def explain(self, result):
        return self.generate(explanation_prompt(result["reasons"]))


def load_models(settings, rules):
    return DemoModels() if settings.demo else TorchModels(settings, rules)
