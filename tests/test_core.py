import tempfile
import unittest
from pathlib import Path

from claimreview.artifacts import validate_manifest, write_manifest
from claimreview.config import Settings, load_rules
from claimreview.evidence import assess, validated_explanation
from claimreview.models import DemoModels
from scripts.model_data import make_split, partition, read_dataset
from scripts.pilot import decision_metrics, time_metrics


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_rules("config/rules.json")
        self.photos = [
            {"photo_id": "overview", "view": "device_overview", "usable": True},
            {"photo_id": "closeup", "view": "screen_closeup", "usable": True},
        ]
        self.report, ok = DemoModels().extract([
            {"id": "m1", "role": "claimant", "text": "I dropped my laptop and cracked the screen."},
            {"id": "m2", "role": "agent", "text": "Could this be water damage?"},
        ], ["screen_crack"])
        self.assertTrue(ok)

    def test_photo_evidence_is_required_and_low_confidence_is_uncertain(self):
        detection = {"damage_class": "screen_crack", "photo_id": "closeup", "confidence": 0.55}
        result = assess(self.rules, "laptop", self.report, self.photos, [detection])
        self.assertEqual(result["status"], "MANUAL_REVIEW")
        self.assertEqual(result["reasons"][0]["reason"], "DETECTION_UNCERTAIN")
        self.assertEqual(result["reasons"][0]["message_ids"], ["m1"])
        result = assess(self.rules, "laptop", self.report, self.photos[:1], [])
        self.assertEqual(result["status"], "MORE_EVIDENCE_REQUIRED")
        self.assertEqual(result["missing_views"], ["screen_closeup"])

    def test_detection_absence_is_inconclusive(self):
        result = assess(self.rules, "laptop", self.report, self.photos, [])
        self.assertEqual(result["status"], "MANUAL_REVIEW")
        self.assertEqual(result["reasons"][0]["reason"], "DAMAGE_NOT_CONFIRMED")

    def test_unsupported_report_keeps_visual_observation(self):
        detection = {"damage_class": "screen_crack", "photo_id": "closeup", "confidence": 0.95}
        visual = assess(self.rules, "laptop", self.report, self.photos, [detection])
        unsupported = assess(self.rules, "laptop", {**self.report, "damage": "water_damage"},
                             self.photos, [detection])
        self.assertEqual(visual["status"], "SUPPORTED")
        self.assertEqual(unsupported["status"], "MANUAL_REVIEW")
        self.assertEqual(unsupported["visual_findings"], visual["visual_findings"])

    def test_explanations_accept_only_grounded_exact_references(self):
        result = assess(self.rules, "laptop", self.report, self.photos, [])
        ref = result["reasons"][0]
        self.assertIn("message m1", validated_explanation(ref, result))
        self.assertIsNone(validated_explanation({**ref, "photo_ids": ["fabricated"]}, result))
        self.assertIsNone(validated_explanation({**ref, "assertion": "Approved"}, result))

    def test_real_environment_rejects_missing_model_artifacts(self):
        settings = Settings(mode="real", database_url="postgresql://example/claims",
                            photo_secret="x" * 40, oidc_issuer="https://identity.example",
                            oidc_audience="claims", oidc_jwks="https://identity.example/jwks",
                            insurer_url="https://insurer.example/reviews", insurer_token="configured",
                            model_version="det-v1", view_version="view-v1", text_version="text-v1",
                            detector="/missing/model.pt")
        with self.assertRaisesRegex(ValueError, "Model artifacts"):
            settings.check()


class DataTests(unittest.TestCase):
    def test_failed_checkpoint_write_preserves_previous_weights(self):
        from scripts.detector import save_checkpoint

        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "detector.pt"
            checkpoint.write_bytes(b"previous good checkpoint")

            def interrupted(_, path):
                path.write_bytes(b"partial checkpoint")
                raise OSError("interrupted")

            with self.assertRaisesRegex(OSError, "interrupted"):
                save_checkpoint(checkpoint, {}, interrupted)
            self.assertEqual(checkpoint.read_bytes(), b"previous good checkpoint")
            self.assertEqual(list(checkpoint.parent.iterdir()), [checkpoint])

    def test_split_by_claim_and_reject_overlap(self):
        rows = [{"claim_id": str(ident), "image": str(photo)} for ident in range(12) for photo in range(3)]
        split = make_split(rows, 1042)
        parts = partition(rows, split)
        self.assertEqual(split, make_split(list(reversed(rows)), 1042))
        self.assertEqual(sum(len(value) for value in parts.values()), len(rows))
        split["test"].append(split["train"][0])
        with self.assertRaisesRegex(ValueError, "more than one split"):
            partition(rows, split)

    def test_duplicate_photo_bytes_across_claims_are_rejected(self):
        import json

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in ("a.png", "b.png"):
                (folder / name).write_bytes(b"same")
            manifest = folder / "dataset.jsonl"
            manifest.write_text("\n".join(json.dumps({"claim_id": name, "image": name, "boxes": []})
                                          for name in ("a.png", "b.png")))
            with self.assertRaisesRegex(ValueError, "across claims"):
                read_dataset(manifest)


class ArtifactTests(unittest.TestCase):
    def test_release_manifest_records_and_rejects_changed_artifacts(self):
        with tempfile.TemporaryDirectory() as working:
            root = Path(working)
            view, text = root / "view", root / "text"
            view.mkdir()
            text.mkdir()
            model = root / "detector.pt"
            model.write_bytes(b"test")
            (view / "config.json").write_text("{}")
            (text / "config.json").write_text("{}")
            checksum = write_manifest(root)
            settings = Settings(model_manifest=str(root / "manifest.json"), model_manifest_sha256=checksum,
                                detector=str(model), view_model=str(view), transformer=str(text))
            validate_manifest(settings, verify_files=True)
            model.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "differ from"):
                validate_manifest(settings, verify_files=True)


class TransportPolicyTests(unittest.TestCase):
    def test_supported_https_targets_and_bounded_retry_dates(self):
        from datetime import datetime, timezone

        from claimreview.transport_policy import https_endpoint, retry_after_seconds

        self.assertTrue(https_endpoint("https://insurer.example/reviews"))
        self.assertFalse(https_endpoint("http://insurer.example/reviews"))
        self.assertFalse(https_endpoint("https://user:password@insurer.example/reviews"))
        self.assertFalse(https_endpoint("https://insurer.example:bad/reviews"))
        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(retry_after_seconds("Tue, 22 Dec 2026 12:02:00 GMT", now), 120)
        self.assertEqual(retry_after_seconds("5000", now), 3600)
        self.assertIsNone(retry_after_seconds("unknown", now))


class PilotTests(unittest.TestCase):
    def test_evidence_accuracy_review_rate_and_median_time(self):
        decisions = [
            {"claim_id": "1", "adjudicated_label": "SUPPORTED", "predicted_label": "SUPPORTED"},
            {"claim_id": "2", "adjudicated_label": "MORE_EVIDENCE_REQUIRED", "predicted_label": "MANUAL_REVIEW"},
        ]
        metrics = decision_metrics(decisions)
        self.assertEqual(metrics["decision_accuracy"], 0.5)
        self.assertEqual(metrics["manual_review_rate"], 0.5)
        pilot = time_metrics([
            {"pair_id": "1", "without_tool_active_seconds": "80", "with_tool_active_seconds": "48"},
            {"pair_id": "2", "without_tool_active_seconds": "120", "with_tool_active_seconds": "72"},
        ])
        self.assertAlmostEqual(pilot["median_reduction"], 0.4)

    def test_baseline_and_false_support_expose_unsafe_or_unhelpful_predictions(self):
        labels = ["MANUAL_REVIEW"] * 8 + ["SUPPORTED", "MORE_EVIDENCE_REQUIRED"]
        rows = [{"claim_id": str(index), "adjudicated_label": label, "predicted_label": "MANUAL_REVIEW"}
                for index, label in enumerate(labels)]
        baseline = decision_metrics(rows)
        self.assertEqual(baseline["decision_accuracy"], baseline["majority_baseline_accuracy"])
        self.assertEqual(baseline["manual_review_rate"], 1)
        self.assertEqual(baseline["supported_recall"], 0)
        self.assertIsNone(baseline["supported_precision"])

        rows[0]["predicted_label"] = "SUPPORTED"
        rows[8]["predicted_label"] = "SUPPORTED"
        risky = decision_metrics(rows)
        self.assertEqual(risky["supported_precision"], 0.5)
        self.assertEqual(risky["supported_recall"], 1)
        self.assertAlmostEqual(risky["false_support_rate"], 1 / 9)


if __name__ == "__main__":
    unittest.main()
