import hmac
import os
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Response
from psycopg.types.json import Jsonb
from uuid import UUID

from claimreview.config import Settings
from claimreview.db import connect
from claimreview.service import digest
from claimreview.schema import ReviewEvent

app = FastAPI(title="Synthetic mock insurer")


def authorized(authorization):
    token = os.getenv("INSURER_RESULTS_TOKEN", "")
    if (os.getenv("APP_MODE") != "demo" or not token or
            not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode())):
        raise HTTPException(401, "Invalid mock credentials")


def ensure_table(conn):
    conn.execute("SELECT pg_advisory_xact_lock(10420012)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mock_receipts "
        "(id uuid PRIMARY KEY, digest text NOT NULL, event jsonb NOT NULL, received_at timestamptz DEFAULT now())"
    )


@app.get("/healthz")
def health():
    return {"status": "ok", "mode": "demo"}


@app.post("/reviews")
def receive(payload: ReviewEvent, idempotency_key: Annotated[UUID, Header()],
            authorization: Annotated[str | None, Header()] = None):
    authorized(authorization)
    if idempotency_key != payload.event_id:
        raise HTTPException(422, "Invalid event")
    event = payload.wire_payload()
    checksum = digest(event)
    with connect(Settings()) as conn:
        ensure_table(conn)
        inserted = conn.execute(
            "INSERT INTO mock_receipts (id,digest,event) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
            (payload.event_id, checksum, Jsonb(event)),
        ).fetchone()
        receipt = conn.execute("SELECT digest FROM mock_receipts WHERE id=%s", (payload.event_id,)).fetchone()
        if receipt["digest"] != checksum:
            raise HTTPException(409, "Conflicting event ID")
    return Response(status_code=201 if inserted else 200)


@app.get("/reviews/{event_id}")
def read(event_id: UUID, authorization: Annotated[str | None, Header()] = None):
    authorized(authorization)
    with connect(Settings()) as conn:
        ensure_table(conn)
        row = conn.execute("SELECT event FROM mock_receipts WHERE id=%s", (event_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Mock receipt not found")
        return row["event"]
