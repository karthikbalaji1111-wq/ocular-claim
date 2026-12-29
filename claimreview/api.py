import base64
import json
from functools import lru_cache
from time import time
from typing import Annotated
from uuid import UUID

import jwt
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Error as DatabaseError

from claimreview.artifacts import validate_manifest
from claimreview.auth import Principal, authenticate, require
from claimreview.config import ModelArtifactsUnavailable, Settings, load_rules
from claimreview.db import audit, connect
from claimreview.schema import (Assessment, ClaimInput, Disposition, DispositionResult, Identifier,
                                EvidenceRevisionResult, ImportClaim, IntakeResult, PhotoAccess, QueueEntry, SupplementalEvidence)
from claimreview.service import append_evidence, disposition, evidence_request_state, intake, visible_claim
from claimreview.storage import MAX_REQUEST_BYTES, ObjectStore

app = FastAPI(title="Claim Evidence Review", version="1.0.0")
PHOTO_TTL = 60


class BoundedRequests:
    def __init__(self, app):
        self.downstream = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.downstream(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > MAX_REQUEST_BYTES:
                await JSONResponse({"detail": "Request exceeds size limit"}, 413)(scope, receive, send)
                return
            if not message.get("more_body"):
                break
        payload = bytes(body)
        del body
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}

        await self.downstream(scope, replay, send)


app.add_middleware(BoundedRequests)


@app.middleware("http")
async def privacy_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "private, no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse({"detail": "Request validation failed"}, status_code=422)


async def unavailable(request, exc):
    return JSONResponse({"detail": "A storage dependency is unavailable"}, status_code=503)


for exception in (DatabaseError, ClientError, BotoCoreError):
    app.add_exception_handler(exception, unavailable)


@lru_cache(maxsize=4)
def store_for(settings):
    return ObjectStore(settings)


@lru_cache(maxsize=4)
def rules_for(path):
    return load_rules(path)


def settings():
    return Settings()


Config = Annotated[Settings, Depends(settings)]


bearer = HTTPBearer(auto_error=False)


def principal(config: Config, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    return authenticate(config, f"Bearer {credentials.credentials}" if credentials else None)


Actor = Annotated[Principal, Depends(principal)]
Key = Annotated[Identifier, Header(alias="Idempotency-Key")]


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/servingz")
def serving_readiness(config: Config):
    try:
        config.check_serving()
        with connect(config) as conn:
            conn.execute("SELECT id FROM claims LIMIT 0")
    except (OSError, ValueError, DatabaseError, BotoCoreError, ClientError):
        return JSONResponse({"status": "not_ready", "mode": config.mode}, 503)
    return {"status": "ready", "mode": config.mode}


def intake_bundle(config, rules):
    try:
        return config.bundle(rules)
    except ValueError as exc:
        raise HTTPException(503, "The assessment bundle is unavailable.") from exc


@app.get("/readyz")
def readiness(config: Config):
    try:
        config.check()
        if not config.demo:
            validate_manifest(config)
        rules = rules_for(config.rules_path)
        store_for(config).ready()
        with connect(config) as conn:
            ready_worker = conn.execute(
                "SELECT 1 FROM worker_health WHERE bundle=%s AND updated_at > now()-interval '45 seconds' LIMIT 1",
                (config.bundle(rules),),
            ).fetchone()
        if not ready_worker:
            return JSONResponse({"status": "not_ready", "reason": "COMPATIBLE_WORKER_UNAVAILABLE",
                                 "mode": config.mode}, 503)
    except ModelArtifactsUnavailable:
        return JSONResponse({"status": "not_ready", "reason": "MODEL_ARTIFACTS_UNAVAILABLE",
                             "mode": config.mode}, 503)
    except (OSError, ValueError, KeyError, TypeError, DatabaseError, BotoCoreError, ClientError):
        return JSONResponse({"status": "not_ready", "reason": "CONFIGURATION_OR_DEPENDENCY_ERROR",
                             "mode": config.mode}, 503)
    return {"status": "ready", "mode": config.mode}


@app.get("/api/v1/browser-auth")
def browser_auth(config: Config):
    if config.demo:
        return {"mode": "demo"}
    if config.mode != "real" or not config.browser_client_id or not config.oidc_issuer.startswith("https://"):
        raise HTTPException(503, "Browser sign-in is unavailable")
    return {"mode": "real", "authority": config.oidc_issuer, "client_id": config.browser_client_id,
            "scope": config.browser_scope}


@app.get("/api/v1/session")
def session(config: Config, actor: Actor):
    return {"mode": config.mode, "subject": actor.subject, "tenant": actor.tenant, "role": actor.role}


@app.post("/api/v1/claims", response_model=IntakeResult, status_code=202)
def create_claim(payload: ClaimInput, key: Key, config: Config, actor: Actor):
    require(actor, "claimant")
    with connect(config) as conn:
        rules = rules_for(config.rules_path)
        claim_id = intake(conn, store_for(config), actor, key, payload, rules, bundle=intake_bundle(config, rules))
    return {"claim_id": str(claim_id)}


@app.post("/api/v1/integrations/claims", response_model=IntakeResult, status_code=202)
def import_claim(payload: ImportClaim, key: Key, config: Config, actor: Actor):
    require(actor, "insurer")
    with connect(config) as conn:
        rules = rules_for(config.rules_path)
        claim_id = intake(conn, store_for(config), actor, key, payload, rules, importing=True,
                          bundle=intake_bundle(config, rules))
    return {"claim_id": str(claim_id)}


@app.post("/api/v1/claims/{claim_id}/evidence", response_model=EvidenceRevisionResult, status_code=202)
def supplement_claim(claim_id: UUID, payload: SupplementalEvidence, key: Key, config: Config, actor: Actor):
    require(actor, "claimant", "adjuster")
    rules = rules_for(config.rules_path)
    with connect(config) as conn:
        revision = append_evidence(conn, store_for(config), actor, claim_id, key, payload, rules,
                                   intake_bundle(config, rules))
    return {"evidence_revision": revision}


@app.post("/api/v1/integrations/claims/{external_id}/evidence", response_model=EvidenceRevisionResult,
          status_code=202)
def supplement_import(external_id: Identifier, payload: SupplementalEvidence, key: Key, config: Config, actor: Actor):
    require(actor, "insurer")
    rules = rules_for(config.rules_path)
    with connect(config) as conn:
        row = conn.execute("SELECT id,owner FROM claims WHERE tenant=%s AND external_id=%s",
                           (actor.tenant, external_id)).fetchone()
        if not row:
            raise HTTPException(404, "Claim not found")
        revision = append_evidence(conn, store_for(config), actor, row["id"], key, payload, rules,
                                   intake_bundle(config, rules))
    return {"evidence_revision": revision}


@app.get("/api/v1/claims", response_model=list[QueueEntry])
def queue(config: Config, actor: Actor, limit: Annotated[int, Query(ge=1, le=100)] = 50,
          offset: Annotated[int, Query(ge=0, le=10000)] = 0):
    require(actor, "claimant", "adjuster")
    with connect(config) as conn:
        return conn.execute(
            "SELECT c.id,c.external_id,c.item,c.created_at,j.status AS job_status,"
            "a.finding->>'status' AS assessment_status,d.decision AS disposition "
            "FROM claims c JOIN jobs j ON j.claim_id=c.id AND j.kind='analysis' AND j.evidence_revision=c.evidence_revision "
            "LEFT JOIN assessments a ON a.claim_id=c.id AND a.evidence_revision=c.evidence_revision "
            "LEFT JOIN LATERAL (SELECT decision FROM dispositions WHERE claim_id=c.id AND evidence_revision=c.evidence_revision "
            "ORDER BY revision DESC LIMIT 1) d ON true "
            "WHERE c.tenant=%s AND (%s='adjuster' OR c.owner=%s) ORDER BY c.created_at DESC,c.id DESC LIMIT %s OFFSET %s",
            (actor.tenant, actor.role, actor.subject, limit, offset),
        ).fetchall()


@app.get("/api/v1/claims/{claim_id}")
def detail(claim_id: UUID, config: Config, actor: Actor):
    require(actor, "claimant", "adjuster")
    with connect(config) as conn:
        claim = visible_claim(conn, actor, claim_id)
        photos = conn.execute(
            "SELECT id,upload_id,submitted_view,width,height,evidence_revision FROM photos WHERE claim_id=%s "
            "AND evidence_revision<=%s ORDER BY upload_id",
            (claim_id, claim["evidence_revision"])).fetchall()
        for field in ("input_digest", "owner", "tenant"):
            claim.pop(field)
        if actor.role == "claimant":
            claim.pop("history_flags")
            status, request = evidence_request_state(conn, claim_id, claim["evidence_revision"])
            return {"claim": claim, "photos": photos, "job": {"status": status}, "evidence_request": request}
        job = conn.execute("SELECT status,attempts,last_error FROM jobs WHERE claim_id=%s AND kind='analysis' "
                           "AND evidence_revision=%s", (claim_id, claim["evidence_revision"])).fetchone()
        result = conn.execute("SELECT finding,created_at FROM assessments WHERE claim_id=%s AND evidence_revision=%s",
                              (claim_id, claim["evidence_revision"])).fetchone()
        events = conn.execute(
            "SELECT d.*,j.status AS delivery_status,j.attempts AS delivery_attempts,"
            "j.id AS delivery_job_id,j.last_error AS delivery_error "
            "FROM dispositions d JOIN jobs j ON j.event_id=d.id WHERE d.claim_id=%s ORDER BY d.revision DESC",
            (claim_id,)).fetchall()
        history = conn.execute(
            "SELECT evidence_revision,finding,created_at FROM assessments WHERE claim_id=%s "
            "AND evidence_revision < %s ORDER BY evidence_revision DESC",
            (claim_id, claim["evidence_revision"]),
        ).fetchall()
        return {"claim": claim, "photos": photos, "job": job, "assessment": Assessment(**result["finding"]) if result else None,
                "assessment_history": history,
                "assessment_created_at": result["created_at"] if result else None, "dispositions": events}


@app.post("/api/v1/claims/{claim_id}/dispositions", response_model=DispositionResult, status_code=202)
def review(claim_id: UUID, payload: Disposition, key: Key, config: Config, actor: Actor):
    require(actor, "adjuster")
    with connect(config) as conn:
        event = disposition(conn, actor, claim_id, key, payload, require_device_confirmation=not config.demo)
    return {"event_id": str(event)}


def photo_secret(config):
    if config.demo:
        return "local-synthetic-demo-photo-grant-key-v1"
    if len(config.photo_secret) < 32:
        raise HTTPException(503, "Photo access is unavailable")
    return config.photo_secret


def photo_row(conn, actor, claim_id, photo_id):
    require(actor, "claimant", "adjuster")
    visible_claim(conn, actor, claim_id)
    row = conn.execute("SELECT storage_key,object_version,normalized_digest FROM photos WHERE claim_id=%s AND id=%s",
                       (claim_id, photo_id)).fetchone()
    if not row:
        raise HTTPException(404, "Photo not found")
    return row


@app.post("/api/v1/claims/{claim_id}/photos/{photo_id}/access", response_model=PhotoAccess)
def authorize_photo(claim_id: UUID, photo_id: UUID, response: Response, config: Config, actor: Actor):
    with connect(config) as conn:
        photo_row(conn, actor, claim_id, photo_id)
        audit(conn, claim_id, actor.subject, "photo_grant_issued", {"photo_id": str(photo_id)})
    response.headers["Cache-Control"] = "no-store"
    token = jwt.encode({"sub": actor.subject, "tenant": actor.tenant, "claim": str(claim_id),
                        "photo": str(photo_id), "exp": int(time()) + PHOTO_TTL, "aud": "photo"},
                       photo_secret(config), algorithm="HS256")
    return {"token": token, "expires_in": PHOTO_TTL}


@app.get("/api/v1/claims/{claim_id}/photos/{photo_id}")
def read_photo(claim_id: UUID, photo_id: UUID, config: Config, actor: Actor,
               grant: Annotated[str, Header(alias="X-Photo-Grant", max_length=2048)]):
    try:
        claims = jwt.decode(grant, photo_secret(config), algorithms=["HS256"], audience="photo",
                            options={"require": ["exp", "aud", "sub"]})
        if (claims["sub"], claims.get("tenant"), claims.get("claim"), claims.get("photo")) != (
                actor.subject, actor.tenant, str(claim_id), str(photo_id)):
            raise jwt.InvalidTokenError()
    except jwt.PyJWTError:
        raise HTTPException(403, "Invalid or expired photo grant") from None
    with connect(config) as conn:
        row = photo_row(conn, actor, claim_id, photo_id)
        audit(conn, claim_id, actor.subject, "photo_download_authorized", {"photo_id": str(photo_id)})
    body = store_for(config).open(row["storage_key"], row["object_version"])
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if row["normalized_digest"]:
        digest = base64.b64encode(bytes.fromhex(row["normalized_digest"])).decode("ascii")
        headers["Content-Digest"] = f"sha-256=:{digest}:"

    def stream():
        with body:
            yield from body.iter_chunks(64 * 1024)

    return StreamingResponse(stream(), media_type="image/png", headers=headers)


@app.get("/metrics", include_in_schema=False)
def metrics(config: Config):
    with connect(config) as conn:
        jobs = conn.execute(
            "SELECT kind,status,count(*) AS amount,sum(elapsed_seconds) AS duration,"
            "max(extract(epoch FROM now()-created_at)) FILTER (WHERE available_at<=now()) AS age "
            "FROM jobs GROUP BY kind,status"
        ).fetchall()
        outcomes = conn.execute("SELECT decision,overrides,count(*) AS amount FROM dispositions "
                                "GROUP BY decision,overrides").fetchall()
        model_runs = conn.execute(
            "SELECT bundle,finding->>'status' AS status,count(*) AS amount "
            "FROM assessments GROUP BY bundle,status"
        ).fetchall()
        unmatched = conn.execute(
            "SELECT count(*) AS amount FROM jobs j WHERE j.kind='analysis' AND j.status='queued' "
            "AND j.requested_bundle IS NOT NULL AND NOT EXISTS (SELECT 1 FROM worker_health h "
            "WHERE h.bundle=j.requested_bundle AND h.updated_at > now()-interval '45 seconds')"
        ).fetchone()["amount"]
        recent = conn.execute(
            "SELECT j.kind,a.outcome,count(*) AS amount, "
            "percentile_cont(0.95) WITHIN GROUP (ORDER BY a.duration_seconds) AS p95 "
            "FROM job_attempts a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.finished_at>now()-interval '15 minutes' GROUP BY j.kind,a.outcome"
        ).fetchall()
        overdue = conn.execute(
            "SELECT kind,count(*) AS amount FROM jobs WHERE status='running' AND lease_until<=now() GROUP BY kind"
        ).fetchall()
    lines = [f"claimreview_unserved_analysis_jobs {unmatched}"]
    for attempt in recent:
        labels = f'kind="{attempt["kind"]}",outcome="{attempt["outcome"]}"'
        lines.append(f'claimreview_job_attempts_last_15min{{{labels}}} {attempt["amount"]}')
        if attempt["p95"] is not None:
            lines.append(f'claimreview_job_attempt_duration_p95_seconds{{{labels}}} {attempt["p95"]}')
    for job in overdue:
        lines.append(f'claimreview_overdue_leases{{kind="{job["kind"]}"}} {job["amount"]}')
    for job in jobs:
        labels = f'kind="{job["kind"]}",status="{job["status"]}"'
        lines.append(f'claimreview_jobs{{{labels}}} {job["amount"]}')
        if job["status"] in {"queued", "running"}:
            lines.append(f'claimreview_queue_oldest_seconds{{{labels}}} {job["age"] or 0}')
        if job["duration"] is not None:
            lines.append(f'claimreview_job_duration_seconds_sum{{{labels}}} {job["duration"]}')
    for outcome in outcomes:
        labels = f'decision="{outcome["decision"]}",override="{str(outcome["overrides"]).lower()}"'
        lines.append(f'claimreview_dispositions{{{labels}}} {outcome["amount"]}')
    for row in model_runs:
        label = json.dumps(row["bundle"], ensure_ascii=False)
        status = json.dumps(row["status"])
        lines.append(f'claimreview_assessments{{bundle={label},status={status}}} {row["amount"]}')
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
