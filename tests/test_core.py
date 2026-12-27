from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openlist_image_api import (  # noqa: E402
    Application,
    OpenListClient,
    SharedImageChain,
    admin_token_from_headers,
    build_index,
    IndexRepository,
    UrlCache,
    URL_RESOLVE_GLOBAL_CONCURRENCY,
    is_loopback_openlist_url,
    normalize_directories,
    normalize_directory,
    validate_config,
)


class ConfigurationTests(unittest.TestCase):
    def test_normalize_virtual_directory(self) -> None:
        self.assertEqual(normalize_directory("/gallery//summer/"), "/gallery/summer")
        self.assertEqual(normalize_directories(["/gallery", "gallery", "/archive"]), ["/gallery", "/archive"])
        with self.assertRaises(ValueError):
            normalize_directory("/gallery/../private")

    def test_openlist_url_is_loopback_only(self) -> None:
        self.assertTrue(is_loopback_openlist_url("http://127.0.0.1:5244"))
        self.assertTrue(is_loopback_openlist_url("http://localhost:5244"))
        self.assertFalse(is_loopback_openlist_url("https://example.invalid"))
        self.assertFalse(is_loopback_openlist_url("http://not-local.invalid:5244"))

    def test_admin_token_header_accepts_webui_and_legacy_names(self) -> None:
        self.assertEqual(admin_token_from_headers({"X-OpenList-Admin-Token": "webui-token"}), "webui-token")
        self.assertEqual(admin_token_from_headers({"X-Admin-Token": "legacy-token"}), "legacy-token")
        self.assertIsNone(admin_token_from_headers({"X-OpenList-Admin-Token": ""}))

    def test_configuration_allows_nat_listener_and_validates_gallery_options(self) -> None:
        defaults = validate_config({})
        self.assertEqual(defaults["listen_host"], "0.0.0.0")
        self.assertEqual(defaults["caption_mode"], "path")
        self.assertEqual(defaults["grid_gap"], 12)
        self.assertEqual(defaults["grid_scale"], 150)
        self.assertEqual(defaults["url_cache_size"], 0)
        self.assertEqual(defaults["url_cache_ttl_seconds"], 7200)
        self.assertEqual(validate_config({"url_cache_size": 8000, "url_cache_ttl_seconds": 7200})["url_cache_size"], 8000)
        self.assertEqual(validate_config({"url_cache_size": 300000})["url_cache_size"], 300000)
        self.assertEqual(validate_config({"url_cache_ttl_seconds": 172800})["url_cache_ttl_seconds"], 172800)
        self.assertTrue(defaults["rate_limits_enabled"])
        with self.assertRaises(ValueError):
            validate_config({"url_cache_size": 300001})
        with self.assertRaises(ValueError):
            validate_config({"url_cache_ttl_seconds": 172801})
        with self.assertRaises(ValueError):
            validate_config({"rate_limits_enabled": "no"})
        self.assertEqual(validate_config({"listen_host": "0.0.0.0"})["listen_host"], "0.0.0.0")
        configured = validate_config({"caption_mode": "name", "grid_gap": 0, "grid_scale": 200})
        self.assertEqual(configured["caption_mode"], "name")
        with self.assertRaises(ValueError):
            validate_config({"listen_host": "localhost"})
        with self.assertRaises(ValueError):
            validate_config({"caption_mode": "url"})
        with self.assertRaises(ValueError):
            validate_config({"grid_scale": 74})
        with self.assertRaises(ValueError):
            validate_config({"openlist_api_url": "http://example.invalid:5244"})


class OpenListClientRetryTests(unittest.TestCase):
    def make_client(self, token_path: Path) -> OpenListClient:
        token_path.write_text("test-token", encoding="utf-8")
        return OpenListClient(
            {
                "openlist_api_url": "http://127.0.0.1:5244",
                "openlist_token_file": str(token_path),
            }
        )

    def test_file_resolve_does_not_retry_non_throttled_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            client = self.make_client(Path(temporary) / "openlist.token")
            error = HTTPError(client.base_url, 500, "upstream failed", {}, io.BytesIO())
            with mock.patch("openlist_image_api.urlopen", side_effect=error) as request:
                with self.assertRaises(RuntimeError):
                    client.resolve_file("/gallery/a.jpg")
            self.assertEqual(request.call_count, 1)

    def test_file_resolve_retries_throttled_error_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            client = self.make_client(Path(temporary) / "openlist.token")
            error = HTTPError(client.base_url, 429, "throttled", {}, io.BytesIO())
            response = mock.MagicMock()
            response.__enter__.return_value = io.StringIO(
                json.dumps(
                    {
                        "code": 200,
                        "data": {
                            "raw_url": "https://example.invalid/gallery/a.jpg",
                            "thumb": "https://example.invalid/thumb/gallery/a.jpg",
                        },
                    }
                )
            )
            with mock.patch("openlist_image_api.urlopen", side_effect=[error, response]) as request:
                with mock.patch("openlist_image_api.time.sleep") as sleep:
                    resolved = client.resolve_file("/gallery/a.jpg")
            self.assertEqual(request.call_count, 2)
            sleep.assert_called_once_with(1.0)
            self.assertEqual(resolved[0], "https://example.invalid/gallery/a.jpg")


    def test_forced_refresh_asks_openlist_to_bypass_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            token_path = Path(temporary) / "openlist.token"
            token_path.write_text("test-token", encoding="utf-8")
            client = OpenListClient({"openlist_api_url": "http://127.0.0.1:5244", "openlist_token_file": str(token_path)})
            payloads: list[dict[str, object]] = []

            def record_post(endpoint: str, payload: dict[str, object], **kwargs: object) -> dict[str, object]:
                del endpoint, kwargs
                payloads.append(payload)
                return {"raw_url": "https://example.invalid/a.jpg", "thumb": ""}

            with mock.patch.object(client, "_post", side_effect=record_post):
                client.resolve_file("/gallery/a.jpg", refresh=True)
                client.resolve_file("/gallery/a.jpg")
            self.assertTrue(payloads[0]["refresh"])
            self.assertFalse(payloads[1]["refresh"])


class OpenListClientResolveConcurrencyTests(unittest.TestCase):
    def test_fs_get_resolves_are_globally_capped(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            token_path = Path(temporary) / "openlist.token"
            token_path.write_text("test-token", encoding="utf-8")
            client = OpenListClient({"openlist_api_url": "http://127.0.0.1:5244", "openlist_token_file": str(token_path)})
            state = {"active": 0, "peak": 0}
            state_lock = threading.Lock()

            def slow_urlopen(*args, **kwargs):
                with state_lock:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                time.sleep(0.1)
                with state_lock:
                    state["active"] -= 1
                response = mock.MagicMock()
                response.__enter__.return_value = io.StringIO(
                    json.dumps({"code": 200, "data": {"raw_url": "https://example.invalid/a.jpg", "thumb": ""}})
                )
                return response

            with mock.patch("openlist_image_api.urlopen", side_effect=slow_urlopen):
                workers = [threading.Thread(target=client.resolve_file, args=(f"/gallery/{index}.jpg",)) for index in range(6)]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join()
            self.assertLessEqual(state["peak"], URL_RESOLVE_GLOBAL_CONCURRENCY)


class UrlCacheConcurrencyTests(unittest.TestCase):
    def test_same_path_concurrent_misses_are_coalesced(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls = 0
                self.lock = threading.Lock()

            def resolve_file(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                with self.lock:
                    self.calls += 1
                time.sleep(0.05)
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        client = Client()
        cache = UrlCache(100, 60)
        with ThreadPoolExecutor(max_workers=8) as executor:
            urls = list(executor.map(lambda _: cache.resolve("/gallery/a.jpg", client), range(8)))
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(set(urls)), 1)
        self.assertEqual(cache.status()["misses"], 1)

    def test_url_cache_survives_restart_from_disk(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls = 0

            def resolve_file(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                self.calls += 1
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary) / "url_cache.json"
            first = UrlCache(8, 3600, persist)
            first.resolve("/gallery/a.jpg", Client())
            first._flush()
            self.assertTrue(persist.exists())
            second = UrlCache(8, 3600, persist)
            client = Client()
            url, thumb = second.resolve("/gallery/a.jpg", client)
            self.assertEqual(client.calls, 0)
            self.assertEqual(url, "https://example.invalid/gallery/a.jpg")
            self.assertEqual(thumb, "https://example.invalid/thumb/gallery/a.jpg")
            self.assertEqual(second.status()["size"], 1)

    def test_url_cache_remembers_thumbnail_without_original(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary) / "url_cache.json"
            cache = UrlCache(8, 3600, persist)
            cache.remember("/gallery/a.jpg", "", "https://example.invalid/thumb/a.jpg")
            cached = cache.cached_pair("/gallery/a.jpg")
            self.assertEqual(cached, ("", "https://example.invalid/thumb/a.jpg"))
            cache._flush()
            restored = UrlCache(8, 3600, persist)
            self.assertEqual(restored.cached_thumb("/gallery/a.jpg"), "https://example.invalid/thumb/a.jpg")

    def test_url_cache_sqlite_migrates_legacy_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "url_cache.json"
            now = time.time()
            legacy.write_text(
                json.dumps({
                    "saved_at": int(now),
                    "entries": {
                        "/gallery/a.jpg": [now, "", "https://example.invalid/thumb/a.jpg"],
                        "/gallery/stale.jpg": [now - 9999, "", "https://example.invalid/thumb/stale.jpg"],
                    },
                }),
                encoding="utf-8",
            )
            cache = UrlCache(8, 3600, root / "url_cache.sqlite3")
            self.assertEqual(cache.cached_thumb("/gallery/a.jpg"), "https://example.invalid/thumb/a.jpg")
            self.assertIsNone(cache.cached_thumb("/gallery/stale.jpg"))
            self.assertTrue((root / "url_cache.sqlite3").exists())
            self.assertTrue((root / "url_cache.json.migrated").exists())
            self.assertFalse(legacy.exists())

    def test_album_preview_listing_warms_cache_in_one_call(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.list_calls = 0
                self.get_calls = 0

            def list_album_entries(self, directory: str) -> list[dict[str, object]]:
                self.list_calls += 1
                self.listed = directory
                return [
                    {"name": "a.jpg", "is_dir": False, "thumb": "https://example.invalid/thumb/a.jpg"},
                    {"name": "b.jpg", "is_dir": False, "thumb": {"bad": True}},
                    {"name": "sub", "is_dir": True, "thumb": "https://example.invalid/dir.jpg"},
                ]

            def resolve_preview(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                self.get_calls += 1
                raise AssertionError("album warm path should not fall back to fs/get")

            _safe_thumb = staticmethod(OpenListClient._safe_thumb)

        application = Application.__new__(Application)
        application.config = {"url_cache_size": 100}
        application.cache = UrlCache(100, 86400)
        application._album_inflight = {}
        application._album_inflight_lock = threading.Lock()
        application._album_failures = {}
        client = Client()
        self.assertTrue(application.ensure_album_previews("/album", client))
        self.assertEqual(client.list_calls, 1)
        self.assertEqual(client.listed, "/album")
        self.assertEqual(application.cache.cached_thumb("/album/a.jpg"), "https://example.invalid/thumb/a.jpg")
        self.assertIsNone(application.cache.cached_thumb("/album/b.jpg"))
        self.assertIsNone(application.cache.cached_thumb("/album/sub"))
        self.assertGreater(application.cache.album_warmed_at("/album"), 0)
        self.assertTrue(application.ensure_album_previews("/album", client))
        self.assertEqual(client.list_calls, 1)
        self.assertEqual(client.get_calls, 0)

    def test_prewarm_directories_orders_largest_albums_first(self) -> None:
        index = {
            "images": [
                {"path": "/a/1.jpg"},
                {"path": "/b/1.jpg"},
                {"path": "/b/2.jpg"},
                {"path": "/c/1.jpg"},
                {"path": "/b/3.jpg"},
            ]
        }
        self.assertEqual(Application._prewarm_directories(index), ["/b", "/a", "/c"])

    def test_album_preview_refreshes_after_refresh_window(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.list_calls = 0

            def list_album_entries(self, directory: str) -> list[dict[str, object]]:
                self.list_calls += 1
                return [{"name": "a.jpg", "is_dir": False, "thumb": "https://example.invalid/thumb/a.jpg"}]

            _safe_thumb = staticmethod(OpenListClient._safe_thumb)

        application = Application.__new__(Application)
        application.config = {"url_cache_size": 100}
        application.cache = UrlCache(100, 86400)
        application._album_inflight = {}
        application._album_inflight_lock = threading.Lock()
        application._album_failures = {}
        application.cache.mark_album_warmed("/album", saved_at=time.time() - 80000)
        client = Client()
        self.assertTrue(application.ensure_album_previews("/album", client, max_age=72000))
        self.assertEqual(client.list_calls, 1)
        self.assertLess(time.time() - application.cache.album_warmed_at("/album"), 5)
        self.assertTrue(application.ensure_album_previews("/album", client, max_age=72000))
        self.assertEqual(client.list_calls, 1)

    def test_preview_resolve_fills_missing_thumbnail_without_returning_original(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.preview_calls = 0

            def resolve_preview(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                self.preview_calls += 1
                return "", "https://example.invalid/thumb" + path

        cache = UrlCache(8, 60)
        cache.remember("/gallery/a.jpg", "https://example.invalid/gallery/a.jpg", "")
        client = Client()
        self.assertEqual(
            cache.resolve_preview("/gallery/a.jpg", client),
            ("", "https://example.invalid/thumb/gallery/a.jpg"),
        )
        self.assertEqual(client.preview_calls, 1)
        self.assertEqual(
            cache.cached_pair("/gallery/a.jpg"),
            (
                "https://example.invalid/gallery/a.jpg",
                "https://example.invalid/thumb/gallery/a.jpg",
            ),
        )

    def test_same_path_preview_misses_are_coalesced(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls = 0
                self.lock = threading.Lock()

            def resolve_preview(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                with self.lock:
                    self.calls += 1
                time.sleep(0.05)
                return "", "https://example.invalid/thumb" + path

        client = Client()
        cache = UrlCache(8, 60)
        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(lambda _: cache.resolve_preview("/gallery/a.jpg", client), range(6)))
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(set(results)), 1)

    def test_disabled_cache_still_singleflights_same_path(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls = 0
                self.lock = threading.Lock()

            def resolve_file(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                with self.lock:
                    self.calls += 1
                time.sleep(0.05)
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        client = Client()
        cache = UrlCache(0, 60)
        with ThreadPoolExecutor(max_workers=8) as executor:
            urls = list(executor.map(lambda _: cache.resolve("/gallery/a.jpg", client), range(8)))
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(set(urls)), 1)
        self.assertEqual(cache.status()["size"], 0)
        self.assertEqual(cache.status()["misses"], 1)

    def test_concurrent_refresh_shares_one_openlist_lookup(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls = 0
                self.lock = threading.Lock()

            def resolve_file(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                with self.lock:
                    self.calls += 1
                time.sleep(0.05)
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        client = Client()
        cache = UrlCache(8, 60)
        cache.resolve("/gallery/a.jpg", client)
        self.assertEqual(client.calls, 1)
        with ThreadPoolExecutor(max_workers=6) as executor:
            urls = list(executor.map(lambda _: cache.resolve("/gallery/a.jpg", client, refresh=True), range(6)))
        self.assertEqual(client.calls, 2)
        self.assertEqual(len(set(urls)), 1)

    def test_prefetch_and_download_url_share_inflight(self) -> None:
        started = threading.Event()
        release = threading.Event()

        class Client:
            def __init__(self) -> None:
                self.calls = 0
                self.lock = threading.Lock()

            def resolve_file(self, path: str, refresh: bool = False, background: bool = False) -> tuple[str, str]:
                with self.lock:
                    self.calls += 1
                started.set()
                release.wait(1)
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        client = Client()
        cache = UrlCache(0, 60)
        results: list[tuple[str, str]] = []

        def prefetch() -> None:
            results.append(cache.resolve("/gallery/a.jpg", client))

        worker = threading.Thread(target=prefetch)
        worker.start()
        self.assertTrue(started.wait(1))
        results.append(cache.resolve("/gallery/a.jpg", client))
        release.set()
        worker.join(1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])

    def test_batch_url_resolution_runs_in_parallel(self) -> None:
        class SlowCache:
            def __init__(self) -> None:
                self.active = 0
                self.maximum = 0
                self.lock = threading.Lock()

            def resolve(self, path: str, client: object) -> tuple[str, str]:
                del client
                with self.lock:
                    self.active += 1
                    self.maximum = max(self.maximum, self.active)
                time.sleep(0.04)
                with self.lock:
                    self.active -= 1
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        application = Application.__new__(Application)
        application.config = {
            "openlist_api_url": "http://127.0.0.1:5244",
            "openlist_token_file": "/tmp/openlist.token",
        }
        application.cache = SlowCache()
        application.url_executor = ThreadPoolExecutor(max_workers=4)
        try:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(8)]
            resolved = application.resolve_images(images)
        finally:
            application.url_executor.shutdown(wait=True)
        self.assertEqual(len(resolved), 8)
        self.assertGreater(application.cache.maximum, 1)

    def test_indexed_images_scans_index_once(self) -> None:
        class CountingRepository:
            def __init__(self) -> None:
                self.loads = 0

            def load(self) -> dict[str, object]:
                self.loads += 1
                return {
                    "images": [
                        {"path": f"/gallery/{index}.jpg", "size": index}
                        for index in range(8)
                    ]
                }

        application = Application.__new__(Application)
        application.repository = CountingRepository()
        resolved = application.indexed_images(
            ["/gallery/1.jpg", "/gallery/3.jpg", "/missing.jpg", "/gallery/3.jpg", "../bad"]
        )
        self.assertEqual(application.repository.loads, 1)
        self.assertEqual(
            [image["path"] for image in resolved],
            ["/gallery/1.jpg", "/gallery/3.jpg", "/missing.jpg"],
        )
        self.assertTrue(resolved[2]["_missing"])
        self.assertEqual(application.indexed_image("/gallery/1.jpg")["size"], 1)
        with self.assertRaises(ValueError):
            application.indexed_image("/missing.jpg")

    def test_resolve_images_lazy_does_not_prefetch(self) -> None:
        class FakeCache:
            def __init__(self) -> None:
                self.hits = 0

            def cached_pair(self, path: str) -> tuple[str, str] | None:
                if path.endswith("/cached.jpg"):
                    self.hits += 1
                    return "https://example.invalid" + path, "https://example.invalid/thumb" + path
                return None

        application = Application.__new__(Application)
        application.cache = FakeCache()
        application.tags = mock.Mock()
        application.prefetch_urls = mock.Mock()
        resolved = application.resolve_images_lazy(
            [{"path": "/gallery/cached.jpg", "size": 1}, {"path": "/gallery/miss.jpg", "size": 2}]
        )
        self.assertEqual(resolved[0]["url"], "https://example.invalid/gallery/cached.jpg")
        self.assertFalse(resolved[0]["needs_url"])
        self.assertEqual(resolved[1]["url"], "")
        self.assertTrue(resolved[1]["needs_url"])
        application.prefetch_urls.assert_not_called()
        application.cache.cached_pair = lambda path: ("", "https://example.invalid/thumb" + path)
        thumb_only = application.resolve_images_lazy([{"path": "/gallery/thumb-only.jpg", "size": 1}])
        self.assertEqual(thumb_only[0]["url"], "")
        self.assertEqual(thumb_only[0]["thumbnail"], "https://example.invalid/thumb/gallery/thumb-only.jpg")
        self.assertFalse(thumb_only[0]["needs_url"])

    def test_resolve_download_urls_truncates_and_keeps_missing_paths(self) -> None:
        class FakeCache:
            def resolve(self, path: str, client: object, refresh: bool = False) -> tuple[str, str]:
                del client, refresh
                if path.endswith("/fail.jpg"):
                    raise RuntimeError("openlist unavailable")
                return "https://example.invalid" + path, "https://example.invalid/thumb" + path

        class FakeRepository:
            def load(self) -> dict[str, object]:
                return {
                    "images": [
                        {"path": "/gallery/ok.jpg", "size": 12},
                        {"path": "/gallery/fail.jpg", "size": 12},
                    ]
                }

        application = Application.__new__(Application)
        application.config = {
            "openlist_api_url": "http://127.0.0.1:5244",
            "openlist_token_file": "/tmp/openlist.token",
        }
        application.repository = FakeRepository()
        application.cache = FakeCache()
        application.url_executor = ThreadPoolExecutor(max_workers=4)
        try:
            paths = [f"/gallery/{index}.jpg" for index in range(51)] + ["/gallery/fail.jpg", "/gallery/ok.jpg"]
            resolved = application.resolve_download_urls(paths)
            self.assertEqual(len(resolved), 50)
            self.assertTrue(all("url" in item or "error" in item for item in resolved))
            missing = application.resolve_download_urls(["/gallery/missing.jpg", "/gallery/fail.jpg", "/gallery/ok.jpg"])
            self.assertEqual(missing[0]["path"], "/gallery/missing.jpg")
            self.assertEqual(missing[0]["error"], "image is not in the current index")
            self.assertEqual(missing[1]["error"], "unable to resolve image URL")
            self.assertEqual(missing[2]["url"], "https://example.invalid/gallery/ok.jpg")
        finally:
            application.url_executor.shutdown(wait=True)

    def test_resolve_download_urls_returns_ready_paths_when_some_are_slow(self) -> None:
        finished = threading.Event()

        class FakeCache:
            def resolve(self, path: str, client: object, refresh: bool = False) -> tuple[str, str]:
                del client, refresh
                if path.endswith("/slow.jpg"):
                    time.sleep(0.2)
                    finished.set()
                return "https://example.invalid" + path, ""

        class FakeRepository:
            def load(self) -> dict[str, object]:
                return {
                    "images": [
                        {"path": "/gallery/fast.jpg", "size": 1},
                        {"path": "/gallery/slow.jpg", "size": 1},
                    ]
                }

        application = Application.__new__(Application)
        application.config = {
            "openlist_api_url": "http://127.0.0.1:5244",
            "openlist_token_file": "/tmp/openlist.token",
        }
        application.repository = FakeRepository()
        application.cache = FakeCache()
        application.url_executor = ThreadPoolExecutor(max_workers=2)
        try:
            with mock.patch("openlist_image_api.URL_RESOLVE_WAIT_SECONDS", 0.05):
                started = time.perf_counter()
                resolved = application.resolve_download_urls(["/gallery/fast.jpg", "/gallery/slow.jpg"])
                elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 0.15)
            by_path = {item["path"]: item for item in resolved}
            self.assertEqual(by_path["/gallery/fast.jpg"]["url"], "https://example.invalid/gallery/fast.jpg")
            self.assertEqual(by_path["/gallery/slow.jpg"]["error"], "url resolve timed out")
            self.assertTrue(finished.wait(0.5))
        finally:
            application.url_executor.shutdown(wait=True)

    def test_resolve_preview_urls_do_not_require_original(self) -> None:
        class FakeCache:
            def resolve_preview(self, path: str, client: object, refresh: bool = False) -> tuple[str, str]:
                del client, refresh
                return "", "https://example.invalid/thumb" + path

        class FakeRepository:
            def load(self) -> dict[str, object]:
                return {"images": [{"path": "/gallery/ok.jpg", "size": 1}]}

        application = Application.__new__(Application)
        application.config = {
            "openlist_api_url": "http://127.0.0.1:5244",
            "openlist_token_file": "/tmp/openlist.token",
        }
        application.repository = FakeRepository()
        application.cache = FakeCache()
        application.url_executor = ThreadPoolExecutor(max_workers=2)
        try:
            resolved = application.resolve_preview_urls(["/gallery/ok.jpg"])
        finally:
            application.url_executor.shutdown(wait=True)
        self.assertEqual(resolved[0]["url"], "")
        self.assertEqual(resolved[0]["thumbnail"], "https://example.invalid/thumb/gallery/ok.jpg")
        self.assertNotIn("error", resolved[0])

    def test_non_cache_config_reload_preserves_url_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config.json"
            config = validate_config({})
            config_path.write_text(json.dumps(config), encoding="utf-8")
            application = Application(config_path)
            original_cache = application.cache
            config["directories"] = ["/gallery"]
            config_path.write_text(json.dumps(config), encoding="utf-8")
            application.reload_config()
            application.url_executor.shutdown(wait=True)
        self.assertIs(application.cache, original_cache)


class IndexRepositoryTests(unittest.TestCase):
    def test_list_directories_reads_openlist_live(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            application = Application.__new__(Application)
            application.config = validate_config({"directories": ["/gallery/sub"]})
            application.repository = IndexRepository(Path(temporary))
            entries = [
                {"name": "b-folder", "is_dir": True},
                {"name": "a-folder", "is_dir": True},
                {"name": "image.jpg", "is_dir": False, "size": 10},
                {"name": "nested", "is_dir": True},
            ]
            with mock.patch.object(OpenListClient, "baidu_photo_mounts", return_value=set()):
                with mock.patch.object(OpenListClient, "list_directory", return_value=entries):
                    result = application.list_directories("/gallery")
            self.assertEqual(
                result,
                [
                    {
                        "name": "a-folder",
                        "path": "/gallery/a-folder",
                        "has_children": True,
                        "storage_driver": "",
                        "leaf": False,
                    },
                    {
                        "name": "b-folder",
                        "path": "/gallery/b-folder",
                        "has_children": True,
                        "storage_driver": "",
                        "leaf": False,
                    },
                    {
                        "name": "nested",
                        "path": "/gallery/nested",
                        "has_children": True,
                        "storage_driver": "",
                        "leaf": False,
                    },
                ],
            )

    def test_root_listing_falls_back_to_configured_directories_when_openlist_fails(self) -> None:
        application = Application.__new__(Application)
        application.config = validate_config({"directories": ["/gallery/sub", "/一刻相册"]})
        with mock.patch.object(OpenListClient, "baidu_photo_mounts", return_value={"/一刻相册"}):
            with mock.patch.object(OpenListClient, "list_directory", side_effect=RuntimeError("down")):
                result = application.list_directories("/")
        self.assertEqual(
            result,
            [
                {
                    "name": "sub",
                    "path": "/gallery/sub",
                    "has_children": True,
                    "storage_driver": "",
                    "leaf": False,
                },
                {
                    "name": "一刻相册",
                    "path": "/一刻相册",
                    "has_children": False,
                    "storage_driver": "BaiduPhoto",
                    "leaf": True,
                },
            ],
        )

    def test_baidu_photo_mount_is_not_expanded_in_directory_picker(self) -> None:
        application = Application.__new__(Application)
        application.config = validate_config({"directories": ["/一刻相册"]})
        with mock.patch.object(OpenListClient, "baidu_photo_mounts", return_value={"/一刻相册"}):
            with mock.patch.object(OpenListClient, "list_directory") as list_directory:
                result = application.list_directories("/一刻相册")
        self.assertEqual(result, [])
        list_directory.assert_not_called()

    def test_root_marks_baidu_photo_storage_as_leaf(self) -> None:
        application = Application.__new__(Application)
        application.config = validate_config({"directories": []})
        entries = [
            {"name": "本机", "is_dir": True},
            {"name": "一刻相册", "is_dir": True},
        ]

        def path_provider(self: OpenListClient, path: str) -> str:
            del self
            return "BaiduPhoto" if path == "/一刻相册" else "Local"

        with mock.patch.object(OpenListClient, "baidu_photo_mounts", return_value=set()):
            with mock.patch.object(OpenListClient, "list_directory", return_value=entries):
                with mock.patch.object(OpenListClient, "path_provider", path_provider):
                    result = application.list_directories("/")
        self.assertEqual(
            result,
            [
                {
                    "name": "一刻相册",
                    "path": "/一刻相册",
                    "has_children": False,
                    "storage_driver": "BaiduPhoto",
                    "leaf": True,
                },
                {
                    "name": "本机",
                    "path": "/本机",
                    "has_children": True,
                    "storage_driver": "",
                    "leaf": False,
                },
            ],
        )

    def test_list_directory_index_scan_uses_patient_timeout_and_smaller_pages(self) -> None:
        client = OpenListClient(
            {
                "openlist_api_url": "http://127.0.0.1:5244",
                "openlist_token_file": "/tmp/openlist.token",
            }
        )
        calls: list[tuple[dict[str, object], float]] = []

        def fake_post(
            self: OpenListClient,
            endpoint: str,
            payload: dict[str, object],
            timeout: float = 15,
            retries: int = 1,
            retry_throttled_only: bool = False,
        ) -> dict[str, object]:
            del self, endpoint, retries, retry_throttled_only
            calls.append((payload, timeout))
            page = int(payload["page"])
            if page == 1:
                return {
                    "content": [{"name": "10030990", "is_dir": True}],
                    "total": 2,
                }
            return {
                "content": [{"name": "cover.jpg", "is_dir": False, "size": 1}],
                "total": 2,
            }

        with mock.patch.object(OpenListClient, "_post", fake_post):
            entries = client.list_directory("/一刻相册", index_scan=True)
        self.assertEqual([item["name"] for item in entries], ["10030990", "cover.jpg"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0]["per_page"], 100)
        self.assertEqual(calls[0][1], 60)
        self.assertEqual(calls[1][0]["page"], 2)
        self.assertTrue(calls[0][0]["path"] == "/一刻相册")

        calls.clear()
        with mock.patch.object(OpenListClient, "_post", fake_post):
            client.list_directory("/gallery", index_scan=False)
        self.assertEqual(calls[0][0]["per_page"], 200)
        self.assertEqual(calls[0][1], 30)

    def test_build_index_baidu_photo_mount_only_scans_digit_author_folders(self) -> None:

        with tempfile.TemporaryDirectory() as temporary:
            config = validate_config({"directories": ["/一刻相册"]})
            config["state_dir"] = temporary
            repository = IndexRepository(Path(temporary))

            def list_directory(self: OpenListClient, path: str, index_scan: bool = False) -> list[dict[str, object]]:
                del self, index_scan
                if path == "/一刻相册":
                    return [
                        {"name": "10030990", "is_dir": True},
                        {"name": "教程", "is_dir": True},
                        {"name": "readme.txt", "is_dir": False, "size": 1},
                        {"name": "cover.jpg", "is_dir": False, "size": 9},
                    ]
                if path == "/一刻相册/10030990":
                    return [
                        {"name": "a.jpg", "is_dir": False, "size": 3},
                        {"name": "nested", "is_dir": True},
                        {"name": "b.png", "is_dir": False, "size": 4},
                    ]
                if path == "/一刻相册/教程":
                    return [{"name": "lesson.jpg", "is_dir": False, "size": 5}]
                if path == "/一刻相册/10030990/nested":
                    return [{"name": "deep.jpg", "is_dir": False, "size": 6}]
                return []

            with mock.patch.object(OpenListClient, "baidu_photo_mounts", return_value={"/一刻相册"}):
                with mock.patch.object(OpenListClient, "list_directory", list_directory):
                    index = build_index(config, repository)
            self.assertEqual(
                {image["path"] for image in index["images"]},
                {"/一刻相册/cover.jpg", "/一刻相册/10030990/a.jpg", "/一刻相册/10030990/b.png"},
            )
            self.assertNotIn("/一刻相册/教程/lesson.jpg", {image["path"] for image in index["images"]})
            self.assertNotIn("/一刻相册/10030990/nested/deep.jpg", {image["path"] for image in index["images"]})

    def test_index_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = IndexRepository(Path(temporary))
            expected = {
                "images": [{"path": "/gallery/a.jpg", "size": 1}],
                "directories": ["/gallery"],
                "generated_at": 1,
                "errors": [],
            }
            repository.save(expected)
            self.assertEqual(repository.load(), expected)

    def test_build_index_uses_bounded_concurrency_and_retries_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = validate_config({"directories": ["/root"]})
            config["state_dir"] = temporary
            repository = IndexRepository(Path(temporary))
            active = 0
            maximum = 0
            calls: dict[str, int] = {}
            lock = threading.Lock()

            def list_directory(self: OpenListClient, path: str, index_scan: bool = False) -> list[dict[str, object]]:
                nonlocal active, maximum
                del self, index_scan
                with lock:
                    calls[path] = calls.get(path, 0) + 1
                    active += 1
                    maximum = max(maximum, active)
                time.sleep(0.01)
                try:
                    if path == "/root/bad":
                        raise RuntimeError("permanent timeout")
                    if path == "/root":
                        return [
                            {"name": "a", "is_dir": True},
                            {"name": "bad", "is_dir": True},
                            {"name": "picture.jpg", "is_dir": False, "size": 4},
                            {"name": "..", "is_dir": True},
                        ]
                    if path == "/root/a":
                        return [{"name": "nested.png", "is_dir": False, "size": 8}]
                    return []
                finally:
                    with lock:
                        active -= 1

            with mock.patch.object(OpenListClient, "list_directory", list_directory):
                index = build_index(config, repository)
            self.assertLessEqual(maximum, 4)
            self.assertEqual(calls["/root/bad"], 2)
            self.assertEqual(
                {image["path"] for image in index["images"]},
                {"/root/picture.jpg", "/root/a/nested.png"},
            )
            self.assertEqual(index["errors"], [{"directory": "/root/bad", "error": "permanent timeout"}])
            self.assertFalse((Path(temporary) / "index.checkpoint.json").exists())

    def test_build_index_resumes_matching_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = validate_config({"directories": ["/root"]})
            config["state_dir"] = temporary
            repository = IndexRepository(Path(temporary))
            checkpoint = Path(temporary) / "index.checkpoint.json"
            from openlist_image_api import _index_config_fingerprint
            checkpoint.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "fingerprint": _index_config_fingerprint(config),
                        "started_at": time.time(),
                        "queue": ["/root/resumed"],
                        "visited": ["/root"],
                        "images": [{"path": "/root/already.jpg", "size": 2}],
                        "retry_pending": [],
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(OpenListClient, "list_directory", return_value=[]):
                index = build_index(config, repository)
            self.assertEqual(index["image_count"], 1)
            self.assertEqual(index["images"], [{"path": "/root/already.jpg", "size": 2}])
            self.assertFalse(checkpoint.exists())

    def test_build_index_ignores_checkpoint_when_fingerprint_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = validate_config({"directories": ["/root"]})
            config["state_dir"] = temporary
            repository = IndexRepository(Path(temporary))
            checkpoint = Path(temporary) / "index.checkpoint.json"
            checkpoint.write_text(json.dumps({"fingerprint": "stale", "queue": ["/stale"], "visited": [], "images": []}), encoding="utf-8")
            with mock.patch.object(OpenListClient, "list_directory", return_value=[] ) as list_directory:
                index = build_index(config, repository)
            list_directory.assert_called_once_with("/root", True)
            self.assertEqual(index["images"], [])
            self.assertFalse(checkpoint.exists())

    def test_build_index_ignores_corrupt_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = validate_config({"directories": ["/root"]})
            config["state_dir"] = temporary
            repository = IndexRepository(Path(temporary))
            checkpoint = Path(temporary) / "index.checkpoint.json"
            checkpoint.write_text("{not-json", encoding="utf-8")
            with mock.patch.object(OpenListClient, "list_directory", return_value=[]):
                index = build_index(config, repository)
            self.assertEqual(index["directory_count"], 1)
            self.assertFalse(checkpoint.exists())

    def test_status_exposes_last_index_duration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            application = Application.__new__(Application)
            application.config = validate_config({})
            application.config["grid_scale"] = 125
            application.repository = IndexRepository(Path(temporary))
            application.cache = UrlCache(0, 0)
            application.refreshing = False
            application.last_refresh_error = ""
            application.repository.save(
                {
                    "images": [],
                    "directories": [],
                    "directory_count": 0,
                    "generated_at": 1,
                    "build_duration_seconds": 12.5,
                    "errors": [],
                }
            )
            self.assertEqual(application.status()["last_build_duration_seconds"], 12.5)


class UrlCacheStalenessTests(unittest.TestCase):
    def test_stale_cache_hits_revalidate_in_background(self) -> None:
        cache = UrlCache(50, 7200)
        cache._entries["/gallery/old.jpg"] = (time.monotonic() - 4000, "https://old.example/a.jpg", "")
        client = mock.MagicMock()
        client.resolve_file.return_value = ("https://new.example/a.jpg", "https://new.example/t.jpg")
        served = cache.resolve("/gallery/old.jpg", client)
        self.assertEqual(served, ("https://old.example/a.jpg", ""))
        for _ in range(50):
            if client.resolve_file.call_count:
                break
            time.sleep(0.02)
        client.resolve_file.assert_called_once_with("/gallery/old.jpg", refresh=True, background=True)
        with cache._lock:
            stamp, url, _thumb = cache._entries["/gallery/old.jpg"]
        self.assertEqual(url, "https://new.example/a.jpg")
        self.assertLess(time.monotonic() - stamp, 60)

    def test_preview_hits_do_not_schedule_background_revalidation(self) -> None:
        cache = UrlCache(50, 7200)
        cache._entries["/gallery/old.jpg"] = (time.monotonic() - 4000, "", "https://old.example/t.jpg")
        client = mock.MagicMock()
        served = cache.resolve_preview("/gallery/old.jpg", client)
        self.assertEqual(served, ("", "https://old.example/t.jpg"))
        time.sleep(0.15)
        client.resolve_preview.assert_not_called()

    def test_revalidation_is_rate_limited(self) -> None:
        cache = UrlCache(50, 7200)
        client = mock.MagicMock()
        client.resolve_file.return_value = ("https://new.example/a.jpg", "")
        for index in range(15):
            cache._entries[f"/gallery/{index}.jpg"] = (time.monotonic() - 4000, f"https://old.example/{index}.jpg", "")
            cache.resolve(f"/gallery/{index}.jpg", client)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and client.resolve_file.call_count < 12:
            time.sleep(0.02)
        time.sleep(0.2)
        self.assertEqual(client.resolve_file.call_count, 12)


class DeviceWalkTests(unittest.TestCase):
    def make_application(self, temporary: str, images: list[dict[str, object]]) -> Application:
        config_path = Path(temporary) / "config.json"
        config = validate_config({})
        config["state_dir"] = temporary
        config_path.write_text(json.dumps(config), encoding="utf-8")
        application = Application(config_path)
        application.repository.save({
            "images": images,
            "directories": ["/gallery"],
            "directory_count": 1,
            "generated_at": 42,
            "errors": [],
        })
        return application

    def test_device_walk_never_repeats_within_a_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            seen: list[str] = []
            info = None
            for _ in range(6):
                batch, info = application.device_images("device-A-aaaa", 5)
                for image in batch:
                    self.assertNotIn(image["path"], seen)
                    seen.append(image["path"])
            self.assertEqual(len(seen), 30)
            self.assertTrue(info and info["id"].startswith("device-"))

    def test_device_progress_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            first_batch, _info = application.device_images("device-B-bbbb", 10)
            application._flush_devices()
            restarted = self.make_application(temporary, images)
            second_batch, _info2 = restarted.device_images("device-B-bbbb", 10)
            first_paths = {image["path"] for image in first_batch}
            for image in second_batch:
                self.assertNotIn(image["path"], first_paths)

    def test_device_walk_honours_folder_filter(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/a/{index}.jpg", "size": index} for index in range(10)]
            images += [{"path": f"/gallery/b/{index}.jpg", "size": index} for index in range(10)]
            application = self.make_application(temporary, images)
            batch, _info = application.device_images("device-C-cccc", 8, folder="/gallery/a")
            for image in batch:
                self.assertTrue(image["path"].startswith("/gallery/a/"))

    def test_device_peek_does_not_mutate_progress(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            _first, info = application.device_images("device-D-dddd", 5)
            cursor_before = info["offset"]
            application.device_images("device-D-dddd", 10, peek=True)
            _again, info_after = application.device_images("device-D-dddd", 5)
            self.assertEqual(info_after["offset"], (cursor_before + 5) % 30)

    def test_new_device_key_inherits_frontier_and_does_not_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            first, _info = application.device_images("device-E-eeee", 5)
            application._flush_devices()
            # 模拟同一物理设备丢失 localStorage 后的新钥匙:必须继承前沿,不得重放开头
            fresh, info = application.device_images("device-F-ffff", 5)
            first_paths = {image["path"] for image in first}
            for image in fresh:
                self.assertNotIn(image["path"], first_paths)
            self.assertTrue(info and info["offset"] >= 5)

    def test_new_device_key_inherits_frontier_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            for _ in range(3):
                application.device_images("device-G-gggg", 5)
            application._flush_devices()
            restarted = self.make_application(temporary, images)
            walked, _info = restarted.device_images("device-H-hhhh", 5)
            state = restarted._device_state("device-H-hhhh")
            self.assertEqual(state["cursor"], 20)
            self.assertEqual(len(state["seen"]), 20)

    def test_new_device_key_inherits_live_in_memory_frontier(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            first, _info = application.device_images("device-J-jjjj", 5)
            # 进度仍在内存(2s debounce 未落盘)时,新钥匙也必须继承前沿
            fresh, _info2 = application.device_images("device-K-kkkk", 5)
            first_paths = {image["path"] for image in first}
            for image in fresh:
                self.assertNotIn(image["path"], first_paths)

    def test_truly_new_deployment_starts_at_zero(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            _first, info = application.device_images("device-I-iiii", 5)
            self.assertEqual(info["offset"], 5)

    def test_keys_share_one_seen_pool_within_a_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            application = self.make_application(temporary, images)
            # 两个钥匙在任一请求前都已载入内存:共享同一进度池,不得互相重放
            application._device_state("device-P-pppp")
            application._device_state("device-Q-qqqq")
            first, _info = application.device_images("device-P-pppp", 5)
            second, _info2 = application.device_images("device-Q-qqqq", 5)
            first_paths = {image["path"] for image in first}
            second_paths = {image["path"] for image in second}
            self.assertFalse(first_paths & second_paths)

    def test_old_key_resume_skips_everything_seen_by_others(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(30)]
            first_generation = self.make_application(temporary, images)
            old_batch, _info = first_generation.device_images("device-old-1111", 3)
            first_generation._flush_devices()
            # 旧钥匙落后于全局前沿时,新会话推进了更多图片
            second_generation = self.make_application(temporary, images)
            main_batch, _info2 = second_generation.device_images("device-main-2222", 10)
            second_generation._flush_devices()
            # 旧钥匙恢复浏览:必须跳过其他钥匙已经展示过的全部图片
            third_generation = self.make_application(temporary, images)
            resumed, _info3 = third_generation.device_images("device-old-1111", 5)
            seen_before = {image["path"] for image in old_batch} | {image["path"] for image in main_batch}
            for image in resumed:
                self.assertNotIn(image["path"], seen_before)


class SharedImageChainTests(unittest.TestCase):
    def test_same_offset_is_shared(self) -> None:
        chain = SharedImageChain(length=5, ttl_seconds=60)
        first, info = chain.slice(8, 42, 3, offset=0)
        second, same = chain.slice(8, 42, 3, chain_id=info["id"], offset=0)
        self.assertEqual(first, second)
        self.assertEqual(info["id"], same["id"])
        self.assertEqual(same["offset"], 3)
        self.assertEqual(same["remaining"], 2)
        self.assertEqual(len(set(first)), 3)

    def test_peek_slice_does_not_advance_high_water(self) -> None:
        chain = SharedImageChain(length=8, ttl_seconds=60)
        _first, info = chain.slice(12, 5, 4, offset=0)
        self.assertEqual(chain.status()["offset"], 4)
        peeked, peek_info = chain.slice(12, 5, 4, chain_id=info["id"], offset=4, advance=False)
        self.assertEqual(peek_info["offset"], 8)
        self.assertEqual(chain.status()["offset"], 4)
        continued, _continued_info = chain.slice(12, 5, 4, chain_id=info["id"], offset=4)
        self.assertEqual(continued, peeked)
        self.assertEqual(chain.status()["offset"], 8)

    def test_visitors_paginate_independently(self) -> None:
        chain = SharedImageChain(length=6, ttl_seconds=60)
        start, info = chain.slice(10, 7, 2, offset=0)
        later, later_info = chain.slice(10, 7, 2, chain_id=info["id"], offset=2)
        restart, restart_info = chain.slice(10, 7, 2, chain_id=info["id"], offset=0)
        self.assertEqual(start, restart)
        self.assertNotEqual(start, later)
        self.assertEqual(later_info["offset"], 4)
        self.assertEqual(restart_info["id"], info["id"])

    def test_exhausted_chain_rotates_but_previous_stays_readable(self) -> None:
        chain = SharedImageChain(length=4, ttl_seconds=60)
        first, info = chain.slice(12, 3, 4, offset=0)
        self.assertEqual(info["remaining"], 0)
        next_chain, rotated = chain.slice(12, 3, 2, chain_id=info["id"], offset=4)
        self.assertTrue(rotated["rotated"])
        self.assertNotEqual(rotated["id"], info["id"])
        continued, previous = chain.slice(12, 3, 2, chain_id=info["id"], offset=2)
        self.assertEqual(previous["id"], info["id"])
        self.assertEqual(continued, first[2:4])
        new_visitor, current = chain.slice(12, 3, 2)
        self.assertEqual(current["id"], rotated["id"])
        self.assertEqual(new_visitor, next_chain)

    def test_ttl_expiry_starts_a_new_chain(self) -> None:
        chain = SharedImageChain(length=4, ttl_seconds=1)
        _first, info = chain.slice(8, 1, 2, offset=0)
        chain._current["expires_at"] = time.monotonic() - 1
        _later, rotated = chain.slice(8, 1, 2)
        self.assertTrue(rotated["rotated"])
        self.assertNotEqual(rotated["id"], info["id"])

    def test_wall_clock_window_rotates_together(self) -> None:
        chain = SharedImageChain(length=4, ttl_seconds=7200)
        with mock.patch.object(chain, "_window_id", return_value=10):
            with mock.patch.object(chain, "_seconds_until_window_end", return_value=7200):
                _first, info = chain.slice(8, 1, 2, offset=0)
        with mock.patch.object(chain, "_window_id", return_value=11):
            with mock.patch.object(chain, "_seconds_until_window_end", return_value=7200):
                _later, rotated = chain.slice(8, 1, 2)
        self.assertTrue(rotated["rotated"])
        self.assertNotEqual(rotated["id"], info["id"])
        self.assertIn("-11-", rotated["id"])

    def test_unfiltered_requests_share_the_same_chain(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config.json"
            config = validate_config({})
            config["state_dir"] = temporary
            config_path.write_text(json.dumps(config), encoding="utf-8")
            application = Application(config_path)
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(8)]
            application.repository.save(
                {
                    "images": images,
                    "directories": ["/gallery"],
                    "directory_count": 1,
                    "generated_at": 99,
                    "errors": [],
                }
            )
            first, info = application.choose_images(3, None, None, None, offset=0, use_shared_chain=True)
            second, _same = application.choose_images(3, None, None, None, offset=0, chain_id=info["id"], use_shared_chain=True)
            next_batch, _next = application.choose_images(3, None, None, None, offset=3, chain_id=info["id"], use_shared_chain=True)
            self.assertEqual([image["path"] for image in first], [image["path"] for image in second])
            self.assertEqual(len({image["path"] for image in first + next_batch}), 6)
            with mock.patch("openlist_image_api.random.sample", side_effect=lambda pool, count: pool[:count]) as sample:
                independent, chain_info = application.choose_images(2, None, None, None)
            self.assertIsNone(chain_info)
            self.assertEqual([image["path"] for image in independent], ["/gallery/0.jpg", "/gallery/1.jpg"])
            sample.assert_called_once()
            application.url_executor.shutdown(wait=True)

    def test_filtered_requests_stay_independent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config.json"
            config = validate_config({})
            config["state_dir"] = temporary
            config_path.write_text(json.dumps(config), encoding="utf-8")
            application = Application(config_path)
            images = [{"path": f"/gallery/{index}.jpg", "size": index} for index in range(6)]
            application.repository.save(
                {
                    "images": images,
                    "directories": ["/gallery"],
                    "directory_count": 1,
                    "generated_at": 7,
                    "errors": [],
                }
            )
            with mock.patch("openlist_image_api.random.sample", side_effect=lambda pool, count: pool[:count]) as sample:
                selected, chain_info = application.choose_images(2, "/gallery", None, None, use_shared_chain=True)
            self.assertIsNone(chain_info)
            self.assertEqual([image["path"] for image in selected], ["/gallery/0.jpg", "/gallery/1.jpg"])
            sample.assert_called_once()
            application.url_executor.shutdown(wait=True)




class ClientIpResolutionTests(unittest.TestCase):
    def test_untrusted_peer_cannot_spoof_forwarded_headers(self) -> None:
        from openlist_image_api import resolve_client_ip
        config = validate_config({})
        headers = {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "5.6.7.8"}
        self.assertEqual(resolve_client_ip("9.9.9.9", headers, config), "9.9.9.9")

    def test_trusted_proxy_honours_forwarding_headers(self) -> None:
        from openlist_image_api import resolve_client_ip
        config = validate_config({"trusted_proxies": ["162.251.92.20"]})
        self.assertEqual(resolve_client_ip("162.251.92.20", {"CF-Connecting-IP": "1.2.3.4"}, config), "1.2.3.4")
        self.assertEqual(
            resolve_client_ip("162.251.92.20", {"X-Forwarded-For": "10.0.0.1, 1.2.3.4"}, config),
            "1.2.3.4",
        )

    def test_trusted_proxy_cidr_and_invalid_headers(self) -> None:
        from openlist_image_api import resolve_client_ip
        config = validate_config({"trusted_proxies": ["162.251.92.0/24"]})
        self.assertEqual(resolve_client_ip("162.251.92.20", {"X-Real-IP": "203.0.113.7"}, config), "203.0.113.7")
        self.assertEqual(resolve_client_ip("162.251.92.20", {"CF-Connecting-IP": "not-an-ip"}, config), "162.251.92.20")


class RateLimiterTests(unittest.TestCase):
    def test_failure_limiter_blocks_after_limit_and_resets(self) -> None:
        from openlist_image_api import FailureLimiter
        limiter = FailureLimiter(2, 60)
        limiter.record_failure("1.1.1.1")
        limiter.record_failure("1.1.1.1")
        self.assertGreater(limiter.retry_after("1.1.1.1"), 0)
        self.assertEqual(limiter.retry_after("2.2.2.2"), 0)
        limiter.reset("1.1.1.1")
        self.assertEqual(limiter.retry_after("1.1.1.1"), 0)

    def test_sliding_window_limiter(self) -> None:
        from openlist_image_api import SlidingWindowLimiter
        limiter = SlidingWindowLimiter(3, 60)
        for _ in range(3):
            self.assertEqual(limiter.check("1.1.1.1"), 0)
        self.assertGreater(limiter.check("1.1.1.1"), 0)
        self.assertEqual(limiter.check("2.2.2.2"), 0)


if __name__ == "__main__":
    unittest.main()
