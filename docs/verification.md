# Verification record

| Check | Latest recorded evidence |
| --- | --- |
| Automated tests | On December 29, 2026, 37 Python tests passed with native PostgreSQL on macOS. The suite includes evidence checks, job fencing, retry behavior and outbox snapshots. |
| Demo and runtime | GitHub Actions passed the containerized API, database, browser, mock insurer, and offline model-runtime checks at `ebb2beb`. The mock insurer exercises delayed acceptance using the same delivery event ID. The existing synthetic model bundle also loaded with PyTorch 2.10.0 on macOS. [Verification run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52493171267) |
| Deployment configuration | Demo and staging Compose files validated, and the verification workflow rendered the Kubernetes base. Live cluster admission and rollout remain pending. |
| Release images | The release workflow built the three locked images and generated their SBOMs at `ebb2beb`. The web image passed its scan after the Nginx and BusyBox upgrades. The API and worker still failed on high-severity packages in the shared Debian base image. [Release run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52493170526) |
| Synthetic benchmark | All three training jobs ran on generated laptop claims. The first local model supported zero of three supported test claims. [Local baseline](synthetic-baseline-2026-12-29.md) · [Benchmark workflow run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52484411810) |
| Insurer staging and production acceptance | The sandbox integration, representative labeled holdout, and adjuster timing pilot remain pending. These are required to measure the challenge targets and approve a production release. |

On a Docker-enabled runner, run `sh scripts/check_demo.sh` from the repository root. The command starts the stack, waits for readiness, and exercises both the regular and human-only workflows. See the [verification workflow](../.github/workflows/verification.yml) for database and browser tests and the [release workflow](../.github/workflows/release-checks.yml) for locked builds, SBOMs and scans.

For real-mode prerequisites, use [industry deployment](industry-deployment.md). Run the [held-out benchmark](models.md#held-out-workflow-evaluation) with representative data before assessing the mandated performance targets.
