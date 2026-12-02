from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from downloader import DownloadManager, HashMismatch, RemoteRateLimited, inspect_route, sanitize_name, website_segment_size
from integrity import verify_folder


FIXTURE = bytes((index * 31 + 17) % 251 for index in range(2_400_123))


class RangeHandler(BaseHTTPRequestHandler):
    ranges: list[str] = []

    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(FIXTURE)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        raw = self.headers.get("Range") or ""
        type(self).ranges.append(raw)
        if raw.startswith("bytes="):
            start_text, end_text = raw[6:].split("-", 1)
            start = int(start_text)
            end = int(end_text) if end_text else len(FIXTURE) - 1
            end = min(end, len(FIXTURE) - 1)
            body = FIXTURE[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(FIXTURE)}")
        else:
            body = FIXTURE
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(body)


class LocalManager(DownloadManager):
    def _verify_remote_hash(self, _base: str, _file_id: int, _digest: str) -> None:
        return


class DownloaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        RangeHandler.ranges = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/fixture.bin"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_segment_strategy_matches_site_shape(self):
        self.assertEqual(website_segment_size(100), 100)
        self.assertGreaterEqual(website_segment_size(3 * 1024 * 1024), 512 * 1024)
        self.assertEqual(website_segment_size(600 * 1024 * 1024), 500 * 1024 * 1024)
        self.assertEqual(website_segment_size(2 * 1024 * 1024 * 1024), 1000 * 1024 * 1024)

    def test_windows_name_sanitizing(self):
        value = sanitize_name('CON: bad/name?.bin. ')
        self.assertNotIn(":", value)
        self.assertNotIn("/", value)
        self.assertFalse(value.endswith((" ", ".")))

    def test_hash_verification_progress_is_exposed(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manager = LocalManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            path = root / "fixture.bin"
            path.write_bytes(FIXTURE)
            task = {"id": "verifytest", "apiBase": "http://127.0.0.1"}
            file = {"id": 1, "name": path.name, "size": len(FIXTURE), "status": "downloading"}
            manager.tasks[task["id"]] = {**task, "state": "downloading", "files": [file]}

            manager._verify_file(task, file, path)

            public_file = manager.list_tasks()["tasks"][0]["files"][0]
            self.assertEqual(public_file["status"], "remote_verifying")
            self.assertEqual(public_file["verifyPhase"], "remote")
            self.assertEqual(public_file["verifyBytesRead"], len(FIXTURE))
            self.assertEqual(public_file["verifyBytesTotal"], len(FIXTURE))

    def test_resume_range_and_byte_identity(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manager = LocalManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            task_id = "localtest"
            stage = root / ".rj-library-downloading" / task_id / "payload"
            stage.mkdir(parents=True)
            partial_size = 321_987
            (stage / "fixture.bin.part").write_bytes(FIXTURE[:partial_size])
            now = time.time()
            manager.tasks[task_id] = {
                "id": task_id,
                "rj": "RJ000001",
                "title": "Local deterministic fixture",
                "apiBase": "http://127.0.0.1",
                "state": "paused",
                "error": "",
                "createdAt": now,
                "updatedAt": now,
                "finishedAt": 0,
                "stage": str(stage),
                "target": str(root / "RJ000001"),
                "speed": 0,
                "files": [{
                    "id": 1,
                    "key": "1:fixture.bin",
                    "name": "fixture.bin",
                    "path": [],
                    "url": self.url,
                    "size": len(FIXTURE),
                    "ext": "bin",
                    "status": "pending",
                    "downloaded": partial_size,
                    "error": "",
                    "xxh3": "",
                }],
            }
            manager.save(force=True)
            manager.resume(task_id)
            deadline = time.time() + 20
            while time.time() < deadline:
                public = manager.list_tasks()["tasks"][0]
                if public["state"] in ("finished", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            self.assertEqual(public["state"], "finished", json.dumps(public, ensure_ascii=False))
            downloaded = (root / "RJ000001" / "fixture.bin").read_bytes()
            self.assertEqual(downloaded, FIXTURE)
            self.assertTrue(any(value.startswith(f"bytes={partial_size}-") for value in RangeHandler.ranges))

    def test_cancel_removes_partial_stage_and_record(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            state_path = root / "downloads.json"
            manager = LocalManager(
                state_path,
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            task_id = "canceltest"
            task_dir = root / ".rj-library-downloading" / task_id
            stage = task_dir / "payload"
            stage.mkdir(parents=True)
            (stage / "fixture.bin.part").write_bytes(FIXTURE[:1024])
            completed = root / "RJ000002" / "already-finished.bin"
            completed.parent.mkdir()
            completed.write_bytes(b"keep")
            manager.tasks[task_id] = {
                "id": task_id,
                "rj": "RJ000001",
                "title": "Cancel fixture",
                "state": "paused",
                "stage": str(stage),
                "target": str(root / "RJ000001"),
                "createdAt": time.time(),
                "files": [],
            }
            manager.save(force=True)

            result = manager.control(task_id, "cancel")

            self.assertTrue(result["removed"])
            self.assertEqual(manager.list_tasks()["tasks"], [])
            self.assertFalse(task_dir.exists())
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["tasks"], [])
            self.assertEqual(completed.read_bytes(), b"keep")

    def test_task_list_pagination_keeps_global_stats(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manager = LocalManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            states = ["finished", "paused", "failed"]
            for index in range(30):
                manager.tasks[f"task{index}"] = {
                    "id": f"task{index}",
                    "rj": f"RJ{index:08d}",
                    "state": states[index % len(states)],
                    "files": [],
                    "createdAt": index,
                }

            full = manager.list_tasks()
            first = manager.list_tasks(1, 24)
            second = manager.list_tasks(2, 24)
            clamped = manager.list_tasks(99, 24)

            self.assertEqual(len(full["tasks"]), 30)
            self.assertEqual(full["stats"], {
                "total": 30,
                "running": 0,
                "paused": 10,
                "completed": 10,
                "failed": 10,
                "speed": 0,
            })

            self.assertEqual(first["pagination"], {
                "page": 1,
                "pageSize": 24,
                "pages": 2,
                "total": 30,
            })
            self.assertEqual(len(first["tasks"]), 24)
            self.assertEqual(first["tasks"][0]["id"], "task29")
            self.assertEqual(len(second["tasks"]), 6)
            self.assertEqual(second["tasks"][-1]["id"], "task0")
            self.assertEqual(second["stats"], full["stats"])
            self.assertEqual(clamped["pagination"]["page"], 2)
            self.assertEqual(len(clamped["tasks"]), 6)

    def test_startup_discards_legacy_cancelled_task(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            state_path = root / "downloads.json"
            task_id = "oldcancel"
            task_dir = root / ".rj-library-downloading" / task_id
            stage = task_dir / "payload"
            stage.mkdir(parents=True)
            (stage / "fixture.bin.part").write_bytes(b"partial")
            state_path.write_text(json.dumps({"version": 1, "tasks": [{
                "id": task_id,
                "state": "cancelled",
                "stage": str(stage),
            }]}), encoding="utf-8")

            manager = LocalManager(
                state_path,
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )

            self.assertEqual(manager.list_tasks()["tasks"], [])
            self.assertFalse(task_dir.exists())
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["tasks"], [])

    def test_ready_files_verify_without_waiting_for_occupied_download_slots(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            started_downloads: list[str] = []
            both_slots_busy = threading.Event()
            release_downloads = threading.Event()
            verified_order: list[int] = []
            verify_lock = threading.Lock()
            max_verify_concurrent = 0
            active_verify = 0

            class SlotBusyManager(DownloadManager):
                def _stream_ranges(self, task_id, file, part, remote_size, control):
                    with verify_lock:
                        started_downloads.append(file["key"])
                        if len(started_downloads) == 2:
                            both_slots_busy.set()
                    if not release_downloads.wait(8):
                        raise RuntimeError("Downloads not released")
                    part.write_bytes(b"data")

                def _verify_remote_hash(self, _base, file_id, _digest):
                    nonlocal max_verify_concurrent, active_verify
                    with verify_lock:
                        active_verify += 1
                        max_verify_concurrent = max(max_verify_concurrent, active_verify)
                        verified_order.append(file_id)
                    time.sleep(0.02)
                    with verify_lock:
                        active_verify -= 1

            manager = SlotBusyManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            now = time.time()
            dl_stage = root / ".rj-library-downloading" / "dl_task" / "payload"
            manager.tasks["dl_task"] = {
                "id": "dl_task", "rj": "RJ100001", "title": "Blocking", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now - 10, "updatedAt": now, "finishedAt": 0,
                "stage": str(dl_stage), "target": str(root / "RJ100001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:a.bin", "name": "a.bin", "path": [], "url": "http://x/a", "size": 4, "status": "pending", "downloaded": 0, "error": "", "xxh3": ""},
                    {"id": 2, "key": "2:b.bin", "name": "b.bin", "path": [], "url": "http://x/b", "size": 4, "status": "pending", "downloaded": 0, "error": "", "xxh3": ""},
                ],
            }
            ready_stage = root / ".rj-library-downloading" / "ready_task" / "payload"
            ready_stage.mkdir(parents=True)
            (ready_stage / "10.bin.part").write_bytes(b"ready1")
            (ready_stage / "11.bin.part").write_bytes(b"ready2")
            manager.tasks["ready_task"] = {
                "id": "ready_task", "rj": "RJ100002", "title": "Ready repair", "apiBase": "http://127.0.0.1",
                "repair": True, "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(ready_stage), "target": str(root / "RJ100002"), "speed": 0,
                "files": [
                    {"id": 10, "key": "10:c.bin", "name": "c.bin", "path": [], "url": "http://x/c", "size": 6, "stageName": "10.bin", "destination": ["c.bin"], "original": None, "status": "pending", "downloaded": 6, "error": "", "xxh3": ""},
                    {"id": 11, "key": "11:d.bin", "name": "d.bin", "path": [], "url": "http://x/d", "size": 6, "stageName": "11.bin", "destination": ["d.bin"], "original": None, "status": "pending", "downloaded": 6, "error": "", "xxh3": ""},
                ],
            }
            (root / "RJ100002").mkdir()
            try:
                manager.resume("dl_task")
                self.assertTrue(both_slots_busy.wait(4))
                manager.resume("ready_task")

                deadline = time.time() + 6
                while time.time() < deadline:
                    ready_public = next(t for t in manager.list_tasks()["tasks"] if t["id"] == "ready_task")
                    if ready_public["state"] == "finished":
                        break
                    time.sleep(0.02)
                self.assertEqual(ready_public["state"], "finished")
                self.assertEqual(set(verified_order), {10, 11})
                self.assertLessEqual(max_verify_concurrent, 1)
                self.assertEqual((root / "RJ100002" / "c.bin").read_bytes(), b"ready1")
                self.assertEqual((root / "RJ100002" / "d.bin").read_bytes(), b"ready2")
            finally:
                release_downloads.set()
                for worker in list(manager.threads.values()):
                    worker.join(timeout=4)

    def test_download_priority_repair_first_and_fifo_among_normal(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            started: list[int] = []
            started_lock = threading.Lock()
            first_two_entered = threading.Event()
            all_queued_started = threading.Event()
            gate1 = threading.Event()
            gate2 = threading.Event()

            class PriorityManager(LocalManager):
                def _stream_ranges(self, task_id, file, part, remote_size, control):
                    with started_lock:
                        started.append(file["id"])
                        if len(started) == 2:
                            first_two_entered.set()
                        if len(started) == 5:
                            all_queued_started.set()
                    if file["id"] == 1:
                        if not gate1.wait(8):
                            raise RuntimeError("Gate1 timeout")
                    elif file["id"] == 2:
                        if not gate2.wait(8):
                            raise RuntimeError("Gate2 timeout")
                    part.write_bytes(b"ok")

            manager = PriorityManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            now = time.time()
            manager.tasks["norm_old"] = {
                "id": "norm_old", "rj": "RJ200001", "title": "Old", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now - 20, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "norm_old" / "payload"),
                "target": str(root / "RJ200001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:f1", "name": "f1", "path": [], "url": "http://x/1", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                    {"id": 2, "key": "2:f2", "name": "f2", "path": [], "url": "http://x/2", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                    {"id": 3, "key": "3:f3", "name": "f3", "path": [], "url": "http://x/3", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                ],
            }
            manager.tasks["norm_new"] = {
                "id": "norm_new", "rj": "RJ200002", "title": "New", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now - 10, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "norm_new" / "payload"),
                "target": str(root / "RJ200002"), "speed": 0,
                "files": [
                    {"id": 4, "key": "4:f4", "name": "f4", "path": [], "url": "http://x/4", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                ],
            }
            (root / "RJ200003").mkdir()
            manager.tasks["repair_new"] = {
                "id": "repair_new", "rj": "RJ200003", "title": "Repair", "apiBase": "http://127.0.0.1",
                "repair": True, "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "repair_new" / "payload"),
                "target": str(root / "RJ200003"), "speed": 0,
                "files": [
                    {"id": 5, "key": "5:f5", "name": "f5", "path": [], "url": "http://x/5", "size": 2, "stageName": "0.bin", "destination": ["f5"], "original": None, "status": "pending", "downloaded": 0, "error": ""},
                ],
            }
            try:
                manager.resume("norm_old")
                self.assertTrue(first_two_entered.wait(4))
                manager.resume("norm_new")
                manager.resume("repair_new")
                deadline = time.time() + 4
                while time.time() < deadline:
                    with manager.lock:
                        if len(manager._download_queue) >= 3:
                            break
                    time.sleep(0.01)
                gate1.set()
                self.assertTrue(all_queued_started.wait(4))
                gate2.set()
                for worker in list(manager.threads.values()):
                    worker.join(timeout=6)
                self.assertEqual(set(started[:2]), {1, 2})
                self.assertEqual(started[2:], [5, 3, 4])  # repair > older normal > newer normal
            finally:
                gate1.set()
                gate2.set()
                for worker in list(manager.threads.values()):
                    worker.join(timeout=4)

    def test_normal_download_verifies_part_before_replace_and_can_retry_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            fail_first = True

            class FlakyHashManager(DownloadManager):
                def _stream_ranges(self, task_id, file, part, remote_size, control):
                    part.write_bytes(b"abcd")

                def _verify_remote_hash(self, _base, _file_id, _digest):
                    nonlocal fail_first
                    if fail_first:
                        fail_first = False
                        raise HashMismatch("XXH3-128 校验失败，文件可能已损坏")

            manager = FlakyHashManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            stage = root / ".rj-library-downloading" / "t1" / "payload"
            now = time.time()
            manager.tasks["t1"] = {
                "id": "t1", "rj": "RJ300001", "title": "Normal", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(stage), "target": str(root / "RJ300001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:track.wav", "name": "track.wav", "path": [], "url": "http://x/1", "size": 4, "status": "pending", "downloaded": 0, "error": "", "xxh3": ""},
                ],
            }
            manager.resume("t1")
            manager.threads["t1"].join(timeout=5)
            failed = manager.list_tasks()["tasks"][0]
            self.assertEqual(failed["state"], "failed")
            self.assertFalse((stage / "track.wav").exists())
            self.assertFalse((stage / "track.wav.part").exists())
            self.assertEqual(failed["files"][0]["downloaded"], 0)

            manager.retry("t1")
            manager.threads["t1"].join(timeout=5)
            done = manager.list_tasks()["tasks"][0]
            self.assertEqual(done["state"], "finished")
            self.assertEqual((root / "RJ300001" / "track.wav").read_bytes(), b"abcd")

    def test_429_rate_limit_auto_pauses_with_reason_and_resumes_to_verify(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            rate_limited_once = True
            stream_calls = 0

            class RateLimitManager(DownloadManager):
                def _stream_ranges(self, task_id, file, part, remote_size, control):
                    nonlocal stream_calls
                    stream_calls += 1
                    part.write_bytes(b"good")

                def _verify_remote_hash(self, _base, _file_id, _digest):
                    nonlocal rate_limited_once
                    if rate_limited_once:
                        rate_limited_once = False
                        raise RemoteRateLimited("云端校验请求过于频繁，请稍后再试（HTTP 429）")

            manager = RateLimitManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            stage = root / ".rj-library-downloading" / "t429" / "payload"
            now = time.time()
            manager.tasks["t429"] = {
                "id": "t429", "rj": "RJ400001", "title": "429 Test", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(stage), "target": str(root / "RJ400001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:a.bin", "name": "a.bin", "path": [], "url": "http://x/a", "size": 4, "status": "pending", "downloaded": 0, "error": "", "xxh3": ""},
                ],
            }
            manager.resume("t429")
            manager.threads["t429"].join(timeout=5)

            paused = manager.list_tasks()["tasks"][0]
            self.assertEqual(paused["state"], "paused")
            self.assertIn("429", paused["error"])
            self.assertEqual(paused["files"][0]["status"], "verify_queued")
            self.assertEqual(paused["files"][0]["verifyPhase"], "remote")
            self.assertEqual(paused["files"][0]["downloaded"], 4)
            self.assertEqual(stream_calls, 1)

            manager.resume("t429")
            manager.threads["t429"].join(timeout=5)
            finished = manager.list_tasks()["tasks"][0]
            self.assertEqual(finished["state"], "finished")
            self.assertEqual(finished["error"], "")
            self.assertEqual(stream_calls, 1)  # did not re-download on resume
            self.assertEqual((root / "RJ400001" / "a.bin").read_bytes(), b"good")

    def test_download_and_verify_use_separate_openers(self):
        from unittest.mock import patch
        import server

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            api_calls = 0
            dl_calls = 0

            class TagOpener:
                def __init__(self, kind):
                    self.kind = kind

                def open(self, req, timeout=30):
                    nonlocal api_calls, dl_calls
                    if self.kind == "api":
                        api_calls += 1
                    else:
                        dl_calls += 1

                    class FakeResp:
                        status = 200

                        def __init__(self, url, kind):
                            self.url = url
                            self.kind = kind
                            self._sent = False

                        def getcode(self):
                            return 200

                        def read(self, _n=-1):
                            if self._sent:
                                return b""
                            self._sent = True
                            if "/api/auth/me" in self.url:
                                return b'{"token":"tok"}'
                            if "/api/media/verify-workfile-hash" in self.url:
                                return b'{"result":true}'
                            return b"abcd"

                        def close(self):
                            pass

                        def __enter__(self):
                            return self

                        def __exit__(self, *_a):
                            return False

                    return FakeResp(req.full_url, self.kind)

            manager = DownloadManager(
                root / "downloads.json",
                lambda: str(root),
                lambda: TagOpener("api"),
                lambda *_args: None,
                download_opener_factory=lambda: TagOpener("download"),
            )
            now = time.time()
            manager.tasks["sep"] = {
                "id": "sep", "rj": "RJ500001", "title": "Sep", "apiBase": "https://api.asmr-300.com",
                "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "sep" / "payload"),
                "target": str(root / "RJ500001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:a.bin", "name": "a.bin", "path": [], "url": "https://cdn.example/a.bin", "size": 4, "status": "pending", "downloaded": 0, "error": ""},
                ],
            }
            manager.resume("sep")
            manager.threads["sep"].join(timeout=5)
            self.assertEqual(manager.list_tasks()["tasks"][0]["state"], "finished")
            self.assertEqual(dl_calls, 1)     # file download used download_opener_factory
            self.assertEqual(api_calls, 2)    # auth + remote verify used opener_factory

            with patch.object(server, "config", {
                "proxy": "manual",
                "proxy_url": "http://127.0.0.1:7890",
                "download_proxy": "none",
                "download_proxy_url": "",
            }, create=True):
                api_opener = server.make_opener("api")
                dl_opener = server.make_opener("download")
                api_proxy = next(h for h in api_opener.handlers if isinstance(h, urllib.request.ProxyHandler))
                dl_proxies = [h for h in dl_opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
                self.assertEqual(api_proxy.proxies, {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
                self.assertEqual(dl_proxies, [])

    def test_inspect_route_distinguishes_proxy_tun_and_direct(self):
        from unittest.mock import patch
        import socket

        proxy_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": "http://127.0.0.1:6268", "https": "http://127.0.0.1:6268"})
        )
        proxy_info = inspect_route("https://api.asmr-300.com/api/auth/me", proxy_opener)
        self.assertEqual(proxy_info["mode"], "proxy")
        self.assertIn("127.0.0.1:6268", proxy_info["summary"])

        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with (
            patch("downloader.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.10", 443))]),
            patch("downloader.socket.socket") as mock_sock,
        ):
            mock_sock.return_value.__enter__.return_value.getsockname.return_value = ("198.18.0.1", 55555)
            tun_info = inspect_route("https://raw.kiko-play-niptan.one/a.mp3", direct_opener)
            self.assertEqual(tun_info["mode"], "tun")
            self.assertTrue(tun_info["fakeIp"])
            self.assertIn("198.18.0.10", tun_info["summary"])
            self.assertIn("198.18.0.1", tun_info["summary"])

        with (
            patch("downloader.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.21.10.20", 443))]),
            patch("downloader.socket.socket") as mock_sock,
        ):
            mock_sock.return_value.__enter__.return_value.getsockname.return_value = ("192.168.1.50", 55556)
            direct_info = inspect_route("https://raw.kiko-play-niptan.one/a.mp3", direct_opener)
            self.assertEqual(direct_info["mode"], "direct")
            self.assertFalse(direct_info["fakeIp"])
            self.assertIn("104.21.10.20", direct_info["summary"])
            self.assertIn("192.168.1.50", direct_info["summary"])

    def test_download_concurrency_scales_workers_dynamically(self):
        from downloader import clamp_download_concurrency

        self.assertEqual(clamp_download_concurrency("bad"), 2)
        self.assertEqual(clamp_download_concurrency(0), 1)
        self.assertEqual(clamp_download_concurrency(99), 99)
        self.assertEqual(clamp_download_concurrency(200), 99)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            concurrency = 2
            lock = threading.Lock()
            active = 0
            max_active = 0
            four_concurrent = threading.Event()
            release = threading.Event()

            class ConcurrentManager(DownloadManager):
                def _stream_ranges(self, _task_id, _file, part, _remote_size, _control):
                    nonlocal active, max_active
                    with lock:
                        active += 1
                        max_active = max(max_active, active)
                        if active >= 4:
                            four_concurrent.set()
                    try:
                        if not release.wait(5):
                            raise RuntimeError("release timeout")
                        part.write_bytes(b"abcd")
                    finally:
                        with lock:
                            active -= 1

                def check_remote_hash(self, _base, _file_id, _digest):
                    return True

            manager = ConcurrentManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_: None,
                download_concurrency_getter=lambda: concurrency,
            )
            now = time.time()
            manager.tasks["scale"] = {
                "id": "scale", "rj": "RJ500002", "title": "Scale", "apiBase": "https://api.asmr-300.com",
                "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "scale" / "payload"),
                "target": str(root / "RJ500002"), "speed": 0,
                "files": [
                    {
                        "id": idx, "key": f"{idx}:f{idx}.bin", "name": f"f{idx}.bin", "path": [],
                        "url": f"https://cdn.example/f{idx}.bin", "size": 4, "status": "pending", "downloaded": 0, "error": "",
                    }
                    for idx in range(1, 5)
                ],
            }
            try:
                manager.resume("scale")
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and max_active < 2:
                    time.sleep(0.01)
                self.assertEqual(max_active, 2)

                concurrency = 4
                manager.notify_concurrency_change()
                self.assertTrue(four_concurrent.wait(3))
                self.assertEqual(max_active, 4)
            finally:
                release.set()
                manager.threads["scale"].join(timeout=5)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and manager.list_tasks()["tasks"][0]["state"] != "finished":
                    time.sleep(0.02)
            self.assertEqual(manager.list_tasks()["tasks"][0]["state"], "finished")

    def test_remaining_concurrency_slots_spill_over_to_next_task(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            lock = threading.Lock()
            active_files: set[int] = set()
            five_concurrent = threading.Event()
            release = threading.Event()

            class SpilloverManager(LocalManager):
                def _stream_ranges(self, _task_id, file, part, _remote_size, _control):
                    with lock:
                        active_files.add(file["id"])
                        if len(active_files) == 5:
                            five_concurrent.set()
                    try:
                        if not release.wait(5):
                            raise RuntimeError("release timeout")
                        part.write_bytes(b"ok")
                    finally:
                        with lock:
                            active_files.discard(file["id"])

            manager = SpilloverManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
                download_concurrency_getter=lambda: 5,
            )
            now = time.time()
            manager.tasks["task_a"] = {
                "id": "task_a", "rj": "RJ600001", "title": "A", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now - 10, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "task_a" / "payload"),
                "target": str(root / "RJ600001"), "speed": 0,
                "files": [
                    {"id": 1, "key": "1:a1", "name": "a1", "path": [], "url": "http://x/1", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                    {"id": 2, "key": "2:a2", "name": "a2", "path": [], "url": "http://x/2", "size": 2, "status": "pending", "downloaded": 0, "error": ""},
                ],
            }
            manager.tasks["task_b"] = {
                "id": "task_b", "rj": "RJ600002", "title": "B", "apiBase": "http://127.0.0.1",
                "state": "paused", "error": "", "createdAt": now, "updatedAt": now, "finishedAt": 0,
                "stage": str(root / ".rj-library-downloading" / "task_b" / "payload"),
                "target": str(root / "RJ600002"), "speed": 0,
                "files": [
                    {"id": idx, "key": f"{idx}:b{idx}", "name": f"b{idx}", "path": [], "url": f"http://x/{idx}", "size": 2, "status": "pending", "downloaded": 0, "error": ""}
                    for idx in range(3, 7)
                ],
            }
            try:
                manager.resume("task_a")
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and len(active_files) < 2:
                    time.sleep(0.01)
                self.assertEqual(active_files, {1, 2})

                manager.resume("task_b")
                self.assertTrue(five_concurrent.wait(3))
                with lock:
                    # Task A's 2 files + first 3 files of Task B occupy all 5 channels simultaneously.
                    self.assertEqual(active_files, {1, 2, 3, 4, 5})
            finally:
                release.set()
                for worker in list(manager.threads.values()):
                    worker.join(timeout=5)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and any(t["state"] != "finished" for t in manager.list_tasks()["tasks"]):
                    time.sleep(0.02)
            self.assertEqual([t["state"] for t in manager.list_tasks()["tasks"]], ["finished", "finished"])

    def test_single_file_multi_segment_parallel_download_and_resume(self):
        from downloader import clamp_file_concurrency, effective_file_segments, build_file_segments

        self.assertEqual(clamp_file_concurrency("bad"), 1)
        self.assertEqual(clamp_file_concurrency(0), 1)
        self.assertEqual(clamp_file_concurrency(99), 99)
        self.assertEqual(clamp_file_concurrency(200), 99)
        self.assertEqual(effective_file_segments(len(FIXTURE), 4), 4)
        self.assertEqual(effective_file_segments(1024, 4), 1)
        built = build_file_segments(len(FIXTURE), 4)
        self.assertEqual(len(built), 4)
        self.assertEqual(sum(s["end"] - s["start"] + 1 for s in built), len(FIXTURE))

        active_lock = threading.Lock()
        active_segs = 0
        max_active_segs = 0
        four_segs_barrier = threading.Barrier(4, timeout=5)

        class SegmentedRangeHandler(RangeHandler):
            def do_GET(self):
                nonlocal active_segs, max_active_segs
                with active_lock:
                    active_segs += 1
                    max_active_segs = max(max_active_segs, active_segs)
                try:
                    if self.path.endswith("/barrier.bin"):
                        four_segs_barrier.wait()
                    super().do_GET()
                finally:
                    with active_lock:
                        active_segs -= 1

        server = ThreadingHTTPServer(("127.0.0.1", 0), SegmentedRangeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                manager = LocalManager(
                    root / "downloads.json",
                    lambda: str(root),
                    urllib.request.build_opener,
                    lambda *_args: None,
                    download_concurrency_getter=lambda: 4,
                    file_concurrency_getter=lambda: 4,
                )
                now = time.time()
                stage = root / ".rj-library-downloading" / "segtest" / "payload"
                manager.tasks["segtest"] = {
                    "id": "segtest",
                    "rj": "RJ700001",
                    "title": "Segmented",
                    "apiBase": "http://127.0.0.1",
                    "state": "paused",
                    "error": "",
                    "createdAt": now,
                    "updatedAt": now,
                    "finishedAt": 0,
                    "stage": str(stage),
                    "target": str(root / "RJ700001"),
                    "speed": 0,
                    "files": [{
                        "id": 1,
                        "key": "1:barrier.bin",
                        "name": "barrier.bin",
                        "path": [],
                        "url": f"http://127.0.0.1:{server.server_port}/barrier.bin",
                        "size": len(FIXTURE),
                        "ext": "bin",
                        "status": "pending",
                        "downloaded": 0,
                        "error": "",
                        "xxh3": "",
                    }],
                }
                manager.resume("segtest")
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    public = manager.list_tasks()["tasks"][0]
                    if public["state"] in ("finished", "failed", "cancelled"):
                        break
                    time.sleep(0.03)
                self.assertEqual(public["state"], "finished", json.dumps(public, ensure_ascii=False))
                self.assertEqual(max_active_segs, 4)
                segs = public["files"][0]["segments"]
                self.assertEqual(len(segs), 4)
                self.assertTrue(all(s["status"] == "finished" and s["downloaded"] == s["size"] for s in segs))
                self.assertEqual((root / "RJ700001" / "barrier.bin").read_bytes(), FIXTURE)

                # Also verify partial segmented resume preserves completed .part.s* segments & resumes remaining bytes
                resumed_stage = root / ".rj-library-downloading" / "segresume" / "payload"
                resumed_stage.mkdir(parents=True)
                part_path = resumed_stage / "resume.bin.part"
                resume_segs = build_file_segments(len(FIXTURE), 4)
                s0, s1, s2, s3 = resume_segs
                part_path.with_name(part_path.name + ".s0").write_bytes(FIXTURE[s0["start"]:s0["end"] + 1])
                s0["downloaded"] = s0["end"] - s0["start"] + 1
                s0["status"] = "finished"
                half_s1 = 100_000
                part_path.with_name(part_path.name + ".s1").write_bytes(FIXTURE[s1["start"]:s1["start"] + half_s1])
                s1["downloaded"] = half_s1
                RangeHandler.ranges = []
                manager.tasks["segresume"] = {
                    "id": "segresume",
                    "rj": "RJ700002",
                    "title": "SegResume",
                    "apiBase": "http://127.0.0.1",
                    "state": "paused",
                    "error": "",
                    "createdAt": now + 1,
                    "updatedAt": now + 1,
                    "finishedAt": 0,
                    "stage": str(resumed_stage),
                    "target": str(root / "RJ700002"),
                    "speed": 0,
                    "files": [{
                        "id": 2,
                        "key": "2:resume.bin",
                        "name": "resume.bin",
                        "path": [],
                        "url": f"http://127.0.0.1:{server.server_port}/resume.bin",
                        "size": len(FIXTURE),
                        "ext": "bin",
                        "status": "pending",
                        "downloaded": s0["downloaded"] + s1["downloaded"],
                        "segments": resume_segs,
                        "error": "",
                        "xxh3": "",
                    }],
                }
                # Even before any bytes download, planning never pre-allocates a full-size zero .part file
                self.assertFalse(part_path.exists())
                manager.resume("segresume")
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    public = next(t for t in manager.list_tasks()["tasks"] if t["id"] == "segresume")
                    if public["state"] in ("finished", "failed", "cancelled"):
                        break
                    time.sleep(0.03)
                self.assertEqual(public["state"], "finished")
                self.assertEqual((root / "RJ700002" / "resume.bin").read_bytes(), FIXTURE)
                self.assertFalse(any(r.startswith(f"bytes={s0['start']}-") for r in RangeHandler.ranges))
                self.assertTrue(any(r.startswith(f"bytes={s1['start'] + half_s1}-") for r in RangeHandler.ranges))
                self.assertFalse(any(part_path.with_name(f"{part_path.name}.s{i}").exists() for i in range(4)))
        finally:
            server.shutdown()
            server.server_close()

    def test_changing_file_concurrency_mid_queue_and_orphan_segments_stays_safe(self):
        from downloader import build_file_segments

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            file_conc = 4
            manager = LocalManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
                download_concurrency_getter=lambda: 4,
                file_concurrency_getter=lambda: file_conc,
            )
            now = time.time()
            stage = root / ".rj-library-downloading" / "chaos" / "payload"
            stage.mkdir(parents=True)

            # File 1: half-downloaded with 4 segments, then user changes concurrency to 2 before resuming.
            f1_segs = build_file_segments(len(FIXTURE), 4)
            f1_part = stage / "f1.bin.part"
            f1_part.with_name(f1_part.name + ".s0").write_bytes(FIXTURE[f1_segs[0]["start"]:f1_segs[0]["end"] + 1])
            f1_segs[0]["downloaded"] = f1_segs[0]["end"] - f1_segs[0]["start"] + 1
            f1_segs[0]["status"] = "finished"

            # File 2: planned with 4 segments at 0 bytes, user changes concurrency to 2 before resuming -> re-plans to 2.
            f2_segs = build_file_segments(len(FIXTURE), 4)
            f2_part = stage / "f2.bin.part"
            f2_part.with_name(f2_part.name + ".s3").write_bytes(b"")  # empty leftover

            # File 3: orphan .part.s1 from an unsaved crash (no segments in metadata) -> must be wiped before fresh plan.
            f3_part = stage / "f3.bin.part"
            f3_part.with_name(f3_part.name + ".s1").write_bytes(b"\xff" * 50_000)

            manager.tasks["chaos"] = {
                "id": "chaos",
                "rj": "RJ700003",
                "title": "Chaos",
                "apiBase": "http://127.0.0.1",
                "state": "paused",
                "error": "",
                "createdAt": now,
                "updatedAt": now,
                "finishedAt": 0,
                "stage": str(stage),
                "target": str(root / "RJ700003"),
                "speed": 0,
                "files": [
                    {
                        "id": 1, "key": "1:f1.bin", "name": "f1.bin", "path": [],
                        "url": self.url, "size": len(FIXTURE), "ext": "bin",
                        "status": "pending", "downloaded": f1_segs[0]["downloaded"],
                        "segments": f1_segs, "error": "", "xxh3": "",
                    },
                    {
                        "id": 2, "key": "2:f2.bin", "name": "f2.bin", "path": [],
                        "url": self.url, "size": len(FIXTURE), "ext": "bin",
                        "status": "pending", "downloaded": 0,
                        "segments": f2_segs, "error": "", "xxh3": "",
                    },
                    {
                        "id": 3, "key": "3:f3.bin", "name": "f3.bin", "path": [],
                        "url": self.url, "size": len(FIXTURE), "ext": "bin",
                        "status": "pending", "downloaded": 0,
                        "error": "", "xxh3": "",
                    },
                ],
            }
            file_conc = 2
            manager.notify_concurrency_change()
            manager.resume("chaos")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                public = manager.list_tasks()["tasks"][0]
                if public["state"] in ("finished", "failed", "cancelled"):
                    break
                time.sleep(0.03)
            self.assertEqual(public["state"], "finished", json.dumps(public, ensure_ascii=False))
            self.assertEqual(len(public["files"][0]["segments"]), 4)
            self.assertEqual(len(public["files"][1]["segments"]), 2)
            self.assertEqual(len(public["files"][2]["segments"]), 2)
            for name in ("f1.bin", "f2.bin", "f3.bin"):
                self.assertEqual((root / "RJ700003" / name).read_bytes(), FIXTURE)

    def test_restart_preserves_completed_hashes_and_rechecks_stale_ones(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            state_path = root / "downloads.json"
            stage = root / ".rj-library-downloading" / "restart" / "payload"
            stage.mkdir(parents=True)
            hash_calls = []

            class TrackingManager(LocalManager):
                def _hash_local_file(self, task, file, path, *, control=None):
                    hash_calls.append(file["key"])
                    return super()._hash_local_file(task, file, path, control=control)

            manager = TrackingManager(state_path, lambda: str(root), urllib.request.build_opener, lambda *_: None)
            files = []
            for index, (name, content) in enumerate((("cached", b"abc"), ("changed", b"abc"),
                                                     ("legacy", b"abc"), ("empty", b"")), 1):
                (stage / f"{name}.part").write_bytes(content)
                files.append({"id": index, "key": name, "name": name, "size": len(content),
                              "downloaded": len(content), "status": "verify_queued"})
            manager.tasks["restart"] = {"id": "restart", "rj": "RJ800002", "state": "downloading",
                                        "stage": str(stage), "target": str(root / "RJ800002"), "files": files}
            manager.save(force=True)
            for file in files:
                manager.last_save = float("inf")  # An ordinary progress save would be throttled.
                manager._run_hash_item("restart", file, "part", 0, file["key"])
            saved = json.loads(state_path.read_text(encoding="utf-8"))["tasks"][0]["files"]
            self.assertTrue(all(file.get("xxh3") and file.get("hashStamp") for file in saved))

            files[0]["verifyBytesRead"] = files[0]["verifyBytesTotal"] = 0
            replacement = stage / "replacement"
            replacement.write_bytes(b"xyz")
            replacement.replace(stage / "changed.part")
            files[2].pop("hashStamp")
            manager.save(force=True)

            hash_calls.clear()
            restarted = TrackingManager(state_path, lambda: str(root), urllib.request.build_opener, lambda *_: None)
            restarted.resume("restart")
            restarted.threads["restart"].join(timeout=5)
            self.assertEqual(restarted.list_tasks()["tasks"][0]["state"], "finished")
            self.assertCountEqual(hash_calls, ["changed", "legacy"])
            self.assertEqual((root / "RJ800002" / "changed").read_bytes(), b"xyz")

    def test_download_verify_hashes_continuously_ahead_of_remote_queue(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            hash_calls: list[int] = []
            remote_started = threading.Event()
            release_remote = threading.Event()
            folder_hashed = threading.Event()
            folder_events = []
            remote_lock = threading.Lock()
            active_remote: set[int] = set()
            max_remote_active = 0
            rate_limited_once = True

            class PipelineManager(DownloadManager):
                def fetch_catalog_files(self, _rj):
                    return "fixture", [{"id": 4, "path": [], "name": "local.bin", "size": 6}]

                def check_remote_hash(self, base, file_id, digest):
                    self._verify_remote_hash(base, file_id, digest)
                    return True

                def _hash_local_file(self, task, file, path, *, control=None):
                    hash_calls.append(file["id"])
                    return super()._hash_local_file(task, file, path, control=control)

                def _verify_remote_hash(self, _base, file_id, _digest):
                    nonlocal max_remote_active, rate_limited_once
                    with remote_lock:
                        active_remote.add(file_id)
                        max_remote_active = max(max_remote_active, len(active_remote))
                        remote_started.set()
                    try:
                        if not release_remote.wait(5):
                            raise RuntimeError("release_remote timeout")
                        with remote_lock:
                            if file_id == 2 and rate_limited_once:
                                rate_limited_once = False
                                raise RemoteRateLimited("云端校验请求过于频繁（HTTP 429）")
                    finally:
                        with remote_lock:
                            active_remote.discard(file_id)

            manager = PipelineManager(
                root / "downloads.json",
                lambda: str(root),
                urllib.request.build_opener,
                lambda *_args: None,
            )
            stage = root / ".rj-library-downloading" / "pipe" / "payload"
            stage.mkdir(parents=True)
            for idx in (1, 2, 3):
                (stage / f"f{idx}.bin.part").write_bytes(f"data-{idx}".encode())
            now = time.time()
            manager.tasks["pipe"] = {
                "id": "pipe",
                "rj": "RJ800001",
                "title": "Verify Pipeline",
                "apiBase": "http://127.0.0.1",
                "state": "paused",
                "error": "",
                "createdAt": now,
                "updatedAt": now,
                "finishedAt": 0,
                "stage": str(stage),
                "target": str(root / "RJ800001"),
                "speed": 0,
                "files": [
                    {
                        "id": idx,
                        "key": f"{idx}:f{idx}.bin",
                        "name": f"f{idx}.bin",
                        "path": [],
                        "url": f"http://x/{idx}",
                        "size": 6,
                        "status": "pending",
                        "downloaded": 6,
                        "error": "",
                        "xxh3": "",
                    }
                    for idx in (1, 2, 3)
                ],
            }
            folder = root / "RJ800004"
            folder.mkdir()
            (folder / "local.bin").write_bytes(b"data-4")

            def run_folder_check():
                for event in verify_folder(manager, folder.name, folder):
                    folder_events.append(event)
                    if event.get("hashDone"):
                        folder_hashed.set()

            folder_thread = threading.Thread(target=run_folder_check, daemon=True)
            try:
                manager.resume("pipe")
                self.assertTrue(remote_started.wait(3))
                folder_thread.start()
                self.assertTrue(folder_hashed.wait(3))
                deadline = time.monotonic() + 3
                snapshot = []
                while time.monotonic() < deadline:
                    snapshot = manager.list_tasks()["tasks"][0]["files"]
                    if all(file["verifyPhase"] == "remote" for file in snapshot):
                        break
                    time.sleep(0.01)
                self.assertEqual(sorted(hash_calls), [1, 2, 3])
                self.assertEqual([file["status"] for file in snapshot],
                                 ["remote_verifying", "verify_queued", "verify_queued"])
                self.assertTrue(all(file["verifyPhase"] == "remote" for file in snapshot))
                self.assertTrue(all(event.get("remoteActive", 0) == 0 for event in folder_events))
            finally:
                release_remote.set()
                thread = manager.threads.get("pipe")
                if thread is not None:
                    thread.join(timeout=5)
                if folder_thread.ident is not None:
                    folder_thread.join(timeout=5)

            self.assertEqual(max_remote_active, 1)
            self.assertEqual(folder_events[-1]["type"], "finished")

            paused = manager.list_tasks()["tasks"][0]
            self.assertEqual(paused["state"], "paused")
            self.assertIn("429", paused["error"])

            # Resuming after 429 must reuse cached local hashes for unfinished files without re-hashing.
            before_resume_hashes = len(hash_calls)
            manager.resume("pipe")
            manager.threads["pipe"].join(timeout=5)
            finished = manager.list_tasks()["tasks"][0]
            self.assertEqual(finished["state"], "finished")
            self.assertEqual(len(hash_calls), before_resume_hashes)
            for idx in (1, 2, 3):
                self.assertEqual((root / "RJ800001" / f"f{idx}.bin").read_bytes(), f"data-{idx}".encode())


if __name__ == "__main__":
    unittest.main()
