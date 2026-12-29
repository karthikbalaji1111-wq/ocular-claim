import base64
from io import BytesIO

from PIL import Image
from fastapi.testclient import TestClient
import pytest

from claimreview.api import app, settings
from claimreview.config import Settings, load_rules
from claimreview.evidence import analyze
from claimreview.models import DemoModels, TorchModels
from claimreview.schema import Assessment, Photo
from claimreview.storage import prepare_photo
from scripts.calibrate_support import compare_thresholds
from scripts.demo import cases


def test_synthetic_pipeline_and_history_invariance():
    config = Settings(mode="demo")
    rules = load_rules("config/rules.json")
    results = []
    for entry in cases():
        store = {}
        photos = []
        for raw in entry["photos"]:
            photo = Photo(**raw)
            data, width, height, checksum = prepare_photo(photo)
            assert width == 640 and height == 420 and checksum
            store[photo.id] = data
            photos.append({"storage_key": photo.id, "submitted_view": photo.view, "upload_id": photo.id})
        claim = {"item": entry["item_type"], "messages": entry["messages"],
                 "history_flags": entry.get("history_flags", [])}
        results.append(Assessment(**analyze(claim, photos, store, DemoModels(), rules, config)))
    assert [row.status for row in results] == [
        "SUPPORTED", "MANUAL_REVIEW", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW", "SUPPORTED"]
    assert results[0].detections == results[-1].detections
    assert results[0].visual_findings == results[-1].visual_findings
    assert results[0].reasons == results[-1].reasons
    assert results[0].independent_review_flags != results[-1].independent_review_flags
    assert all(abs(actual - expected) <= 4 for actual, expected in
               zip(results[0].detections[0].bbox, (152, 90, 435, 338), strict=True))
    assert results[0].explanation_status == "validated"
    assert results[2].missing_views == ["screen_closeup"]


def test_support_calibration_keeps_evidence_gates_and_excludes_false_support():
    rules = load_rules("config/rules.json")
    conversation = {"item": "laptop", "damage": "screen_crack", "message_ids": ["report"]}
    views = [{"usable": True, "photo_id": view, "view": view} for view in rules["views"]]

    def validation_case(identifier, label, score, photos, text_status="available"):
        return ({"claim_id": identifier, "item_type": "laptop", "adjudicated_label": label},
                {"conversation": conversation, "photos": photos, "text_extraction_status": text_status,
                 "detections": [{"damage_class": "screen_crack", "photo_id": "screen_closeup", "confidence": score}]})

    examples = [validation_case("supported", "SUPPORTED", 0.55, views),
                validation_case("manual", "MANUAL_REVIEW", 0.45, views),
                validation_case("missing", "MORE_EVIDENCE_REQUIRED", 0.99, views[1:]),
                validation_case("text", "MANUAL_REVIEW", 0.99, views, "unavailable")]
    baseline, candidate = compare_thresholds(examples, rules, "screen_crack", 0.0)

    assert baseline["supported_recall"] == 0
    assert candidate["support_score"] == 0.55
    assert candidate["supported_recall"] == 1 and candidate["false_support_rate"] == 0
    assert candidate["decision_accuracy"] == 1
    assert rules["damage"]["screen_crack"]["support_score"] == 0.80


@pytest.mark.parametrize(("submitted_view", "expected_status", "expected_issues"), [
    ("unknown", "SUPPORTED", []),
    ("device_overview", "MORE_EVIDENCE_REQUIRED", ["SUBMITTED_VIEW_MISMATCH"]),
])
def test_closeup_view_distinguishes_unknown_from_conflicting_labels(submitted_view, expected_status, expected_issues):
    config = Settings(mode="demo")
    entry = cases()[0]
    claim = {"item": entry["item_type"], "messages": entry["messages"], "history_flags": []}
    photos = [{"storage_key": photo["id"], "upload_id": photo["id"],
               "submitted_view": submitted_view if photo["id"] == "p-screen" else photo["view"]}
              for photo in entry["photos"]]
    store = {photo["id"]: base64.b64decode(photo["content_base64"]) for photo in entry["photos"]}

    result = analyze(claim, photos, store, DemoModels(), load_rules(config.rules_path), config)

    closeup = next(photo for photo in result["photos"] if photo["photo_id"] == "p-screen")
    assert closeup["view"] == "screen_closeup"
    assert closeup["issues"] == expected_issues
    assert result["status"] == expected_status


def test_explanation_failure_preserves_structured_findings():
    class UnavailableExplanation(DemoModels):
        def explain(self, finding):
            raise RuntimeError("offline")

    entry = cases()[0]
    photos = [{"storage_key": row["id"], "submitted_view": row["view"], "upload_id": row["id"]}
              for row in entry["photos"]]
    store = {row["id"]: base64.b64decode(row["content_base64"]) for row in entry["photos"]}
    config = Settings(mode="demo")
    result = analyze({"item": "laptop", "messages": entry["messages"], "history_flags": []},
                     photos, store, UnavailableExplanation(), load_rules(config.rules_path), config)
    assert result["status"] == "SUPPORTED"
    assert result["detections"]
    assert result["explanation"] is None
    assert result["explanation_status"] == "unavailable"


def test_partial_conversation_preserves_valid_findings_and_requires_manual_review():
    class PartialReport(DemoModels):
        extract = TorchModels.extract

        def generate(self, prompt):
            if "Actually" in prompt:
                raise ValueError("Could not interpret correction")
            return {"item": "laptop", "damage": "screen_crack", "cause": "drop"}

    entry = cases()[0]
    messages = [*entry["messages"], {"role": "claimant", "id": "m-02", "text": "Actually, these photos may be from my old laptop."}]
    rows = [{"storage_key": photo["id"], "upload_id": photo["id"], "submitted_view": photo["view"]}
            for photo in entry["photos"]]
    objects = {photo["id"]: base64.b64decode(photo["content_base64"]) for photo in entry["photos"]}
    config = Settings(mode="demo")
    result = analyze({"item": "laptop", "messages": messages, "history_flags": []}, rows, objects,
                     PartialReport(), load_rules(config.rules_path), config)

    assert result["status"] == "MANUAL_REVIEW"
    assert result["text_extraction_status"] == "unavailable"
    assert result["reasons"][0]["reason"] == "CONVERSATION_EXTRACTION_INCOMPLETE"
    assert result["conversation"]["damage"] == "screen_crack"
    assert result["conversation"]["message_ids"] == ["m-01"]
    assert result["visual_findings"]["screen_crack"]["observation"] == "LOCALIZED"
    assert result["explanation_status"] == "unavailable"


def test_mislabeled_and_oversize_dimensions_are_rejected():
    stream = BytesIO()
    Image.new("RGB", (6000, 32)).save(stream, "PNG")
    with pytest.raises(ValueError):
        prepare_photo(Photo(id="large", view="unknown", media_type="image/png",
                            content_base64=base64.b64encode(stream.getvalue()).decode()))
    clean = cases()[0]["photos"][0]
    with pytest.raises(ValueError):
        prepare_photo(Photo(**{**clean, "media_type": "image/jpeg"}))


def test_missing_models_return_readiness_error():
    config = Settings(mode="real", database_url="postgresql://unused/claims", photo_secret="x" * 40,
                      oidc_issuer="https://identity.example", oidc_audience="claims",
                      oidc_jwks="https://identity.example/jwks", insurer_url="https://insurer.example/reviews",
                      insurer_token="configured", model_version="v1", view_version="v1",
                      text_version="v1", detector="/missing/model.pt")
    app.dependency_overrides[settings] = lambda: config
    try:
        client = TestClient(app)
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.json()["reason"] == "MODEL_ARTIFACTS_UNAVAILABLE"
        assert client.get("/api/v1/session", headers={"Authorization": "Bearer demo-adjuster"}).status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_real_authentication_enforces_the_configured_tenant(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from claimreview import auth

    config = Settings(mode="real", deployment_tenant="sandbox", oidc_issuer="https://identity.example",
                      oidc_jwks="https://identity.example/jwks", oidc_audience="claims")
    monkeypatch.setattr(auth, "jwks", lambda _: SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key="test-key")
    ))
    identity = {"sub": "reviewer", "tenant": "sandbox", "role": "adjuster"}
    monkeypatch.setattr(auth.jwt, "decode", lambda *args, **kwargs: identity)
    assert auth.authenticate(config, "Bearer test").tenant == "sandbox"
    identity["tenant"] = "another-insurer"
    with pytest.raises(HTTPException) as error:
        auth.authenticate(config, "Bearer test")
    assert error.value.status_code == 403


def test_versioned_evidence_store_reuses_exact_object_version(monkeypatch):
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    from claimreview.storage import EvidenceVersionUnavailable, ObjectStore

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    storage = ObjectStore(Settings(s3_bucket="test-bucket", s3_require_version=True))
    photo = b"synthetic normalized evidence"
    key = "claims/test.png"
    with Stubber(storage.client) as client:
        client.add_response("head_bucket", {}, {"Bucket": storage.bucket})
        client.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": storage.bucket})
        client.add_response("put_object", {"VersionId": "v1"}, {"Bucket": storage.bucket, "Key": key,
                                                          "Body": photo, "ContentType": "image/png"})
        client.add_response("get_object", {"Body": StreamingBody(BytesIO(photo), len(photo))},
                            {"Bucket": storage.bucket, "Key": key, "VersionId": "v1"})
        client.add_response("put_object", {}, {"Bucket": storage.bucket, "Key": key,
                                              "Body": photo, "ContentType": "image/png"})
        storage.ready()
        assert storage.get(key, storage.put(key, photo)) == photo
        with pytest.raises(EvidenceVersionUnavailable):
            storage.put(key, photo)
