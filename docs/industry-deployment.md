# Industry deployment and release verification

Use one deployment per insurer tenant. The API rejects access tokens from other tenants after issuer and audience validation. Delivery rechecks the claim tenant before sending and v2 events include the tenant. Keep synthetic databases, object stores, tokens and external endpoints isolated from real claims.

## State transitions and evidence

- Intake creates evidence revision 1 and a queued analysis job pinned to the configured rules, model versions and manifest digest. The API can accept evidence while model files are offline. A worker must verify those artifacts before it can claim matching work. One completed assessment is retained per evidence revision.
- A machine or adjuster decision of `MORE_EVIDENCE_REQUIRED` opens supplemental intake. An owner, adjuster, or authorized insurer service submits new photos with new source IDs and the expected evidence revision. The existing photos remain available, the same request can be retried, and the new revision receives its own assessment.
- A terminal analysis error opens the human-only form. An adjuster can also take over a queued or running analysis explicitly. The transaction revokes its worker lease and records the takeover. The adjuster records a decision and a reason. The export includes `analysis_status: "unavailable"` with `assessment: null`, even if an operator later recovers the failed model job. Pending analysis still waits for completion or terminal failure.
- The API accepts decisions only against the current evidence revision and expected disposition revision. Delivery preserves the disposition sequence and its original evidence context. Existing v1 events retain their original JSON shape on delivery or redrive.
- New photos retain original and normalized image digests. Staging and Kubernetes require versioned evidence storage and persist the exact version returned by S3. Analysis and the adjuster interface verify normalized bytes against their digest. The insurer's approved system of record must retain original files where required under its evidence policy. [S3 object version access](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html), [HTTP digest fields](https://www.rfc-editor.org/rfc/rfc9530)

## Environment requirements

| Capability | Supply before staging |
| --- | --- |
| Identity | Issuer, authorized JWKS URL, RS256 access-token audience, `sub`, `tenant`, `role`, `iat` and `exp`. Register a public browser client for Authorization Code + PKCE, exact redirects `https://<review-host>/oidc/callback` and `https://<review-host>` (logout), API audience, and CORS for browser discovery and token exchange. `OIDC_BROWSER_ORIGIN` must match the IdP's HTTPS origin. Browser tokens are kept in memory. [OIDC browser library](https://authts.github.io/oidc-client-ts/) |
| PostgreSQL | PostgreSQL 17 or an approved compatible service with TLS, backups and an appropriately sized connection budget. Provision migration, API, analysis and delivery roles, then run migrations and [grants](../deploy/runtime-grants.sql). Use a connection pooler if replica count and upload concurrency require it. Preserve advisory locks and normal transactional behavior. |
| Object storage | Private versioned bucket with an approved encryption, access logging, retention and legal hold policy. API requires Get/Put and bucket versioning readiness access. API and analysis need `s3:GetObjectVersion` for reads by version. Preflight checks bucket versioning. Use scoped workload identity or separate secrets. Configure S3 default region and endpoint. An empty `S3_ENDPOINT` uses the Boto3 provider default. [Boto3 credential chain](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html) |
| Models | Detector, view classifier, transformer artifacts and model cards described in [models](models.md). Place them in a frozen release directory and run `python -m scripts.model_manifest /path/to/release`. Set `MODEL_MANIFEST_SHA256` to the returned value in the release configuration. The inference worker verifies the full directory inventory before loading. |
| Insurer API | An approved HTTPS sandbox endpoint and an OAuth client or static service bearer token. Import tokens must carry `role=insurer` and bind to the deployment tenant. Verify receipt durability and duplicate-event handling against [the contract](integration.md). OAuth client credentials are supported. Configure an insurer-approved transport adapter if mutual TLS is required. |
| Images | Build API, CPU model worker and web from the supplied Dockerfiles. The release workflow uses the committed Linux amd64 Python locks and the npm lock, exercises the model image and demo, emits SBOMs and scans the three images. Approve the release and deploy immutable image digests. Set per-environment credentials through the platform secret manager. |

## Deploy to staging

For a single host, copy [the example environment](../deploy/staging.env.example) to an untracked `.env.staging`, fill the values above, and publish the three images. Managed PostgreSQL and object storage are the default. The `local-db` and `synthetic-storage` Compose profiles are for isolated tests. The synthetic store uses [SeaweedFS mini](https://github.com/seaweedfs/seaweedfs/wiki/Quick-Start-with-weed-mini) with configured administrator credentials and a separate volume. To upgrade a local demo created with the previous storage server, seed the new synthetic store or explicitly migrate old objects to it before reusing its PostgreSQL volume.

```sh
docker build --platform linux/amd64 --build-arg REQUIRE_LOCKS=1 --target api -t registry.example/claimreview-api:release .
docker build --platform linux/amd64 --build-arg REQUIRE_LOCKS=1 --target worker -t registry.example/claimreview-worker:release .
docker build --platform linux/amd64 --build-arg REQUIRE_LOCKS=1 -t registry.example/claimreview-web:release web
docker compose --env-file .env.staging -f deploy/staging.compose.yaml run --rm migrate
# Apply deploy/runtime-grants.sql as the database owner after creating the login roles.
docker compose --env-file .env.staging -f deploy/staging.compose.yaml up -d
docker compose --env-file .env.staging -f deploy/staging.compose.yaml exec -T api \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/readyz').read().decode())"
```

Place the web service behind a trusted TLS ingress. The Compose port binds to loopback. Internal API probes are `/healthz` for process health, `/servingz` for web API and database availability, and `/readyz` for model, object store and analysis worker readiness. The API remains usable for human review when analysis is offline.

Run `sh scripts/lock_release.sh` with registry access when updating release dependencies and review the changed locks in Git. The default local demo build still installs native Python dependencies for its host architecture.

## Scale on Kubernetes

The [Kustomize base](../deploy/kubernetes/kustomization.yaml) includes separate Deployments, service accounts, an API ingress policy, autoscaling, disruption budgets, and a migration Job. It targets managed PostgreSQL and object storage. Provide ingress, certificate, storage, secret integration and the Metrics Server for your cluster. Set `claimreview-models` to a versioned, populated volume that supports read-only mounts across nodes. Copy [the ingress example](../deploy/kubernetes/ingress.example.yaml), set the approved domain and ingress class, and configure the controller’s upload ceiling, throttling and TLS.

Configure these objects before applying the overlay:

| Kubernetes object | Required fields |
| --- | --- |
| ConfigMap `claimreview-runtime` | `APP_MODE=real`, `DEPLOYMENT_TENANT`, `S3_BUCKET`, `S3_ENDPOINT`, `AWS_DEFAULT_REGION`, `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL`, `OIDC_BROWSER_CLIENT_ID`, `OIDC_BROWSER_SCOPE`, `OIDC_BROWSER_ORIGIN` |
| ConfigMap `claimreview-model` | `DETECTOR_PATH=/models/detector.pt`, `VIEW_MODEL_DIR=/models/view`, `TRANSFORMER_DIR=/models/text`, `MODEL_MANIFEST=/models/manifest.json`, `MODEL_MANIFEST_SHA256`, and `MODEL_VERSION`, `VIEW_MODEL_VERSION`, `TEXT_MODEL_VERSION` |
| Secret `claimreview-migrator` | Migration `DATABASE_URL` |
| Secret `claimreview-api` | API `DATABASE_URL`, `PHOTO_GRANT_SECRET`, storage credentials if workload identity is unavailable |
| Secret `claimreview-analysis` | Analysis `DATABASE_URL`, separate storage credentials if needed |
| Secret `claimreview-delivery` | Delivery `DATABASE_URL`, `INSURER_RESULTS_URL`, and either `INSURER_RESULTS_TOKEN` or `INSURER_TOKEN_URL`, `INSURER_CLIENT_ID`, `INSURER_CLIENT_SECRET`, and optional `INSURER_SCOPE` |

Use an environment overlay to replace example images with approved digests. Apply the namespace and the migration Job first, wait for its completion, and apply runtime grants before deploying the app. Use a new migration Job name when adding a migration. Reconcile the full Kustomize overlay and wait for the four deployments. Configure ingress rate and body limits, trusted TLS, and network controls through the insurer's platform. Confirm the probe paths and the private metrics scrape route.

CPU-based replica ranges are starting values. Measure queue wait and throughput with representative images and configured model artifacts. Track `claimreview_unserved_analysis_jobs`, queue oldest age, terminal failures, delivery latency, database connections, and model resource usage. Use a queue-depth or age metrics adapter to scale workers in response to sustained backlog. Tune capacity and replicas against observed load and the database budget. [Kubernetes autoscaling](https://kubernetes.io/docs/concepts/workloads/autoscaling/horizontal-pod-autoscale/)

## Production preflight and staging smoke

The release workflow boots the candidate images in an isolated Compose network with generated photos and model fixtures. It uses separate PostgreSQL runtime roles, versioned S3 objects, signed tenant credentials, and a mock receiver with TLS and durable receipts. The test verifies cross-tenant and cross-user boundaries, protected photo access, the real model execution path, and retry after a pending acknowledgment. The browser demo suite runs separately.

After building the candidate images, run the same check on a Docker-enabled host with the Python dependencies installed:

```sh
python -m scripts.verify_staging_stack --api claimreview-api:candidate \
  --worker claimreview-worker:candidate --web claimreview-web:candidate
```

Run `python -m scripts.preflight <api|analysis|delivery> --production` inside the corresponding container. It checks the deployed role's configuration, PostgreSQL TLS connection settings and migrations, storage access where needed, and the identity discovery and model manifest appropriate to that role. It does not import claims or contact the insurer's review receiver.

After preflight, use approved sandbox records and credentials to test the receiver. The smoke command imports an explicitly supplied sample, checks retry idempotency and protected evidence, waits for the expected real-model status, and records an adjuster disposition. It emits the claim and event IDs for receipt reconciliation. Its fixture and credentials must belong to a dedicated insurer sandbox tenant.

```sh
python -m scripts.staging_smoke approved-sandbox-claim.json \
  --api https://claims-sandbox.example.com --tenant insurer-sandbox --expected SUPPORTED --confirm-device-match
```

Set `STAGING_IMPORT_TOKEN` and `STAGING_ADJUSTER_TOKEN` in the command environment from the sandbox secret source. Confirm the reported event ID with the sandbox receiver. Run separate negative tests for wrong-tenant access, revoked credentials, unavailable weights, and receiver retries.

## Release gates

1. Run the synthetic API, PostgreSQL, and browser suites on a Docker-enabled runner. Verify both supplemental evidence and human-only insurer export. Run the synthetic burst test to collect baseline intake and completion latency.
2. Conduct a real-mode staging run using approved artifacts and insurer sandbox credentials. Verify cross-user and wrong-tenant rejection, browser SSO, private storage, model availability, result receipt and retry idempotency.
3. Prove a coordinated rollback, lost-receipt retry, failed dependency fallback, backup restore, and agreed operational objectives at measured representative load. Test the applicable privacy, retention, access and evidence policies.
4. Run the representative labeled benchmark and controlled adjuster pilot in [models](models.md) and [the research plan](research-and-plan.md). Approve the metric and thresholds, intended use, human oversight and escalation procedures before live claims.

The deployment files and synthetic checks are supplied for validation. A production release requires the signed results of these gates.
