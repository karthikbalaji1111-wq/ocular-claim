# Verification record

| Check | Latest recorded evidence |
| --- | --- |
| Automated tests | On December 29, 2026, 37 Python tests passed with native PostgreSQL on macOS. The suite includes evidence checks, job fencing, retry behavior and outbox snapshots. |
| Demo and runtime | GitHub Actions passed the browser demo and the real-mode synthetic staging test at `34dbc6e`. Staging exercised tenant credentials, protected versioned evidence, separate database roles, model inference, and a receiver-side receipt over TLS after a pending acknowledgment. [Release workflow run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52514861699) |
| Deployment configuration | Demo and staging Compose files validated, and the verification workflow rendered the Kubernetes base. Live cluster admission and rollout remain pending. |
| Release images | The three locked images built and generated SBOMs at `34dbc6e`. The API and worker use a pinned Wolfi base. All three images passed the high and critical vulnerability scans. [Release workflow run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52514861699) |
| Synthetic benchmark | With transfer learning, the detector reached 100% mAP@0.50 and 55.54% mAP@0.50:0.95 on 33 generated test images. The fused workflow recovered zero of three supported claims. [Local results](synthetic-baseline-2026-12-29.md) |
| Insurer staging and production acceptance | The sandbox integration, representative labeled holdout, and adjuster timing pilot remain pending. These are required to measure the challenge targets and approve a production release. |

On a Docker-enabled runner, run `sh scripts/check_demo.sh` from the repository root. The command starts the stack, waits for readiness, and exercises both the regular and human-only workflows. See the [verification workflow](../.github/workflows/verification.yml) for database and browser tests and the [release workflow](../.github/workflows/release-checks.yml) for locked builds, SBOMs and scans.

For real-mode prerequisites, use [industry deployment](industry-deployment.md). Run the [held-out benchmark](models.md#held-out-workflow-evaluation) with representative data before assessing the mandated performance targets.
