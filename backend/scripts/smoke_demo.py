import asyncio
import io
import json
import time
import zipfile
from datetime import datetime, timezone

import httpx

from src.config import settings

BASE_URL = "http://127.0.0.1:8000"
PACK_SLUG = "mvp-smoke-linux-kernel"
BUNDLE_NAME = "MVP Demo Bundle"


def _expect(response: httpx.Response, expected: set[int], action: str) -> dict | list | None:
    if response.status_code not in expected:
        detail = response.text[:800]
        raise RuntimeError(f"{action} returned HTTP {response.status_code}: {detail}")
    if not response.content:
        return None
    if "application/json" in response.headers.get("content-type", ""):
        return response.json()
    return None


async def _wait_for_job(
    client: httpx.AsyncClient, path: str, *, timeout_seconds: int, action: str
) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = await client.get(path)
        job = _expect(response, {200}, f"Read {action} status")
        if not isinstance(job, dict):
            raise RuntimeError(f"{action} status response was not a JSON object")
        state = job.get("status")
        print(f"{action}: {state} (job #{job.get('id', job.get('job_id'))})")
        if state == "done":
            return job
        if state == "failed":
            raise RuntimeError(f"{action} failed: {job.get('error') or 'unknown error'}")
        await asyncio.sleep(3)
    raise TimeoutError(f"{action} did not finish within {timeout_seconds}s")


async def run_smoke() -> None:
    if not settings.DEMO_ADMIN_EMAIL or not settings.DEMO_ADMIN_PASSWORD:
        raise RuntimeError("Set DEMO_ADMIN_EMAIL and DEMO_ADMIN_PASSWORD in .env first")

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=httpx.Timeout(90, connect=10)) as client:
        _expect(await client.get("/health"), {200}, "API health")
        readiness = _expect(await client.get("/ready"), {200}, "API readiness")
        print(f"API ready: {json.dumps(readiness, ensure_ascii=False)}")

        login = _expect(
            await client.post(
                "/auth/login",
                json={"email": settings.DEMO_ADMIN_EMAIL, "password": settings.DEMO_ADMIN_PASSWORD},
            ),
            {200},
            "Admin login",
        )
        if not isinstance(login, dict) or not login.get("access_token"):
            raise RuntimeError("Admin login did not return an access token")
        client.headers["Authorization"] = f"Bearer {login['access_token']}"
        print("Admin login: OK")

        domains = _expect(await client.get("/domains", params={"limit": 500}), {200}, "List domains")
        if not isinstance(domains, list):
            raise RuntimeError("Domain list was not a JSON array")
        domain = next((item for item in domains if item.get("slug") == "linux-kernel"), None)
        if domain is None:
            raise RuntimeError("Demo seed domain 'linux-kernel' is missing; run scripts.seed_demo first")
        print(f"Domain list serialization: OK ({len(domains)} domains)")

        hint = _expect(
            await client.post(
                "/catalog/hint",
                json={"intent": "Create a skill for reviewing Linux kernel device-driver code using official kernel documentation."},
            ),
            {200},
            "Catalog hint",
        )
        print("Catalog hint: OK")
        hint_draft_job_id = hint.get("draft_job_id") if isinstance(hint, dict) else None
        hint_draft_job = None
        if hint_draft_job_id:
            try:
                hint_draft_job = await _wait_for_job(
                    client,
                    f"/my/skills/drafts/{hint_draft_job_id}",
                    timeout_seconds=900,
                    action="Catalog hint background draft",
                )
                result = hint_draft_job.get("draft") or {}
                if not result.get("grounded") or not result.get("sources"):
                    print("Catalog hint background draft: completed without grounded sources")
                    hint_draft_job = None
                else:
                    print("Catalog hint background draft: grounded and ready")
            except RuntimeError as exc:
                # Hint generation is supplementary; an empty selected pack should
                # not prevent the independent, indexed-pack demo path below.
                print(f"Catalog hint background draft: unavailable ({exc})")

        pack_response = await client.get(f"/knowledge-packs/{PACK_SLUG}")
        if pack_response.status_code == 404:
            pack_data = _expect(
                await client.post(
                    "/knowledge-packs",
                    json={
                        "name": "MVP Smoke Linux Kernel Pack",
                        "slug": PACK_SLUG,
                        "domain_id": domain["id"],
                        "description": "Repeatable smoke-test pack for Linux kernel driver documentation.",
                    },
                ),
                {201},
                "Create smoke knowledge pack",
            )
        else:
            pack_data = _expect(pack_response, {200}, "Read smoke knowledge pack")
        if not isinstance(pack_data, dict):
            raise RuntimeError("Knowledge pack response was not a JSON object")
        pack_id = int(pack_data["id"])
        print(f"Knowledge pack ready: {pack_data['slug']} (id={pack_id})")

        search_payload = {
            "query": "Linux kernel device driver registration and initialization",
            "knowledge_pack_slugs": [PACK_SLUG],
            "limit": 10,
            "top_n": 5,
        }
        search = _expect(
            await client.post("/knowledge/search", json=search_payload),
            {200},
            "Search indexed pack",
        )
        if not isinstance(search, list) or not search:
            discovery = _expect(
                await client.post(
                    "/knowledge/ingest/web",
                    json={
                        "query": "official Linux kernel device driver development documentation kernel.org",
                        "document_type": "manual",
                        "knowledge_type": "reference",
                        "knowledge_pack_id": pack_id,
                    },
                ),
                {202},
                "Queue web discovery",
            )
            if not isinstance(discovery, dict):
                raise RuntimeError("Discovery response was not a JSON object")
            discovery_job = await _wait_for_job(
                client,
                f"/knowledge/ingest/jobs/{discovery['job_id']}",
                timeout_seconds=900,
                action="RAG discovery/indexing",
            )
            result = discovery_job.get("result") or {}
            indexed = result.get("succeeded") or []
            duplicates = result.get("skipped_duplicates") or []
            if not indexed and not duplicates:
                raise RuntimeError("Discovery completed but found no indexable or previously indexed sources")
            print(f"RAG ingestion: {len(indexed)} indexed, {len(duplicates)} duplicate(s) skipped")
            search = _expect(
                await client.post("/knowledge/search", json=search_payload),
                {200},
                "Search indexed pack",
            )
        else:
            print("RAG ingestion: using already indexed smoke-pack documents")
        if not isinstance(search, list) or not search:
            raise RuntimeError("RAG search returned no results for the smoke pack")
        print(f"RAG retrieval: OK ({len(search)} results)")

        bundles = _expect(await client.get("/config-bundles"), {200}, "List config bundles")
        if not isinstance(bundles, list):
            raise RuntimeError("Config bundle response was not a JSON array")
        bundle = next((item for item in bundles if item.get("name") == BUNDLE_NAME), None)
        if bundle is None:
            raise RuntimeError("MVP Demo Bundle is missing; run scripts.seed_demo first")
        bundle_id = int(bundle["id"])
        if pack_id not in {item["id"] for item in bundle.get("knowledge_packs", [])}:
            _expect(
                await client.post(
                    f"/config-bundles/{bundle_id}/items",
                    json={"knowledge_pack_ids": [pack_id]},
                ),
                {200},
                "Attach smoke pack to bundle",
            )

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        if hint_draft_job is not None:
            draft_job = hint_draft_job
            draft_job_id = int(hint_draft_job_id)
            used_pack_ids = {
                int(pack["id"])
                for pack in (draft_job.get("draft") or {}).get("used_packs", [])
                if pack.get("id") is not None
            }
            bundle_pack_ids = {item["id"] for item in bundle.get("knowledge_packs", [])}
            bundle_pack_ids.add(pack_id)
            missing_pack_ids = used_pack_ids - bundle_pack_ids
            if missing_pack_ids:
                _expect(
                    await client.post(
                        f"/config-bundles/{bundle_id}/items",
                        json={"knowledge_pack_ids": sorted(missing_pack_ids)},
                    ),
                    {200},
                    "Attach draft source packs to bundle",
                )
        else:
            draft_request = _expect(
                await client.post(
                    "/my/skills/drafts",
                    json={
                        "intent": "Write a concise SKILL.md for reviewing Linux kernel device-driver code. Ground every technical instruction in the selected documentation.",
                        "skill_name": f"Kernel Driver Smoke {timestamp}",
                        "description": "Smoke-test skill grounded in indexed Linux kernel documentation.",
                        "config_bundle_id": bundle_id,
                        "knowledge_pack_ids": [pack_id],
                        "search_queries": ["Linux kernel device driver registration and initialization API"],
                    },
                ),
                {202},
                "Queue grounded skill draft",
            )
            if not isinstance(draft_request, dict):
                raise RuntimeError("Draft response was not a JSON object")
            draft_job_id = int(draft_request["job_id"])
            draft_job = await _wait_for_job(
                client,
                f"/my/skills/drafts/{draft_job_id}",
                timeout_seconds=900,
                action="Grounded skill generation",
            )
        draft = draft_job.get("draft")
        if not isinstance(draft, dict) or not draft.get("grounded") or not draft.get("sources"):
            raise RuntimeError("Generated skill was not grounded in retrieved sources")
        print(f"Grounded skill: OK ({len(draft['sources'])} source(s))")

        skill = _expect(
            await client.post(
                f"/my/skills/drafts/{draft_job_id}/confirm",
                json={"domain_ids": [domain["id"]]},
            ),
            {201},
            "Save generated skill",
        )
        if not isinstance(skill, dict):
            raise RuntimeError("Saved skill response was not a JSON object")
        _expect(
            await client.post(
                f"/config-bundles/{bundle_id}/items",
                json={"skill_ids": [skill["id"]]},
            ),
            {200},
            "Attach skill to demo bundle",
        )

        exported = await client.get(f"/config-bundles/{bundle_id}/export")
        if exported.status_code != 200:
            raise RuntimeError(f"Bundle export returned HTTP {exported.status_code}: {exported.text[:800]}")
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            entries = archive.namelist()
            if "agent.json" not in entries or not any(path.startswith("skills/") for path in entries):
                raise RuntimeError("Export ZIP is missing agent.json or the saved skill")
        print(f"Bundle export: OK ({len(exported.content)} bytes, {len(entries)} files)")
        print("MVP smoke test: PASSED")


if __name__ == "__main__":
    asyncio.run(run_smoke())
