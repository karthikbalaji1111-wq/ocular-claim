# Dataset and model artifacts

## Generated development dataset

Generate a local corpus of laptop illustrations, conversations, and known outcomes. Use this data to exercise training and evaluation while collecting adjudicated insurance claims. The generator does not use data or images from an outside source.

```sh
python -m pip install -r requirements.txt
python -m scripts.synthetic_dataset --output artifacts/synthetic-claims --seed 1042
```

The output includes detector boxes in `photos.jsonl`, per-claim evidence in `workflow.jsonl`, text training pairs in `text_examples.jsonl`, and one shared `split.json`. Each split includes cracked screens, intact screens with reported damage, missing close-ups, unrecognized views, unsupported water damage, and reports that explicitly deny a crack. Claimant sentences differ across splits, and the text pairs use the exact serving prompts. The manifest rows and `provenance.json` identify the data as synthetic. Use the generated `split.json` for the model and workflow evaluation commands. The command requires a new output directory to protect existing data. Scores on these illustrations describe synthetic pipeline behavior only.

Train the initial view classifier from the same image rows and claim split. It expects a `view` value on each image and every split must contain the configured views and `unknown`.

```sh
python -m pip install -r requirements-train.txt
python -m scripts.view_classifier \
  --manifest artifacts/synthetic-claims/photos.jsonl --split artifacts/synthetic-claims/split.json \
  --output artifacts/synthetic-models/view
```

The trainer selects its checkpoint using validation loss and reports accuracy, coverage at the worker's 0.80 confidence threshold, and accuracy among those confident predictions on the test split. It writes a local ViT artifact and its image processor in the serving format below.

Train the initial text model from the generated extraction and explanation pairs.

```sh
python -m scripts.text_model \
  --manifest artifacts/synthetic-claims/text_examples.jsonl --split artifacts/synthetic-claims/split.json \
  --output artifacts/synthetic-models/text
```

This creates a small T5 model and its tokenizer locally. It selects the checkpoint by validation loss and reports the number of JSON outputs and exact target matches for each task on the held-out split. The synthetic conversations have a limited vocabulary and scope. Use these results as a development baseline.

See the [first trained synthetic baseline](synthetic-baseline-2026-12-29.md) for detector, view, text, and fused-workflow results and artifact fingerprints.

## Detector dataset

Use one JSON object per line. Paths are relative to the manifest. Specify pixel-coordinate boxes `[left, top, right, bottom]` over losslessly normalized, EXIF-oriented photos, with exclusive right and bottom image boundaries.

```json
{"claim_id":"C-101","image":"photos/c101-screen.png","boxes":[{"damage_class":"screen_crack","bbox":[92,115,371,290]}]}
{"claim_id":"C-101","image":"photos/c101-overview.png","boxes":[]}
```

Annotate each visually distinguishable crack region with the smallest enclosing rectangle under a consistent annotation guide. Include intact, glare, reflections, protectors, and partially occluded screens. Use an empty box list only for an image reviewed as a negative at the configured labeling standard. Keep ambiguous images available for abstention studies and avoid silently treating them as negative labels. Document annotation disagreement and adjudication, provenance, consent or other processing authority, and cohort coverage.

The splitter assigns whole claims to 70/15/15 approximately, uses a published seed, and rejects exact duplicates across claims. Before splitting, group repeated submissions of the same incident or device into one effective claim group and review perceptual near-duplicates. Check positive representation in each split and stratify manually at the group level if needed. Seal the test manifest and save its checksum.

Convert a local COCO export after checking its source permissions and reviewing the image groups. Supply a JSON object with the original image filenames as keys and verified claim or device groups as values. Supply a category map such as `{"crack": "screen_crack"}` separately. The importer includes images without mapped boxes as detector negatives, so verify that they are genuinely negative for the mapped classes.

```sh
python -m scripts.import_coco --annotations approved-data/instances.json --images approved-data/images \
  --groups approved-data/groups.json --categories approved-data/categories.json \
  --source reviewed-screen-images --output artifacts/imported-screen-images
```

One candidate for detector development is labto's laptop-screen export, which the publisher lists as CC BY 4.0. It includes multiple damage categories and should be reviewed for device grouping, labeling quality, and permitted use before training. It supplies detection images. Insurer conversations, claim outcomes, and adjuster timings need their own evidence. [Dataset version and COCO export](https://universe.roboflow.com/labto/laptop-screen-damage-detection-kuja2/dataset/1)

```sh
python -m pip install -r requirements-train.txt
python -m scripts.detector split --manifest data/photos.jsonl --split data/split.json --seed 1042
python -m scripts.detector train --manifest data/photos.jsonl --split data/split.json \
  --checkpoint artifacts/detector.pt --epochs 12 --seed 1042 --pretrained
python -m scripts.detector evaluate --manifest data/photos.jsonl --split data/split.json \
  --checkpoint artifacts/detector.pt --partition test
```

The first pretrained run downloads the selected torchvision COCO weights. Cache and record the upstream artifact digest beforehand in a controlled build environment. For GPU training use a matching PyTorch/torchvision CUDA environment and select `--device cuda` with `CUBLAS_WORKSPACE_CONFIG=:4096:8` when required by deterministic mode. Record the framework, hardware, seed, dataset checksum, split, and tuning parameters. The best checkpoint is picked by validation mAP@0.50:0.95. Frozen test results should report both AP metrics. The runtime detector class array must equal the sorted damage keys in `config/rules.json`.

For a low-memory training smoke run on generated inputs, use `--batch-size 1 --epochs 1 --min-size 128 --max-size 256`. The resize settings are stored in the checkpoint and reused by evaluation and serving. Use representative image sizes for quality benchmarks. Existing checkpoints without resize settings use the default Faster R-CNN transform.

## Serving artifacts

| Location | Artifact contract |
| --- | --- |
| `/models/detector.pt` | PyTorch tensor/state dictionary with `classes` and `state_dict` from the training command. Runtime loads with `weights_only=True`. |
| `/models/view/` | Hugging Face image processor, local config, and safetensors weights for an image classifier. Include `device_overview`, `screen_closeup`, and `unknown` in `id2label`. Review the seeded threshold of 0.80 on validation and confirm device framing/quality errors end up in the unknown/gap path. |
| `/models/text/` | Local Hugging Face seq2seq tokenizer, config and safetensors. Train or validate both prompt tasks implemented in `claimreview/models.py`. For `claim_extract_v1`, output exactly `item`, `damage`, and `cause` using snake-case or JSON null for unreported values. Preserve negation and label unsupported damage explicitly. For `claim_explain_v1`, copy one supplied reason/reference object as compact JSON. The service renders trusted text if the selected object matches. |

Artifacts are frozen per rollout. Run `python -m scripts.model_manifest /path/to/release` to generate the inventory and configure its fingerprint as `MODEL_MANIFEST_SHA256`. Publish model cards, hashes, provenance, known failure slices, training and evaluation reports, and the approved operating thresholds in the release record. Build or provision artifacts on a controlled system, verify recorded checksums during deployment, and mount them read-only with access limited to deployment operators. Real mode loads models without network downloads or remote model code. An absent or incompatible model prevents the worker from announcing readiness. The CPU image is the default staging image. A GPU image requires a compatible torch/CUDA build and a configured GPU runtime.

If extraction fails on a claimant message, the workflow retains valid message findings and localized damage for the adjuster. It sends the evidence to manual review and suppresses the generated explanation because the missing message could change the interpretation.

## Held-out workflow evaluation

Use a separate one-line-per-claim manifest covering the same full set of claim IDs as the frozen split. Supply approved images relative to the manifest, claimant messages, item type and the adjudicated evidence outcome. Keep the entire claim in one split. The evaluator rejects exact copies across splits and never sends data to an external endpoint.

```json
{"claim_id":"C-101","item_type":"laptop","messages":[{"id":"m-01","role":"claimant","text":"My laptop screen cracked after a drop."}],"photos":[{"id":"p-01","view":"screen_closeup","image":"photos/c101-screen.png","media_type":"image/png"}],"adjudicated_label":"MORE_EVIDENCE_REQUIRED"}
```

With `APP_MODE=real` and the audited artifact environment, run:

```sh
python -m scripts.evaluate_workflow --manifest data/workflow.jsonl --split data/split.json --partition test
```

The report ties accuracy, the manual-review rate, extraction and explanation availability, and median inference time to the exact artifact bundle and dataset fingerprints. Both detector and workflow reports repeat the manifest's declared data sources. Older rows without a source appear as `unspecified`. Compare decision accuracy against the majority-class baseline and inspect precision and recall for `SUPPORTED`. The false-support rate is the share of claims adjudicated as a different status that were predicted as `SUPPORTED`. Rates with no applicable cases are reported as `null`. Record detector mAP separately. Measure active adjuster time in the pilot below.

Fit a candidate support threshold on the validation partition, with the same model bundle and evidence rules. The command preserves the view, quality, and conversation gates. It writes candidate rules only when the observed validation results satisfy the false-support limit and recover a supported claim.

```sh
python -m scripts.calibrate_support --manifest data/workflow.jsonl --split data/split.json \
  --damage screen_crack --max-false-support-rate 0 --candidate-rules artifacts/candidate-rules.json
RULES_PATH=artifacts/candidate-rules.json python -m scripts.evaluate_workflow \
  --manifest data/workflow.jsonl --split data/split.json --partition test
```

Use the candidate as input to a sealed test and an insurer review of both missed and false support. Zero observed failures on a small validation set gives limited evidence about future cases.

## Decision and pilot measurement

```sh
python -m scripts.pilot --decisions evidence-decisions.csv --times adjuster-pilot.csv
```

Use CSV headers `claim_id,adjudicated_label,predicted_label` and `pair_id,without_tool_active_seconds,with_tool_active_seconds`. Use one row per claim and per completed matched pair respectively. Include abstentions as their recorded evidence status. Baseline and aided review should use comparable cases with adjudicated labels. Exclude timing records only under a preregistered rule and report exclusions. Review the evaluation contract in [research and plan](research-and-plan.md).
