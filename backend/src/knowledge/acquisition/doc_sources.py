import asyncio
from datetime import datetime, timezone
import hashlib
import logging
import os
import re
from urllib.parse import urljoin

import httpx

from src.knowledge.acquisition.fetch import Fetcher, validate_safe_url
from src.knowledge.documents_schema.raw_document import RawDocument

logger = logging.getLogger(__name__)

_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_DOC_EXTENSIONS = (".md", ".mdx", ".rst", ".txt")
_SKIP_FILENAMES = {
    "license",
    "license.md",
    "license.txt",
    "changelog.md",
    "changes.md",
    "code_of_conduct.md",
    "contributing.md",
    "security.md",
}


def extract_llms_txt_links(text: str, base_url: str, max_pages: int = 30) -> list[str]:
    """Extracts unique HTTP(S) documentation links from an llms.txt index file."""
    urls: list[str] = []
    seen: set[str] = set()
    for match in _MD_LINK_RE.finditer(text):
        raw_target = match.group(1).strip().strip("<>")
        if not raw_target or raw_target.startswith("#"):
            continue
        resolved = urljoin(base_url, raw_target).split("#", 1)[0]
        if resolved in seen or resolved == base_url:
            continue
        try:
            validate_safe_url(resolved)
        except Exception:
            continue
        seen.add(resolved)
        urls.append(resolved)
        if len(urls) >= max_pages:
            break
    return urls


async def fetch_llms_txt(
    fetcher: Fetcher,
    url: str,
    *,
    follow_links: bool = True,
    max_pages: int = 30,
) -> list[RawDocument]:
    """Fetches an llms.txt or llms-full.txt URL and optionally follows its Markdown doc links."""
    validate_safe_url(url)
    root_doc = await fetcher.fetch(url)
    text = root_doc.content.decode("utf-8", errors="replace")

    normalized_root = RawDocument(
        source=root_doc.source,
        content=root_doc.content,
        content_type="text/markdown",
        content_hash=root_doc.content_hash,
        fetched_at=root_doc.fetched_at,
    )

    is_full = url.lower().endswith("llms-full.txt")
    if is_full or not follow_links:
        return [normalized_root]

    links = extract_llms_txt_links(text, url, max_pages=max_pages)
    if not links:
        return [normalized_root]

    async def _safe_fetch(link: str) -> RawDocument | None:
        try:
            doc = await fetcher.fetch(link)
            ctype = doc.content_type
            if link.lower().endswith((".md", ".mdx", ".txt")):
                ctype = "text/markdown"
            return RawDocument(
                source=doc.source,
                content=doc.content,
                content_type=ctype,
                content_hash=doc.content_hash,
                fetched_at=doc.fetched_at,
            )
        except Exception as exc:
            logger.warning("Failed to fetch linked llms.txt page %s: %s", link, exc)
            return None

    fetched = await asyncio.gather(*(_safe_fetch(link) for link in links))
    docs = [doc for doc in fetched if doc is not None]
    return docs if docs else [normalized_root]


async def fetch_github_docs(
    client: httpx.AsyncClient,
    repo: str,
    *,
    branch: str = "main",
    docs_path: str = "docs",
    max_files: int = 50,
    github_token: str | None = None,
    timeout: float = 15.0,
) -> list[RawDocument]:
    """Fetches Markdown/RST/TXT documentation files from a public GitHub repository via GitHub API."""
    clean_repo = repo.strip().strip("/")
    if not _REPO_RE.match(clean_repo):
        raise ValueError(f"Invalid GitHub repository format (expected 'owner/name'): {repo}")

    clean_branch = branch.strip()
    if not clean_branch or ".." in clean_branch or "/" in clean_branch:
        raise ValueError(f"Invalid branch name: {branch}")

    clean_prefix = docs_path.strip().strip("/")
    if ".." in clean_prefix:
        raise ValueError(f"Invalid docs_path: {docs_path}")

    token = github_token or os.getenv("GITHUB_TOKEN")
    api_headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Platform-RAG-Docs-Ingestor/1.0",
    }
    if token:
        api_headers["Authorization"] = f"Bearer {token}"

    tree_url = f"https://api.github.com/repos/{clean_repo}/git/trees/{clean_branch}?recursive=1"
    tree_resp = await client.get(tree_url, headers=api_headers, timeout=timeout)
    if tree_resp.status_code == 404:
        raise ValueError(f"GitHub repository '{clean_repo}' or branch '{clean_branch}' not found")
    if tree_resp.status_code == 403:
        raise ValueError("GitHub API rate limit exceeded; configure GITHUB_TOKEN for higher limits")
    if tree_resp.status_code >= 400:
        raise ValueError(f"GitHub API error (HTTP {tree_resp.status_code}) for {clean_repo}")

    tree_data = tree_resp.json()
    entries = tree_data.get("tree", [])

    selected_paths: list[str] = []
    prefix_with_slash = f"{clean_prefix}/" if clean_prefix else ""
    for item in entries:
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        if prefix_with_slash and not (path == clean_prefix or path.startswith(prefix_with_slash)):
            continue
        lower_path = path.lower()
        if not lower_path.endswith(_DOC_EXTENSIONS):
            continue
        basename = lower_path.rsplit("/", 1)[-1]
        if basename in _SKIP_FILENAMES:
            continue
        selected_paths.append(path)
        if len(selected_paths) >= max_files:
            break

    if not selected_paths:
        return []

    semaphore = asyncio.Semaphore(5)

    async def _download(path: str) -> RawDocument | None:
        raw_url = f"https://raw.githubusercontent.com/{clean_repo}/{clean_branch}/{path}"
        source_url = f"https://github.com/{clean_repo}/blob/{clean_branch}/{path}"
        async with semaphore:
            try:
                resp = await client.get(raw_url, timeout=timeout)
                if resp.status_code >= 400 or not resp.content:
                    return None
                return RawDocument(
                    source=source_url,
                    content=resp.content,
                    content_type="text/markdown",
                    content_hash=hashlib.sha256(resp.content).hexdigest(),
                    fetched_at=datetime.now(timezone.utc),
                )
            except Exception as exc:
                logger.warning("Failed to download GitHub doc %s: %s", raw_url, exc)
                return None

    downloaded = await asyncio.gather(*(_download(p) for p in selected_paths))
    return [doc for doc in downloaded if doc is not None]
