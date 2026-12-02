"""Google sign-in through the configured Supabase Auth project's PKCE flow."""

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import requests

CALLBACK_PATH = "/api/account/google/callback"
VERIFIER_COOKIE = "stock_monitor_google_pkce"
VERIFIER_PATTERN = re.compile(r"[A-Za-z0-9_-]{64}")


@dataclass(frozen=True, repr=False)
class SupabaseGoogle:
    origin: str
    publishable_key: str

    @classmethod
    def load(cls, local_config: Path):
        try:
            local = json.loads(local_config.read_text(encoding="utf-8")) if local_config.is_file() else {}
            if not isinstance(local, dict):
                return None
            url = str(os.environ.get("SUPABASE_URL") or local.get("SUPABASE_URL") or "").strip().rstrip("/")
            key = str(os.environ.get("SUPABASE_PUBLISHABLE_KEY") or local.get("SUPABASE_PUBLISHABLE_KEY") or "").strip()
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.path or parsed.query or parsed.fragment or not _public_key(key)):
                return None
        except (OSError, ValueError):
            return None
        return cls(url, key)

    def authorize_url(self, callback: str, verifier: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        return self.origin + "/auth/v1/authorize?" + urlencode({
            "provider": "google",
            "redirect_to": callback,
            "code_challenge": challenge,
            "code_challenge_method": "s256",
        })

    def exchange(self, code: str, verifier: str) -> tuple[str, str]:
        result = requests.post(
            self.origin + "/auth/v1/token",
            params={"grant_type": "pkce"},
            headers={"apikey": self.publishable_key},
            json={"auth_code": code, "code_verifier": verifier},
            timeout=8,
            allow_redirects=False,
        )
        if result.status_code != 200:
            raise ValueError("Supabase did not confirm the sign-in")
        user = result.json().get("user") or {}
        identities = user.get("identities") or []
        metadata = user.get("app_metadata") or {}
        if not any(identity.get("provider") == "google" for identity in identities) and metadata.get("provider") != "google":
            raise ValueError("Supabase did not confirm a Google identity")
        subject = str(UUID(user.get("id", "")))
        email = user.get("email")
        return subject, email if isinstance(email, str) and 0 < len(email) <= 254 else ""


def _public_key(key: str) -> bool:
    if re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key):
        return True
    # Legacy Supabase anon keys are public JWTs. Service-role keys are rejected.
    try:
        _, payload, _ = key.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return claims.get("role") == "anon"
    except (ValueError, AttributeError):
        return False
