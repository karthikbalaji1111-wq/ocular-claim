"""Train a local seq2seq model for evidence extraction and citation selection."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from scripts.model_data import partition, source_counts


TASKS = {"extract", "explain"}


def read_examples(manifest, split):
    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    if any(row.get("task") not in TASKS or not isinstance(row.get("target"), dict)
           or not isinstance(row.get("prompt"), str) or not row["prompt"].strip() for row in rows):
        raise ValueError("Each text example needs an extract or explain task, a prompt, and a JSON object target")
    parts = partition(rows, json.loads(split.read_text()))
    for name, examples in parts.items():
        if {row["task"] for row in examples} != TASKS:
            raise ValueError(f"The {name} split must contain both text tasks")
    return parts


def serialize(target):
    return json.dumps(target, ensure_ascii=False, separators=(",", ":"))


def make_tokenizer(rows):
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import PreTrainedTokenizerFast

    special = ["[PAD]", "</s>", "[UNK]"]
    backend = Tokenizer(models.BPE(unk_token=special[2]))
    backend.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    backend.decoder = decoders.ByteLevel()
    sentences = ([row["prompt"], serialize(row["target"])] for row in rows)
    trainer = trainers.BpeTrainer(vocab_size=1024, special_tokens=special,
                                 initial_alphabet=pre_tokenizers.ByteLevel.alphabet())
    backend.train_from_iterator(sentences, trainer)
    return PreTrainedTokenizerFast(tokenizer_object=backend, pad_token=special[0],
                                   eos_token=special[1], unk_token=special[2])


def batches(rows, tokenizer, batch_size, shuffle=False):
    import torch
    from torch.nn.utils.rnn import pad_sequence

    def collate(batch):
        encoded = tokenizer([row["prompt"] for row in batch], padding=True, return_tensors="pt",
                            return_token_type_ids=False)
        if encoded["input_ids"].shape[-1] > 1024:
            raise ValueError("Training prompt exceeds the serving context limit")
        targets = tokenizer([serialize(row["target"]) for row in batch], add_special_tokens=False)["input_ids"]
        labels = pad_sequence([torch.tensor([*tokens, tokenizer.eos_token_id]) for tokens in targets],
                              batch_first=True, padding_value=-100)
        return encoded, labels, batch

    return torch.utils.data.DataLoader(rows, batch_size=batch_size, shuffle=shuffle, collate_fn=collate)


def validation_loss(model, loader, device):
    import torch

    model.eval()
    loss, count = 0.0, 0
    with torch.inference_mode():
        for encoded, labels, rows in loader:
            loss += model(**encoded.to(device), labels=labels.to(device)).loss.item() * len(rows)
            count += len(rows)
    return loss / count


def evaluate(model, loader, tokenizer, device):
    import torch

    model.eval()
    summary = {task: {"examples": 0, "json_outputs": 0, "exact_matches": 0} for task in sorted(TASKS)}
    with torch.inference_mode():
        for encoded, _, rows in loader:
            tokens = model.generate(**encoded.to(device), max_new_tokens=160, do_sample=False)
            predictions = tokenizer.batch_decode(tokens, skip_special_tokens=True)
            for row, prediction in zip(rows, predictions, strict=True):
                task = summary[row["task"]]
                task["examples"] += 1
                try:
                    result = json.loads(prediction)
                except ValueError:
                    continue
                task["json_outputs"] += isinstance(result, dict)
                task["exact_matches"] += result == row["target"]
    return summary


def train(args):
    import torch
    from transformers import T5Config, T5ForConditionalGeneration

    if args.output.exists():
        raise FileExistsError(args.output)
    parts = read_examples(args.manifest, args.split)
    sources = source_counts(parts["test"])
    torch.manual_seed(args.seed)
    tokenizer = make_tokenizer(parts["train"])
    settings = T5Config(vocab_size=len(tokenizer), d_model=64, d_ff=128, d_kv=16, num_heads=4,
                        num_layers=2, num_decoder_layers=2, dropout_rate=0.0,
                        pad_token_id=tokenizer.pad_token_id, decoder_start_token_id=tokenizer.pad_token_id,
                        eos_token_id=tokenizer.eos_token_id)
    model = T5ForConditionalGeneration(settings).to(args.device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr)
    training = batches(parts["train"], tokenizer, args.batch_size, shuffle=True)
    validation = batches(parts["validation"], tokenizer, args.batch_size)
    best_loss, best_state = float("inf"), None
    for epoch in range(1, args.epochs + 1):
        model.train()
        for encoded, labels, _ in training:
            optimizer.zero_grad()
            loss = model(**encoded.to(args.device), labels=labels.to(args.device)).loss
            if not torch.isfinite(loss):
                raise ValueError("Text model loss diverged")
            loss.backward()
            optimizer.step()
        loss = validation_loss(model, validation, args.device)
        print(json.dumps({"epoch": epoch, "split": "validation", "loss": loss}), flush=True)
        if loss < best_loss:
            best_loss, best_state = loss, deepcopy(model.state_dict())

    model.load_state_dict(best_state)
    summary = evaluate(model, batches(parts["test"], tokenizer, args.batch_size), tokenizer, args.device)
    args.output.mkdir(parents=True, exist_ok=False)
    model.save_pretrained(args.output, safe_serialization=True)
    tokenizer.save_pretrained(args.output)
    print(json.dumps({"model": "t5", "split": "test", "seed": args.seed,
                      "declared_example_sources": sources, "tasks": summary}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1042)
    parser.add_argument("--lr", type=float, default=0.002)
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
