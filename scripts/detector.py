"""Faster R-CNN fine-tuning and COCO evaluation on immutable claim splits."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.model_data import make_split, partition, read_dataset, source_counts


def inputs(args):
    rows = read_dataset(args.manifest)
    return partition(rows, json.loads(args.split.read_text()))


def make_loader(args, rows, classes, shuffle=False):
    import torch
    from PIL import Image
    from torchvision.transforms.functional import to_tensor

    class Dataset(torch.utils.data.Dataset):
        def __len__(self):
            return len(rows)

        def __getitem__(self, index):
            row = rows[index]
            with Image.open(args.manifest.parent / row["image"]) as picture:
                if picture.getexif().get(274, 1) != 1:
                    raise ValueError("Normalize image orientation before annotating")
                image = to_tensor(picture.convert("RGB"))
            boxes = []
            labels = []
            for annotation in row["boxes"]:
                box = annotation["bbox"]
                if box[2] > image.shape[2] or box[3] > image.shape[1]:
                    raise ValueError("Annotation extends beyond the image")
                boxes.append(box)
                labels.append(classes.index(annotation["damage_class"]) + 1)
            return image, {
                "boxes": torch.tensor(boxes, dtype=torch.float32).reshape(-1, 4),
                "labels": torch.tensor(labels, dtype=torch.int64),
                "image_id": torch.tensor(index + 1),
            }

    return torch.utils.data.DataLoader(Dataset(), batch_size=args.batch_size, shuffle=shuffle,
                                       collate_fn=lambda items: tuple(zip(*items)))


def score(network, loader, classes, device):
    import torch
    from pycocotools.coco import COCO
    from pycocotools.cocoeval import COCOeval

    def xywh(box):
        left, top, right, bottom = box
        return [left, top, right - left, bottom - top]

    ground_truth = {"info": {}, "images": [], "annotations": [],
                    "categories": [{"id": i, "name": name} for i, name in enumerate(classes, start=1)]}
    predictions = []
    network.eval()
    with torch.inference_mode():
        for images, targets in loader:
            outputs = network([image.to(device) for image in images])
            for image, target, output in zip(images, targets, outputs, strict=True):
                image_id = target["image_id"].item()
                ground_truth["images"].append({"id": image_id, "width": image.shape[2], "height": image.shape[1]})
                for box, label in zip(target["boxes"].tolist(), target["labels"].tolist(), strict=True):
                    bounds = xywh(box)
                    ground_truth["annotations"].append(
                        {"id": len(ground_truth["annotations"]) + 1, "image_id": image_id,
                         "category_id": label, "bbox": bounds, "area": bounds[2] * bounds[3], "iscrowd": 0})
                for box, label, confidence in zip(output["boxes"].tolist(), output["labels"].tolist(),
                                                  output["scores"].tolist(), strict=True):
                    predictions.append({"image_id": image_id, "category_id": label,
                                        "bbox": xywh(box), "score": confidence})
    if set(range(1, len(classes) + 1)) != {a["category_id"] for a in ground_truth["annotations"]}:
        raise ValueError("Evaluation split must contain labeled positives for every supported class")
    if not predictions:
        return {"mAP@0.50": 0.0, "mAP@0.50:0.95": 0.0, "images": len(ground_truth["images"])}
    truth = COCO()
    truth.dataset = ground_truth
    truth.createIndex()
    evaluator = COCOeval(truth, truth.loadRes(predictions), "bbox")
    evaluator.evaluate()
    evaluator.accumulate()
    evaluator.summarize()
    return {"mAP@0.50": float(evaluator.stats[1]), "mAP@0.50:0.95": float(evaluator.stats[0]),
            "images": len(ground_truth["images"])}


def configure(seed):
    import numpy as np
    import random
    import torch

    np.random.seed(seed)
    random.seed(seed)
    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True)
    if torch.cuda.is_available():
        torch.backends.cudnn.benchmark = False


def save_checkpoint(path, payload, save):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".detector-", dir=path.parent) as directory:
        staged = Path(directory) / path.name
        save(payload, staged)
        staged.replace(path)


def train(args):
    import torch
    from torchvision.models.detection import FasterRCNN_ResNet50_FPN_V2_Weights, fasterrcnn_resnet50_fpn_v2
    from torchvision.models.detection.faster_rcnn import FastRCNNPredictor

    configure(args.seed)
    parts = inputs(args)
    classes = sorted(json.loads(args.rules.read_text())["damage"])
    input_resize = {"min_size": args.min_size, "max_size": args.max_size}
    net = fasterrcnn_resnet50_fpn_v2(
        weights=FasterRCNN_ResNet50_FPN_V2_Weights.COCO_V1 if args.pretrained else None,
        weights_backbone=None, box_score_thresh=0.0, **input_resize,
    )
    width = net.roi_heads.box_predictor.cls_score.in_features
    net.roi_heads.box_predictor = FastRCNNPredictor(width, len(classes) + 1)
    net.to(args.device)
    training = make_loader(args, parts["train"], classes, shuffle=True)
    validation = make_loader(args, parts["validation"], classes)
    optimizer = torch.optim.SGD(net.parameters(), lr=args.lr, momentum=0.9, weight_decay=0.0005)
    best = -1
    for epoch in range(args.epochs):
        net.train()
        loss_total = 0.0
        for images, targets in training:
            optimizer.zero_grad()
            loss = sum(net([image.to(args.device) for image in images],
                           [{key: value.to(args.device) for key, value in target.items()} for target in targets]).values())
            if not torch.isfinite(loss):
                raise ValueError("Training loss diverged")
            loss_total += loss.detach().item()
            loss.backward()
            optimizer.step()
        report = score(net, validation, classes, args.device)
        print(json.dumps({"epoch": epoch + 1, "split": "validation", "mean_training_loss": loss_total / len(training),
                          "declared_image_sources": source_counts(parts["validation"]), **report}), flush=True)
        if report["mAP@0.50:0.95"] > best:
            best = report["mAP@0.50:0.95"]
            save_checkpoint(args.checkpoint, {"classes": classes, "state_dict": net.state_dict(),
                                              "input_resize": input_resize}, torch.save)


def evaluate(args):
    import torch
    from torchvision.models.detection import fasterrcnn_resnet50_fpn_v2

    configure(args.seed)
    parts = inputs(args)
    checkpoint = torch.load(args.checkpoint, weights_only=True, map_location="cpu")
    classes = checkpoint["classes"]
    net = fasterrcnn_resnet50_fpn_v2(weights=None, weights_backbone=None, num_classes=len(classes) + 1,
                                    box_score_thresh=0.0, **checkpoint.get("input_resize", {}))
    net.load_state_dict(checkpoint["state_dict"])
    rows = parts[args.partition]
    metrics = score(net.to(args.device), make_loader(args, rows, classes), classes, args.device)
    print(json.dumps({"split": args.partition, "claims": len({row["claim_id"] for row in rows}),
                      "declared_image_sources": source_counts(rows), "classes": classes, **metrics}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["split", "train", "evaluate"])
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", required=True, type=Path)
    parser.add_argument("--checkpoint", default=Path("artifacts/detector.pt"), type=Path)
    parser.add_argument("--rules", default=Path("config/rules.json"), type=Path)
    parser.add_argument("--seed", type=int, default=1042)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--lr", type=float, default=0.003)
    parser.add_argument("--min-size", type=int, default=800, help="Training resize for the shorter image edge")
    parser.add_argument("--max-size", type=int, default=1333, help="Training resize limit for the longer image edge")
    parser.add_argument("--pretrained", action="store_true")
    parser.add_argument("--partition", choices=["validation", "test"], default="test")
    args = parser.parse_args()
    if args.action == "split":
        rows = read_dataset(args.manifest)
        with args.split.open("x") as output:
            json.dump(make_split(rows, args.seed), output, indent=2)
    elif args.action == "train":
        if not 64 <= args.min_size <= args.max_size <= 4096:
            parser.error("Training sizes must satisfy 64 <= --min-size <= --max-size <= 4096")
        if args.epochs < 1 or args.batch_size < 1 or not 0 < args.lr < 1:
            parser.error("Use positive epochs and batch size and a learning rate between zero and one")
        train(args)
    else:
        evaluate(args)


if __name__ == "__main__":
    main()
