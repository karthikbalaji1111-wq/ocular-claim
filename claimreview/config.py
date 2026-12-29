import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from claimreview.transport_policy import bearer_value, https_endpoint


class ModelArtifactsUnavailable(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    mode: str = field(default_factory=lambda: os.getenv("APP_MODE", "unconfigured"))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    s3_endpoint: str | None = field(default_factory=lambda: os.getenv("S3_ENDPOINT") or None)
    s3_bucket: str = field(default_factory=lambda: os.getenv("S3_BUCKET", "claim-evidence"))
    s3_require_version: bool = field(default_factory=lambda: os.getenv("S3_REQUIRE_VERSION", "false").lower() == "true")
    oidc_issuer: str = field(default_factory=lambda: os.getenv("OIDC_ISSUER", ""))
    oidc_audience: str = field(default_factory=lambda: os.getenv("OIDC_AUDIENCE", ""))
    oidc_jwks: str = field(default_factory=lambda: os.getenv("OIDC_JWKS_URL", ""))
    photo_secret: str = field(default_factory=lambda: os.getenv("PHOTO_GRANT_SECRET", ""))
    insurer_url: str = field(default_factory=lambda: os.getenv("INSURER_RESULTS_URL", ""))
    insurer_token: str = field(default_factory=lambda: os.getenv("INSURER_RESULTS_TOKEN", ""))
    insurer_token_url: str = field(default_factory=lambda: os.getenv("INSURER_TOKEN_URL", ""))
    insurer_client_id: str = field(default_factory=lambda: os.getenv("INSURER_CLIENT_ID", ""))
    insurer_client_secret: str = field(default_factory=lambda: os.getenv("INSURER_CLIENT_SECRET", ""))
    insurer_scope: str = field(default_factory=lambda: os.getenv("INSURER_SCOPE", ""))
    detector: str = field(default_factory=lambda: os.getenv("DETECTOR_PATH", ""))
    transformer: str = field(default_factory=lambda: os.getenv("TRANSFORMER_DIR", ""))
    view_model: str = field(default_factory=lambda: os.getenv("VIEW_MODEL_DIR", ""))
    model_version: str = field(default_factory=lambda: os.getenv("MODEL_VERSION", ""))
    view_version: str = field(default_factory=lambda: os.getenv("VIEW_MODEL_VERSION", ""))
    text_version: str = field(default_factory=lambda: os.getenv("TEXT_MODEL_VERSION", ""))
    model_manifest: str = field(default_factory=lambda: os.getenv("MODEL_MANIFEST", ""))
    model_manifest_sha256: str = field(default_factory=lambda: os.getenv("MODEL_MANIFEST_SHA256", ""))
    deployment_tenant: str = field(default_factory=lambda: os.getenv("DEPLOYMENT_TENANT", ""))
    browser_client_id: str = field(default_factory=lambda: os.getenv("OIDC_BROWSER_CLIENT_ID", ""))
    browser_scope: str = field(default_factory=lambda: os.getenv("OIDC_BROWSER_SCOPE", "openid profile"))
    worker_kind: str = field(default_factory=lambda: os.getenv("WORKER_KIND", "all"))
    device: str = field(default_factory=lambda: os.getenv("MODEL_DEVICE", "cpu"))
    rules_path: str = field(default_factory=lambda: os.getenv("RULES_PATH", "config/rules.json"))

    @property
    def demo(self):
        return self.mode == "demo"

    @property
    def versions(self):
        if self.demo:
            return {"detector": "demo-pixel-fixture-v1", "view": "demo-layout-fixture-v1",
                    "text": "demo-conversation-fixture-v1"}
        return {"detector": self.model_version, "view": self.view_version, "text": self.text_version}

    def bundle(self, rules):
        if not self.demo:
            self.check_model_identity()
        parts = (*self.versions.values(), rules["version"], rules["digest"])
        return "/".join(parts if self.demo else (*parts, self.model_manifest_sha256))

    def check_model_identity(self):
        if self.mode != "real" or not all(self.versions.values()):
            raise ValueError("Real model versions are required")
        if not re.fullmatch(r"[0-9a-f]{64}", self.model_manifest_sha256):
            raise ModelArtifactsUnavailable("An approved model manifest digest is required")

    def check_serving(self):
        if self.mode not in {"demo", "real"} or not self.database_url:
            raise ValueError("APP_MODE and DATABASE_URL are required")
        if self.demo:
            return
        if (not self.oidc_audience or len(self.photo_secret) < 32 or not self.browser_client_id
                or not self.deployment_tenant or not all(https_endpoint(url) for url in (
                    self.oidc_issuer, self.oidc_jwks))):
            raise ValueError("Real API mode requires a deployment tenant, HTTPS IdP and photo secret")

    def check_models(self):
        if self.mode not in {"demo", "real"} or not self.database_url:
            raise ValueError("APP_MODE and DATABASE_URL are required")
        if not self.demo:
            self.check_artifacts()

    def check_artifacts(self):
        if (not self.detector or not Path(self.detector).is_file() or
                not all(path and Path(path).is_dir() for path in (self.transformer, self.view_model))):
            raise ModelArtifactsUnavailable("Model artifacts are unavailable")
        self.check_model_identity()
        if not self.model_manifest or not Path(self.model_manifest).is_file():
            raise ModelArtifactsUnavailable("An approved model manifest is required")

    def check(self):
        self.check_models()
        self.check_serving()

    def check_delivery(self):
        if self.demo:
            return
        if (self.mode != "real" or not self.database_url or not self.deployment_tenant
                or not https_endpoint(self.insurer_url)):
            raise ValueError("Real delivery requires an authorized tenant and HTTPS destination")
        if self.insurer_token_url:
            if (self.insurer_token or not https_endpoint(self.insurer_token_url)
                    or not self.insurer_client_id or not self.insurer_client_secret):
                raise ValueError("Configure HTTPS OAuth client credentials or a static bearer token")
        elif not bearer_value(self.insurer_token) or self.insurer_client_id or self.insurer_client_secret:
            raise ValueError("Configure a bearer token or an OAuth token endpoint")


def load_rules(path):
    import hashlib

    raw = Path(path).read_bytes()
    rules = json.loads(raw)
    views = set(rules["views"])
    quality = rules["quality"]
    if (quality["minimum_edge"] < 32 or not 0 <= quality["minimum_contrast"] <= 128
            or not 0 <= quality["minimum_detail"] <= 255
            or not 0 < quality["maximum_clipped_fraction"] <= 1):
        raise ValueError("Invalid photo quality configuration")
    if not rules["version"] or not views or not rules["damage"]:
        raise ValueError("Rules must declare a version, views and damage classes")
    for rule in rules["damage"].values():
        required, detection = set(rule["required_views"]), set(rule["detection_views"])
        if not detection or not detection <= required <= views:
            raise ValueError("Invalid evidence view configuration")
        if not 0 < rule["uncertain_score"] < rule["support_score"] <= 1:
            raise ValueError("Invalid detector thresholds")
    rules["digest"] = hashlib.sha256(raw).hexdigest()
    return rules
