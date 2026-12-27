"""Tests for REST API endpoints."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

from domain_scout.api import ScanRequest, create_app, get_app
from domain_scout.models import DeltaReport, DiscoveredDomain, EntityInput
from domain_scout.tests.conftest import mock_result as _mock_result


@pytest.fixture
def client() -> TestClient:
    """Create a test client with no cache."""
    app = create_app(cache=None, max_concurrent=2)
    return TestClient(app)


@pytest.fixture
def mock_discover() -> Iterator[AsyncMock]:
    """Patch Scout.discover_async to return a canned result."""
    with patch(
        "domain_scout.api.Scout.discover_async",
        new_callable=AsyncMock,
        return_value=_mock_result(),
    ) as mocked:
        yield mocked


def _mock_httpx_client(
    *, status_code: int = 200, side_effect: Exception | None = None
) -> AsyncMock:
    """Build a mock httpx.AsyncClient for /ready endpoint tests."""
    mock_client = AsyncMock()
    if side_effect:
        mock_client.get = AsyncMock(side_effect=side_effect)
    else:
        mock_resp = MagicMock()
        mock_resp.status_code = status_code
        mock_client.get = AsyncMock(return_value=mock_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    return mock_client


class TestHealth:
    def test_health(self, client: TestClient) -> None:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "version" in data

    def test_path_with_a_line_break_is_another_path(self, client: TestClient) -> None:
        assert client.get("/health%0A").status_code == 404


class TestReady:
    def test_ready_ok(self, client: TestClient) -> None:
        """Ready endpoint returns 'ready' when crt.sh probe succeeds."""
        with patch("domain_scout.api.httpx.AsyncClient", return_value=_mock_httpx_client()):
            resp = client.get("/ready")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ready"
        assert "version" in data
        assert data["details"]["crt_sh"] == "ok"

    def test_ready_degraded(self, client: TestClient) -> None:
        """Ready endpoint returns 'degraded' when crt.sh probe fails."""
        mock = _mock_httpx_client(side_effect=ConnectionError("refused"))
        with patch("domain_scout.api.httpx.AsyncClient", return_value=mock):
            resp = client.get("/ready")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "degraded"
        assert data["details"]["crt_sh"] == "unreachable"


class TestScan:
    def test_scan_basic(self, client: TestClient, mock_discover: AsyncMock) -> None:
        resp = client.post(
            "/scan",
            json={
                "entity": {
                    "company_name": "TestCorp",
                    "seed_domain": ["test.com"],
                }
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["entity"]["company_name"] == "TestCorp"
        assert "run_metadata" in data

    def test_scan_with_profile(self, client: TestClient, mock_discover: AsyncMock) -> None:
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "profile": "strict",
            },
        )
        assert resp.status_code == 200

    def test_scan_invalid_profile(self, client: TestClient) -> None:
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "profile": "invalid_profile",
            },
        )
        # Pydantic validates ProfileName literal → 422
        assert resp.status_code == 422

    @pytest.mark.parametrize("headers", [{}, {"Content-Type": ""}])
    def test_scan_needs_a_content_type(
        self, client: TestClient, mock_discover: AsyncMock, headers: dict[str, str]
    ) -> None:
        # Browsers send such a request to another site without asking that site first.
        body = b'{"entity": {"company_name": "Acme Corp"}}'
        assert client.post("/scan", content=body, headers=headers).status_code == 422
        mock_discover.assert_not_awaited()

    def test_scan_with_timeout(self, client: TestClient, mock_discover: AsyncMock) -> None:
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "timeout": 30,
            },
        )
        assert resp.status_code == 200

    def test_scan_with_deep(self, client: TestClient, mock_discover: AsyncMock) -> None:
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "deep": True,
            },
        )
        assert resp.status_code == 200

    def test_scan_timeout_capped(self, client: TestClient, mock_discover: AsyncMock) -> None:
        """Timeout values are capped at 300 by Pydantic le= constraint."""
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "timeout": 600,
            },
        )
        assert resp.status_code == 422

    def test_scan_500_on_failure(self, client: TestClient) -> None:
        """Scan returns 500 when discover_async raises."""
        with patch(
            "domain_scout.api.Scout.discover_async",
            new_callable=AsyncMock,
            side_effect=RuntimeError("boom"),
        ):
            resp = client.post(
                "/scan",
                json={"entity": {"company_name": "TestCorp"}},
            )
        assert resp.status_code == 500
        assert "Internal scan error" in resp.json()["detail"]

    def test_scan_429_on_semaphore_timeout(self, client: TestClient) -> None:
        """Scan returns 429 when semaphore acquisition times out."""
        with (
            patch("domain_scout.api._SEMAPHORE_TIMEOUT", 0.01),
            patch(
                "domain_scout.api.Scout.discover_async",
                new_callable=AsyncMock,
                return_value=_mock_result(),
            ),
        ):
            # Create app with 0 concurrent slots — no request can ever acquire
            app = create_app(cache=None, max_concurrent=0)
            zero_client = TestClient(app)
            resp = zero_client.post(
                "/scan",
                json={"entity": {"company_name": "TestCorp"}},
            )
        assert resp.status_code == 429
        assert "Too many concurrent scans" in resp.json()["detail"]


class TestMetricsEndpoint:
    def test_metrics_returns_200(self, client: TestClient) -> None:
        """The /metrics endpoint returns Prometheus text format."""
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers.get("content-type", "")
        assert "domain_scout_scans_total" in resp.text


class TestGetApp:
    def test_get_app_default(self) -> None:
        """get_app() returns a working FastAPI app with default config."""
        with patch.dict(os.environ, {"DOMAIN_SCOUT_CACHE": "false"}):
            app = get_app()
        test_client = TestClient(app)
        resp = test_client.get("/health")
        assert resp.status_code == 200

    def test_get_app_warehouse_env(self) -> None:
        """get_app() reads warehouse/subsidiaries/local_mode env vars."""
        env = {
            "DOMAIN_SCOUT_CACHE": "false",
            "DOMAIN_SCOUT_WAREHOUSE_PATH": "/opt/warehouse",
            "DOMAIN_SCOUT_SUBSIDIARIES_PATH": "/opt/subs.csv",
            "DOMAIN_SCOUT_LOCAL_MODE": "local_first",
        }
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.default_warehouse_path == "/opt/warehouse"
        assert app.state.default_subsidiaries_path == "/opt/subs.csv"
        assert app.state.default_local_mode == "local_first"

    def test_get_app_auto_local_first(self) -> None:
        """get_app() auto-enables local_first when warehouse path is set."""
        env = {
            "DOMAIN_SCOUT_CACHE": "false",
            "DOMAIN_SCOUT_WAREHOUSE_PATH": "/opt/warehouse",
        }
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.default_local_mode == "local_first"

    def test_get_app_invalid_local_mode_ignored(self) -> None:
        """get_app() ignores invalid DOMAIN_SCOUT_LOCAL_MODE values."""
        env = {
            "DOMAIN_SCOUT_CACHE": "false",
            "DOMAIN_SCOUT_LOCAL_MODE": "bogus",
        }
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.default_local_mode == "disabled"

    def test_get_app_explicit_disabled_respected(self) -> None:
        """Explicit disabled mode is not overridden by auto-enable logic."""
        env = {
            "DOMAIN_SCOUT_CACHE": "false",
            "DOMAIN_SCOUT_LOCAL_MODE": "disabled",
            "DOMAIN_SCOUT_WAREHOUSE_PATH": "/opt/warehouse",
        }
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.default_local_mode == "disabled"

    def test_get_app_invalid_max_concurrent_env_uses_default(self) -> None:
        """Non-numeric DOMAIN_SCOUT_MAX_CONCURRENT falls back to the default,
        not an opaque startup crash (#169)."""
        env = {"DOMAIN_SCOUT_CACHE": "false", "DOMAIN_SCOUT_MAX_CONCURRENT": "abc"}
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.semaphore._value == 3  # default, startup not prevented
        assert TestClient(app).get("/health").status_code == 200

    def test_get_app_valid_max_concurrent_env_honored(self) -> None:
        """A valid DOMAIN_SCOUT_MAX_CONCURRENT is still parsed and applied (#169)."""
        env = {"DOMAIN_SCOUT_CACHE": "false", "DOMAIN_SCOUT_MAX_CONCURRENT": "7"}
        with patch.dict(os.environ, env, clear=False):
            app = get_app()
        assert app.state.semaphore._value == 7

    def test_get_app_cache_lock_conflict_falls_back_to_cacheless(self) -> None:
        """A DuckDB write-lock conflict (another worker holds cache.db) degrades
        to cache=None instead of crashing, enforcing the single-writer
        constraint for the direct multi-worker uvicorn path (#169)."""
        duckdb = pytest.importorskip("duckdb")

        def _raise_lock(*args: object, **kwargs: object) -> None:
            raise duckdb.IOException("Could not set lock on file cache.db")

        env = {"DOMAIN_SCOUT_CACHE": "true"}
        with (
            patch.dict(os.environ, env, clear=False),
            patch("domain_scout.api.DuckDBCache", _raise_lock),
        ):
            app = get_app()
        assert app.state.cache is None
        assert TestClient(app).get("/health").status_code == 200

    def test_get_app_missing_cache_extra_falls_back_to_cacheless(self) -> None:
        """A base install without the [cache] extra (duckdb absent) with
        DOMAIN_SCOUT_CACHE unset degrades to cache=None instead of crash-looping
        with ImportError at startup — the path 'serve' and 'uvicorn ...:get_app'
        take by default (#193)."""
        # Simulate the base install: duckdb is None, so DuckDBCache.__init__
        # raises its real ImportError from the single `duckdb is None` guard.
        env = dict(os.environ)
        env.pop("DOMAIN_SCOUT_CACHE", None)  # unset -> cache defaults to enabled
        with (
            patch.dict(os.environ, env, clear=True),
            patch("domain_scout.cache.duckdb", None),
            capture_logs() as logs,
        ):
            app = get_app()
        assert app.state.cache is None
        assert TestClient(app).get("/health").status_code == 200
        events = [e["event"] for e in logs]
        assert events.count("api.cache_disabled_missing_extra") == 1


class TestScanRequest:
    def test_minimal(self) -> None:
        req = ScanRequest(entity=EntityInput(company_name="Acme"))
        assert req.entity.company_name == "Acme"
        assert req.profile is None
        assert req.timeout is None
        assert req.deep is False

    def test_full(self) -> None:
        req = ScanRequest(
            entity=EntityInput(
                company_name="Acme",
                seed_domain=["acme.com"],
                location="NYC",
                industry="tech",
            ),
            profile="strict",
            timeout=60,
            deep=True,
        )
        assert req.profile == "strict"
        assert req.timeout == 60
        assert req.deep is True

    def test_scan_warehouse_path_traversal(
        self, client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Scan returns 400 when warehouse_path contains path traversal."""
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "local_mode": "local_only",
                "warehouse_path": "../../../etc/passwd",
            },
        )
        assert resp.status_code == 400
        assert "Invalid warehouse_path" in resp.json()["detail"]

        # Absolute paths must be rejected as traversal
        resp_absolute = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "local_mode": "local_only",
                "warehouse_path": "/opt/warehouse",
            },
        )
        assert resp_absolute.status_code == 400
        assert "Invalid warehouse_path" in resp_absolute.json()["detail"]

    def test_scan_subsidiaries_path_traversal(
        self, client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Scan returns 400 when subsidiaries_path contains path traversal."""
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "subsidiaries_path": "../../etc/passwd",
            },
        )
        assert resp.status_code == 400
        assert "Invalid subsidiaries_path" in resp.json()["detail"]

        # Absolute paths must also be rejected
        resp_absolute = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "subsidiaries_path": "/etc/passwd",
            },
        )
        assert resp_absolute.status_code == 400
        assert "Invalid subsidiaries_path" in resp_absolute.json()["detail"]


class TestServerDefaults:
    """Tests for server-default configuration via create_app params."""

    @pytest.fixture
    def default_client(self, tmp_path: Path) -> TestClient:
        app = create_app(
            cache=None,
            max_concurrent=2,
            default_warehouse_path=str(tmp_path / "warehouse"),
            default_subsidiaries_path=str(tmp_path / "subs.csv"),
            default_local_mode="local_first",
        )
        return TestClient(app)

    def test_server_defaults_used(
        self, default_client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Server defaults are applied when request omits local_mode/paths."""
        with patch("domain_scout.api.Scout.__init__", return_value=None):
            resp = default_client.post(
                "/scan",
                json={"entity": {"company_name": "TestCorp"}},
            )
        assert resp.status_code == 200
        assert mock_discover.call_count == 1

    def test_request_overrides_server_defaults(
        self, default_client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Per-request values override server defaults."""
        with patch("domain_scout.api.Scout.__init__", return_value=None):
            resp = default_client.post(
                "/scan",
                json={
                    "entity": {"company_name": "TestCorp"},
                    "local_mode": "local_only",
                    "warehouse_path": "other/warehouse",
                },
            )
        assert resp.status_code == 200

    def test_request_disabled_overrides_server_default(
        self,
        mock_discover: AsyncMock,
    ) -> None:
        """Explicit local_mode='disabled' in request overrides server default."""
        app = create_app(
            cache=None,
            max_concurrent=2,
            default_local_mode="local_first",
            default_warehouse_path="/opt/warehouse",
        )
        client = TestClient(app)
        resp = client.post(
            "/scan",
            json={
                "entity": {"company_name": "TestCorp"},
                "local_mode": "disabled",
            },
        )
        assert resp.status_code == 200


class TestAPIKeyAuth:
    @pytest.fixture
    def auth_client(self) -> TestClient:
        app = create_app(cache=None, max_concurrent=2, api_key="secret-key")
        return TestClient(app)

    def test_missing_api_key_unauthorized(self, auth_client: TestClient) -> None:
        """Requests without API key return 401 on protected endpoints."""
        resp = auth_client.post("/scan", json={"entity": {"company_name": "TestCorp"}})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "API Key required"

        resp = auth_client.get("/cache/stats")
        assert resp.status_code == 401

        resp = auth_client.post("/cache/clear")
        assert resp.status_code == 401

        resp = auth_client.post(
            "/diff",
            json={
                "baseline": json.loads(_mock_result().model_dump_json()),
                "current": json.loads(_mock_result().model_dump_json()),
            },
        )
        assert resp.status_code == 401

    def test_invalid_api_key_unauthorized(self, auth_client: TestClient) -> None:
        """Requests with an invalid API key return 401."""
        resp = auth_client.post(
            "/scan",
            json={"entity": {"company_name": "TestCorp"}},
            headers={"X-API-Key": "wrong-key"},
        )
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid API Key"

    def test_valid_api_key_succeeds(
        self, auth_client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Requests with a valid API key succeed."""
        resp = auth_client.post(
            "/scan",
            json={"entity": {"company_name": "TestCorp"}},
            headers={"X-API-Key": "secret-key"},
        )
        assert resp.status_code == 200

        resp = auth_client.get("/cache/stats", headers={"X-API-Key": "secret-key"})
        assert resp.status_code == 200

        resp = auth_client.post(
            "/diff",
            json={
                "baseline": json.loads(_mock_result().model_dump_json()),
                "current": json.loads(_mock_result().model_dump_json()),
            },
            headers={"X-API-Key": "secret-key"},
        )
        assert resp.status_code == 200

    def test_public_endpoints_unaffected(self, auth_client: TestClient) -> None:
        """Endpoints like /health and /ready remain accessible without a key."""
        resp = auth_client.get("/health")
        assert resp.status_code == 200

        with patch("domain_scout.api.httpx.AsyncClient", return_value=_mock_httpx_client()):
            resp = auth_client.get("/ready")
        assert resp.status_code == 200

    def test_valid_bearer_token_succeeds(
        self, auth_client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """Authorization: Bearer fallback accepts the same key as X-API-Key.

        Motivation: some MCP clients and corporate proxies route auth through
        the standard Authorization header but don't forward custom X-API-Key.
        Bearer provides a fallback that preserves the same key-validation path.
        """
        resp = auth_client.post(
            "/scan",
            json={"entity": {"company_name": "TestCorp"}},
            headers={"Authorization": "Bearer secret-key"},
        )
        assert resp.status_code == 200

    def test_invalid_bearer_token_unauthorized(self, auth_client: TestClient) -> None:
        """Wrong Bearer token returns 401, same as wrong X-API-Key."""
        resp = auth_client.post(
            "/scan",
            json={"entity": {"company_name": "TestCorp"}},
            headers={"Authorization": "Bearer wrong-key"},
        )
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid API Key"

    def test_xapi_key_precedence_over_bearer(
        self, auth_client: TestClient, mock_discover: AsyncMock
    ) -> None:
        """When both headers are sent, X-API-Key wins (existing primary path).

        A valid X-API-Key paired with an invalid Bearer must succeed — proves
        precedence order in verify_api_key: api_key_header is checked first.
        """
        resp = auth_client.post(
            "/scan",
            json={"entity": {"company_name": "TestCorp"}},
            headers={
                "X-API-Key": "secret-key",
                "Authorization": "Bearer wrong-key",
            },
        )
        assert resp.status_code == 200

    def test_bearer_works_on_cache_stats_endpoint(self, auth_client: TestClient) -> None:
        """Bearer fallback applies to all protected endpoints, not just /scan.

        All four protected endpoints share Depends(verify_api_key), so the
        auth path is identical. One explicit non-/scan coverage backs the
        PR-description claim that Bearer works across the whole protected
        surface.
        """
        resp = auth_client.get(
            "/cache/stats",
            headers={"Authorization": "Bearer secret-key"},
        )
        assert resp.status_code == 200


class TestAppLifespan:
    def test_lifespan_closes_cache(self) -> None:
        """App lifespan closes cache on shutdown."""
        mock_cache = MagicMock()
        app = create_app(cache=mock_cache)
        with TestClient(app):
            pass
        mock_cache.close.assert_called_once()

    def test_lifespan_no_cache(self) -> None:
        """App lifespan handles absent cache smoothly."""
        app = create_app()
        with TestClient(app):
            pass


class TestDiffEndpoint:
    @pytest.fixture
    def diff_client(self) -> TestClient:
        app = create_app(cache=None, max_concurrent=2, api_key="secret-key")
        return TestClient(app)

    def test_diff_success(self, diff_client: TestClient) -> None:
        baseline = _mock_result()
        current = _mock_result()

        req_data = {
            "baseline": json.loads(baseline.model_dump_json()),
            "current": json.loads(current.model_dump_json()),
        }

        resp = diff_client.post("/diff", json=req_data, headers={"X-API-Key": "secret-key"})
        assert resp.status_code == 200

        report = DeltaReport.model_validate(resp.json())
        assert report.added == []
        assert report.removed == []
        assert report.changed == []
        assert report.warnings == []
        assert report.summary.added == 0
        assert report.summary.removed == 0
        assert report.summary.unchanged == 0
        assert report.summary.baseline_total == 0
        assert report.summary.current_total == 0

    def test_diff_detects_added_domain(self, diff_client: TestClient) -> None:
        baseline = _mock_result()
        current = _mock_result()
        current.domains = [
            DiscoveredDomain(domain="new.example.com", confidence=0.9, sources=["ct"])
        ]

        resp = diff_client.post(
            "/diff",
            json={
                "baseline": json.loads(baseline.model_dump_json()),
                "current": json.loads(current.model_dump_json()),
            },
            headers={"X-API-Key": "secret-key"},
        )
        assert resp.status_code == 200
        report = DeltaReport.model_validate(resp.json())
        assert len(report.added) == 1
        assert report.added[0].domain == "new.example.com"
        assert report.summary.added == 1

    def test_diff_invalid_payload(self, diff_client: TestClient) -> None:
        baseline = _mock_result()

        # Missing 'current' in the payload
        req_data = {"baseline": json.loads(baseline.model_dump_json())}

        resp = diff_client.post("/diff", json=req_data, headers={"X-API-Key": "secret-key"})
        # Should be unprocessable entity because 'current' is required
        assert resp.status_code == 422


class TestScanScoutLifecycle:
    """The /scan handler must always close its Scout instance (issue #164)."""

    def test_scan_closes_scout(self, client: TestClient, mock_discover: AsyncMock) -> None:
        with patch("domain_scout.api.Scout.close") as mock_close:
            resp = client.post("/scan", json={"entity": {"company_name": "Test Co"}})
        assert resp.status_code == 200
        mock_close.assert_called_once()

    def test_scan_closes_scout_on_failure(self, client: TestClient) -> None:
        with (
            patch(
                "domain_scout.api.Scout.discover_async",
                new_callable=AsyncMock,
                side_effect=RuntimeError("boom"),
            ),
            patch("domain_scout.api.Scout.close") as mock_close,
        ):
            resp = client.post("/scan", json={"entity": {"company_name": "Test Co"}})
        assert resp.status_code == 500
        mock_close.assert_called_once()
