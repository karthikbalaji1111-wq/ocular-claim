"""Seed the synthetic fixtures or verify the running demo with stdlib HTTP."""
import argparse
import base64
import json
import os
import time
import urllib.error
import urllib.request
from io import BytesIO
from uuid import uuid4

ADJUSTER = "demo-adjuster"
ALEX = "demo-claimant-alex"
SAM = "demo-claimant-sam"
IMPORT = "demo-insurer-import"


def fixture_image(view, damaged=False, unusable=False):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (640, 420), "#bcc7be")
    canvas = ImageDraw.Draw(image)
    if unusable:
        canvas.rectangle((0, 0, 640, 420), fill="#686d6b")
    else:
        canvas.rectangle((0, 266, 640, 420), fill="#7b897f")
        for x in range(0, 640, 16):
            canvas.line([(x, 266), (x - 25, 420)], fill="#8d9a8e", width=1)
        if view == "device_overview":
            screen = (106, 59, 533, 323)
            canvas.polygon([(104, 318), (535, 318), (595, 377), (46, 377)], fill="#34433f")
            canvas.rounded_rectangle((69, 365, 573, 390), radius=10, fill="#53635d")
            for y in range(330, 359, 9):
                for x in range(119, 519, 19):
                    canvas.rectangle((x, y, x + 14, y + 5), fill="#788985")
        else:
            screen = (23, 18, 617, 395)
        canvas.rounded_rectangle(screen, radius=14, fill="#202e2d")
        x1, y1, x2, y2 = screen
        canvas.rectangle((x1 + 13, y1 + 13, x2 - 13, y2 - 13), fill="#405b58")
        for y in range(y1 + 17, y2 - 15, 4):
            canvas.line((x1 + 16, y, x2 - 16, y), fill=(66 + y % 11, 100 + y % 13, 94 + y % 9))
        canvas.polygon([(x1 + 30, y1 + 35), (x2 - 130, y1 + 40), (x1 + 70, y2 - 30)], fill="#527876")
        if damaged:
            marker = (255, 0, 200)
            canvas.line([(171, 121), (249, 170), (313, 161), (364, 242), (433, 278)], fill=marker, width=3)
            canvas.line([(364, 242), (336, 286), (344, 336)], fill=marker, width=3)
            canvas.line([(249, 170), (220, 228), (153, 256)], fill=marker, width=2)
            canvas.line([(313, 161), (356, 103), (410, 91)], fill=marker, width=2)
        canvas.rectangle((6, 6, 10, 10), fill=(0, 230, 255) if view == "device_overview" else (0, 245, 130))
    body = BytesIO()
    image.save(body, "PNG")
    return base64.b64encode(body.getvalue()).decode()


def cases(prefix="DEMO"):
    def case(name, message, photos):
        return {"external_claim_id": f"{prefix}-{name}", "item_type": "laptop", "owner": "alex",
                "messages": [{"id": "m-01", "role": "claimant", "text": message}], "photos": photos}

    def photo(identifier, view, damaged=False, unusable=False):
        return {"id": identifier, "view": view, "media_type": "image/png",
                "content_base64": fixture_image(view, damaged, unusable)}

    overview = photo("p-overview", "device_overview")
    cracked = photo("p-screen", "screen_closeup", damaged=True)
    intact = photo("p-screen", "screen_closeup")
    dark = photo("p-screen", "screen_closeup", unusable=True)
    message = "I dropped my laptop and its screen cracked."
    return [
        case("101-CRACK", message, [overview, cracked]),
        case("102-INTACT", message, [overview, intact]),
        case("103-INCOMPLETE", message, [overview, dark]),
        case("104-WATER", "I spilled water on my laptop and report water damage.", [overview, intact]),
        {**case("105-HISTORY", message, [overview, cracked]), "history_flags": ["repeat_claims_30d"]},
    ]



class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = urllib.request.build_opener(NoRedirect())

def request(base, path, token=None, body=None, key=None, expected=200, headers=None, method=None):
    request_headers = dict(headers or {})
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    if key:
        request_headers["Idempotency-Key"] = key
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=request_headers, method=method)
    try:
        with HTTP.open(req, timeout=15) as response:
            status, content = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, content = exc.code, exc.read()
    if status != expected:
        raise RuntimeError(f"{req.method} {path.split('?')[0]} returned {status}; expected {expected}")
    if not content:
        return None
    return content if content.startswith(b"\x89PNG") else json.loads(content)


def until(call, predicate, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = call()
        if predicate(value):
            return value
        time.sleep(1)
    raise RuntimeError("Timed out waiting on the demo")


def seed(api, prefix):
    results = []
    for claim in cases(prefix):
        result = request(api, "/api/v1/integrations/claims", IMPORT, claim,
                         claim["external_claim_id"], expected=202)
        results.append(result["claim_id"])
        print(claim["external_claim_id"], result["claim_id"], flush=True)
    return results


def verify(api, insurer):
    prefix = "VERIFY-" + uuid4().hex[:8]
    ids = seed(api, prefix)
    fixtures = cases(prefix)
    duplicate = request(api, "/api/v1/integrations/claims", IMPORT, fixtures[0],
                        fixtures[0]["external_claim_id"], expected=202)
    assert duplicate["claim_id"] == ids[0]
    conflicting = {**fixtures[0], "item_type": "tablet"}
    request(api, "/api/v1/integrations/claims", IMPORT, conflicting,
            fixtures[0]["external_claim_id"], expected=409)

    paths = [f"/api/v1/claims/{identifier}" for identifier in ids]
    request(api, paths[0], SAM, expected=404)
    request(api, paths[0], "demo-other-tenant-adjuster", expected=404)
    request(api, paths[0], ALEX)
    results = [until(lambda: request(api, path, ADJUSTER), lambda value: value["assessment"]) for path in paths]
    findings = [result["assessment"] for result in results]
    assert [finding["status"] for finding in findings] == [
        "SUPPORTED", "MANUAL_REVIEW", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW", "SUPPORTED",
    ]
    assert findings[0]["mode"] == "demo" and findings[0]["explanation_status"] == "validated"
    assert findings[0]["visual_findings"] == findings[4]["visual_findings"]
    assert findings[0]["detections"] == findings[4]["detections"]
    assert findings[4]["independent_review_flags"] == ["repeat_claims_30d"]
    assert findings[1]["reasons"][0]["reason"] == "DAMAGE_NOT_CONFIRMED"
    assert findings[2]["missing_views"] == ["screen_closeup"]
    assert findings[3]["reasons"][0]["reason"] == "UNSUPPORTED_REPORTED_DAMAGE"
    detection = findings[0]["detections"][0]
    photo = next(row for row in results[0]["photos"] if row["upload_id"] == detection["photo_id"])
    image_path = f'{paths[0]}/photos/{photo["id"]}'
    request(api, image_path + "/access", SAM, expected=404, method="POST")
    access = request(api, image_path + "/access", ADJUSTER, method="POST")
    png = request(api, image_path, ADJUSTER, headers={"X-Photo-Grant": access["token"]})
    assert png.startswith(b"\x89PNG") and 0 < detection["bbox"][2] < photo["width"]
    request(api, image_path, ALEX, headers={"X-Photo-Grant": access["token"]}, expected=403)

    payload = {"decision": "MANUAL_REVIEW", "reason": "Verify the device identifier with the claimant.",
               "expected_revision": 0}
    request(api, paths[0] + "/dispositions", ALEX, payload, "forbidden", expected=403)
    event = request(api, paths[0] + "/dispositions", ADJUSTER, payload, "review", expected=202)
    assert request(api, paths[0] + "/dispositions", ADJUSTER, payload, "review", expected=202) == event
    exported = until(lambda: request(api, paths[0], ADJUSTER),
                     lambda value: value["dispositions"][0]["delivery_status"] == "succeeded")
    assert exported["assessment"] == findings[0]
    receipt = request(insurer, "/reviews/" + event["event_id"], "demo-insurer-results")
    assert receipt["assessment"]["status"] == "SUPPORTED" and receipt["review"]["overrides"]
    request(insurer, "/reviews", "demo-insurer-results", receipt, event["event_id"], expected=200)
    incomplete = paths[2]
    requested = {"decision": "MORE_EVIDENCE_REQUIRED", "reason": "Provide a clear screen close-up.",
                 "expected_revision": 0, "expected_evidence_revision": 1}
    evidence_request = request(api, incomplete + "/dispositions", ADJUSTER, requested, "request-photo", expected=202)
    new_photo = {**fixtures[0]["photos"][1], "id": "p-supplement"}
    supplement = {"expected_evidence_revision": 1, "photos": [new_photo]}
    request(api, incomplete + "/evidence", SAM, supplement, "supplement", expected=404)
    importer_path = f'/api/v1/integrations/claims/{fixtures[2]["external_claim_id"]}/evidence'
    assert request(api, importer_path, IMPORT, supplement, "supplement", expected=202) == {"evidence_revision": 2}
    assert request(api, importer_path, IMPORT, supplement, "supplement", expected=202) == {"evidence_revision": 2}
    request(api, incomplete + "/evidence", ALEX, supplement, "different-key", expected=409)
    amended = until(lambda: request(api, incomplete, ADJUSTER), lambda value: (
        value["claim"]["evidence_revision"] == 2 and value["assessment"]
    ))
    assert amended["assessment"]["status"] == "SUPPORTED"
    assert amended["assessment_history"][0]["finding"]["status"] == "MORE_EVIDENCE_REQUIRED"
    assert amended["assessment"]["detections"][0]["photo_id"] == "p-supplement"
    request(api, incomplete + "/dispositions", ADJUSTER, requested, "stale-review", expected=409)
    final = {"decision": "SUPPORTED", "reason": "Visible crack on the replacement close-up.",
             "expected_revision": 1, "expected_evidence_revision": 2}
    amended_event = request(api, incomplete + "/dispositions", ADJUSTER, final, "complete-review", expected=202)
    until(lambda: request(api, incomplete, ADJUSTER),
          lambda value: value["dispositions"][0]["delivery_status"] == "succeeded")
    first = request(insurer, "/reviews/" + evidence_request["event_id"], "demo-insurer-results")
    second = request(insurer, "/reviews/" + amended_event["event_id"], "demo-insurer-results")
    assert (first["evidence_revision"], second["evidence_revision"]) == (1, 2)
    assert (first["assessment"]["status"], second["assessment"]["status"]) == ("MORE_EVIDENCE_REQUIRED", "SUPPORTED")
    assert second["schema_version"] == 2 and second["tenant"] == "demo"
    print("Verified intake, duplicate webhooks, tenant and owner controls, asynchronous analysis, photo overlay "
          "coordinates, evidence cases, history invariance, override, versioned evidence supplementation, export and deduplication.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["seed", "verify"])
    parser.add_argument("--api", default=os.getenv("DEMO_API", "http://127.0.0.1:8000"))
    parser.add_argument("--insurer", default=os.getenv("DEMO_INSURER", "http://127.0.0.1:8001"))
    args = parser.parse_args()
    if args.action == "seed":
        seed(args.api, "DEMO")
    else:
        verify(args.api, args.insurer)


if __name__ == "__main__":
    main()
