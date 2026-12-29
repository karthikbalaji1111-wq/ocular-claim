# Verification record

| Check | Latest recorded evidence |
| --- | --- |
| Automated tests | On December 29, 2026, 37 Python tests passed with native PostgreSQL on macOS. The suite includes evidence checks, job fencing, retry behavior and outbox snapshots. |
| Demo and runtime | GitHub Actions passed the containerized API, database, browser, mock insurer, and offline model-runtime checks at `2aa77fc`. The mock insurer exercises delayed acceptance using the same delivery event ID. [Verification run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52485175841) |
| Deployment configuration | Demo and staging Compose files validated, and the verification workflow rendered the Kubernetes base. Live cluster admission and rollout remain pending. |
| Release images | A release run built the API, worker and web images with the committed dependency locks and generated their SBOMs. The API image scan failed on high-severity Debian and Python package findings. The Playwright patch passed the npm audit in the same run. [Release run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52484901263) |
| Synthetic benchmark | All three training jobs ran on generated laptop claims. The first local model supported zero of three supported test claims. [Local baseline](synthetic-baseline-2026-12-29.md) · [Benchmark workflow run](https://github.com/karthikbalaji1111-wq/ocular-claim/actions/runs/52484411810) |
| Insurer staging and production acceptance | The sandbox integration, representative labeled holdout, and adjuster timing pilot remain pending. These are required to measure the challenge targets and approve a production release. |

On a Docker-enabled runner, run `sh scripts/check_demo.sh` from the repository root. The command starts the stack, waits for readiness, and exercises both the regular and human-only workflows. See the [verification workflow](../.github/workflows/verification.yml) for database and browser tests and the [release workflow](../.github/workflows/release-checks.yml) for locked builds, SBOMs and scans.

For real-mode prerequisites, use [industry deployment](industry-deployment.md). Run the [held-out benchmark](models.md#held-out-workflow-evaluation) with representative data before assessing the mandated performance targets.
