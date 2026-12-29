# Verification record

| Check | Result in this workspace |
| --- | --- |
| Evidence, model artifacts, transport policy and benchmark calculations | Ten standard-library tests passed |
| Insurer adapter | Three simulated HTTP tests passed with the locally cached httpx package. They covered OAuth refresh, persistent event identity, invalid tokens, retry delays and redirect rejection. |
| Source and schema | Python compiled to a writable temporary cache. TypeScript and TSX syntax transpiled with the local compiler. Previous targeted Pydantic checks covered supplemental intake and v1/v2 events. |
| Deployment configuration | Demo and staging Compose files validated. The Kubernetes base rendered with Kustomize. Live cluster admission and rollout remain pending. |
| Demo API and browser | Test paths cover intake, photos and overlays, supplemental evidence, retained revisions, human takeover during a pending or terminal analysis, insurer export and receipt deduplication. Running the stack here was blocked by Docker socket permissions. |
| Database, S3, and real-model compatibility tests | Tests cover lease fencing, outbox snapshots, attempt outcomes, versioned photo reads, and real framework execution with random local checkpoints. Docker could not start, and the package registry was unreachable. Native PostgreSQL could not allocate shared memory in the sandbox. |
| Lockfiles, dependency scans and SBOMs | The release workflow supplies these gates. Local lock generation failed on package registry DNS. |
| Insurer staging, labeled model results and review-time pilot | Pending the insurer sandbox, approved weights and representative adjudicated data. No live claims, production throughput, benchmark targets or release approval were verified here. |

On a Docker-enabled runner, run `sh scripts/check_demo.sh` from the repository root. The command starts the stack, waits for readiness, and exercises both the regular and human-only workflows. See the [verification workflow](../.github/workflows/verification.yml) for database and browser tests and the [release workflow](../.github/workflows/release-checks.yml) for locked builds, SBOMs and scans.

For real-mode prerequisites, use [industry deployment](industry-deployment.md). Run the [held-out benchmark](models.md#held-out-workflow-evaluation) with representative data before assessing the mandated performance targets.
