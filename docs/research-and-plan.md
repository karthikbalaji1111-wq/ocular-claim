# Research and production implementation plan

The system answers an evidence question for laptop screen cracks. An adjuster records the evidence disposition and the insurer retains authority over policy coverage, payout, fraud investigation, and final claim disposition.

| Decision | Rationale |
| --- | --- |
| Fine-tune torchvision Faster R-CNN ResNet-50 FPN v2 | A fine-tunable detector provides bounding boxes, class scores, and a simple PyTorch serving path. Use evaluation on real damage data to compare accuracy and latency before changing architecture. [TorchVision fine-tuning tutorial](https://docs.pytorch.org/tutorials/intermediate/torchvision_tutorial.html) |
| Verify the image view independently | A close-up and an overview answer different questions. The view classifier has an unknown class and an abstention threshold. The quality screen records contrast and edge detail. Required-view gaps take priority over a support decision even when a crack is visible. |
| Extract conversation fields and constrain generated explanations | Models run from approved local artifacts. The extractor processes claimant messages individually and the service attaches their IDs. The explanation model selects an allowed structured reference. The service validates it and renders approved wording so unsupported generated claims cannot reach the UI. [Hugging Face Auto classes](https://huggingface.co/docs/transformers/en/model_doc/auto) |
| Persist jobs and an outbox in PostgreSQL | Claim creation and analysis enqueue commit together. A disposition and its export event commit together. A leased queue uses row locks and stale worker fencing. The receiver uses stable event IDs for duplicate deliveries. [PostgreSQL row locking](https://www.postgresql.org/docs/current/sql-select.html), [AWS transactional outbox guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) |
| Store evidence in private object storage | Decode images under memory and pixel budgets. Use opaque keys and authenticate both grant issuance and photo access. Browser photo bytes use a short-lived grant in a request header. This also keeps storage endpoint credentials and URLs on the server. [OWASP upload guidance](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html), [OWASP authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) |
| Log evidence decisions and human overrides | Audit model/rule versions, assessment creation, review revisions, and delivery. Seek jurisdiction-specific review for evidence retention, adverse outcomes, and governance. The NAIC model bulletin provides a U.S. governance reference where applicable. [NAIC model bulletin](https://content.naic.org/sites/default/files/inline-files/2023-12-4%20Model%20Bulletin_Adopted_0.pdf) |

## Evidence decision rules

| Situation | Evidence status |
| --- | --- |
| Supported damage, required usable views, and qualifying localized box | SUPPORTED |
| Supported and clearly reported damage with one or more required views absent, unusable, or unconfirmed | MORE_EVIDENCE_REQUIRED |
| Unsupported or conflicting report, item mismatch, uncertainty, or no qualifying detection in a complete set | MANUAL_REVIEW |

Photographic observations remain available for supported classes even when the conversation reports unsupported damage. History flags appear as separate workflow context. A confidence score is detector output and needs calibration before it can be interpreted as probability. Photos support statements about visible damage. The separately labeled claimed cause comes from the conversation.

## Stages and release gates

1. **Synthetic vertical slice.** Deliver claim import, private storage, asynchronous analysis, evidence detail, signed photo access, disposition and mock export. Gate on the integration and browser suites in the verification workflow.
2. **Evidence capture and adjudication.** Agree on accepted request sources, photo handling rules, the intake contract, and evidence outcomes with the insurer. Obtain representative photos and transcripts with an approved processing basis. Double-label evidence cases, resolve disagreements with an adjuster, and set aside a sealed holdout.
3. **Model development.** Fine-tune the detector and train a view classifier with overview, close-up, and unknown classes. Fit quality/view/detector thresholds on validation only. Fit the text artifact to the documented extraction and explanation tasks. Measure detector precision, recall, both AP metrics, localization error, view abstention and false acceptance, and end-to-end evidence decisions.
4. **Staging with insurer sandbox.** Validate token claims, transport security, tenant and role mapping, onboarding and revocation, request limits, and duplicate export receipt handling. Use approved artifacts with recorded digests and run a claim with representative proof through a staging-only insurer tenant. Exercise interrupted jobs, expired grants, dependency outages, migration compatibility, and restore.
5. **Human-supervised pilot.** Run shadow review first. Then run a randomized, counterbalanced pilot using comparable cases and baseline conditions. Report manual review rate, active review times, overrides, disagreements, and errors by evidence quality, item category, and acquisition channel where cohort size permits. Require insurer signoff on metrics, quality guardrails, and operational readiness before widening traffic.

## Measurement contract

- **Localization.** Report COCO box mAP@0.50 and mAP@0.50:0.95 on the same sealed holdout. The proposal is to use mAP@0.50 for the brief’s ≥95% acceptance threshold and always report mAP@0.50:0.95 for localization quality. Obtain explicit stakeholder agreement before evaluating acceptance. [COCO detection evaluation](https://cocodataset.org/dataset/detection-eval.htm)
- **Decision accuracy.** Report exact match across all adjudicated claims for the three evidence statuses, including inconclusive cases. Target ≥80%. Report per-status confusion and the percentage routed to manual review. Preserve representative intact photos and unsupported claims to expose false support. Include confidence intervals using claim-level resampling and break down common errors.
- **Review time.** Define active time as viewing evidence, navigating, and recording a completed disposition. Exclude idle time and time waiting for processing. Compare median active seconds by cohort and calculate the relative reduction from the baseline median. Target roughly 40%, with error and override rates as guardrails. Randomize or match claim difficulty and adjuster experience, and track total queue-to-review time separately.

No representative benchmark or adjuster pilot has been measured. Synthetic fixture outcomes are useful for functional regression verification.
