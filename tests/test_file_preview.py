import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler, Request

import server


class FilePreviewTests(unittest.TestCase):
    def test_only_text_and_images_are_listed_and_served_inline(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve() / "RJ123456"
            work.mkdir()
            files = {
                " cover & art.JPG": b"\xff\xd8\xff",
                "台本.txt": "日本語の台本".encode("cp932"),
                "unicode.txt": "Unicode".encode("utf-16"),
                "icon.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                "other.html": b"<script></script>",
                "track.mp3": b"audio",
            }
            for name, body in files.items():
                (work / name).write_bytes(body)
            (work.parent / "outside.txt").write_text("outside", encoding="utf-8")

            with (
                patch.object(server, "rj_folder", return_value=work),
                patch.object(server, "log", lambda *_: None),
                server.RJHTTPServer(("127.0.0.1", 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(thread.join, 3)
                browser = build_opener(ProxyHandler({}))
                origin = f"http://127.0.0.1:{httpd.server_port}"

                def preview(name):
                    return "/api/preview?" + urlencode({"rj": work.name, "path": name})

                try:
                    with browser.open(f"{origin}/api/files?rj={work.name}") as response:
                        entries = {entry["name"]: entry for entry in json.load(response)["entries"]}
                    for name, mime in [
                        (" cover & art.JPG", "image/jpeg"),
                        ("台本.txt", "text/plain; charset=shift_jis"),
                        ("unicode.txt", "text/plain; charset=utf-16le"),
                        ("icon.svg", "image/svg+xml"),
                    ]:
                        with self.subTest(name=name):
                            self.assertEqual(entries[name]["previewUrl"], preview(name))
                            with browser.open(origin + entries[name]["previewUrl"]) as response:
                                self.assertEqual(response.headers["Content-Type"], mime)
                                self.assertTrue(response.headers["Content-Disposition"].startswith("inline;"))
                                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                                if name.endswith(".svg"):
                                    self.assertIn("sandbox", response.headers["Content-Security-Policy"])
                                self.assertEqual(response.read(), files[name])
                    request = Request(origin + preview(" cover & art.JPG"), method="HEAD")
                    with browser.open(request) as response:
                        self.assertEqual(response.headers["Content-Length"], "3")
                        self.assertEqual(response.read(), b"")
                    self.assertIsNone(entries["other.html"]["previewUrl"])
                    self.assertIsNone(entries["track.mp3"]["previewUrl"])
                    self.assertTrue(entries["track.mp3"]["url"].startswith("/api/stream?"))
                    for name in ("other.html", "track.mp3", "../outside.txt"):
                        with self.assertRaises(HTTPError) as error:
                            browser.open(origin + preview(name))
                        self.assertEqual(error.exception.code, 403)
                        error.exception.close()
                finally:
                    httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
