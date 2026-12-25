"""Unit tests for the server-side Photon geocoding proxy (Milestone 8B).

All upstream HTTP calls are mocked; no live Photon or internet access is required.
"""

from __future__ import annotations

from pathlib import Path
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.routers.geocoding import (
    GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS,
    GEOCODING_RATE_LIMIT_MAX_REQUESTS,
    PHOTON_REVERSE_URL,
    PHOTON_SEARCH_URL,
    _SlidingWindowRateLimiter,
    _format_exception_chain,
    reset_geocoding_rate_limiter,
)

SAMPLE_GEOJSON = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [77.5946, 12.9716]},
            "properties": {
                "osm_id": 12345,
                "osm_type": "N",
                "name": "Bengaluru",
                "state": "Karnataka",
                "country": "India",
            },
        }
    ],
}


def _mock_async_client(get_side_effect=None, response=None) -> MagicMock:
    mock_client = AsyncMock()
    if get_side_effect is not None:
        mock_client.get.side_effect = get_side_effect
    else:
        mock_client.get.return_value = response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False
    return mock_client


class GeocodingProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_geocoding_rate_limiter()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        reset_geocoding_rate_limiter()

    def test_search_success_preserves_geojson_and_forwards_params(self) -> None:
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)

        with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
            res = self.client.get("/api/geocoding/search", params={"q": "  Bengaluru  "})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), SAMPLE_GEOJSON)
        mock_http.get.assert_awaited_once()
        called_url = mock_http.get.call_args.args[0]
        called_params = mock_http.get.call_args.kwargs["params"]
        self.assertEqual(called_url, PHOTON_SEARCH_URL)
        self.assertEqual(called_params, {"q": "Bengaluru", "limit": 6, "lang": "en"})

    def test_search_forwards_custom_limit_and_lang(self) -> None:
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)

        with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
            res = self.client.get(
                "/api/geocoding/search",
                params={"q": "Paris", "limit": 10, "lang": "fr"},
            )

        self.assertEqual(res.status_code, 200)
        called_params = mock_http.get.call_args.kwargs["params"]
        self.assertEqual(called_params, {"q": "Paris", "limit": 10, "lang": "fr"})

    def test_reverse_success_preserves_geojson_and_forwards_params(self) -> None:
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)

        with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
            res = self.client.get(
                "/api/geocoding/reverse",
                params={"lat": 12.9716, "lon": 77.5946},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), SAMPLE_GEOJSON)
        called_url = mock_http.get.call_args.args[0]
        called_params = mock_http.get.call_args.kwargs["params"]
        self.assertEqual(called_url, PHOTON_REVERSE_URL)
        self.assertEqual(called_params, {"lat": 12.9716, "lon": 77.5946, "lang": "en"})

    def test_search_validation_rejects_bad_query_limit_and_lang(self) -> None:
        with patch("app.routers.geocoding.httpx.AsyncClient") as mock_cls:
            self.assertEqual(self.client.get("/api/geocoding/search").status_code, 422)
            self.assertEqual(self.client.get("/api/geocoding/search?q=a").status_code, 422)
            self.assertEqual(self.client.get("/api/geocoding/search?q=%20%20%20").status_code, 422)
            self.assertEqual(
                self.client.get("/api/geocoding/search", params={"q": "x" * 201}).status_code,
                422,
            )
            self.assertEqual(
                self.client.get("/api/geocoding/search?q=Delhi&limit=0").status_code,
                422,
            )
            self.assertEqual(
                self.client.get("/api/geocoding/search?q=Delhi&limit=21").status_code,
                422,
            )
            self.assertEqual(
                self.client.get("/api/geocoding/search?q=Delhi&limit=abc").status_code,
                422,
            )
            self.assertEqual(
                self.client.get("/api/geocoding/search?q=Delhi&lang=en;bad").status_code,
                422,
            )
            mock_cls.assert_not_called()

    def test_reverse_validation_rejects_out_of_range_coordinates(self) -> None:
        with patch("app.routers.geocoding.httpx.AsyncClient") as mock_cls:
            self.assertEqual(self.client.get("/api/geocoding/reverse").status_code, 422)
            self.assertEqual(
                self.client.get("/api/geocoding/reverse?lat=91&lon=0").status_code, 422
            )
            self.assertEqual(
                self.client.get("/api/geocoding/reverse?lat=-91&lon=0").status_code, 422
            )
            self.assertEqual(
                self.client.get("/api/geocoding/reverse?lat=0&lon=181").status_code, 422
            )
            self.assertEqual(
                self.client.get("/api/geocoding/reverse?lat=0&lon=-181").status_code, 422
            )
            mock_cls.assert_not_called()

    def test_client_cannot_override_upstream_host_or_inject_params(self) -> None:
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)

        with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
            res = self.client.get(
                "/api/geocoding/search",
                params={
                    "q": "London",
                    "url": "https://evil.example/api",
                    "host": "evil.example",
                    "base_url": "https://evil.example",
                    "extra": "injected",
                },
            )

        self.assertEqual(res.status_code, 200)
        called_url = mock_http.get.call_args.args[0]
        called_params = mock_http.get.call_args.kwargs["params"]
        self.assertEqual(called_url, PHOTON_SEARCH_URL)
        self.assertEqual(called_params, {"q": "London", "limit": 6, "lang": "en"})

    def test_upstream_timeout_returns_504(self) -> None:
        mock_http = _mock_async_client(get_side_effect=httpx.ReadTimeout("internal timeout detail"))

        with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
            res = self.client.get("/api/geocoding/search?q=London")

        self.assertEqual(res.status_code, 504)
        self.assertNotIn("internal timeout detail", res.json()["detail"])

    def test_upstream_connection_failure_returns_502(self) -> None:
        mock_http = _mock_async_client(get_side_effect=httpx.ConnectError("secret host error"))

        with (
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
            self.assertLogs("app.routers.geocoding", level="WARNING") as log_ctx,
        ):
            res = self.client.get("/api/geocoding/reverse?lat=12.97&lon=77.59")

        self.assertEqual(res.status_code, 502)
        self.assertNotIn("secret host error", res.json()["detail"])
        combined_logs = "\n".join(log_ctx.output)
        self.assertIn("chain=ConnectError -> unknown", combined_logs)
        self.assertNotIn("secret host error", combined_logs)

    def test_upstream_connection_failure_logs_nested_chain_only(self) -> None:
        deepest = ConnectionResetError("secret inner detail 1.2.3.4")
        middle = OSError("secret middle detail")
        middle.__context__ = deepest
        err = httpx.ConnectError("secret outer error")
        err.__cause__ = middle
        mock_http = _mock_async_client(get_side_effect=err)

        with (
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
            self.assertLogs("app.routers.geocoding", level="WARNING") as log_ctx,
        ):
            res = self.client.get("/api/geocoding/search?q=Bengaluru")

        self.assertEqual(res.status_code, 502)
        combined_logs = "\n".join(log_ctx.output)
        self.assertIn("chain=ConnectError -> OSError -> ConnectionResetError", combined_logs)
        self.assertNotIn("secret outer error", combined_logs)
        self.assertNotIn("secret middle detail", combined_logs)
        self.assertNotIn("secret inner detail", combined_logs)
        self.assertNotIn("1.2.3.4", combined_logs)

    def test_exception_chain_handles_cycles_and_max_depth(self) -> None:
        a = RuntimeError("secret a")
        b = ValueError("secret b")
        a.__cause__ = b
        b.__cause__ = a
        self.assertEqual(_format_exception_chain(a), "RuntimeError -> ValueError")

        root = RuntimeError("level 0")
        current = root
        for i in range(1, 15):
            nxt = OSError(f"level {i}")
            current.__cause__ = nxt
            current = nxt
        chain_names = _format_exception_chain(root, max_depth=10).split(" -> ")
        self.assertEqual(len(chain_names), 10)
        self.assertEqual(chain_names[0], "RuntimeError")
        self.assertTrue(all(n == "OSError" for n in chain_names[1:]))

    def test_upstream_non_success_statuses(self) -> None:
        cases = [(429, 429), (503, 503), (500, 502), (404, 502)]
        for upstream_status, expected_status in cases:
            with self.subTest(upstream_status=upstream_status):
                resp = httpx.Response(upstream_status, text="upstream error body")
                mock_http = _mock_async_client(response=resp)
                with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
                    res = self.client.get("/api/geocoding/search?q=Tokyo")
                self.assertEqual(res.status_code, expected_status)
                self.assertNotIn("upstream error body", res.json()["detail"])

    def test_upstream_invalid_json_returns_502(self) -> None:
        invalid_payloads = (
            b"not valid json",
            b"[1, 2, 3]",
            b'{"type": "Point", "coordinates": [0, 0]}',
            b'{"type": "FeatureCollection", "features": "not-a-list"}',
            b'{"features": []}',
        )
        for body in invalid_payloads:
            with self.subTest(body=body):
                resp = httpx.Response(
                    200,
                    content=body,
                    headers={"content-type": "application/json"},
                )
                mock_http = _mock_async_client(response=resp)
                with patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http):
                    res = self.client.get("/api/geocoding/search?q=Berlin")
                self.assertEqual(res.status_code, 502)
                self.assertEqual(
                    res.json()["detail"],
                    "Geocoding service returned an invalid response.",
                )

    def test_default_mode_does_not_collapse_shared_proxy_ip_to_30_per_minute(self) -> None:
        """By default, per-client limiting is off so a shared proxy IP uses the global cap."""
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)
        shared_proxy_client = TestClient(app, client=("10.0.0.1", 50000))

        with (
            patch.dict(os.environ, {}, clear=False),
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
        ):
            os.environ.pop("GEOCODING_PER_CLIENT_RATE_LIMIT_ENABLED", None)
            os.environ.pop("GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS", None)
            for _ in range(GEOCODING_RATE_LIMIT_MAX_REQUESTS + 5):
                res = shared_proxy_client.get("/api/geocoding/search?q=Delhi")
                self.assertEqual(res.status_code, 200)

    def test_forged_x_forwarded_for_cannot_bypass_per_client_rate_limit(self) -> None:
        """When per-client limiting is enabled, rotating X-Forwarded-For hits the same bucket."""
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)
        same_socket_client = TestClient(app, client=("203.0.113.10", 50000))

        with (
            patch.dict(os.environ, {"GEOCODING_PER_CLIENT_RATE_LIMIT_ENABLED": "true"}, clear=False),
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
        ):
            for i in range(GEOCODING_RATE_LIMIT_MAX_REQUESTS):
                res = same_socket_client.get(
                    "/api/geocoding/search?q=Delhi",
                    headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
                )
                self.assertEqual(res.status_code, 200)

            blocked = same_socket_client.get(
                "/api/geocoding/search?q=Delhi",
                headers={"X-Forwarded-For": "198.51.100.250"},
            )
            self.assertEqual(blocked.status_code, 429)
            retry_after = int(blocked.headers["Retry-After"])
            self.assertGreaterEqual(retry_after, 1)

    def test_trusted_proxy_distinct_client_hosts_are_independent(self) -> None:
        """When per-client limiting is enabled, distinct ASGI client hosts get independent buckets."""
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)
        client_a = TestClient(app, client=("203.0.113.10", 50000))
        client_b = TestClient(app, client=("203.0.113.99", 50001))

        with (
            patch.dict(os.environ, {"GEOCODING_PER_CLIENT_RATE_LIMIT_ENABLED": "true"}, clear=False),
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
        ):
            for _ in range(GEOCODING_RATE_LIMIT_MAX_REQUESTS):
                res = client_a.get("/api/geocoding/search?q=Delhi")
                self.assertEqual(res.status_code, 200)

            blocked_a = client_a.get("/api/geocoding/search?q=Delhi")
            self.assertEqual(blocked_a.status_code, 429)
            self.assertGreaterEqual(int(blocked_a.headers["Retry-After"]), 1)

            allowed_b = client_b.get("/api/geocoding/reverse?lat=12.97&lon=77.59")
            self.assertEqual(allowed_b.status_code, 200)

    def test_global_rate_limit_blocks_across_distinct_clients(self) -> None:
        """Global sliding-window limit is configurable and returns 429 + Retry-After."""
        self.assertGreater(
            GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS,
            GEOCODING_RATE_LIMIT_MAX_REQUESTS,
        )
        upstream_resp = httpx.Response(200, json=SAMPLE_GEOJSON)
        mock_http = _mock_async_client(response=upstream_resp)
        small_global = _SlidingWindowRateLimiter(max_requests=3, window_seconds=60.0, max_clients=1)

        with (
            patch.dict(os.environ, {"GEOCODING_GLOBAL_RATE_LIMIT_MAX_REQUESTS": "3"}, clear=False),
            patch("app.routers.geocoding.httpx.AsyncClient", return_value=mock_http),
            patch("app.routers.geocoding._global_rate_limiter", small_global),
        ):
            for i in range(3):
                c = TestClient(app, client=(f"203.0.113.{i + 1}", 50000 + i))
                self.assertEqual(c.get("/api/geocoding/search?q=London").status_code, 200)

            fourth_client = TestClient(app, client=("203.0.113.50", 50050))
            blocked = fourth_client.get("/api/geocoding/search?q=London")
            self.assertEqual(blocked.status_code, 429)
            self.assertGreaterEqual(int(blocked.headers["Retry-After"]), 1)

    def test_proxy_diagnostic_disabled_by_default(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_PROXY_DIAGNOSTICS", None)
            res = self.client.get("/api/geocoding/diag/proxy")
        self.assertEqual(res.status_code, 404)

    def test_proxy_diagnostic_masks_full_ips_and_reports_comparisons(self) -> None:
        diag_client = TestClient(app, client=("10.0.0.5", 50000))
        with patch.dict(os.environ, {"ENABLE_PROXY_DIAGNOSTICS": "true"}, clear=False):
            res = diag_client.get(
                "/api/geocoding/diag/proxy",
                headers={
                    "True-Client-IP": "203.0.113.42",
                    "CF-Connecting-IP": "203.0.113.42",
                    "X-Forwarded-For": "203.0.113.42, 10.0.0.5",
                },
            )
        self.assertEqual(res.status_code, 200)
        raw_text = res.text
        self.assertNotIn("203.0.113.42", raw_text)
        self.assertNotIn("10.0.0.5", raw_text)
        data = res.json()
        self.assertEqual(len(data["boot_id"]), 8)
        self.assertTrue(data["headers"]["true_client_ip"]["valid_ip"])
        self.assertTrue(data["headers"]["cf_connecting_ip"]["valid_ip"])
        self.assertFalse(data["headers"]["x_forwarded_for"]["truncated"])
        self.assertEqual(data["headers"]["x_forwarded_for"]["entry_count"], 2)
        self.assertTrue(data["comparisons"]["tci_equals_cf"])
        self.assertTrue(data["comparisons"]["tci_equals_xff_first"])
        self.assertFalse(data["comparisons"]["tci_equals_socket"])

        with patch.dict(os.environ, {"ENABLE_PROXY_DIAGNOSTICS": "true"}, clear=False):
            oversized = diag_client.get(
                "/api/geocoding/diag/proxy",
                headers={"X-Forwarded-For": ("203.0.113.1, " * 400).strip(", ")},
            )
        self.assertEqual(oversized.status_code, 200)
        self.assertEqual(oversized.json()["boot_id"], data["boot_id"])
        self.assertTrue(oversized.json()["headers"]["x_forwarded_for"]["truncated"])


if __name__ == "__main__":
    unittest.main()
