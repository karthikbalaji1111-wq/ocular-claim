"""Redrive one terminal job from an authorized operations shell."""
import argparse
from uuid import UUID

from claimreview.config import Settings
from claimreview.db import audit, connect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job_id", type=UUID)
    parser.add_argument("--operator", required=True)
    args = parser.parse_args()
    with connect(Settings()) as conn:
        job = conn.execute(
            "UPDATE jobs SET attempts=0,status='queued',available_at=now(),completed_at=NULL,elapsed_seconds=NULL "
            "WHERE id=%s AND status='failed' AND manual_takeover_at IS NULL RETURNING claim_id,kind",
            (args.job_id,),
        ).fetchone()
        if not job:
            raise SystemExit("No redrivable failed job with that ID")
        audit(conn, job["claim_id"], args.operator, "job_redriven",
              {"job_id": str(args.job_id), "kind": job["kind"]})


if __name__ == "__main__":
    main()
