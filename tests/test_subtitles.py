from pathlib import Path
import tempfile
import unittest

from subtitles import matching_subtitles, read_subtitle


class SubtitleTests(unittest.TestCase):
    def test_matches_audio_extension_then_sidecar_then_shared_track(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sidecars = ("mp3/Voice.MP3.VTT", "mp3/Voice.lrc", "wav/Voice.wav",
                        "Kikoeru.Extras/Subtitles/zh/Voice.lrc", "other/Voice.lrc",
                        "mp3/Voice.flac.vtt", "mp3/Voice.srt")
            for name in sidecars:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertEqual(matching_subtitles(root, root / "mp3/Voice.mp3"), [
                {"path": "mp3/Voice.MP3.VTT", "priority": 0},
                {"path": "mp3/Voice.lrc", "priority": 1},
                {"path": "mp3/Voice.srt", "priority": 1},
                {"path": "Kikoeru.Extras/Subtitles/zh/Voice.lrc", "priority": 2},
            ])
            self.assertEqual(matching_subtitles(root, root / "wav/Voice.wav"), [
                {"path": "Kikoeru.Extras/Subtitles/zh/Voice.lrc", "priority": 2},
            ])

    def test_webvtt_keeps_explicit_intervals_and_overlaps(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "track.vtt"
            path.write_text(
                "WEBVTT - sample\n\nNOTE Ignore this\n00:00.000 --> 00:10.000\n\n"
                "first\n00:01.000 --> 00:03.000 align:start\n<v Speaker>A &amp; B\n\n\n"
                "00:02.500 --> 00:04.000\n<c.red>Second</c>\n",
                encoding="utf-8-sig",
            )
            self.assertEqual(read_subtitle(path), [
                {"start": 1, "end": 3, "text": "A & B"},
                {"start": 2.5, "end": 4, "text": "Second"},
            ])

    def test_srt_decodes_text_and_keeps_cue_end_times(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "track.SRT"
            for encoding in ("utf-8-sig", "utf-16", "gb18030"):
                with self.subTest(encoding=encoding):
                    path.write_bytes((
                        "1\r\n00:00:01,125 --> 00:00:02,500\r\n<i>第一行</i>\r\n第二行 &amp; 字幕\r\n\r\n"
                        "2\r\n00:00:04.250-->00:00:06.000\r\n下一段\r\n"
                    ).encode(encoding))
                    self.assertEqual(read_subtitle(path), [
                        {"start": 1.125, "end": 2.5, "text": "第一行\n第二行 & 字幕"},
                        {"start": 4.25, "end": 6, "text": "下一段"},
                    ])

    def test_lrc_decodes_bom_and_gb18030_with_offsets_and_repeated_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "track.lrc"
            for encoding in ("utf-8-sig", "gb18030"):
                with self.subTest(encoding=encoding):
                    path.write_bytes(
                        "[offset:+100]\r\n[00:03.00][00:01.00]中文\r\n"
                        "[00:01.00]第二行\r\n[00:02] \r\n".encode(encoding)
                    )
                    self.assertEqual(read_subtitle(path), [
                        {"start": 0.9, "end": 1.9, "text": "中文\n第二行"},
                        {"start": 2.9, "end": None, "text": "中文"},
                    ])


if __name__ == "__main__":
    unittest.main()
