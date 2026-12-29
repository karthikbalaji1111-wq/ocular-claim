"""Exercise a local synthetic deployment and report observed intake and completion latency."""
import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from scripts.demo import ADJUSTER, IMPORT, cases, request, until


def percentiles(samples):
    ordered = sorted(samples)
    return {f"p{p}": round(ordered[max(0, math.ceil(len(ordered) * p / 100) - 1)], 3)
            for p in (50, 95, 99)} if ordered else {}


def exercise(base, fixture, index, timeout):
    payload = {**fixture, "external_claim_id": f'{fixture["external_claim_id"]}-{index}'}
    start = time.monotonic()
    try:
        created = request(base, "/api/v1/integrations/claims", IMPORT, payload, payload["external_claim_id"],
                          expected=202)
        intake = time.monotonic() - start
        path = f'/api/v1/claims/{created["claim_id"]}'
        detail = until(lambda: request(base, path, ADJUSTER), lambda value: (
            value["job"]["status"] in {"succeeded", "failed"}
        ), timeout)
        return {"intake_seconds": intake, "total_seconds": time.monotonic() - start,
                "success": detail["job"]["status"] == "succeeded"}
    except (RuntimeError, OSError):
        return {"success": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--claims", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if args.claims < 1 or args.concurrency < 1 or args.timeout < 1:
        parser.error("Claim count, concurrency and timeout must be positive")
    if request(args.api, "/api/v1/browser-auth")["mode"] != "demo":
        parser.error("This workload requires an explicitly configured demo deployment")
    fixture = cases("LOAD-" + uuid4().hex[:8])[0]
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        rows = list(pool.map(lambda index: exercise(args.api, fixture, index, args.timeout), range(args.claims)))
    success = [row for row in rows if row["success"]]
    print(json.dumps({"mode": "demo", "claims": len(rows), "failed": len(rows) - len(success),
                      "duration_seconds": round(time.monotonic() - start, 3),
                      "intake_seconds": percentiles([row["intake_seconds"] for row in success]),
                      "completion_seconds": percentiles([row["total_seconds"] for row in success])}, indent=2))
    return 0 if len(success) == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
