"""Exercise release images in a disposable staging tenant with synthetic evidence."""
import argparse
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import ssl
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from claimreview.artifacts import sha256_file
from scripts.demo import cases, request, until


ISSUER = "https://fixture:8443"
AUDIENCE = "claim-evidence-api"
TENANT = "synthetic-staging"
ROLES = ("claimreview_api", "claimreview_analysis", "claimreview_delivery", "claimreview_receiver")


def make_identity_fixture(directory):
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(tls_key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("fixture"),
                                                               x509.IPAddress(ip_address("127.0.0.1"))]), False)
                   .sign(tls_key, hashes.SHA256()))
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    (directory / "tls.pem").write_bytes(pem)
    (directory / "ca.pem").write_bytes(pem)
    (directory / "tls-key.pem").write_bytes(tls_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (directory / "tls-key.pem").chmod(0o600)
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    (directory / "jwks.json").write_text(json.dumps({"keys": [{**jwk, "kid": "staging-fixture", "use": "sig"}]}))
    return signing_key


def token(key, subject, role, tenant=TENANT):
    now = datetime.now(timezone.utc)
    return jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + timedelta(minutes=10),
                       "sub": subject, "role": role, "tenant": tenant}, key, algorithm="RS256",
                      headers={"kid": "staging-fixture"})


def fixture_environment(directory, images, user, database_password, role_passwords, receiver_token):
    def database(role, name="claims"):
        password = role_passwords.get(role, database_password)
        return f"postgresql://{role}:{password}@db:5432/{name}"

    storage_key, storage_secret = token_hex(10), token_hex(20)
    return {
        "API_IMAGE": images.api, "WORKER_IMAGE": images.worker, "WEB_IMAGE": images.web,
        "STAGING_FIXTURE_DIR": str(directory), "STAGING_FIXTURE_USER": user,
        "POSTGRES_USER": "claimreview_migrator", "POSTGRES_PASSWORD": database_password,
        "DATABASE_URL": database("claimreview_api"), "ANALYSIS_DATABASE_URL": database("claimreview_analysis"),
        "DELIVERY_DATABASE_URL": database("claimreview_delivery"),
        "MIGRATION_DATABASE_URL": database("claimreview_migrator"),
        "STAGING_RECEIVER_DATABASE_URL": database("claimreview_receiver", "receiver"),
        "DEPLOYMENT_TENANT": TENANT, "OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": AUDIENCE,
        "OIDC_JWKS_URL": ISSUER + "/jwks", "OIDC_BROWSER_ORIGIN": ISSUER,
        "OIDC_BROWSER_CLIENT_ID": "claim-evidence-web", "PHOTO_GRANT_SECRET": token_hex(32),
        "INSURER_RESULTS_URL": ISSUER + "/reviews", "INSURER_RESULTS_TOKEN": receiver_token,
        "INSURER_TOKEN_URL": "", "INSURER_CLIENT_ID": "", "INSURER_CLIENT_SECRET": "",
        "MODEL_ARTIFACT_DIR": str(directory / "models"),
        "MODEL_MANIFEST_SHA256": sha256_file(directory / "models/manifest.json"),
        "MODEL_VERSION": "staging-fixture", "VIEW_MODEL_VERSION": "staging-fixture", "TEXT_MODEL_VERSION": "staging-fixture",
        "S3_ENDPOINT": "http://object:8333", "S3_BUCKET": "staging-evidence", "S3_REQUIRE_VERSION": "true",
        "OBJECT_ADMIN_ACCESS_KEY": storage_key, "OBJECT_ADMIN_SECRET_KEY": storage_secret,
        "API_STORAGE_ACCESS_KEY": storage_key, "API_STORAGE_SECRET_KEY": storage_secret,
        "ANALYSIS_STORAGE_ACCESS_KEY": storage_key, "ANALYSIS_STORAGE_SECRET_KEY": storage_secret,
    }


def wait_for_ready(web):
    for _ in range(90):
        try:
            with urlopen(web + "/api/v1/browser-auth", timeout=3) as response:
                if json.load(response).get("authority") == ISSUER:
                    return
        except URLError:
            pass
        time.sleep(2)
    raise RuntimeError("The staging web image did not reach the production-mode API")


def verify_claim(web, receiver, signing_key, receiver_token, trust):
    wait_for_ready(web)
    with urlopen(web + "/", timeout=5) as response:
        assert b"Claims Workspace" in response.read()
    importer = token(signing_key, "synthetic-importer", "insurer")
    adjuster = token(signing_key, "synthetic-adjuster", "adjuster")
    claimant = token(signing_key, "alex", "claimant")
    stranger = token(signing_key, "sam", "claimant")
    foreign = token(signing_key, "synthetic-adjuster", "adjuster", "outside-tenant")
    assert request(web, "/api/v1/session", adjuster)["mode"] == "real"
    request(web, "/api/v1/session", foreign, expected=403)
    payload = {**cases("STAGING")[0], "item_type": "tablet", "history_flags": ["repeat_claims_30d"]}
    intake = "/api/v1/integrations/claims"
    key = payload["external_claim_id"]
    request(web, intake, claimant, payload, key, expected=403)
    accepted = request(web, intake, importer, payload, key, expected=202)
    assert request(web, intake, importer, payload, key, expected=202) == accepted
    claim = f"/api/v1/claims/{accepted['claim_id']}"
    request(web, claim, stranger, expected=404)
    assessed = until(lambda: request(web, claim, adjuster),
                     lambda row: row["job"]["status"] in {"succeeded", "failed"}, seconds=180)
    assert assessed["job"]["status"] == "succeeded", assessed["job"]
    assert assessed["assessment"]["mode"] == "real"
    assert assessed["assessment"]["status"] == "MANUAL_REVIEW"
    assert assessed["assessment"]["independent_review_flags"] == ["repeat_claims_30d"]
    assert "assessment" not in request(web, claim, claimant)
    photo = f'{claim}/photos/{assessed["photos"][0]["id"]}'
    grant = request(web, photo + "/access", adjuster, method="POST")["token"]
    headers = {"X-Photo-Grant": grant}
    request(web, photo, claimant, headers=headers, expected=403)
    assert request(web, photo, adjuster, headers=headers).startswith(b"\x89PNG\r\n\x1a\n")
    decision = {"decision": "MANUAL_REVIEW", "reason": "Synthetic staging review of a tablet submission.",
                "expected_evidence_revision": 1, "expected_revision": 0}
    dispositions = claim + "/dispositions"
    request(web, dispositions, adjuster, {**decision, "decision": "SUPPORTED"}, "support", expected=422)
    event = request(web, dispositions, adjuster, decision, "review", expected=202)
    assert request(web, dispositions, adjuster, decision, "review", expected=202) == event
    checked = until(lambda: request(web, claim, adjuster)["dispositions"][0],
                    lambda row: row["delivery_status"] in {"succeeded", "failed"})
    assert checked["delivery_status"] == "succeeded", checked["delivery_error"]
    assert checked["delivery_attempts"] >= 2
    receipt_request = Request(receiver + "/reviews/" + event["event_id"],
                              headers={"Authorization": f"Bearer {receiver_token}"})
    with urlopen(receipt_request, context=trust, timeout=10) as response:
        receipt = json.load(response)
    assert receipt["event_id"] == event["event_id"] and receipt["tenant"] == TENANT
    assert receipt["review"]["decision"] == "MANUAL_REVIEW" and receipt["assessment"]["mode"] == "real"
    print(json.dumps({"mode": "real", "assessment": "MANUAL_REVIEW", "insurer_receipt": "confirmed",
                      "delivery_attempts": checked["delivery_attempts"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="claimreview-api:candidate")
    parser.add_argument("--worker", default="claimreview-worker:candidate")
    parser.add_argument("--web", default="claimreview-web:candidate")
    images = parser.parse_args()
    project = "claimreview-staging-test-" + token_hex(5)
    artifacts = Path("artifacts").resolve()
    artifacts.mkdir(exist_ok=True)
    user = f"{os.getuid()}:{os.getgid()}"
    with TemporaryDirectory(prefix=project + "-", dir=artifacts) as scratch:
        root = Path(scratch)
        signing_key = make_identity_fixture(root)
        shutil.copyfile("tests/real_mode_fixture.py", root / "real_mode_fixture.py")
        fixture_container = subprocess.check_output([
            "docker", "create", "--network", "none", images.worker, "python", "-m", "scripts.verify_model_runtime",
            "--output", "/tmp/models",
        ], text=True).strip()
        try:
            subprocess.run(["docker", "start", "--attach", fixture_container], check=True)
            subprocess.run(["docker", "cp", fixture_container + ":/tmp/models", root / "models"], check=True)
        finally:
            subprocess.run(["docker", "rm", fixture_container], check=True, stdout=subprocess.DEVNULL)
        models = root / "models"
        models.chmod(0o755)
        for artifact in models.rglob("*"):
            artifact.chmod(0o755 if artifact.is_dir() else 0o644)
        passwords = {role: token_hex(20) for role in ROLES}
        receiver_token = token_hex(32)
        env = {**os.environ, **fixture_environment(root, images, user, token_hex(20), passwords, receiver_token)}
        command = ["docker", "compose", "-p", project, "-f", "deploy/staging.compose.yaml",
                   "-f", "deploy/staging-test.compose.yaml", "--profile", "local-db", "--profile", "synthetic-storage"]

        def compose(*args, **options):
            return subprocess.run([*command, *args], env=env, check=True, text=True, **options)

        try:
            compose("up", "-d", "--wait", "db", "object")
            compose("run", "--rm", "--no-deps", "migrate")
            statements = "\n".join(f"CREATE ROLE {role} LOGIN PASSWORD '{password}';" for role, password in passwords.items())
            compose("exec", "-T", "db", "psql", "-v", "ON_ERROR_STOP=1", "-U", "claimreview_migrator", "-d", "claims",
                    input=statements + "\nCREATE DATABASE receiver OWNER claimreview_receiver;\n" +
                    Path("deploy/runtime-grants.sql").read_text())
            compose("run", "--rm", "--no-deps", "bucket")
            compose("run", "--rm", "--no-deps", "worker", "python", "-c",
                    "from claimreview.artifacts import validate_manifest; from claimreview.config import Settings, load_rules; "
                    "from claimreview.models import load_models; config=Settings(); validate_manifest(config, verify_files=True); "
                    "load_models(config,load_rules(config.rules_path))")
            compose("up", "-d", "--wait", "api", "worker", "delivery", "web", "fixture")
            web = "http://" + compose("port", "web", "8080", capture_output=True).stdout.strip()
            receiver = "https://" + compose("port", "fixture", "8443", capture_output=True).stdout.strip()
            verify_claim(web, receiver, signing_key, receiver_token, ssl.create_default_context(cafile=str(root / "ca.pem")))
        except Exception:
            compose("logs", "--tail", "70")
            raise
        finally:
            compose("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    main()
