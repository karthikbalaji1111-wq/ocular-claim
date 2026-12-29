# Insurer adapter contract

The API publishes interactive schema at `/docs` and OpenAPI JSON at `/openapi.json`. Export an intake API snapshot with `python -m scripts.openapi > openapi.json` and an outbound event schema with `python -m scripts.openapi --contract review-event > review-event.json` in an environment with the API dependencies installed. All claim, photo and integration endpoints use bearer authentication. All mutating intake and disposition operations require an `Idempotency-Key` header of up to 100 identifier characters.

## Inbound claim import

Use `POST /api/v1/integrations/claims` with an insurer service access token that carries issuer, audience, expiration, issued-at time, subject, tenant, and `role=insurer`. The tenant is always taken from the resolved identity. The owner is the claimant identity subject within that tenant. Only this endpoint accepts history flags. Restrict the IdP client to authorized importer service accounts and supply approved flag codes only.

```json
{
  "external_claim_id": "CLM-2026-101",
  "item_type": "laptop",
  "owner": "claimant-identity-101",
  "messages": [
    {"id": "m-01", "role": "claimant", "text": "I dropped my laptop and the screen cracked."}
  ],
  "photos": [
    {"id": "p-01", "view": "device_overview", "media_type": "image/png", "content_base64": "<base64 PNG bytes>"}
  ],
  "history_flags": ["repeat_claims_30d"]
}
```

Use the stable upstream event ID as the idempotency key and preserve the exact request on retry. Try examples with valid image bytes through `python -m scripts.demo seed`. The API returns HTTP 202 with a stable `claim_id`. A key reused for another request or an external claim ID reused with conflicting data returns 409. Submitters may use `POST /api/v1/claims` with a claimant token and the same schema excluding `owner` and `history_flags`. Evidence snapshots are immutable. Submit new photos through the supplemental evidence endpoint below.

Upload limits are six photos, 4 MiB original per photo, 34 MiB request, 32 to 4096 pixels per edge, and 8 million decoded pixels per photo. Use single-image PNG or JPEG. The server strips metadata and keeps the normalized image used for inference. Insurers that require original bytes for chain of custody must also retain their source files in the approved system of record. References use source upload/message IDs. Coordinates are pixel `xyxy` in the normalized PNG.


## Supplemental evidence

The insurer posts to `/api/v1/integrations/claims/{external_claim_id}/evidence`. The claimant or adjuster uses `/api/v1/claims/{claim_id}/evidence` under object-level authorization. The current evidence revision must be complete or terminal and have a request for more evidence. Send the expected revision and 1–6 new photos with source IDs that have not been used on this claim. Up to 24 accumulated photos are supported. The first evidence revision is 1. An exact repeat with the same request key returns the originally assigned revision. The latest disposition overrides the machine recommendation for determining whether supplemental evidence is requested.

Claimants can read `GET /api/v1/claims/{claim_id}` to find the open `evidence_request`. It contains the current `evidence_revision` and `requested_views`, which can be empty for a human request without model suggestions. When supplemental evidence is unavailable, `evidence_request` is `null`. The response keeps internal review reasons and history flags private.

```json
{
  "expected_evidence_revision": 1,
  "photos": [{"id": "p-03", "view": "screen_closeup", "media_type": "image/png",
              "content_base64": "<base64 PNG bytes>"}]
}
```

Success returns `202 {"evidence_revision": 2}`. A stale evidence revision or a closed evidence request returns 409. When recording an adjuster disposition, send `expected_evidence_revision` with `expected_revision` to protect against concurrent evidence changes. If analysis is still pending, an adjuster can explicitly take over with `human_only: true`. That supersedes the queued or running inference job without deleting the submitted photos.

In real mode, the adjuster must confirm that the photos show the insured device before recording a `SUPPORTED` disposition. Pass `device_match_confirmed: true` after reviewing that link. The service returns 422 for a new supported disposition without confirmation. The confirmation stays with that disposition and its audit record. It does not change the versioned outbound event format.

## Outbound evidence review event

Every adjuster disposition creates an immutable revision and delivery event. Persist the event ID and body digest atomically with processing, then acknowledge completion with HTTP 200, 201 or 204. Return one of those codes for an exact duplicate of a completed event, including a retry after the previous response was lost. Return 202 while the event is still pending and 409 for a conflicting body with the same event ID. Apply revisions in order per external claim and treat any stale revision as already processed if its ID was recorded.

```json
{
  "schema_version": 2,
  "tenant": "insurer-sandbox",
  "evidence_revision": 1,
  "analysis_status": "completed",
  "event_type": "claim.evidence_review.recorded",
  "event_id": "3d619446-a405-474a-8b20-ff56228ef50f",
  "external_claim_id": "CLM-2026-101",
  "revision": 1,
  "review": {
    "decision": "MANUAL_REVIEW",
    "reason": "Verify the device identifier with the claimant.",
    "overrides": true,
    "adjuster_id": "reviewer-17",
    "recorded_at": "2026-12-22T08:30:00Z"
  },
  "assessment": {
    "status": "SUPPORTED",
    "reasons": [{"reason": "DAMAGE_LOCALIZED", "photo_ids": ["p-02"], "message_ids": ["m-01"]}],
    "versions": {"detector": "screen-cracks-v1", "view": "laptop-views-v1", "text": "claim-text-v1"},
    "rules_version": "laptop-evidence-v1",
    "rules_digest": "example-rules-file-sha256",
    "mode": "real"
  }
}
```

The worker posts to `INSURER_RESULTS_URL` and uses either `INSURER_RESULTS_TOKEN` or OAuth client credentials. For OAuth set `INSURER_TOKEN_URL`, `INSURER_CLIENT_ID`, `INSURER_CLIENT_SECRET`, and optional `INSURER_SCOPE`. The token endpoint must use HTTPS. A 401 refreshes an OAuth token once with the same event ID and payload. The receiver's `Retry-After` delay is honored for retryable responses, up to one hour. Transport errors and HTTP 202, 408, 425, 429 and 5xx are retried with bounded exponential delay and jitter for at most five attempts. An HTTP 202 is recorded as `INSURER_CONFIRMATION_PENDING`. The receiver must support safe replay of the POST and return a completion acknowledgment once the event has been processed. Delivery uses `Idempotency-Key: <event_id>`, and the worker snapshots the exact event body before the first outbound request. A terminal failure blocks later revisions until reconciliation.

Each deployment enforces one `DEPLOYMENT_TENANT` and approved HTTPS receiver. Version 2 receivers must accept a human disposition with `analysis_status: "unavailable"` and `assessment: null`. Treat carried-over v1 events as the legacy single-tenant format. Existing v1 deliveries retain their original shape when retried.

The mock receiver accepts `POST /reviews` and serves completed receipts at `GET /reviews/{event_id}` using `demo-insurer-results`. It uses a persistent PostgreSQL deduplication table in the demo instance. Set `MOCK_INSURER_ACK_DELAY_SECONDS=3` before bringing up demo Compose to exercise pending acknowledgments. A retry of the same event returns 202 until the recorded delay elapses, then returns 200 and exposes the receipt. Use `python -m scripts.demo verify` to test duplicate inbound claims, cross-user and cross-tenant denial, a completed review, a mock export receipt, and duplicate delivery.
