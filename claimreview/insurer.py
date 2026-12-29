import json
import time
from urllib.parse import quote_plus

import httpx

from claimreview.transport_policy import bearer_value, retry_after_seconds


class DeliveryError(Exception):
    def __init__(self, code, retryable, retry_after=None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


def retryable_status(status):
    return status in {408, 425, 429} or status >= 500


class InsurerClient:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.client = httpx.Client(timeout=httpx.Timeout(12, connect=4), follow_redirects=False,
                                   transport=transport)
        self.token = None
        self.expires_at = 0.0

    def close(self):
        self.client.close()

    def get_token(self):
        settings = self.settings
        if not settings.insurer_token_url:
            return settings.insurer_token
        if self.token and time.monotonic() < self.expires_at:
            return self.token
        self.token = None
        form = {"grant_type": "client_credentials"}
        if settings.insurer_scope:
            form["scope"] = settings.insurer_scope
        auth = httpx.BasicAuth(quote_plus(settings.insurer_client_id), quote_plus(settings.insurer_client_secret))
        with self.client.stream("POST", settings.insurer_token_url, data=form, auth=auth,
                                headers={"Accept": "application/json"}) as response:
            if not response.is_success:
                raise DeliveryError("INSURER_AUTH_REJECTED", retryable_status(response.status_code),
                                    retry_after_seconds(response.headers.get("Retry-After")))
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > 32 * 1024:
                    raise DeliveryError("INSURER_AUTH_INVALID", False)
                data.extend(chunk)
        try:
            payload = json.loads(data)
            token = payload["access_token"]
            expires = payload.get("expires_in", 60)
            token_type = payload["token_type"]
            if (not bearer_value(token) or not isinstance(token_type, str) or token_type.lower() != "bearer"
                    or type(expires) is not int or expires < 1):
                raise ValueError("Invalid token response")
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise DeliveryError("INSURER_AUTH_INVALID", False) from exc
        self.token = token
        self.expires_at = time.monotonic() + max(0, min(expires, 86_400) - min(30, expires / 2))
        return token

    def send(self, event):
        for refresh in (False, True):
            token = self.get_token()
            headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": event["event_id"]}
            with self.client.stream("POST", self.settings.insurer_url, json=event, headers=headers) as response:
                status = response.status_code
                if status in {200, 201, 204}:
                    return
                if status == 202:
                    raise DeliveryError("INSURER_CONFIRMATION_PENDING", True,
                                        retry_after_seconds(response.headers.get("Retry-After")))
                if response.is_success:
                    raise DeliveryError("INSURER_ACKNOWLEDGMENT_UNRECOGNIZED", False)
                if status == 401 and self.settings.insurer_token_url and not refresh:
                    self.token = None
                    continue
                raise DeliveryError("INSURER_REJECTED", retryable_status(status),
                                    retry_after_seconds(response.headers.get("Retry-After")))
