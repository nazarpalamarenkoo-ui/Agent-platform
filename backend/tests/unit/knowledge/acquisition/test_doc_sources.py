from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from src.knowledge.acquisition.doc_sources import (
    extract_llms_txt_links,
    fetch_github_docs,
    fetch_llms_txt,
)
from src.knowledge.acquisition.fetch import Fetcher
from src.knowledge.acquisition.ranking.ranker import Ranker
from src.knowledge.documents_schema.discovery_model import DiscoveryResult

pytestmark = pytest.mark.unit


def _resp(status_code=200, content=b"", json_data=None, headers=None):
    r = MagicMock(spec=httpx.Response)
    r.status_code = status_code
    r.content = content
    r.headers = headers or {"content-type": "text/plain"}
    if json_data is not None:
        r.json = MagicMock(return_value=json_data)
    return r


class TestLlmsTxtIngestion:

    def test_extract_llms_txt_links_resolves_and_filters_unsafe_urls(self):
        md = """
        # Docs
        - [Intro](/docs/intro.md)
        - [Guide](https://docs.example.com/guide.md)
        - [Duplicate](https://docs.example.com/guide.md#section)
        - [SSRF](http://127.0.0.1/secret)
        - [Anchor](#top)
        """
        links = extract_llms_txt_links(md, "https://docs.example.com/llms.txt", max_pages=10)
        assert links == [
            "https://docs.example.com/docs/intro.md",
            "https://docs.example.com/guide.md",
        ]

    @pytest.mark.asyncio
    async def test_fetch_llms_full_txt_returns_single_markdown_doc(self):
        client = MagicMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=_resp(content=b"# Full Documentation\nDetails here"))
        fetcher = Fetcher(client=client)

        docs = await fetch_llms_txt(fetcher, "https://docs.example.com/llms-full.txt")

        assert len(docs) == 1
        assert docs[0].source == "https://docs.example.com/llms-full.txt"
        assert docs[0].content_type == "text/markdown"
        client.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_llms_txt_follows_markdown_links(self):
        client = MagicMock(spec=httpx.AsyncClient)
        index_md = b"# Index\n- [API](https://docs.example.com/api.md)\n"
        api_md = b"# API Reference\nGET /items"
        client.get = AsyncMock(side_effect=[_resp(content=index_md), _resp(content=api_md)])
        fetcher = Fetcher(client=client)

        docs = await fetch_llms_txt(fetcher, "https://docs.example.com/llms.txt", follow_links=True)

        assert len(docs) == 1
        assert docs[0].source == "https://docs.example.com/api.md"
        assert docs[0].content == api_md
        assert docs[0].content_type == "text/markdown"


class TestGithubDocsIngestion:

    @pytest.mark.asyncio
    async def test_fetches_markdown_and_rst_files_under_docs_path_skipping_noise(self):
        client = MagicMock(spec=httpx.AsyncClient)
        tree_payload = {
            "tree": [
                {"type": "blob", "path": "README.md"},
                {"type": "blob", "path": "docs/guide.md"},
                {"type": "blob", "path": "docs/api.rst"},
                {"type": "blob", "path": "docs/LICENSE.md"},
                {"type": "blob", "path": "docs/image.png"},
            ]
        }

        async def fake_get(url, **kwargs):
            if "api.github.com" in url:
                return _resp(json_data=tree_payload)
            if url.endswith("docs/guide.md"):
                return _resp(content=b"# Guide\nStep 1")
            if url.endswith("docs/api.rst"):
                return _resp(content=b"API\n===\nDetails")
            return _resp(status_code=404)

        client.get = AsyncMock(side_effect=fake_get)

        docs = await fetch_github_docs(client, "tiangolo/fastapi", branch="master", docs_path="docs")

        assert len(docs) == 2
        sources = {d.source for d in docs}
        assert sources == {
            "https://github.com/tiangolo/fastapi/blob/master/docs/guide.md",
            "https://github.com/tiangolo/fastapi/blob/master/docs/api.rst",
        }
        assert all(d.content_type == "text/markdown" for d in docs)

    @pytest.mark.asyncio
    async def test_rejects_invalid_repo_format(self):
        client = MagicMock(spec=httpx.AsyncClient)
        with pytest.raises(ValueError, match="Invalid GitHub repository"):
            await fetch_github_docs(client, "../etc/passwd")


class TestRankerOpenDocsPrioritization:

    def test_prioritizes_readthedocs_and_docs_subdomains_over_aggregators(self):
        ranker = Ranker(top_n=5)
        items = [
            DiscoveryResult(
                url="https://quora.com/q1",
                title="Arduino Guide",
                snippet="Arduino schematics",
                domain="quora.com",
                mime_type="text/html",
            ),
            DiscoveryResult(
                url="https://docs.arduino.cc/hardware",
                title="Arduino Guide",
                snippet="Arduino schematics",
                domain="docs.arduino.cc",
                mime_type="text/html",
            ),
            DiscoveryResult(
                url="https://myproj.readthedocs.io/en/latest/",
                title="Arduino Guide",
                snippet="Arduino schematics",
                domain="myproj.readthedocs.io",
                mime_type="text/html",
            ),
        ]

        ranked = ranker.rank("Arduino Guide", items)
        assert [r.domain for r in ranked] == [
            "myproj.readthedocs.io",
            "docs.arduino.cc",
            "quora.com",
        ]
