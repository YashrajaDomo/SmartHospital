"""Resilient service-to-service HTTP: timeout on every call, retry with exponential backoff for
idempotent calls, and a circuit breaker per downstream service. Forwards the caller's token,
the correlation id and (via OTel httpx instrumentation) the W3C traceparent."""
import logging
import threading
import time

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .auth import service_token
from .config import settings
from .context import bearer_token, get_correlation_id
from .errors import AppError, DependencyTimeout, DependencyUnavailable
from .logging import log
from .telemetry import inc


class CircuitBreaker:
    def __init__(self, name: str, threshold: int = 5, reset_after: float = 30.0):
        self.name, self.threshold, self.reset_after = name, threshold, reset_after
        self.failures, self.opened_at, self.lock = 0, 0.0, threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.failures < self.threshold:
                return True
            if time.time() - self.opened_at > self.reset_after:  # half-open: let one try through
                return True
            return False

    def success(self):
        with self.lock:
            self.failures = 0

    def failure(self):
        with self.lock:
            self.failures += 1
            if self.failures == self.threshold:
                self.opened_at = time.time()
                inc("sh.circuit_breaker.opened", target=self.name)
                log("circuit_breaker.opened", logging.WARNING, error_code="DEP_UNAVAILABLE", resource=self.name)


class _Transient(Exception):
    pass


class ServiceClient:
    def __init__(self, name: str, timeout: float = 5.0):
        self.name = name
        self.base = settings().url(name)
        self.timeout = timeout
        self.breaker = CircuitBreaker(name)
        self.client = httpx.Client(timeout=timeout)

    def _headers(self, use_service_token: bool) -> dict:
        tok = service_token() if use_service_token or not bearer_token.get() else bearer_token.get()
        return {"authorization": f"Bearer {tok}", "x-correlation-id": get_correlation_id()}

    def request(self, method: str, path: str, *, service_auth: bool = False, retries: int | None = None, **kw):
        if not self.breaker.allow():
            raise DependencyUnavailable(f"{self.name} circuit open")
        idempotent = method.upper() in ("GET", "PUT", "DELETE", "HEAD")
        attempts = retries if retries is not None else (3 if idempotent else 1)

        @retry(stop=stop_after_attempt(attempts), wait=wait_exponential(multiplier=0.2, max=2),
               retry=retry_if_exception_type(_Transient), reraise=True)
        def _do():
            try:
                r = self.client.request(method, self.base + path, headers=self._headers(service_auth), **kw)
            except httpx.TimeoutException as e:
                raise _Transient("timeout") from e
            except httpx.TransportError as e:
                raise _Transient("unavailable") from e
            if r.status_code in (502, 503, 504):
                raise _Transient(str(r.status_code))
            return r

        try:
            r = _do()
        except _Transient as e:
            self.breaker.failure()
            if str(e) == "timeout":
                raise DependencyTimeout(f"{self.name} timed out")
            raise DependencyUnavailable(f"{self.name} unavailable")
        self.breaker.success()
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
            except Exception:
                err = {}
            raise AppError(err.get("message", f"{self.name} error"), err.get("code", "DEP_ERROR"), r.status_code)
        return r.json() if r.content else None

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)


_clients: dict[str, ServiceClient] = {}


def client(name: str) -> ServiceClient:
    if name not in _clients:
        _clients[name] = ServiceClient(name)
    return _clients[name]
