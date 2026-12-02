from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import server


class FavoritesTest(unittest.TestCase):
    def test_public_favorites_paginates_works(self):
        items = [
            {
                "rj": f"RJ{index:06d}",
                "path": "a.mp3",
                "name": "a.mp3",
                "addedAt": index,
            }
            for index in range(30)
        ]
        with (
            patch.object(server, "_favorites", items),
            patch.object(server, "cache", {"works": {}}, create=True),
            patch.object(server, "rj_folder", lambda _rj: None),
            patch.object(server, "_cover_url_for", lambda _rj: None),
        ):
            first = server.public_favorites(1, 24)
            second = server.public_favorites(2, 24)
            clamped = server.public_favorites(99, 24)

        self.assertEqual(first["count"], 30)
        self.assertEqual(first["pagination"], {
            "page": 1,
            "pageSize": 24,
            "pages": 2,
            "total": 30,
            "totalTracks": 30,
        })
        self.assertEqual(len(first["works"]), 24)
        self.assertEqual(first["works"][0]["rj"], "RJ000029")
        self.assertEqual(first["works"][-1]["rj"], "RJ000006")
        self.assertEqual(len(first["works"][0]["tracks"]), 1)
        self.assertNotIn("_folder", first["works"][0])

        self.assertEqual(len(second["works"]), 6)
        self.assertEqual(second["works"][0]["rj"], "RJ000005")
        self.assertEqual(second["works"][-1]["rj"], "RJ000000")
        self.assertEqual(len(second["works"][-1]["tracks"]), 1)

        self.assertEqual(clamped["pagination"]["page"], 2)
        self.assertEqual(len(clamped["works"]), 6)

    def test_toggle_list_group_natural_order_and_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            scan_dir = root / "library"
            covers = root / "covers"
            covers.mkdir(parents=True)
            (covers / "100001.jpg").write_bytes(b"\xff\xd8\xff" + b"1" * 1200)

            work1 = scan_dir / "RJ100001"
            (work1 / "Disc 1").mkdir(parents=True)
            for name in ("1.wav", "2.wav", "10.wav"):
                (work1 / "Disc 1" / name).write_bytes(b"0")
            work2 = scan_dir / "RJ100002"
            work2.mkdir(parents=True)
            (work2 / "track.mp3").write_bytes(b"0")

            fav_path = root / "favorites.json"
            cache_data = {
                "works": {
                    "RJ100001": {
                        "rj": "RJ100001",
                        "cover": "100001.jpg",
                        "fetchedAt": 123.0,
                        "meta": {"title": "作品一", "circle": {"name": "社团甲"}},
                    }
                }
            }

            with (
                patch.object(server, "config", {**server.DEFAULT_CONFIG, "scan_dir": str(scan_dir)}, create=True),
                patch.object(server, "COVER_DIR", covers),
                patch.object(server, "FAVORITES_PATH", fav_path),
                patch.object(server, "_favorites", []),
                patch.object(server, "cache", cache_data, create=True),
                patch.object(server, "_scan_cache", {**server._scan_cache}, create=True),
                patch.object(server, "log", lambda *_: None),
                server.RJHTTPServer(("127.0.0.1", 0), server.Handler) as httpd,
            ):
                server.get_scan(force=True)
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f"http://127.0.0.1:{httpd.server_port}/api/favorites"

                def get():
                    with opener.open(url, timeout=4) as response:
                        return response.status, json.load(response)

                def post(body):
                    req = urllib.request.Request(
                        url,
                        json.dumps(body).encode(),
                        {"Content-Type": "application/json"},
                    )
                    try:
                        response = opener.open(req, timeout=4)
                    except urllib.error.HTTPError as exc:
                        response = exc
                    with response:
                        return response.status, json.load(response)

                try:
                    status, empty = get()
                    self.assertEqual(status, 200)
                    self.assertEqual(empty["works"], [])

                    # Invalid path traversal rejected
                    bad_status, _ = post({"rj": "RJ100001", "path": "../secret.wav"})
                    self.assertEqual(bad_status, 400)

                    # Add tracks out of natural order; response should group by RJ & sort 1, 2, 10 naturally
                    self.assertTrue(post({"rj": "RJ100001", "path": "Disc 1/10.wav", "name": "10.wav"})[1]["favorited"])
                    self.assertTrue(post({"rj": "RJ100001", "path": "Disc 1/2.wav", "name": "2.wav"})[1]["favorited"])
                    self.assertTrue(post({"rj": "RJ100001", "path": "Disc 1/1.wav", "name": "1.wav"})[1]["favorited"])
                    self.assertTrue(post({"rj": "RJ100002", "path": "track.mp3", "name": "track.mp3"})[1]["favorited"])

                    status, listed = get()
                    self.assertEqual(status, 200)
                    self.assertEqual(listed["count"], 4)
                    by_rj = {w["rj"]: w for w in listed["works"]}
                    self.assertEqual(by_rj["RJ100001"]["title"], "作品一")
                    self.assertEqual(by_rj["RJ100001"]["circle"], "社团甲")
                    self.assertTrue(by_rj["RJ100001"]["cover"].startswith("/api/cover/RJ100001.jpg?v="))
                    self.assertEqual(
                        [t["name"] for t in by_rj["RJ100001"]["tracks"]],
                        ["1.wav", "2.wav", "10.wav"],
                    )
                    self.assertTrue(all(t["exists"] for t in by_rj["RJ100001"]["tracks"]))
                    self.assertEqual(by_rj["RJ100001"]["tracks"][0]["folder"], "Disc 1")

                    # Toggle removes an existing favorite
                    res_status, removed = post({"rj": "RJ100001", "path": "Disc 1/2.wav"})
                    self.assertEqual(res_status, 200)
                    self.assertFalse(removed["favorited"])
                    by_rj_after = {w["rj"]: w for w in removed["works"]}
                    self.assertEqual(
                        [t["name"] for t in by_rj_after["RJ100001"]["tracks"]],
                        ["1.wav", "10.wav"],
                    )

                    # Reload from disk
                    server._favorites = []
                    server.load_favorites()
                    self.assertEqual(len(server._favorites), 3)
                finally:
                    httpd.shutdown()
                    thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
