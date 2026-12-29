"""Exercise human-only review against terminal and pending synthetic analysis jobs."""
import os
from uuid import uuid4

from claimreview.auth import DEMO_IDENTITIES
from claimreview.config import Settings, load_rules
from claimreview.db import connect
from claimreview.schema import ImportClaim
from claimreview.service import intake
from claimreview.storage import ObjectStore
from scripts.demo import ADJUSTER, IMPORT, cases, request, until


def verify(settings, rules, seed, terminal, api, insurer):
    payload = ImportClaim.model_validate(seed)
    bundle = settings.bundle(rules) if terminal else "synthetic-no-compatible-worker"
    with connect(settings) as conn:
        claim_id = intake(conn, ObjectStore(settings), DEMO_IDENTITIES[IMPORT], payload.external_claim_id,
                          payload, rules, importing=True, bundle=bundle)
        if terminal:
            # Commit the terminal fixture before a worker can reserve it.
            conn.execute(
                "UPDATE jobs SET status='failed',last_error='SYNTHETIC_MODEL_FAILURE',attempts=5,"
                "completed_at=now() WHERE claim_id=%s AND kind='analysis'", (claim_id,),
            )
    path = f"/api/v1/claims/{claim_id}"
    detail = request(api, path, ADJUSTER)
    assert detail["job"]["status"] == ("failed" if terminal else "queued") and detail["assessment"] is None
    review = {"decision": "MANUAL_REVIEW", "reason": "Human review during synthetic analysis unavailability.",
              "expected_revision": 0, "expected_evidence_revision": 1, "human_only": not terminal}
    if not terminal:
        request(api, path + "/dispositions", ADJUSTER, {**review, "human_only": False}, "wait", expected=409)
    event = request(api, path + "/dispositions", ADJUSTER, review, "human-only-review", expected=202)
    done = until(lambda: request(api, path, ADJUSTER),
                 lambda entry: entry["dispositions"][0]["delivery_status"] == "succeeded")
    assert done["dispositions"][0]["assessment_available"] is False
    assert done["job"]["last_error"] == ("SYNTHETIC_MODEL_FAILURE" if terminal else "HUMAN_TAKEOVER")
    receipt = request(insurer, "/reviews/" + event["event_id"], "demo-insurer-results")
    assert receipt["analysis_status"] == "unavailable" and receipt["assessment"] is None


def main():
    settings = Settings()
    if not settings.demo:
        raise SystemExit("This check requires APP_MODE=demo.")
    rules = load_rules(settings.rules_path)
    api = os.getenv("DEMO_API", "http://127.0.0.1:8000")
    insurer = os.getenv("DEMO_INSURER", "http://127.0.0.1:8001")
    fixtures = cases(f"FALLBACK-{uuid4().hex[:8]}")
    verify(settings, rules, fixtures[0], True, api, insurer)
    verify(settings, rules, fixtures[1], False, api, insurer)
    print("Verified insurer receipts for human-only review of terminal and pending synthetic analysis.")


if __name__ == "__main__":
    main()
