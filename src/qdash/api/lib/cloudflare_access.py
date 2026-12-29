"""Verify Cloudflare Access user assertions for two distinct Access applications."""

import hashlib
import os
import re
from dataclasses import dataclass
from functools import lru_cache

import jwt

from qdash.api.lib.errors import PermissionDeniedError

MCP_PREFIX = "cfmcp."


@dataclass(frozen=True)
class AccessConfig:
    issuer: str
    web_aud: str
    mcp_aud: str
    host: str


def access_config() -> AccessConfig | None:
    """Incomplete configuration disables both enrollment and delegated access."""
    issuer, web, mcp = (
        os.getenv("QDASH_CF_" + key, "").strip() for key in ("ISSUER", "WEB_AUD", "MCP_AUD")
    )
    public_url = os.getenv("CLIENT_URL", "").strip().lower()
    origin = re.fullmatch(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)/?", public_url)
    if (
        not re.fullmatch(r"https://[a-z0-9-]+\.cloudflareaccess\.com", issuer)
        or not all(re.fullmatch("[a-f0-9]{64}", aud) for aud in (web, mcp))
        or web == mcp
        or not origin
    ):
        return None
    return AccessConfig(issuer, web, mcp, origin[1])


@lru_cache(maxsize=4)
def _keys(issuer: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(issuer + "/cdn-cgi/access/certs", timeout=4)


@dataclass(frozen=True)
class AccessIdentity:
    key: str
    email: str

    @property
    def confirmation_id(self) -> str:
        """An opaque, stable fingerprint naming this account to the browser that reviews it."""
        return hashlib.sha256(self.key.encode()).hexdigest()


def verified_identity(assertion: str, *, web: bool) -> AccessIdentity:
    """Trust the configured issuer and audience only, never headers naming an email."""
    config = access_config()
    denied = "A valid Cloudflare Access user login is required."
    if not config or not assertion or len(assertion) > 16384 or not assertion.isascii():
        raise PermissionDeniedError(denied)
    audience = config.web_aud if web else config.mcp_aud
    try:
        key = _keys(config.issuer).get_signing_key_from_jwt(assertion)
        claims = jwt.decode(
            assertion,
            key.key,
            algorithms=["RS256"],
            issuer=config.issuer,
            audience=audience,
            options={"require": ["exp", "iss", "aud", "sub", "email"]},
        )
    except (jwt.PyJWTError, TypeError, ValueError, OSError):
        raise PermissionDeniedError(denied) from None
    sub, email = claims["sub"], claims["email"]
    if (
        not isinstance(sub, str)
        or not sub.strip()
        or not isinstance(email, str)
        or not email.strip()
        or claims["aud"] not in (audience, [audience])
    ):
        raise PermissionDeniedError(denied)
    return AccessIdentity(f"{config.issuer}/{sub}", email)
