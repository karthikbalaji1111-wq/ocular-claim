import os
import uuid

import pytest

from claimreview.auth import Principal
from claimreview.config import Settings
from claimreview.db import connect, migrate
from claimreview.worker import fail, finish, reserve

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL for PostgreSQL integration tests")


def test_interruption_and_retry_do_not_duplicate_assessment():
    config = Settings(database_url=URL)
    migrate(config)
    claim_id, job_id = uuid.uuid4(), uuid.uuid4()
    try:
        with connect(config) as conn:
            conn.execute(
                "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
                "VALUES (%s,'test','alex',%s,'laptop','[]','[]','test')", (claim_id, str(claim_id)),
            )
            conn.execute("INSERT INTO jobs (id,claim_id,kind) VALUES (%s,%s,'analysis')", (job_id, claim_id))
        with connect(config) as conn:
            first = reserve(conn, "analysis")
            assert first["id"] == job_id
            assert fail(conn, first, 0.1, "ANALYSIS_ERROR")["status"] == "queued"
            conn.execute("UPDATE jobs SET available_at=now() WHERE id=%s", (job_id,))
        with connect(config) as conn:
            interrupted = reserve(conn, "analysis")
            conn.execute("UPDATE jobs SET lease_until=now()-interval '1 second' WHERE id=%s", (job_id,))
        with connect(config) as conn:
            retried = reserve(conn, "analysis")
            assert retried["attempts"] == 3
            finding = {"status": "SUPPORTED"}
            assert not finish(conn, interrupted, 0.2, {"version": "test"}, "test", finding)
            assert finish(conn, retried, 0.2, {"version": "test"}, "test", finding)
        with connect(config) as conn:
            assert reserve(conn, "analysis") is None
            assert conn.execute("SELECT count(*) AS n FROM assessments WHERE claim_id=%s", (claim_id,)).fetchone()["n"] == 1
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_permissions_reject_cross_owner_and_cross_tenant():
    from fastapi import HTTPException
    from claimreview.service import visible_claim

    config = Settings(database_url=URL)
    migrate(config)
    claim_id = uuid.uuid4()
    with connect(config) as conn:
        conn.execute(
            "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
            "VALUES (%s,'claims-test','alex',%s,'laptop','[]','[]','test')", (claim_id, str(claim_id)),
        )
        assert visible_claim(conn, Principal("alex", "claims-test", "claimant"), claim_id)["id"] == claim_id
        for principal in (Principal("sam", "claims-test", "claimant"), Principal("alex", "other", "adjuster")):
            with pytest.raises(HTTPException) as exc:
                visible_claim(conn, principal, claim_id)
            assert exc.value.status_code == 404
        conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_inference_bundle_fencing_and_stable_human_only_export():
    from psycopg.types.json import Jsonb

    from claimreview.schema import Disposition
    from claimreview.service import disposition, enqueue_analysis
    from claimreview.worker import event_payload

    config = Settings(database_url=URL)
    migrate(config)
    claim_id = uuid.uuid4()
    actor = Principal("reviewer", "test", "adjuster")
    try:
        with connect(config) as conn:
            conn.execute(
                "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
                "VALUES (%s,'test','alex',%s,'laptop','[]','[]','test')", (claim_id, str(claim_id)),
            )
            enqueue_analysis(conn, claim_id, 1, "test-approved")
        with connect(config) as conn:
            assert reserve(conn, "analysis", "test-other") is None
            assert reserve(conn, "analysis", "test-approved", "different-tenant") is None
            job = reserve(conn, "analysis", "test-approved", "test")
            assert job["claim_id"] == claim_id
            assert fail(conn, job, 0.1, "ANALYSIS_ERROR", permanent=True)["status"] == "failed"
        with connect(config) as conn:
            payload = Disposition(decision="MANUAL_REVIEW", reason="Human review after model failure.",
                                  expected_revision=0, expected_evidence_revision=1)
            identifier = disposition(conn, actor, claim_id, "fallback", payload)
            assert disposition(conn, actor, claim_id, "fallback", payload) == identifier
            recorded, tenant = event_payload(conn, identifier)
            assert tenant == "test"
            assert recorded["analysis_status"] == "unavailable" and recorded["assessment"] is None
            conn.execute("INSERT INTO assessments (claim_id,bundle,rules_version,finding) VALUES (%s,%s,%s,%s)",
                         (claim_id, "test-approved", "test", Jsonb({"status": "SUPPORTED"})))
            assert event_payload(conn, identifier) == (recorded, tenant)
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_intake_queues_the_declared_bundle_when_model_files_are_unavailable(monkeypatch, tmp_path):
    from dataclasses import replace
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from claimreview import api
    from claimreview.config import load_rules
    from scripts.demo import cases

    config = Settings(mode="real", database_url=URL, deployment_tenant="sandbox",
                      detector=str(tmp_path / "unavailable.pt"), model_version="det-v1",
                      view_version="view-v1", text_version="text-v1", model_manifest_sha256="a" * 64)
    fixture = cases()[0]
    external_id = str(uuid.uuid4())
    payload = {"external_claim_id": external_id, "item_type": fixture["item_type"],
               "messages": fixture["messages"], "photos": fixture["photos"]}
    objects = {}

    def put(key, data):
        objects[key] = data
        return "version-1"

    migrate(config)
    monkeypatch.setattr(api, "store_for", lambda _: SimpleNamespace(put=put))
    monkeypatch.setitem(api.app.dependency_overrides, api.settings, lambda: config)
    monkeypatch.setitem(api.app.dependency_overrides, api.principal, lambda: Principal("alex", "sandbox", "claimant"))
    try:
        with TestClient(api.app) as client:
            assert client.get("/readyz").json()["reason"] == "MODEL_ARTIFACTS_UNAVAILABLE"
            first = client.post("/api/v1/claims", json=payload, headers={"Idempotency-Key": external_id})
            repeated = client.post("/api/v1/claims", json=payload, headers={"Idempotency-Key": external_id})
            assert first.status_code == repeated.status_code == 202
            assert first.json() == repeated.json()
            assert len(objects) == len(payload["photos"])

            invalid = replace(config, model_manifest_sha256="unapproved")
            monkeypatch.setitem(api.app.dependency_overrides, api.settings, lambda: invalid)
            unavailable = client.post("/api/v1/claims", json=payload, headers={"Idempotency-Key": "invalid-bundle"})
            assert unavailable.status_code == 503
        with connect(config) as conn:
            job = conn.execute("SELECT status,requested_bundle FROM jobs WHERE claim_id=%s",
                               (first.json()["claim_id"],)).fetchone()
            assert job == {"status": "queued", "requested_bundle": config.bundle(load_rules(config.rules_path))}
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE tenant='sandbox' AND external_id=%s", (external_id,))


def test_real_supported_disposition_requires_and_records_device_confirmation(monkeypatch):
    from fastapi.testclient import TestClient

    from claimreview import api
    from claimreview.service import enqueue_analysis

    config = Settings(mode="real", database_url=URL, deployment_tenant="sandbox")
    claim_id = uuid.uuid4()
    actor = Principal("reviewer", "sandbox", "adjuster")
    migrate(config)
    monkeypatch.setitem(api.app.dependency_overrides, api.settings, lambda: config)
    monkeypatch.setitem(api.app.dependency_overrides, api.principal, lambda: actor)
    try:
        with connect(config) as conn:
            conn.execute(
                "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
                "VALUES (%s,'sandbox','alex',%s,'laptop','[]','[]','test')", (claim_id, str(claim_id)),
            )
            enqueue_analysis(conn, claim_id, 1, "test-approved")
        path = f"/api/v1/claims/{claim_id}/dispositions"
        headers = {"Idempotency-Key": "device-confirmation"}
        review = {"decision": "SUPPORTED", "reason": "Checked the covered device against the submitted evidence.",
                  "expected_revision": 0, "human_only": True}
        with TestClient(api.app) as client:
            rejected = client.post(path, json=review, headers=headers)
            assert rejected.status_code == 422
            assert "insured device" in rejected.json()["detail"]
            review["device_match_confirmed"] = True
            result = client.post(path, json=review, headers=headers)
            assert result.status_code == 202
            repeated = client.post(path, json=review, headers=headers)
            assert repeated.status_code == 202 and repeated.json() == result.json()
            detail = client.get(f"/api/v1/claims/{claim_id}")
            assert detail.json()["dispositions"][0]["device_match_confirmed"] is True
        with connect(config) as conn:
            audit = conn.execute("SELECT details FROM audit WHERE claim_id=%s AND action='disposition_recorded'",
                                 (claim_id,)).fetchone()
            assert audit["details"]["device_match_confirmed"] is True
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_claimant_sees_requested_views_without_internal_findings(monkeypatch):
    from fastapi.testclient import TestClient

    from claimreview import api
    from claimreview.schema import Disposition
    from claimreview.service import disposition, enqueue_analysis

    config = Settings(mode="demo", database_url=URL)
    claim_id = uuid.uuid4()
    migrate(config)
    monkeypatch.setitem(api.app.dependency_overrides, api.settings, lambda: config)
    try:
        with connect(config) as conn:
            conn.execute(
                "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
                "VALUES (%s,'demo','alex',%s,'laptop','[]','[\"repeat_claims_30d\"]','test')", (claim_id, str(claim_id)),
            )
            enqueue_analysis(conn, claim_id, 1, "evidence-request-test")
            job = reserve(conn, "analysis", "evidence-request-test", "demo")
            finding = {"status": "MORE_EVIDENCE_REQUIRED", "missing_views": ["screen_closeup"]}
            assert finish(conn, job, 0.2, {"version": "test"}, "evidence-request-test", finding)

        path = f"/api/v1/claims/{claim_id}"
        headers = {"Authorization": "Bearer demo-claimant-alex"}
        with TestClient(api.app) as client:
            response = client.get(path, headers=headers)
            assert response.status_code == 200
            claim = response.json()
            assert claim["evidence_request"] == {"evidence_revision": 1, "requested_views": ["screen_closeup"]}
            assert "history_flags" not in claim["claim"] and "assessment" not in claim
            assert client.get(path, headers={"Authorization": "Bearer demo-claimant-sam"}).status_code == 404

            with connect(config) as conn:
                actor = Principal("reviewer", "demo", "adjuster")
                review = Disposition(decision="MANUAL_REVIEW", reason="Reviewed in the insurer's system.",
                                     expected_revision=0)
                disposition(conn, actor, claim_id, "close-request", review)
            assert client.get(path, headers=headers).json()["evidence_request"] is None
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_human_takeover_fences_an_active_analysis_and_stabilizes_outbox():
    import json

    import httpx

    from claimreview.api import detail
    from claimreview.insurer import InsurerClient
    from claimreview.schema import Disposition
    from claimreview.service import disposition, enqueue_analysis
    from claimreview.worker import process, snapshot_event

    config = Settings(mode="demo", database_url=URL, insurer_url="https://sandbox.example/reviews",
                      insurer_token="synthetic")
    migrate(config)
    claim_id = uuid.uuid4()
    actor = Principal("operator", "test", "adjuster")
    requests = []

    def receiver(request):
        requests.append((request.headers["Idempotency-Key"], json.loads(request.content)))
        if len(requests) == 1:
            return httpx.Response(202, headers={"Retry-After": "90"})
        return httpx.Response(201)

    insurer = InsurerClient(config, httpx.MockTransport(receiver))
    try:
        with connect(config) as conn:
            conn.execute(
                "INSERT INTO claims (id,tenant,owner,external_id,item,messages,history_flags,input_digest) "
                "VALUES (%s,'test','alex',%s,'laptop','[]','[]','test')", (claim_id, str(claim_id)),
            )
            enqueue_analysis(conn, claim_id, 1, "takeover-test")
        with connect(config) as conn:
            analysis = reserve(conn, "analysis", "takeover-test")
        with connect(config) as conn:
            decision = Disposition(decision="MANUAL_REVIEW", reason="Time-sensitive manual review.",
                                   expected_revision=0, human_only=True)
            event_id = disposition(conn, actor, claim_id, "takeover", decision)
            assert disposition(conn, actor, claim_id, "takeover", decision) == event_id
        with connect(config) as conn:
            assert not finish(conn, analysis, 1.0, {"version": "test"}, "takeover-test", {"status": "SUPPORTED"})
            attempt = conn.execute("SELECT outcome FROM job_attempts WHERE lease_token=%s",
                                   (analysis["lease_token"],)).fetchone()
            assert attempt["outcome"] == "superseded"
            delivery = reserve(conn, "delivery")
            event = snapshot_event(conn, delivery)
            assert event[0]["analysis_status"] == "unavailable"
            assert event[0]["event_id"] == str(event_id)
        process(config, None, None, None, None, delivery, insurer)
        review = detail(claim_id, config, actor)["dispositions"][0]
        assert review["delivery_job_id"] == delivery["id"]
        assert review["delivery_error"] == "INSURER_CONFIRMATION_PENDING"
        with connect(config) as conn:
            status = conn.execute("SELECT status,last_error,available_at>now() AS deferred FROM jobs WHERE id=%s",
                                  (delivery["id"],)).fetchone()
            assert status == {"status": "queued", "last_error": "INSURER_CONFIRMATION_PENDING", "deferred": True}
            assert not conn.execute("SELECT 1 FROM audit WHERE claim_id=%s AND action='review_exported'",
                                    (claim_id,)).fetchone()
            conn.execute("UPDATE jobs SET available_at=now() WHERE id=%s", (delivery["id"],))
            retry = reserve(conn, "delivery")
            assert retry["id"] == delivery["id"]
            assert snapshot_event(conn, retry) == event
        process(config, None, None, None, None, retry, insurer)
        assert detail(claim_id, config, actor)["dispositions"][0]["delivery_error"] is None
        with connect(config) as conn:
            outcomes = conn.execute("SELECT outcome FROM job_attempts WHERE job_id=%s ORDER BY attempt_no",
                                    (delivery["id"],)).fetchall()
            assert [row["outcome"] for row in outcomes] == ["retry", "succeeded"]
            assert conn.execute("SELECT status,last_error FROM jobs WHERE id=%s", (delivery["id"],)).fetchone() == {
                "status": "succeeded", "last_error": None,
            }
        assert requests == [(str(event_id), event[0])] * 2
    finally:
        insurer.close()
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))


def test_mock_insurer_keeps_pending_events_idempotent(monkeypatch):
    from fastapi.testclient import TestClient

    from claimreview.mock_insurer import app, ensure_table
    from claimreview.schema import ReviewEvent

    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setenv("INSURER_RESULTS_TOKEN", "synthetic-receiver-token")
    monkeypatch.setenv("MOCK_INSURER_ACK_DELAY_SECONDS", "90")
    monkeypatch.setenv("DATABASE_URL", URL)
    event_id = str(uuid.uuid4())
    event = ReviewEvent.model_validate({
        "schema_version": 2, "event_type": "claim.evidence_review.recorded", "event_id": event_id,
        "tenant": "demo", "external_claim_id": "test-receipt", "revision": 1, "analysis_status": "unavailable",
        "review": {"decision": "MANUAL_REVIEW", "reason": "Synthetic manual disposition", "overrides": False,
                   "adjuster_id": "demo-reviewer", "recorded_at": "2026-12-29T00:00:00Z"},
        "assessment": None,
    }).wire_payload()
    headers = {"Authorization": "Bearer synthetic-receiver-token", "Idempotency-Key": event_id}
    receipt_path = f"/reviews/{event_id}"
    config = Settings()
    with connect(config) as conn:
        ensure_table(conn)
    try:
        with TestClient(app) as client:
            first = client.post("/reviews", json=event, headers=headers)
            assert first.status_code == 202 and 0 < int(first.headers["Retry-After"]) <= 90
            assert client.post("/reviews", json=event, headers=headers).status_code == 202
            assert client.get(receipt_path, headers=headers).status_code == 404
            conflict = {**event, "external_claim_id": "another-claim"}
            assert client.post("/reviews", json=conflict, headers=headers).status_code == 409

            with connect(config) as conn:
                conn.execute("UPDATE mock_receipts SET available_at=now() WHERE id=%s", (event_id,))
            assert client.post("/reviews", json=event, headers=headers).status_code == 200
            assert client.get(receipt_path, headers=headers).json() == event
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM mock_receipts WHERE id=%s", (event_id,))
