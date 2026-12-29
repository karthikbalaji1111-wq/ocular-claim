import json
import logging
import os
import random
import signal
import threading
import time
import uuid
from pathlib import Path

from psycopg.types.json import Jsonb

from claimreview.artifacts import validate_manifest
from claimreview.config import Secodexttings, load_rules
from claimreview.db import audit, connect
from claimreview.evidence import analyze
from claimreview.insurer import DeliveryError, InsurerClient
from claimreview.models import load_models
from claimreview.schema import Assessment, ReviewEvent
from claimreview.storage import ObjectStore

ATTEMPTS = 5
LEASE_SECONDS = 300
LOG = logging.getLogger("claimreview.worker")


def log(event, **fields):
    LOG.info(json.dumps({"event": event, **fields}, default=str))


def reserve(conn, kind, bundle=None, tenant=None):
    conn.execute(
        """
        WITH expired AS (
          SELECT j.id,j.lease_token FROM jobs j WHERE j.kind=%s AND j.status='running' AND j.lease_until<=now()
            AND j.attempts>=%s AND (%s::text IS NULL OR j.requested_bundle IS NULL OR j.requested_bundle=%s)
            AND (%s::text IS NULL OR EXISTS (SELECT 1 FROM claims c WHERE c.id=j.claim_id AND c.tenant=%s))
          ORDER BY lease_until LIMIT 50 FOR UPDATE SKIP LOCKED
        ), terminal AS (
          UPDATE jobs j SET status='failed',completed_at=now(),last_error='LEASE_EXPIRED',
            lease_token=NULL,lease_until=NULL
          FROM expired WHERE j.id=expired.id RETURNING expired.lease_token
        )
        UPDATE job_attempts a SET finished_at=now(),outcome='expired',error_code='LEASE_EXPIRED'
        FROM terminal WHERE a.lease_token=terminal.lease_token AND a.finished_at IS NULL
        """,
        (kind, ATTEMPTS, bundle, bundle, tenant, tenant),
    )
    token = uuid.uuid4()
    return conn.execute(
        """
        WITH candidate AS (
          SELECT j.id,j.lease_token AS previous_lease FROM jobs j
          WHERE j.kind=%s AND j.attempts<%s
            AND (%s::text IS NULL OR j.requested_bundle IS NULL OR j.requested_bundle=%s)
            AND (%s::text IS NULL OR EXISTS (SELECT 1 FROM claims c WHERE c.id=j.claim_id AND c.tenant=%s))
            AND ((j.status='queued' AND j.available_at<=now())
              OR (j.status='running' AND j.lease_until<=now()))
            AND (j.kind='analysis' OR NOT EXISTS (
              SELECT 1 FROM jobs p JOIN dispositions older ON older.id=p.event_id
              JOIN dispositions latest ON latest.id=j.event_id
              WHERE p.claim_id=j.claim_id AND older.revision<latest.revision AND p.status<>'succeeded'
            ))
          ORDER BY j.available_at,j.created_at,j.id
          LIMIT 1 FOR UPDATE OF j SKIP LOCKED
        ), picked AS (
          UPDATE jobs j SET status='running',attempts=j.attempts+1,lease_token=%s,
            lease_until=now()+make_interval(secs => %s),requested_bundle=coalesce(j.requested_bundle,%s)
          FROM candidate WHERE j.id=candidate.id RETURNING j.*,candidate.previous_lease
        ), interrupted AS (
          UPDATE job_attempts a SET finished_at=now(),outcome='expired',error_code='LEASE_EXPIRED'
          FROM picked WHERE a.lease_token=picked.previous_lease AND a.finished_at IS NULL
        ), started AS (
          INSERT INTO job_attempts (lease_token,job_id,attempt_no)
          SELECT lease_token,id,attempts FROM picked
        )
        SELECT * FROM picked
        """, (kind, ATTEMPTS, bundle, bundle, tenant, tenant, token, LEASE_SECONDS, bundle),
    ).fetchone()


def finish_attempt(conn, job, duration, outcome, error_code=None):
    conn.execute(
        "UPDATE job_attempts SET finished_at=now(),outcome=%s,duration_seconds=%s,error_code=%s "
        "WHERE lease_token=%s AND finished_at IS NULL",
        (outcome, duration, error_code, job["lease_token"]),
    )


def finish(conn, job, duration, rules, bundle, finding):
    row = conn.execute(
        "UPDATE jobs SET status='succeeded',completed_at=now(),elapsed_seconds=%s,last_error=NULL,"
        "lease_until=NULL,lease_token=NULL WHERE id=%s AND status='running' AND lease_token=%s "
        "AND lease_until>now() RETURNING id",
        (duration, job["id"], job["lease_token"]),
    ).fetchone()
    if not row:
        return False
    finish_attempt(conn, job, duration, "succeeded")
    if job["kind"] == "analysis":
        conn.execute("INSERT INTO assessments (claim_id,bundle,rules_version,finding,evidence_revision) VALUES (%s,%s,%s,%s,%s)",
                     (job["claim_id"], bundle, rules["version"], Jsonb(finding), job["evidence_revision"]))
        audit(conn, job["claim_id"], "worker", "assessment_created",
              {"status": finding["status"], "bundle": bundle, "rules_version": rules["version"],
               "evidence_revision": job["evidence_revision"]})
    else:
        audit(conn, job["claim_id"], "worker", "review_exported", {"event_id": str(job["event_id"])})
    return True


def fail(conn, job, duration, error_code, permanent=False, retry_delay=None):
    terminal = permanent or job["attempts"] >= ATTEMPTS
    delay = retry_delay if retry_delay is not None else min(300, 2 ** job["attempts"])
    result = conn.execute(
        "UPDATE jobs SET status=%s,available_at=now()+make_interval(secs => %s),"
        "completed_at=CASE WHEN %s THEN now() ELSE NULL END,elapsed_seconds=%s,"
        "last_error=%s,lease_token=NULL,lease_until=NULL "
        "WHERE id=%s AND lease_token=%s AND status='running' AND lease_until>now() RETURNING status",
        ("failed" if terminal else "queued", delay, terminal, duration,
         error_code, job["id"], job["lease_token"]),
    ).fetchone()
    if result:
        finish_attempt(conn, job, duration, "failed" if terminal else "retry", error_code)
    return result


def event_payload(conn, event_id):
    row = conn.execute(
        "SELECT d.*,c.external_id,c.tenant,a.finding FROM dispositions d JOIN claims c ON c.id=d.claim_id "
        "LEFT JOIN assessments a ON a.claim_id=c.id AND a.evidence_revision=d.evidence_revision "
        "AND d.assessment_available WHERE d.id=%s", (event_id,),
    ).fetchone()
    return ReviewEvent.model_validate({
        "schema_version": row["event_schema_version"],
        "tenant": row["tenant"],
        "evidence_revision": row["evidence_revision"],
        "analysis_status": "completed" if row["assessment_available"] else "unavailable",
        "event_type": "claim.evidence_review.recorded",
        "event_id": str(row["id"]),
        "external_claim_id": row["external_id"],
        "revision": row["revision"],
        "review": {"decision": row["decision"], "reason": row["reason"], "overrides": row["overrides"],
                   "adjuster_id": row["actor"], "recorded_at": row["created_at"].isoformat()},
        "assessment": {key: row["finding"][key] for key in (
            "status", "reasons", "versions", "rules_version", "rules_digest", "mode")} if row["finding"] else None,
    }).wire_payload(), row["tenant"]


def snapshot_event(conn, job):
    leased = conn.execute(
        "SELECT j.outbound_payload,c.tenant FROM jobs j JOIN claims c ON c.id=j.claim_id "
        "WHERE j.id=%s AND j.status='running' AND j.lease_token=%s AND j.lease_until>now() FOR UPDATE OF j",
        (job["id"], job["lease_token"]),
    ).fetchone()
    if not leased:
        return None
    if leased["outbound_payload"] is not None:
        return leased["outbound_payload"], leased["tenant"]
    payload, tenant = event_payload(conn, job["event_id"])
    conn.execute("UPDATE jobs SET outbound_payload=%s WHERE id=%s", (Jsonb(payload), job["id"]))
    return payload, tenant


def process(settings, store, models, rules, bundle, job, insurer):
    started = time.monotonic()
    try:
        with connect(settings) as conn:
            if job["kind"] == "analysis":
                claim = conn.execute("SELECT * FROM claims WHERE id=%s", (job["claim_id"],)).fetchone()
                photos = conn.execute("SELECT * FROM photos WHERE claim_id=%s AND evidence_revision<=%s "
                                      "ORDER BY upload_id", (job["claim_id"], job["evidence_revision"])).fetchall()
            else:
                snapshot = snapshot_event(conn, job)
                if snapshot is None:
                    log("job_lease_lost", kind=job["kind"], job_id=job["id"], attempt=job["attempts"])
                    return
                event, tenant = snapshot
        if job["kind"] == "analysis":
            finding = Assessment.model_validate(analyze(claim, photos, store, models, rules, settings)).model_dump(mode="json")
        else:
            if not settings.demo and tenant != settings.deployment_tenant:
                raise DeliveryError("INSURER_TENANT_MISMATCH", False)
            insurer.send(event)
            finding = None
        duration = round(time.monotonic() - started, 3)
        with connect(settings) as conn:
            completed = finish(conn, job, duration, rules, bundle, finding)
        log("job_completed" if completed else "job_lease_lost", kind=job["kind"], job_id=job["id"],
            attempt=job["attempts"], duration_seconds=duration, bundle=bundle)
    except Exception as exc:
        duration = round(time.monotonic() - started, 3)
        delivery_error = exc if isinstance(exc, DeliveryError) else None
        permanent = delivery_error is not None and not delivery_error.retryable
        code = delivery_error.code if delivery_error else (
            "DELIVERY_ERROR" if job["kind"] == "delivery" else "ANALYSIS_ERROR"
        )
        delay = min(300, 2 ** job["attempts"]) + random.uniform(0, 1)
        if delivery_error and delivery_error.retry_after is not None:
            delay = max(delay, delivery_error.retry_after)
        with connect(settings) as conn:
            state = fail(conn, job, duration, code, permanent, delay)
        log("job_failed", kind=job["kind"], job_id=job["id"], bundle=bundle,
            attempt=job["attempts"], duration_seconds=duration, error_code=code,
            next_status=state["status"] if state else "lease_lost", exception=type(exc).__name__)


def heartbeat(settings, identifier, bundle, stop):
    while not stop.is_set():
        try:
            with connect(settings) as conn:
                conn.execute(
                    "INSERT INTO worker_health VALUES (%s,%s,now()) "
                    "ON CONFLICT (id) DO UPDATE SET updated_at=excluded.updated_at,bundle=excluded.bundle",
                    (identifier, bundle),
                )
                conn.execute("DELETE FROM worker_health WHERE updated_at<now()-interval '1 day'")
        except Exception as exc:
            log("heartbeat_failed", exception=type(exc).__name__)
        stop.wait(10)


def watchdog():
    log("job_execution_timeout")
    os._exit(1)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    marker = os.getenv("WORKER_READY_FILE")
    ready_file = Path(marker) if marker else None
    try:
        if ready_file:
            ready_file.unlink(missing_ok=True)
        kinds = {"all": ("delivery", "analysis"), "analysis": ("analysis",), "delivery": ("delivery",)}
        active_kinds = kinds[settings.worker_kind]
        if not settings.demo and not settings.deployment_tenant:
            raise ValueError("Real workers require a deployment tenant")
        rules = models = store = bundle = insurer = None
        if "analysis" in active_kinds:
            settings.check_models()
            rules = load_rules(settings.rules_path)
            if not settings.demo:
                validate_manifest(settings, verify_files=True)
            models = load_models(settings, rules)
            store = ObjectStore(settings)
            bundle = settings.bundle(rules)
        if "delivery" in active_kinds:
            settings.check_delivery()
            insurer = InsurerClient(settings)
        if ready_file:
            ready_file.write_text("ready\n")
    except Exception as exc:
        LOG.error(json.dumps({"event": "worker_configuration_error", "exception": type(exc).__name__}))
        return 1
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    identifier, health = uuid.uuid4(), None
    if bundle:
        health = threading.Thread(target=heartbeat, args=(settings, identifier, bundle, stop), daemon=True)
        health.start()
    log("worker_started", mode=settings.mode, bundle=bundle, kinds=active_kinds)
    try:
        while not stop.is_set():
            processed = False
            for kind in active_kinds:
                if stop.is_set():
                    break
                try:
                    with connect(settings) as conn:
                        job = reserve(conn, kind, bundle if kind == "analysis" else None,
                                      None if settings.demo else settings.deployment_tenant)
                    if job:
                        processed = True
                        timer = threading.Timer(LEASE_SECONDS - 20, watchdog)
                        timer.daemon = True
                        timer.start()
                        try:
                            process(settings, store, models, rules, bundle, job, insurer)
                        finally:
                            timer.cancel()
                except Exception as exc:
                    log("worker_poll_failed", exception=type(exc).__name__)
                    stop.wait(3)
            if not processed:
                stop.wait(1)
    finally:
        stop.set()
        if ready_file:
            ready_file.unlink(missing_ok=True)
        if insurer:
            insurer.close()
        if health:
            health.join(timeout=8)
            try:
                with connect(settings) as conn:
                    conn.execute("DELETE FROM worker_health WHERE id=%s", (identifier,))
            except Exception as exc:
                log("heartbeat_cleanup_failed", exception=type(exc).__name__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
