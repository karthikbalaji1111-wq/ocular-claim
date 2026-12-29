from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError

from claimreview.transport_policy import https_endpoint


@dataclass(frozen=True)
class Principal:
    subject: str
    tenant: str
    role: str


DEMO_IDENTITIES = {
    "demo-claimant-alex": Principal("alex", "demo", "claimant"),
    "demo-claimant-sam": Principal("sam", "demo", "claimant"),
    "demo-adjuster": Principal("reviewer", "demo", "adjuster"),
    "demo-insurer-import": Principal("mock-insurer", "demo", "insurer"),
    "demo-other-tenant-adjuster": Principal("reviewer", "other", "adjuster"),
}


@lru_cache(maxsize=4)
def jwks(url):
    return PyJWKClient(url, timeout=4)


def authenticate(settings, authorization):
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 8192:
        raise HTTPException(401, "Bearer credentials required", headers={"WWW-Authenticate": "Bearer"})
    if settings.demo:
        if token in DEMO_IDENTITIES:
            return DEMO_IDENTITIES[token]
        raise HTTPException(401, "Invalid demo credentials")
    if (settings.mode != "real" or not settings.oidc_audience or
            not all(https_endpoint(url) for url in (settings.oidc_issuer, settings.oidc_jwks))):
        raise HTTPException(503, "Authentication unavailable")
    try:
        key = jwks(settings.oidc_jwks).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], issuer=settings.oidc_issuer,
            audience=settings.oidc_audience, options={"require": ["exp", "sub", "iat", "tenant", "role"]},
        )
        subject, tenant, role = claims["sub"], claims["tenant"], claims["role"]
        if (not all(isinstance(value, str) and 0 < len(value) <= 200 and "\0" not in value
                    for value in (subject, tenant, role))
                or role not in {"claimant", "adjuster", "insurer"}):
            raise ValueError("Invalid principal")
        if not settings.deployment_tenant or tenant != settings.deployment_tenant:
            raise HTTPException(403, "Tenant is outside this deployment")
        return Principal(subject, tenant, role)
    except PyJWKClientConnectionError:
        raise HTTPException(503, "Identity signing keys are unavailable") from None
    except (jwt.PyJWTError, ValueError):
        raise HTTPException(401, "Invalid credentials") from None


def require(principal, *roles):
    if principal.role not in roles:
        raise HTTPException(403, "Insufficient permissions")
