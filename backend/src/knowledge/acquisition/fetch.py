import asyncio
import hashlib
import ipaddress
import mimetypes
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.knowledge.documents_schema.raw_document import RawDocument

BLOCKED_STATUS_CODES = {401, 403, 405, 451}

RETRYABLE_STATUS_CODES = {429, 503}

ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "host.docker.internal",
    "postgres",
    "redis",
    "qdrant",
    "searxng",
}


class FetcherUnavailableError(Exception):
    ""
class FetcherBlockedError(Exception):
    ""


def validate_safe_url(url: str) -> None:
    """Raise FetcherBlockedError if URL targets private/loopback/internal networks (SSRF protection)."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES or not parsed.hostname:
        raise FetcherBlockedError(f"Blocked unsafe URL scheme or missing host: {url}")

    host = parsed.hostname.lower().strip(".")
    if host in BLOCKED_HOSTNAMES or host.endswith(".internal") or host.endswith(".local"):
        raise FetcherBlockedError(f"Blocked internal hostname in URL: {url}")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Domain name rather than an IP literal
        return

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise FetcherBlockedError(f"Blocked private or reserved IP address in URL: {url}")


class Fetcher:

    def __init__(
        self,
        client: httpx.AsyncClient,
        timeout: float = 10.0,
        max_concurrency: int = 5,
        per_domain_delay: float = 0.0,
    ):
        self.client = client
        self.timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self.per_domain_delay = max(0.0, float(per_domain_delay))
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._domain_last_request: dict[str, float] = {}

    async def _wait_for_domain_slot(self, url: str) -> None:
        if self.per_domain_delay <= 0.0:
            return
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return
        lock = self._domain_locks.setdefault(host, asyncio.Lock())
        async with lock:
            last = self._domain_last_request.get(host)
            now = time.monotonic()
            if last is not None:
                wait_for = self.per_domain_delay - (now - last)
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
            self._domain_last_request[host] = time.monotonic()

    async def fetch(self, url: str) -> RawDocument:
        validate_safe_url(url)
        await self._wait_for_domain_slot(url)
        async with self._semaphore:
            return await self._fetch_with_retry(url)

    @retry(
        retry=retry_if_exception_type(FetcherUnavailableError),
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    async def _fetch_with_retry(self, url: str) -> RawDocument:
        try:
            response = await self.client.get(url, timeout=self.timeout)
        except httpx.ConnectError as e:
            raise FetcherUnavailableError(f"Cannot connect to {url}: {e}") from e
        except httpx.TimeoutException as e:
            raise FetcherUnavailableError(f"Timeout fetching {url}: {e}") from e

        status = response.status_code

        if status in RETRYABLE_STATUS_CODES:
            raise FetcherUnavailableError(f"HTTP {status} for {url}")
        if status in BLOCKED_STATUS_CODES:
            raise FetcherBlockedError(f"Blocked by site (HTTP {status}) for {url}")
        if status >= 400:
            raise httpx.HTTPError(f"HTTP {status} for {url}")

        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()

        if not content_type or content_type == "application/octet-stream":
            guessed, _ = mimetypes.guess_type(url)
            content_type = guessed or "text/html"

        return RawDocument(
            source=url,
            content=response.content,
            content_type=content_type,
            content_hash=hashlib.sha256(response.content).hexdigest(),
            fetched_at=datetime.now(timezone.utc),
        )