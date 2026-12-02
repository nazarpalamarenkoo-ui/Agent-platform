import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.db.db_connection import get_db
from src.dependencies import get_qdrant_client
from src.observability import (
    RequestContextMiddleware,
    RequestIdFilter,
    get_request_id,
    health_router,
)

pytestmark = pytest.mark.unit


def _build_test_app(arq_pool=None, db_session=None, qdrant_client=None) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    app.state.arq_pool = arq_pool

    if db_session is not None:
        async def _override_db():
            yield db_session
        app.dependency_overrides[get_db] = _override_db

    if qdrant_client is not None:
        app.dependency_overrides[get_qdrant_client] = lambda: qdrant_client

    @app.get("/echo-request-id")
    async def echo_request_id():
        return {"request_id": get_request_id()}

    return app


class TestRequestContextMiddleware:

    @pytest.mark.asyncio
    async def test_generates_request_id_when_missing(self):
        app = _build_test_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/echo-request-id")

        assert resp.status_code == 200
        header_id = resp.headers.get("X-Request-ID")
        assert header_id is not None and len(header_id) == 32
        assert resp.json()["request_id"] == header_id

    @pytest.mark.asyncio
    async def test_propagates_incoming_x_request_id(self):
        app = _build_test_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/echo-request-id", headers={"X-Request-ID": "custom-trace-123"})

        assert resp.status_code == 200
        assert resp.headers.get("X-Request-ID") == "custom-trace-123"
        assert resp.json()["request_id"] == "custom-trace-123"

    def test_request_id_filter_attaches_request_id_to_log_record(self):
        log_filter = RequestIdFilter()
        record = logging.LogRecord(
            name="test", level=logging.INFO, pathname="", lineno=1, msg="hello", args=(), exc_info=None
        )
        assert log_filter.filter(record) is True
        assert getattr(record, "request_id", None) == "-"


class TestHealthAndReadiness:

    @pytest.mark.asyncio
    async def test_health_endpoint_returns_ok(self):
        app = _build_test_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/health")

        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_ready_returns_200_when_all_dependencies_healthy(self):
        arq_pool = MagicMock()
        arq_pool.ping = AsyncMock(return_value=True)
        db_session = MagicMock()
        db_session.execute = AsyncMock(return_value=1)
        qdrant = MagicMock()
        qdrant.get_collections = AsyncMock(return_value=[])

        app = _build_test_app(arq_pool=arq_pool, db_session=db_session, qdrant_client=qdrant)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/ready")

        assert resp.status_code == 200
        assert resp.json() == {
            "status": "ready",
            "checks": {"postgres": "ok", "redis": "ok", "qdrant": "ok"},
        }

    @pytest.mark.asyncio
    async def test_ready_returns_503_when_dependency_fails(self):
        arq_pool = MagicMock()
        arq_pool.ping = AsyncMock(side_effect=RuntimeError("redis down"))
        db_session = MagicMock()
        db_session.execute = AsyncMock(return_value=1)
        qdrant = MagicMock()
        qdrant.get_collections = AsyncMock(return_value=[])

        app = _build_test_app(arq_pool=arq_pool, db_session=db_session, qdrant_client=qdrant)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/ready")

        assert resp.status_code == 503
        assert resp.json() == {
            "status": "degraded",
            "checks": {"postgres": "ok", "redis": "unavailable", "qdrant": "ok"},
        }


class TestSingletonLifecycle:

    @pytest.mark.asyncio
    async def test_warmup_and_close_singletons_manage_global_instances(self, monkeypatch):
        from src import dependencies

        fake_qdrant = MagicMock(close=AsyncMock())
        fake_http = MagicMock(aclose=AsyncMock())
        fake_fetch_http = MagicMock(aclose=AsyncMock())
        fake_llm = MagicMock(aclose=AsyncMock())
        fake_judge = MagicMock(aclose=AsyncMock())
        fake_embed = MagicMock()
        fake_reranker = MagicMock()

        monkeypatch.setattr(dependencies, "AsyncQdrantClient", MagicMock(return_value=fake_qdrant))
        http_factory = MagicMock(side_effect=[fake_http, fake_fetch_http])
        monkeypatch.setattr(dependencies.httpx, "AsyncClient", http_factory)
        monkeypatch.setattr(dependencies, "LLMClient", MagicMock(return_value=fake_llm))
        monkeypatch.setattr(dependencies, "JudgeLLMClient", MagicMock(return_value=fake_judge))
        monkeypatch.setattr(dependencies, "Embedding", MagicMock(return_value=fake_embed))
        monkeypatch.setattr(dependencies, "Reranker", MagicMock(return_value=fake_reranker))

        await dependencies.close_singletons()
        await dependencies.warmup_singletons(preload_ml_models=True)

        assert dependencies._qdrant_client is fake_qdrant
        assert dependencies._http_client is fake_http
        assert dependencies._fetch_http_client is fake_fetch_http
        assert dependencies._llm_client is fake_llm
        assert dependencies._judge_llm_client is fake_judge
        assert dependencies._embedding is fake_embed
        assert dependencies._reranker is fake_reranker

        await dependencies.close_singletons()

        fake_http.aclose.assert_awaited_once()
        fake_fetch_http.aclose.assert_awaited_once()
        fake_llm.aclose.assert_awaited_once()
        fake_judge.aclose.assert_awaited_once()
        fake_qdrant.close.assert_awaited_once()
        assert dependencies._qdrant_client is None
        assert dependencies._http_client is None
        assert dependencies._fetch_http_client is None
        assert dependencies._llm_client is None
        assert dependencies._judge_llm_client is None
        assert dependencies._embedding is None
        assert dependencies._reranker is None

    @pytest.mark.asyncio
    async def test_main_lifespan_warms_up_and_closes_singletons(self, monkeypatch):
        from src import main

        fake_pool = MagicMock(aclose=AsyncMock())
        mock_create_pool = AsyncMock(return_value=fake_pool)
        mock_warmup = AsyncMock()
        mock_close = AsyncMock()
        mock_dispose = AsyncMock()

        monkeypatch.setattr(main, "create_pool", mock_create_pool)
        monkeypatch.setattr(main, "warmup_singletons", mock_warmup)
        monkeypatch.setattr(main, "close_singletons", mock_close)
        monkeypatch.setattr(main, "dispose_engine", mock_dispose)

        test_app = FastAPI()
        async with main.lifespan(test_app):
            assert test_app.state.arq_pool is fake_pool
            mock_warmup.assert_awaited_once_with(preload_ml_models=True)
            mock_close.assert_not_awaited()

        fake_pool.aclose.assert_awaited_once()
        mock_close.assert_awaited_once()
        mock_dispose.assert_awaited_once()


class TestStructuredLoggingAndMetrics:

    def test_structured_json_formatter_outputs_single_line_json_with_context(self):
        import json
        from src.core.logging import StructuredJsonFormatter, bind_log_context, get_job_id

        formatter = StructuredJsonFormatter(service_name="platform-worker")
        with bind_log_context(request_id="req-abc-999", job_id=42, user_id=7):
            assert get_job_id() == 42
            record = logging.LogRecord(
                name="src.worker.tasks.skill_draft",
                level=logging.INFO,
                pathname="",
                lineno=10,
                msg="Draft generated in %d ms",
                args=(350,),
                exc_info=None,
            )
            record.duration_ms = 350.0
            line = formatter.format(record)

        parsed = json.loads(line)
        assert parsed["service"] == "platform-worker"
        assert parsed["level"] == "INFO"
        assert parsed["request_id"] == "req-abc-999"
        assert parsed["job_id"] == 42
        assert parsed["user_id"] == 7
        assert parsed["event"] == "Draft generated in 350 ms"
        assert parsed["duration_ms"] == 350.0

    @pytest.mark.asyncio
    async def test_metrics_endpoint_exposes_http_llm_and_arq_metrics(self):
        from src.core.metrics import metrics_registry

        metrics_registry.reset()
        metrics_registry.observe_llm_call(
            model="openai/gpt-oss-120b",
            status="success",
            duration_seconds=0.42,
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
        )
        metrics_registry.observe_arq_job(
            job_name="run_skill_draft",
            status="done",
            duration_seconds=1.25,
        )

        app = _build_test_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.get("/echo-request-id")
            resp = await client.get("/metrics")

        assert resp.status_code == 200
        assert "text/plain" in resp.headers.get("content-type", "")
        text = resp.text
        assert 'platform_http_requests_total{method="GET",path="/echo-request-id",status="200"} 1' in text
        assert 'platform_llm_calls_total{model="openai/gpt-oss-120b",status="success"} 1' in text
        assert 'platform_llm_tokens_total{model="openai/gpt-oss-120b",type="total"} 150' in text
        assert 'platform_arq_jobs_total{job_name="run_skill_draft",status="done"} 1' in text

    @pytest.mark.asyncio
    async def test_run_tracked_job_binds_request_id_and_records_arq_metrics(self):
        from src.core.logging import get_job_id, get_request_id
        from src.core.metrics import metrics_registry
        from src.worker.tracked import run_tracked_job

        metrics_registry.reset()
        job_repo = MagicMock()
        job_repo.mark_running = AsyncMock()
        job_repo.mark_done = AsyncMock()
        job_repo.mark_failed = AsyncMock()

        seen_context = {}

        async def work():
            seen_context["request_id"] = get_request_id()
            seen_context["job_id"] = get_job_id()
            return {"ok": True}

        outcome = await run_tracked_job(
            job_repo,
            77,
            work,
            request_id="trace-from-api-1",
            job_name="run_skill_draft",
        )

        assert outcome == {"job_id": 77, "status": "done"}
        assert seen_context == {"request_id": "trace-from-api-1", "job_id": 77}
        assert 'platform_arq_jobs_total{job_name="run_skill_draft",status="done"} 1' in (
            metrics_registry.render_prometheus()
        )

    def test_worker_metrics_http_server_serves_metrics_and_health(self):
        import urllib.request
        from src.core.metrics import (
            metrics_registry,
            start_metrics_http_server,
            stop_metrics_http_server,
        )

        metrics_registry.reset()
        metrics_registry.observe_arq_job(job_name="run_discovery_ingest", status="done", duration_seconds=0.5)
        server = start_metrics_http_server(0, host="127.0.0.1")
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as resp:
                assert resp.status == 200
                body = resp.read().decode("utf-8")
                assert 'platform_arq_jobs_total{job_name="run_discovery_ingest",status="done"} 1' in body

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                assert resp.status == 200
        finally:
            stop_metrics_http_server(server)


class TestCandidateCacheAndRetention:

    @pytest.mark.asyncio
    async def test_candidate_collector_uses_redis_cache_and_skips_db_on_hit(self):
        from types import SimpleNamespace
        from src.catalog.hint.candidate_collector import CandidateCollector

        store: dict[str, str] = {}

        class FakeRedis:
            async def get(self, key):
                return store.get(key)

            async def set(self, key, value, ex=None):
                store[key] = value

        skill_repo = MagicMock(list_candidates=AsyncMock(return_value=[SimpleNamespace(id=1, skill_name="SQL", description="SQL skill")]))
        tool_repo = MagicMock(list_candidates=AsyncMock(return_value=[]))
        pack_repo = MagicMock(list_candidates=AsyncMock(return_value=[]))
        agent_repo = MagicMock(list_candidates=AsyncMock(return_value=[]))

        collector = CandidateCollector(
            skill_repo=skill_repo,
            tool_repo=tool_repo,
            pack_repo=pack_repo,
            agent_repo=agent_repo,
            redis=FakeRedis(),
            cache_ttl=60,
        )

        first = await collector.collect(viewer_id=42)
        second = await collector.collect(viewer_id=42)

        assert len(first) == 1 and first[0].key == "skill:1"
        assert second == first
        skill_repo.list_candidates.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_cleanup_stale_records_deletes_and_returns_summary(self):
        from contextlib import asynccontextmanager
        from src.worker.tasks.maintenance import cleanup_stale_records

        session = MagicMock()
        session.execute = AsyncMock(
            side_effect=[
                MagicMock(rowcount=5),
                MagicMock(rowcount=2),
                MagicMock(rowcount=11),
            ]
        )
        session.commit = AsyncMock()

        @asynccontextmanager
        async def fake_session_factory():
            yield session

        summary = await cleanup_stale_records({"session_factory": fake_session_factory})

        assert summary == {
            "deleted_jobs": 5,
            "deleted_devices": 2,
            "deleted_notifications": 11,
        }
        assert session.execute.await_count == 3
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_current_user_caches_in_redis_and_invalidates(self, monkeypatch):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from src.api.auth import auth as auth_mod
        from src.core.logging import get_user_id
        from src.db.enums.user_role import UserRole
        from src.db.models.users import User

        store: dict[str, str] = {}

        class FakeRedis:
            async def get(self, key):
                return store.get(key)

            async def set(self, key, value, ex=None):
                store[key] = value

            async def delete(self, key):
                store.pop(key, None)

        redis = FakeRedis()
        db_user = User(
            id=99,
            username="alice",
            email="alice@example.com",
            password_hash="hashed",
            role=UserRole.ADMIN,
            token_limit=50000,
            tokens_used=1200,
            created_at=datetime.now(timezone.utc),
        )
        repo_mock = MagicMock()
        repo_mock.get_auth_user_by_id = AsyncMock(return_value=db_user)
        monkeypatch.setattr(auth_mod, "UserRepository", MagicMock(return_value=repo_mock))

        token = auth_mod.create_access_token(99)
        fake_request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(arq_pool=redis)),
            state=SimpleNamespace(),
        )

        # 1. Cache miss -> queries DB once & populates Redis
        u1 = await auth_mod.get_current_user(fake_request, token=token, session=MagicMock())
        assert u1.id == 99 and u1.is_admin is True
        assert get_user_id() == 99
        assert repo_mock.get_auth_user_by_id.await_count == 1

        # 2. Cache hit -> 0 DB queries
        u2 = await auth_mod.get_current_user(fake_request, token=token, session=MagicMock())
        assert u2.id == 99 and u2.username == "alice" and u2.is_admin is True
        assert repo_mock.get_auth_user_by_id.await_count == 1

        # 3. After invalidation -> queries DB again
        await auth_mod.invalidate_user_cache(redis, 99)
        u3 = await auth_mod.get_current_user(fake_request, token=token, session=MagicMock())
        assert u3.id == 99
        assert repo_mock.get_auth_user_by_id.await_count == 2

    @pytest.mark.asyncio
    async def test_refresh_token_cookie_rotation_and_logout_revocation(self):
        from datetime import datetime, timezone
        from src.api.auth.routes import router as auth_router
        from src.db.enums.user_role import UserRole
        from src.db.models.users import User
        from src.dependencies import get_user_service

        store: dict[str, str] = {}

        class FakeRedis:
            async def get(self, key):
                return store.get(key)

            async def set(self, key, value, ex=None):
                store[key] = value

            async def delete(self, key):
                store.pop(key, None)

            def pipeline(self, transaction=True):
                pipe = MagicMock()
                pipe.__aenter__ = AsyncMock(return_value=pipe)
                pipe.__aexit__ = AsyncMock(return_value=False)
                pipe.set = MagicMock()
                pipe.incr = MagicMock()
                pipe.ttl = MagicMock()
                pipe.execute = AsyncMock(return_value=[True, 1, 900])
                return pipe

        user = User(
            id=55,
            username="bob",
            email="bob@example.com",
            password_hash="h",
            role=UserRole.USER,
            token_limit=10000,
            tokens_used=0,
            created_at=datetime.now(timezone.utc),
        )
        fake_service = MagicMock()
        fake_service.authenticate_user = AsyncMock(return_value=user)
        fake_service.user_repo = MagicMock(get_auth_user_by_id=AsyncMock(return_value=user))

        app = FastAPI()
        app.state.arq_pool = FakeRedis()
        app.include_router(auth_router)
        app.dependency_overrides[get_user_service] = lambda: fake_service

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Login issues access_token + HttpOnly refresh_token cookie
            login_resp = await client.post(
                "/auth/login",
                json={"email": "bob@example.com", "password": "Password1!"},
            )
            assert login_resp.status_code == 200
            first_refresh = login_resp.cookies.get("refresh_token")
            assert first_refresh is not None
            assert "httponly" in login_resp.headers.get("set-cookie", "").lower()

            # 2. Refresh rotates cookie & revokes old jti
            refresh_resp = await client.post("/auth/refresh", cookies={"refresh_token": first_refresh})
            assert refresh_resp.status_code == 200
            assert "access_token" in refresh_resp.json()
            second_refresh = refresh_resp.cookies.get("refresh_token")
            assert second_refresh is not None and second_refresh != first_refresh

            # 3. Replaying old rotated refresh token is rejected with 401
            replay_resp = await client.post("/auth/refresh", cookies={"refresh_token": first_refresh})
            assert replay_resp.status_code == 401

            # 4. Logout revokes active refresh token
            logout_resp = await client.post("/auth/logout", cookies={"refresh_token": second_refresh})
            assert logout_resp.status_code == 204
            after_logout = await client.post("/auth/refresh", cookies={"refresh_token": second_refresh})
            assert after_logout.status_code == 401

    @pytest.mark.asyncio
    async def test_reconcile_qdrant_orphans_deletes_only_missing_chunk_points(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from src.worker.tasks.maintenance import reconcile_qdrant_orphans

        qdrant = MagicMock()
        qdrant.collection_exists = AsyncMock(return_value=True)
        qdrant.scroll = AsyncMock(
            side_effect=[
                ([SimpleNamespace(id="pt-1"), SimpleNamespace(id="pt-orphan")], "offset-1"),
                ([SimpleNamespace(id="pt-2")], None),
            ]
        )
        qdrant.delete = AsyncMock()

        scalars_1 = MagicMock(all=MagicMock(return_value=["pt-1"]))
        scalars_2 = MagicMock(all=MagicMock(return_value=["pt-2"]))
        session = MagicMock()
        session.execute = AsyncMock(
            side_effect=[
                MagicMock(scalars=MagicMock(return_value=scalars_1)),
                MagicMock(scalars=MagicMock(return_value=scalars_2)),
            ]
        )

        @asynccontextmanager
        async def fake_session_factory():
            yield session

        summary = await reconcile_qdrant_orphans(
            {"qdrant": qdrant, "session_factory": fake_session_factory},
            collection_name="knowledge_chunks",
            batch_size=2,
        )

        assert summary == {"scanned": 3, "deleted_orphans": 1}
        qdrant.delete.assert_awaited_once()
        deleted_points = qdrant.delete.await_args.kwargs["points_selector"].points
        assert deleted_points == ["pt-orphan"]
