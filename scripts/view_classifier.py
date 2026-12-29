"""Train and evaluate a local view classifier on the shared claim split."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from claimreview.config import load_rules
from scripts.model_data import partition, read_dataset, source_counts


def load_partitions(manifest, split, labels):
    rows = read_dataset(manifest)
    parts = partition(rows, json.loads(split.read_text()))
    for name, images in parts.items():
        if {row.get("view") for row in images} != set(labels):
            raise ValueError(f"The {name} split must cover all configured views and unknown")
    return parts


def batches(rows, root, labels, processor, batch_size, shuffle):
    import torch
    from PIL import Image

    def collate(batch):
        pictures, targets = [], []
        for row in batch:
            with Image.open(root / row["image"]) as photo:
                pictures.append(photo.convert("RGB"))
            targets.append(labels.index(row["view"]))
        return processor(images=pictures, return_tensors="pt")["pixel_values"], torch.tensor(targets)

    return torch.utils.data.DataLoader(rows, batch_size=batch_size, shuffle=shuffle, collate_fn=collate)


def evaluate(model, loader, device):
    import torch

    model.eval()
    correct, confident, confident_correct, count, loss = 0, 0, 0, 0, 0.0
    with torch.inference_mode():
        for pixels, target in loader:
            target = target.to(device)
            result = model(pixel_values=pixels.to(device), labels=target)
            confidence, prediction = result.logits.softmax(dim=-1).max(dim=-1)
            matches = prediction == target
            accepted = confidence >= 0.80
            correct += matches.sum().item()
            confident += accepted.sum().item()
            confident_correct += (matches & accepted).sum().item()
            count += len(target)
            loss += result.loss.item() * len(target)
    return {"images": count, "accuracy": correct / count, "loss": loss / count,
            "confidence_coverage": confident / count,
            "accuracy_when_confident": confident_correct / confident if confident else None}


def train(args):
    import torch
    from transformers import ViTConfig, ViTForImageClassification, ViTImageProcessor

    if args.output.exists():
        raise FileExistsError(args.output)
    labels = [*load_rules(args.rules)["views"], "unknown"]
    parts = load_partitions(args.manifest, args.split, labels)
    torch.manual_seed(args.seed)
    processor = ViTImageProcessor(size={"height": 96, "width": 96})
    settings = ViTConfig(image_size=96, patch_size=16, hidden_size=64, num_hidden_layers=2,
                         num_attention_heads=4, intermediate_size=128, num_labels=len(labels),
                         id2label=dict(enumerate(labels)), label2id={name: i for i, name in enumerate(labels)})
    model = ViTForImageClassification(settings).to(args.device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr)
    loaders = {name: batches(rows, args.manifest.parent, labels, processor, args.batch_size, shuffle=name == "train")
               for name, rows in parts.items()}
    best_loss, best_state = float("inf"), None
    for epoch in range(1, args.epochs + 1):
        model.train()
        for pixels, target in loaders["train"]:
            optimizer.zero_grad()
            loss = model(pixel_values=pixels.to(args.device), labels=target.to(args.device)).loss
            if not torch.isfinite(loss):
                raise ValueError("View classifier loss diverged")
            loss.backward()
            optimizer.step()
        report = evaluate(model, loaders["validation"], args.device)
        print(json.dumps({"epoch": epoch, "split": "validation", **report}), flush=True)
        if report["loss"] < best_loss:
            best_loss, best_state = report["loss"], deepcopy(model.state_dict())

    model.load_state_dict(best_state)
    test_report = evaluate(model, loaders["test"], args.device)
    args.output.mkdir(parents=True, exist_ok=False)
    model.save_pretrained(args.output, safe_serialization=True)
    processor.save_pretrained(args.output)
    report = {"model": "vit", "split": "test", "labels": labels, "seed": args.seed,
              "declared_image_sources": source_counts(parts["test"]), **test_report}
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rules", type=Path, default=Path("config/rules.json"))
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1042)
    parser.add_argument("--lr", type=float, default=0.001)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    if args.epochs < 1 or args.batch_size < 1 or not 0 < args.lr < 1:
        parser.error("Use positive epochs and batch size and a learning rate between zero and one")
    try:
        train(args)
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
