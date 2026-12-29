"""Verify one explicitly supplied claim against an isolated insurer staging tenant."""
import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

from claimreview.schema import ImportClaim
from claimreview.transport_policy import https_endpoint
from scripts.demo import request, until


OUTCOMES = ("SUPPORTED", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("claim", type=Path, help="Approved sandbox ImportClaim JSON with photo bytes")
    parser.add_argument("--api", required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--expected", choices=OUTCOMES, required=True)
    parser.add_argument("--confirm-device-match", action="store_true",
                        help="Attest that the fixture photos show the insured sandbox device")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    importer = os.getenv("STAGING_IMPORT_TOKEN")
    adjuster = os.getenv("STAGING_ADJUSTER_TOKEN")
    if not https_endpoint(args.api) or not importer or not adjuster or args.timeout < 1:
        parser.error("Supply an HTTPS staging origin, valid timeout and both staging tokens")
    if args.expected == "SUPPORTED" and not args.confirm_device_match:
        parser.error("Check the fixture's device identity and supply --confirm-device-match for SUPPORTED")
    payload = ImportClaim.model_validate_json(args.claim.read_bytes()).model_dump(mode="json")
    payload["external_claim_id"] = f"STAGE-VALIDATION-{uuid4().hex[:12]}"
    base = args.api.rstrip("/")
    for credential, role in ((importer, "insurer"), (adjuster, "adjuster")):
        session = request(base, "/api/v1/session", credential)
        check = session["mode"] == "real" and session["tenant"] == args.tenant and session["role"] == role
        if not check:
            raise SystemExit("The credentials do not belong to the designated real-mode staging tenant")
    key = payload["external_claim_id"]
    endpoint = "/api/v1/integrations/claims"
    first = request(base, endpoint, importer, payload, key, expected=202)
    repeated = request(base, endpoint, importer, payload, key, expected=202)
    if repeated != first:
        raise SystemExit("The staging import did not preserve the idempotent claim ID")

    path = f"/api/v1/claims/{first['claim_id']}"
    detail = until(lambda: request(base, path, adjuster),
                   lambda row: row["job"]["status"] in {"succeeded", "failed"}, args.timeout)
    finding = detail["assessment"]
    if not finding or finding["mode"] != "real" or finding["status"] != args.expected:
        raise SystemExit("The staging claim did not receive its expected real-model assessment")
    if not detail["photos"]:
        raise SystemExit("The staging fixture must include a photo")
    photo_path = f"{path}/photos/{detail['photos'][0]['id']}"
    grant = request(base, photo_path + "/access", adjuster, method="POST")
    image = request(base, photo_path, adjuster, headers={"X-Photo-Grant": grant["token"]})
    if not isinstance(image, bytes) or not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise SystemExit("Protected photo did not yield normalized PNG evidence")
    decision = {"decision": args.expected, "reason": "Authorized staging verification of evidence workflow.",
                "expected_evidence_revision": detail["claim"]["evidence_revision"], "expected_revision": 0,
                "device_match_confirmed": args.confirm_device_match}
    event = request(base, path + "/dispositions", adjuster, decision, "staging-disposition", expected=202)
    checked = until(lambda: request(base, path, adjuster),
                    lambda row: bool(row["dispositions"]) and row["dispositions"][0]["delivery_status"]
                    in {"failed", "succeeded"}, args.timeout)
    disposition = checked["dispositions"][0]
    if disposition["delivery_status"] != "succeeded" or str(disposition["id"]) != event["event_id"]:
        raise SystemExit("The authorized staging review was not accepted by the configured insurer receiver")
    print(json.dumps({"mode": "real", "tenant": args.tenant, "claim_id": first["claim_id"],
                      "event_id": event["event_id"], "evidence_status": finding["status"],
                      "insurer_delivery": disposition["delivery_status"],
                      "model_versions": finding["versions"], "rules_version": finding["rules_version"]}, indent=2))


if __name__ == "__main__":
    main()
