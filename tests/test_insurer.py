import json
import unittest

import httpx

from claimreview.config import Settings
from claimreview.insurer import DeliveryError, InsurerClient


class InsurerAdapterTests(unittest.TestCase):
    def config(self, **options):
        return Settings(mode="real", deployment_tenant="sandbox", database_url="postgresql://db/claims",
                        insurer_url="https://sandbox.example/reviews", **options)

    def test_oauth_refresh_after_401_preserves_event_id_and_json(self):
        settings = self.config(insurer_token_url="https://id.example/token", insurer_client_id="reviewer",
                               insurer_client_secret="synthetic-secret", insurer_scope="reviews")
        settings.check_delivery()
        state = {"tokens": 0, "deliveries": []}
        event = {"event_id": "review-event", "schema_version": 2}
        def transport(request):
            if request.url.host == "id.example":
                self.assertTrue(request.headers["Authorization"].startswith("Basic "))
                self.assertIn(b"grant_type=client_credentials", request.content)
                self.assertIn(b"scope=reviews", request.content)
                state["tokens"] += 1
                return httpx.Response(200, json={"access_token": f"test-token-{state['tokens']}",
                                                 "token_type": "Bearer", "expires_in": 120})
            state["deliveries"].append((request.headers["Idempotency-Key"], json.loads(request.content)))
            if request.headers["Authorization"] == "Bearer test-token-1":
                return httpx.Response(401)
            return httpx.Response(201)
        client = InsurerClient(settings, httpx.MockTransport(transport))
        self.addCleanup(client.close)
        client.send(event)
        client.send(event)
        self.assertEqual(state["tokens"], 2)
        self.assertEqual(state["deliveries"], [("review-event", event)] * 3)

    def test_retry_after_is_exposed_to_worker_and_redirect_is_rejected(self):
        settings = self.config(insurer_token="synthetic")
        responses = iter([
            httpx.Response(429, headers={"Retry-After": "90"}),
            httpx.Response(307, headers={"Location": "https://elsewhere.example/"}),
        ])
        client = InsurerClient(settings, httpx.MockTransport(lambda _: next(responses)))
        self.addCleanup(client.close)
        with self.assertRaises(DeliveryError) as limited:
            client.send({"event_id": "sample"})
        self.assertTrue(limited.exception.retryable)
        self.assertEqual(limited.exception.retry_after, 90)
        with self.assertRaises(DeliveryError) as redirected:
            client.send({"event_id": "sample"})
        self.assertFalse(redirected.exception.retryable)

    def test_unrecognized_success_status_does_not_complete_delivery(self):
        settings = self.config(insurer_token="synthetic")
        client = InsurerClient(settings, httpx.MockTransport(lambda _: httpx.Response(207)))
        self.addCleanup(client.close)
        with self.assertRaisesRegex(DeliveryError, "INSURER_ACKNOWLEDGMENT_UNRECOGNIZED") as rejected:
            client.send({"event_id": "sample"})
        self.assertFalse(rejected.exception.retryable)

    def test_invalid_token_response_is_not_forwarded(self):
        settings = self.config(insurer_token_url="https://id.example/token", insurer_client_id="reviewer",
                               insurer_client_secret="synthetic-secret")
        def transport(request):
            self.assertEqual(request.url.host, "id.example")
            return httpx.Response(200, json={"access_token": "bad token", "token_type": "Bearer"})
        client = InsurerClient(settings, httpx.MockTransport(transport))
        self.addCleanup(client.close)
        with self.assertRaisesRegex(DeliveryError, "INSURER_AUTH_INVALID"):
            client.send({"event_id": "sample"})
