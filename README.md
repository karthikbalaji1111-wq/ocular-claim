# Insurance claim evidence review

A FastAPI and React workspace for reviewing laptop screen crack claims. It stores private photo evidence, analyzes claims in a background worker, and sends versioned adjuster decisions to an insurer adapter. The synthetic demo and real-model mode are explicitly separated.

## Run the local demo

From the repository root, with Docker and Compose running:

```sh
docker compose up --build -d
curl -f http://127.0.0.1:8000/readyz
docker compose exec -T -e DEMO_API=http://api:8000 api python -m scripts.demo seed
```

Open [the adjuster workspace](http://127.0.0.1:8080). It starts as the synthetic demo adjuster. Pick `DEMO-101-CRACK` to see the localized region and evidence references. Record a disposition with a reason and watch the export status. On the incomplete case, add a usable screen close-up and watch the assessment advance to a new evidence revision. The queue also contains an intact screen, an unusable close-up, unsupported water damage, and the same cracked photos with an independent history flag. Run `docker compose down` to stop the demo while retaining its volumes.

| Component | Local address |
| --- | --- |
| Adjuster web app | [localhost:8080](http://127.0.0.1:8080) |
| API schema and examples | [localhost:8000/docs](http://127.0.0.1:8000/docs) |
| API liveness and readiness | [healthz](http://127.0.0.1:8000/healthz), [readyz](http://127.0.0.1:8000/readyz) |
| Mock insurer | [localhost:8001/docs](http://127.0.0.1:8001/docs) |

Demo bearer credentials are `demo-adjuster`, `demo-claimant-alex`, `demo-claimant-sam`, and `demo-insurer-import`. Compose uses isolated synthetic demo credentials. Photo, storage and database keys stay server-side.

## Workflow and deployment

Intake validates the request, decodes JPEG/PNG photos, and stores normalized images in S3. PostgreSQL commits the claim and its queued job together. The worker evaluates image quality and required views, records detector boxes and source messages, then evaluates the versioned rules. The UI draws pixel-coordinate overlays and presents source references. The adjuster records a decision with a reason and may override the evidence recommendation. The immutable assessment and decision revision remain linked. An outbox job exports the review with a stable event ID.

- [Research, architecture tradeoffs, and production plan](docs/research-and-plan.md)
- [Industry deployment, insurer identity, and Kubernetes scaling](docs/industry-deployment.md)
- [Rollout, rollback, recovery, backup, and retention](docs/operations.md)
- [Insurer adapter, API contract, and sample payloads](docs/integration.md)
- [Annotation schema, detector training and evaluation, and artifact formats](docs/models.md)
- [Verification record](docs/verification.md)
- [Project completeness and industry deployment audit](docs/deployment-audit.md)

Staging composes separate API, model worker, web, database, and object storage services. The API and worker have separate image targets. The staging worker loads Faster R-CNN, a view classifier, and a seq2seq text model from local versioned artifacts. Staging uses insurer SSO and one authorized tenant. The inference worker verifies a model manifest, and delivery runs independently. Adjusters can take over stalled or failed analysis. The insurer contract records the explicit human-only state, while analysis readiness reports missing artifacts or worker availability.

## Verify

Run `sh scripts/check_demo.sh` from the repository root to build and start the synthetic stack, then exercise the API, supplemental evidence, human takeover, and mock insurer export.

```sh
python -m unittest discover -s tests -p test_core.py -v
python -m pip install -r requirements-test.txt
python -m pytest
docker compose exec -T -e DEMO_API=http://api:8000 -e DEMO_INSURER=http://insurer:8000 api \
  python -m scripts.demo verify
docker compose exec -T -e DEMO_API=http://api:8000 -e DEMO_INSURER=http://insurer:8000 api \
  python -m scripts.verify_manual
python -m scripts.load_demo --claims 30 --concurrency 4
```

The database integration tests expect a dedicated empty PostgreSQL database in `TEST_DATABASE_URL`. The GitHub Actions verification workflow starts the demo, checks intake through mock export, exercises interruption and retry on a dedicated database, and checks a rendered overlay and override with Playwright. Accuracy and review-time targets require trained artifacts, real adjudicated data, and a controlled adjuster pilot.
