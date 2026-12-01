from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

import xxhash

import server
from downloader import DownloadError
from integrity import IntegrityQueue


class ControlledCatalog:
    def __init__(self):
        self.started = []
        self.checking_first = threading.Event()
        self.release_first = threading.Event()

    def fetch_catalog_files(self, rj):
        self.started.append(rj)
        if rj == "RJ000002":
            raise DownloadError("测试云端目录不可用")
        return "fixture", [
            {"id": int(rj[2:]), "path": [], "name": "present.txt", "size": 4},
            {"id": 4, "path": [], "name": "missing.txt", "size": 4},
        ]

    def check_remote_hash(self, _base, file_id, digest):
        if file_id == 1:
            self.checking_first.set()
            if not self.release_first.wait(10):
                raise RuntimeError("测试没有放行第一个任务")
        return digest == xxhash.xxh3_128_hexdigest(b"test")


class IntegrityQueueTests(unittest.TestCase):
    def test_submissions_survive_disconnect_and_run_in_order(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for rj in ("RJ000001", "RJ000002", "RJ000003"):
                (root / rj).mkdir()
                (root / rj / "present.txt").write_bytes(b"test")
                (root / rj / "extra.txt").touch()
            (root / "RJ000004.zip").touch()
            catalog = ControlledCatalog()
            record_path = root / "integrity.json"
            queue = IntegrityQueue(catalog, server.save_integrity_record, lambda *_: None)
            with (
                patch.object(server, "config", {**server.DEFAULT_CONFIG, "scan_dir": str(root)}, create=True),
                patch.object(server, "INTEGRITY_PATH", record_path),
                patch.object(server, "_integrity", {}),
                patch.object(server, "integrity_queue", queue),
                patch.object(server, "log", lambda *_: None),
                server.RJHTTPServer(("127.0.0.1", 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{httpd.server_port}/api/integrity"

                def request(rj=None, **params):
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    body = json.dumps({"rj": rj}).encode() if rj else None
                    headers = {"Content-Type": "application/json"} if body else {}
                    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", body, headers)
                    with opener.open(req, timeout=3) as response:
                        return response.status, json.load(response)

                try:
                    with self.assertRaises(urllib.error.HTTPError) as archive:
                        request("RJ000004")
                    with archive.exception as response:
                        self.assertEqual(response.code, 409)
                        self.assertIn("请先解压", json.load(response)["error"])
                    status, first = request("RJ000001")
                    self.assertEqual(status, 202)
                    self.assertTrue(catalog.checking_first.wait(3))
                    status, same = request("RJ000001")
                    self.assertEqual(status, 200)
                    self.assertEqual(same["task"]["id"], first["task"]["id"])
                    _, second = request("RJ000002")
                    _, third = request("RJ000003")
                    _, duplicate = request("RJ000002")
                    self.assertTrue(second["waiting"] and third["waiting"])
                    self.assertEqual(duplicate["task"]["id"], second["task"]["id"])

                    # Every HTTP call uses a fresh client, including the progress lookup.
                    _, snapshot = request()
                    self.assertEqual(
                        [(task["state"], task["position"]) for task in snapshot["tasks"]],
                        [("running", 0), ("queued", 1), ("queued", 2)],
                    )
                    self.assertEqual(snapshot["detail"]["event"]["type"], "remote")
                    self.assertEqual(snapshot["detail"]["path"], "present.txt")
                    self.assertEqual(catalog.started, ["RJ000001"])

                    catalog.release_first.set()
                    deadline = time.monotonic() + 4
                    while time.monotonic() < deadline:
                        _, snapshot = request(id=first["task"]["id"])
                        if all(task["state"] in {"completed", "failed"} for task in snapshot["tasks"]):
                            break
                        time.sleep(0.03)
                    self.assertEqual(catalog.started, ["RJ000001", "RJ000002", "RJ000003"])
                    self.assertEqual([task["state"] for task in snapshot["tasks"]], ["completed", "failed", "completed"])
                    detail = snapshot["detail"]
                    self.assertEqual([row["status"] for row in detail["results"]], ["matched", "missing"])
                    self.assertEqual(detail["extras"], ["extra.txt"])
                    _, partial = request(id=detail["id"], afterId=detail["id"], after=2)
                    self.assertEqual(partial["detail"]["results"], [])
                    self.assertEqual(partial["detail"]["extras"], ["extra.txt"])
                    _, delta = request(id=detail["id"], afterId=detail["id"], after=3)
                    self.assertEqual(delta["detail"]["extras"], [])
                    _, failed = request(id=second["task"]["id"])
                    self.assertEqual(failed["detail"]["error"], "测试云端目录不可用")
                    saved = json.loads(record_path.read_text(encoding="utf-8"))["records"]
                    self.assertEqual(set(saved), {"RJ000001", "RJ000003"})
                    self.assertEqual(saved["RJ000001"][0]["taskId"], detail["id"])
                finally:
                    catalog.release_first.set()
                    httpd.shutdown()
                    thread.join(timeout=3)

    def test_hashing_continues_ahead_and_remote_verifies_concurrently(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rj_dir = root / "RJ000010"
            rj_dir.mkdir()
            for name in ("a.wav", "b.wav", "c.wav"):
                (rj_dir / name).write_bytes(b"test")

            lock = threading.Lock()
            two_in_flight = threading.Event()
            release_remote = threading.Event()
            in_flight = 0
            max_in_flight = 0
            seen_digests = []

            class ConcurrentCatalog:
                def fetch_catalog_files(self, _rj):
                    return "fixture", [
                        {"id": 1, "path": [], "name": "a.wav", "size": 4},
                        {"id": 2, "path": [], "name": "b.wav", "size": 4},
                        {"id": 3, "path": [], "name": "c.wav", "size": 4},
                        {"id": 4, "path": [], "name": "d.wav", "size": 4},
                    ]

                def check_remote_hash(self, _base, file_id, digest):
                    nonlocal in_flight, max_in_flight
                    with lock:
                        seen_digests.append(file_id)
                        in_flight += 1
                        max_in_flight = max(max_in_flight, in_flight)
                        if in_flight >= 2:
                            two_in_flight.set()
                    try:
                        if file_id in (1, 2):
                            if not release_remote.wait(5):
                                raise RuntimeError("remote release timeout")
                        return digest == xxhash.xxh3_128_hexdigest(b"test")
                    finally:
                        with lock:
                            in_flight -= 1

            record_path = root / "integrity.json"
            queue = IntegrityQueue(ConcurrentCatalog(), server.save_integrity_record, lambda *_: None)
            with (
                patch.object(server, "config", {**server.DEFAULT_CONFIG, "scan_dir": str(root)}, create=True),
                patch.object(server, "INTEGRITY_PATH", record_path),
                patch.object(server, "_integrity", {}),
                patch.object(server, "log", lambda *_: None),
            ):
                try:
                    submitted = queue.enqueue("RJ000010", rj_dir, root)
                    task_id = submitted["task"]["id"]
                    self.assertTrue(two_in_flight.wait(3))

                    deadline = time.monotonic() + 3
                    detail = None
                    while time.monotonic() < deadline:
                        detail = queue.snapshot(task_id=task_id)["detail"]
                        if detail and detail["hashed"] == 4:
                            break
                        time.sleep(0.01)

                    self.assertIsNotNone(detail)
                    self.assertEqual(detail["hashed"], 4)
                    self.assertEqual(detail["remoteActive"], 2)
                    self.assertEqual(max_in_flight, 2)
                finally:
                    release_remote.set()

                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    detail = queue.snapshot(task_id=task_id)["detail"]
                    if detail and detail["state"] == "completed":
                        break
                    time.sleep(0.01)

                self.assertEqual(detail["state"], "completed")
                self.assertEqual(
                    [(row["path"], row["status"]) for row in detail["results"]],
                    [("a.wav", "matched"), ("b.wav", "matched"), ("c.wav", "matched"), ("d.wav", "missing")],
                )
                self.assertEqual(sorted(seen_digests), [1, 2, 3])

    def test_remote_rate_limit_stops_subsequent_remote_calls(self):
        from downloader import RemoteRateLimited

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rj_dir = root / "RJ000011"
            rj_dir.mkdir()
            for name in ("1.wav", "2.wav", "3.wav", "4.wav"):
                (rj_dir / name).write_bytes(b"test")

            lock = threading.Lock()
            calls = []
            rate_hit = threading.Event()
            release_second = threading.Event()

            class RateLimitedCatalog:
                def fetch_catalog_files(self, _rj):
                    return "fixture", [
                        {"id": i, "path": [], "name": f"{i}.wav", "size": 4}
                        for i in range(1, 5)
                    ]

                def check_remote_hash(self, _base, file_id, _digest):
                    with lock:
                        calls.append(file_id)
                    if file_id == 1:
                        rate_hit.set()
                        raise RemoteRateLimited("云端校验请求过于频繁，请稍后再试（HTTP 429）")
                    if file_id == 2:
                        rate_hit.wait(3)
                        release_second.wait(3)
                        return True
                    return True

            record_path = root / "integrity.json"
            queue = IntegrityQueue(RateLimitedCatalog(), server.save_integrity_record, lambda *_: None)
            with (
                patch.object(server, "config", {**server.DEFAULT_CONFIG, "scan_dir": str(root)}, create=True),
                patch.object(server, "INTEGRITY_PATH", record_path),
                patch.object(server, "_integrity", {}),
                patch.object(server, "log", lambda *_: None),
            ):
                try:
                    task_id = queue.enqueue("RJ000011", rj_dir, root)["task"]["id"]
                    self.assertTrue(rate_hit.wait(3))
                    time.sleep(0.05)
                finally:
                    release_second.set()

                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    detail = queue.snapshot(task_id=task_id)["detail"]
                    if detail and detail["state"] == "completed":
                        break
                    time.sleep(0.01)

                self.assertEqual(detail["state"], "completed")
                statuses = {row["path"]: row["status"] for row in detail["results"]}
                self.assertEqual(statuses["1.wav"], "unverified")
                self.assertEqual(statuses["3.wav"], "unverified")
                self.assertEqual(statuses["4.wav"], "unverified")
                self.assertLessEqual(len(calls), 2)
