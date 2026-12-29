# First trained synthetic baseline

The detector, view classifier, and text model were trained locally and loaded together by the standard real-model adapter on generated laptop claims. This is a development benchmark. **The detector is the largest measured blocker.** It did not support any of the three claims adjudicated as supported in the synthetic test split.

| Check | Measured on synthetic test inputs |
| --- | --- |
| Data | 108 generated claims, split into 72 train, 18 validation, and 18 test. The test split contains 33 images. |
| Crack detector | mAP@0.50 was 0.56%. mAP@0.50:0.95 was 0.25%. The checkpoint selected after all four training epochs achieved these same scores. |
| Photo-view classifier | 31 of 33 images classified correctly. It exceeded the confidence threshold on 31 images and classified 30 of those correctly. |
| Text extraction | 15 of 18 expected JSON results matched exactly. |
| Text explanation references | 18 of 18 expected references matched in the isolated text test. The fused workflow accepted grounded explanations for 15 of 18 claims. |
| Fused evidence decision | 15 of 18 matched the expected status, compared with 9 of 18 for the majority baseline. It routed 11 to manual review and requested more evidence on 7. Recall for `SUPPORTED` was 0 of 3. |
| Analysis runtime | Median 3.52 seconds per generated claim in the local evaluator. Adjuster time savings have not been measured. |

## Reproducing the evaluation

Use the [generated dataset and model training commands](models.md) with seed `1042`. The measured view and text artifacts used eight and thirty training epochs, respectively. The detector selected epoch two out of a four-epoch, from-scratch run with batch size one and image resize limits of 160 and 320. The manual [synthetic benchmark workflow](../.github/workflows/synthetic-benchmark.yml) runs the same pipeline on GitHub and returns the reports as an artifact.

- Held-out claim manifest SHA-256 `94e0bcef7327ef8992431c80e9360d0c2cde2f038c5ce898396ec6c30b949e38`
- Shared split SHA-256 `edb17f3a99d541a3d9d3b63386709e4fd282a284cc16cd17143b3166e3ca16dd`
- Served model manifest SHA-256 `7f1721d12dd818e973c32cae32fc476d86715dff946813ef455861801c478b0b`

The local run saved its detector, view, text, and workflow reports and verified the artifact inventory before inference. Generated data and checkpoints stay in `artifacts/` outside version control.

The first GitHub benchmark used one detector epoch. Its downloadable reports show 0% detector mAP@0.50, 14 of 18 correct workflow decisions, and zero of three supported claims recovered. The run verifies that training and evaluation execute in CI. [GitHub benchmark results](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52484411810)

## Detector transfer-learning result

An independently frozen checkpoint from the first epoch of a COCO-initialized run reached 100% mAP@0.50 and 55.54% mAP@0.50:0.95 on the same 33 generated test images. It used batch size two, a learning rate of 0.002, and resize bounds of 320 and 512 pixels. The view and text models came from the first baseline. The fused workflow still matched 15 of 18 labels and recovered zero of three supported claims. The test shows that better synthetic localization alone did not improve the claim decision. A representative photo and claim benchmark is still required.

The frozen transfer bundle manifest SHA-256 was `f4b506b0e262acc53012c8ec11a4311975112d04323eb0ca1ad27862ed3320b1`.

## Remaining production evidence

- Collect or license representative crack annotations with source provenance and verified device grouping. Keep the insurer holdout separate from tuning and measure both detector AP and claim-level false support and missed support.
- Benchmark the supported claim scope with authorized adjudicated cases. The aggregate synthetic score is high enough to obscure the current failure on positive cases.
- Verify insurer identity, durable receiver acknowledgments, access and retention policy, and an actual adjuster pilot before live deployment.
