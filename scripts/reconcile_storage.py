"""Read-only inventory of older evidence objects absent from PostgreSQL."""
import argparse
import json
from datetime import datetime, timedelta, timezone

from claimreview.config import Settings
from claimreview.db import connect
from claimreview.storage import ObjectStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--minimum-age-hours", type=int, default=24)
    parser.add_argument("--emit-candidates", action="store_true")
    args = parser.parse_args()
    if args.minimum_age_hours < 1:
        parser.error("Set a positive minimum age")
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=args.minimum_age_hours)
    settings = Settings()
    store = ObjectStore(settings)
    scanned, eligible, missing = 0, 0, 0
    paginator = store.client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=store.bucket, Prefix="claims/"):
        objects = page.get("Contents", [])
        scanned += len(objects)
        keys = [entry["Key"] for entry in objects if entry["LastModified"] < cutoff]
        if not keys:
            continue
        eligible += len(keys)
        with connect(settings) as conn:
            rows = conn.execute("SELECT storage_key FROM photos WHERE storage_key=ANY(%s::text[])", (keys,))
            referenced = {row["storage_key"] for row in rows}
        candidates = [key for key in keys if key not in referenced]
        missing += len(candidates)
        if args.emit_candidates:
            for key in candidates:
                print(json.dumps({"candidate_key": key}))
    print(json.dumps({"mode": settings.mode, "objects_scanned": scanned, "older_objects": eligible,
                      "unreferenced_candidates": missing, "observed_at": now.isoformat()}))


if __name__ == "__main__":
    main()
