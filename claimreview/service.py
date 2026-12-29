import hashlib
import json
import uuid

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from claimreview.db import audit
from claimreview.storage import prepare_photo


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def lock(conn, *parts):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (json.dumps(parts),))


def prior_request(conn, principal, operation, key, request_digest):
    lock(conn, principal.tenant, principal.subject, operation, key)
    result = conn.execute(
        "SELECT digest, result_id FROM idempotency WHERE tenant=%s AND principal=%s "
        "AND operation=%s AND request_key=%s", (principal.tenant, principal.subject, operation, key),
    ).fetchone()
    if result and result["digest"] != request_digest:
        raise HTTPException(409, "Idempotency key already used with different data")
    return result["result_id"] if result else None


def remember_request(conn, principal, operation, key, request_digest, result_id):
    conn.execute(
        "INSERT INTO idempotency VALUES (%s, %s, %s, %s, %s, %s)",
        (principal.tenant, principal.subject, operation, key, request_digest, result_id),
    )


def visible_claim(conn, principal, claim_id, for_update=False):
    claim = conn.execute(
        "SELECT * FROM claims WHERE id=%s AND tenant=%s AND (%s IN ('adjuster','insurer') OR owner=%s)"
        + (" FOR NO KEY UPDATE" if for_update else ""),
        (claim_id, principal.tenant, principal.role, principal.subject),
    ).fetchone()
    if not claim:
        raise HTTPException(404, "Claim not found")
    return claim


def intake(conn, store, principal, key, payload, rules, importing=False, bundle=None):
    owner = payload.owner if importing else principal.subject
    flags = sorted(set(payload.history_flags)) if importing else []
    operation = "import" if importing else "intake"
    raw = payload.model_dump()
    request_digest = digest(raw)
    original = prior_request(conn, principal, operation, key, request_digest)
    if original:
        return original

    lock(conn, principal.tenant, payload.external_claim_id)
    existing = conn.execute("SELECT * FROM claims WHERE tenant=%s AND external_id=%s",
                            (principal.tenant, payload.external_claim_id)).fetchone()
    content_digest = digest({"claim": raw, "owner": owner, "flags": flags})
    if existing:
        if existing["owner"] != owner or existing["input_digest"] != content_digest:
            raise HTTPException(409, "External claim ID already in use")
        claim_id = existing["id"]
    else:
        claim_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO claims (id, tenant, owner, external_id, item, messages, history_flags, input_digest) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (claim_id, principal.tenant, owner, payload.external_claim_id, payload.item_type,
             Jsonb(raw["messages"]), Jsonb(flags), content_digest),
        )
        save_photos(conn, store, claim_id, 1, payload.photos, rules)
        enqueue_analysis(conn, claim_id, 1, bundle)
        audit(conn, claim_id, principal.subject, "claim_imported" if importing else "claim_created",
              {"photo_count": len(payload.photos), "evidence_revision": 1})
    remember_request(conn, principal, operation, key, request_digest, claim_id)
    return claim_id


def photo_view(photo, rules):
    if photo.view not in rules["views"] and photo.view != "unknown":
        raise HTTPException(422, "Unrecognized photo view")
    try:
        return prepare_photo(photo)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def save_photos(conn, store, claim_id, evidence_revision, photos, rules):
    for photo in photos:
        normalized, width, height, original_digest = photo_view(photo, rules)
        photo_id = uuid.uuid4()
        storage_key = f"claims/{claim_id}/{photo_id}.png"
        version = store.put(storage_key, normalized)
        conn.execute(
            "INSERT INTO photos (id,claim_id,upload_id,storage_key,submitted_view,width,height,digest,"
            "evidence_revision,normalized_digest,object_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (photo_id, claim_id, photo.id, storage_key, photo.view, width, height, original_digest,
             evidence_revision, hashlib.sha256(normalized).hexdigest(), version),
        )


def enqueue_analysis(conn, claim_id, evidence_revision, bundle, job_id=None):
    conn.execute(
        "INSERT INTO jobs (id,claim_id,kind,evidence_revision,requested_bundle) VALUES (%s,%s,'analysis',%s,%s)",
        (job_id or uuid.uuid4(), claim_id, evidence_revision, bundle),
    )


def evidence_request_state(conn, claim_id, evidence_revision):
    state = conn.execute(
        "SELECT j.status, a.finding->>'status' AS assessment_status, "
        "a.finding->'missing_views' AS missing_views, "
        "(SELECT d.decision FROM dispositions d WHERE d.claim_id=j.claim_id AND d.evidence_revision=j.evidence_revision "
        "ORDER BY d.revision DESC LIMIT 1) AS decision "
        "FROM jobs j LEFT JOIN assessments a ON a.claim_id=j.claim_id AND a.evidence_revision=j.evidence_revision "
        "WHERE j.claim_id=%s AND j.evidence_revision=%s AND j.kind='analysis'",
        (claim_id, evidence_revision),
    ).fetchone()
    if not state:
        return None, None
    if (state["status"] not in {"succeeded", "failed"} or
            (state["decision"] or state["assessment_status"]) != "MORE_EVIDENCE_REQUIRED"):
        return state["status"], None
    return state["status"], {"evidence_revision": evidence_revision, "requested_views": state["missing_views"] or []}


def append_evidence(conn, store, principal, claim_id, key, payload, rules, bundle):
    claim = visible_claim(conn, principal, claim_id, for_update=True)
    operation = f"supplement:{claim_id}"
    request_digest = digest(payload.model_dump())
    existing_job = prior_request(conn, principal, operation, key, request_digest)
    if existing_job:
        return conn.execute("SELECT evidence_revision FROM jobs WHERE id=%s", (existing_job,)).fetchone()["evidence_revision"]
    evidence_revision = claim["evidence_revision"]
    if payload.expected_evidence_revision != evidence_revision:
        raise HTTPException(409, "Evidence changed. Reload before submitting.")
    _, request = evidence_request_state(conn, claim_id, evidence_revision)
    if request is None:
        raise HTTPException(409, "A request for more evidence is required before appending photos.")
    prior = conn.execute("SELECT upload_id FROM photos WHERE claim_id=%s", (claim_id,)).fetchall()
    if {p["upload_id"] for p in prior}.intersection(photo.id for photo in payload.photos):
        raise HTTPException(409, "Photo IDs must remain unique within the claim.")
    if len(prior) + len(payload.photos) > 24:
        raise HTTPException(422, "The claim exceeds the cumulative limit of 24 photos.")
    revision = evidence_revision + 1
    job_id = uuid.uuid4()
    save_photos(conn, store, claim_id, revision, payload.photos, rules)
    conn.execute("UPDATE claims SET evidence_revision=%s WHERE id=%s", (revision, claim_id))
    enqueue_analysis(conn, claim_id, revision, bundle, job_id)
    audit(conn, claim_id, principal.subject, "evidence_appended", {"evidence_revision": revision,
                                                                 "photo_count": len(payload.photos)})
    remember_request(conn, principal, operation, key, request_digest, job_id)
    return revision


def disposition(conn, principal, claim_id, key, payload, *, require_device_confirmation=False):
    claim = visible_claim(conn, principal, claim_id, for_update=True)
    operation = f"disposition:{claim_id}"
    body = payload.model_dump()
    if not body["human_only"]:
        body.pop("human_only")
    if not body["device_match_confirmed"]:
        body.pop("device_match_confirmed")
    if body["expected_evidence_revision"] == 1:
        body.pop("expected_evidence_revision")  # Preserve existing revision-one request digests.
    request_digest = digest(body)
    original = prior_request(conn, principal, operation, key, request_digest)
    if original:
        return original
    if require_device_confirmation and payload.decision == "SUPPORTED" and not payload.device_match_confirmed:
        raise HTTPException(422, "Confirm that the photos show the insured device before recording support.")
    evidence_revision = claim["evidence_revision"]
    if evidence_revision != payload.expected_evidence_revision:
        raise HTTPException(409, "Evidence changed. Reload before submitting.")
    job = conn.execute(
        "SELECT id,status,lease_token FROM jobs WHERE claim_id=%s AND evidence_revision=%s "
        "AND kind='analysis' FOR UPDATE", (claim_id, evidence_revision),
    ).fetchone()
    assessment = conn.execute("SELECT finding FROM assessments WHERE claim_id=%s AND evidence_revision=%s",
                              (claim_id, evidence_revision)).fetchone()
    if not job:
        raise HTTPException(409, "The analysis job is unavailable.")
    if assessment and payload.human_only:
        raise HTTPException(409, "Machine findings are available. Reload before submitting.")
    if not assessment and job["status"] != "failed":
        if not payload.human_only or job["status"] not in {"queued", "running"}:
            raise HTTPException(409, "Evidence assessment is pending.")
        conn.execute(
            "UPDATE jobs SET status='failed',completed_at=now(),manual_takeover_at=now(),"
            "lease_token=NULL,lease_until=NULL,last_error='HUMAN_TAKEOVER' WHERE id=%s",
            (job["id"],),
        )
        conn.execute(
            "UPDATE job_attempts SET finished_at=now(),outcome='superseded',error_code='HUMAN_TAKEOVER' "
            "WHERE lease_token=%s AND finished_at IS NULL", (job["lease_token"],),
        )
        audit(conn, claim_id, principal.subject, "analysis_replaced_by_human_review",
              {"evidence_revision": evidence_revision, "job_id": str(job["id"])})
    previous = conn.execute("SELECT coalesce(max(revision),0) AS revision FROM dispositions WHERE claim_id=%s",
                            (claim_id,)).fetchone()["revision"]
    if previous != payload.expected_revision:
        raise HTTPException(409, "Disposition changed. Reload before submitting.")
    identifier = uuid.uuid4()
    overrides = bool(assessment and payload.decision != assessment["finding"]["status"])
    conn.execute(
        "INSERT INTO dispositions (id, claim_id, revision, actor, decision, reason, overrides, "
        "evidence_revision, assessment_available, event_schema_version, device_match_confirmed) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,2,%s)",
        (identifier, claim_id, previous + 1, principal.subject, payload.decision, payload.reason, overrides,
         evidence_revision, assessment is not None, payload.device_match_confirmed),
    )
    conn.execute("INSERT INTO jobs (id,claim_id,kind,event_id,evidence_revision) VALUES (%s,%s,'delivery',%s,%s)",
                 (uuid.uuid4(), claim_id, identifier, evidence_revision))
    audit(conn, claim_id, principal.subject, "disposition_recorded",
          {"revision": previous + 1, "decision": payload.decision, "overrides": overrides,
           "evidence_revision": evidence_revision, "assessment_available": assessment is not None,
           "device_match_confirmed": payload.device_match_confirmed})
    remember_request(conn, principal, operation, key, request_digest, identifier)
    return identifier
