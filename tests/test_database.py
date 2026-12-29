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


def test_human_takeover_fences_an_active_analysis_and_stabilizes_outbox():
    from claimreview.schema import Disposition
    from claimreview.service import disposition, enqueue_analysis
    from claimreview.worker import snapshot_event

    config = Settings(database_url=URL)
    migrate(config)
    claim_id = uuid.uuid4()
    actor = Principal("operator", "test", "adjuster")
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
            assert fail(conn, delivery, 1.0, "NETWORK", retry_delay=0)["status"] == "queued"
        with connect(config) as conn:
            retry = reserve(conn, "delivery")
            assert retry["id"] == delivery["id"]
            assert snapshot_event(conn, retry) == event
            assert finish(conn, retry, 0.5, None, None, None)
            outcomes = conn.execute("SELECT outcome FROM job_attempts WHERE job_id=%s ORDER BY attempt_no",
                                    (delivery["id"],)).fetchall()
            assert [row["outcome"] for row in outcomes] == ["retry", "succeeded"]
    finally:
        with connect(config) as conn:
            conn.execute("DELETE FROM claims WHERE id=%s", (claim_id,))
