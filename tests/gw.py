"""Shared helper for tests that run against a live gateway (security, evals, load).
The demo password is read from the DEMO_USER_PASSWORD environment variable or, failing that, from the
git-ignored .env at the repository root. It is never printed or written anywhere."""
import os
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8088").rstrip("/")
API = BASE_URL + "/api/v1"


def demo_password() -> str:
    pw = os.environ.get("DEMO_USER_PASSWORD", "")
    if not pw:
        env = ROOT / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.startswith("DEMO_USER_PASSWORD="):
                    pw = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not pw:
        raise RuntimeError("DEMO_USER_PASSWORD is not set (env var or .env)")
    return pw


class Gateway:
    def __init__(self, timeout: float = 90):
        self.c = httpx.Client(timeout=timeout)
        self.tokens: dict[str, str] = {}

    def token(self, user: str) -> str:
        if user not in self.tokens:
            r = self.c.post(f"{API}/auth/login", json={"username": user, "password": demo_password()})
            r.raise_for_status()
            self.tokens[user] = r.json()["access_token"]
        return self.tokens[user]

    def h(self, user: str) -> dict:
        return {"authorization": f"Bearer {self.token(user)}"}

    def req(self, user: str | None, method: str, path: str, retry_auth: bool = True, **kw) -> httpx.Response:
        extra = kw.pop("headers", {})
        r = self.c.request(method, API + path, headers={**(self.h(user) if user else {}), **extra}, **kw)
        if r.status_code == 401 and user and retry_auth:  # access token expired during a long run: sign in again
            self.tokens.pop(user, None)
            r = self.c.request(method, API + path, headers={**self.h(user), **extra}, **kw)
        return r
