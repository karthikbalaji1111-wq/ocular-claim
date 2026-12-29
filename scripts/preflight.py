"""Check release dependencies without importing claims or sending insurer results."""
import argparse
import json
from pathlib import Path

import httpx
from psycopg.conninfo import conninfo_to_dict

from claimreview.artifacts import validate_manifest
from claimreview.config import Settings, load_rules
from claimreview.db import connect
from claimreview.storage import ObjectStore


def database(settings, production):
    if production and conninfo_to_dict(settings.database_url).get("sslmode") != "verify-full":
        raise ValueError("Use verify-full for a production database")
    with connect(settings) as conn:
        if conn.info.server_version < 170000:
            raise ValueError("PostgreSQL 17 or newer is required for deployment")
        if conn.execute("SELECT pg_is_in_recovery() AS recovery").fetchone()["recovery"]:
            raise ValueError("Database connection is read-only")
        versions = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
        expected = {path.name for path in Path("migrations").glob("*.sql")}
        if not expected <= versions:
            raise ValueError("One or more required migrations have not been applied")


def identity(settings):
    from urllib.parse import urljoin

    url = urljoin(settings.oidc_issuer.rstrip("/") + "/", ".well-known/openid-configuration")
    with httpx.Client(timeout=5, follow_redirects=False) as client:
        discovery = client.get(url)
        discovery.raise_for_status()
        provider = discovery.json()
        if (provider.get("issuer") != settings.oidc_issuer or provider.get("jwks_uri") != settings.oidc_jwks
                or "code" not in provider.get("response_types_supported", [])):
            raise ValueError("Identity discovery does not match the deployment")
        keys = client.get(settings.oidc_jwks)
        keys.raise_for_status()
        if not any(key.get("kty") == "RSA" and key.get("use", "sig") == "sig"
                   for key in keys.json().get("keys", [])):
            raise ValueError("The identity provider has no RSA signing keys")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("component", choices=["api", "analysis", "delivery"])
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    config = Settings()
    checklist = [("database", lambda: database(config, args.production))]
    settings_checks = {
        "api": [("api_configuration", config.check_serving), ("artifacts", config.check_models)],
        "analysis": [("artifacts", config.check_models)],
        "delivery": [("delivery_configuration", config.check_delivery)],
    }
    checklist[:0] = settings_checks[args.component]
    if args.component in {"api", "analysis"}:
        checklist += [("rules", lambda: load_rules(config.rules_path)),
                      ("object_storage", lambda: ObjectStore(config).ready())]
        if not config.demo:
            checklist.append(("model_manifest", lambda: validate_manifest(
                config, verify_files=args.component == "analysis")))
    if args.component == "api" and not config.demo:
        checklist.append(("identity_discovery", lambda: identity(config)))
    results = []
    if args.production and config.mode != "real":
        parser.error("A production preflight requires APP_MODE=real")
    for name, check in checklist:
        try:
            check()
            results.append({"check": name, "status": "pass"})
        except Exception as exc:
            results.append({"check": name, "status": "fail", "error_type": type(exc).__name__})
    print(json.dumps({"component": args.component, "mode": config.mode, "checks": results}, indent=2))
    return int(any(entry["status"] == "fail" for entry in results))


if __name__ == "__main__":
    raise SystemExit(main())
