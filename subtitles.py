"""Local subtitle matching and timestamp parsing."""

from __future__ import annotations

import html
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import TypedDict


SUBTITLE_EXTS = {".vtt", ".lrc", ".srt"}
MAX_SUBTITLE_BYTES = 2 * 1024 * 1024
_VTT_TIME = r"(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}"
_VTT_TIMING = re.compile(rf"^({_VTT_TIME})[ \t]+-->[ \t]+({_VTT_TIME})(?:[ \t]+.*)?$")
_SRT_TIME = r"[0-9]{2,}:[0-5][0-9]:[0-5][0-9][,.][0-9]{3}"
_SRT_TIMING = re.compile(rf"^({_SRT_TIME})[ \t]*-->[ \t]*({_SRT_TIME})(?:[ \t]+.*)?$")
_CUE_SEPARATOR = re.compile(r"\n(?:[ \t]*\n)+")
_LRC_TIME = re.compile(r"\[([0-9]+):([0-5][0-9])(?:[.:]([0-9]{1,3}))?\]")
_LRC_OFFSET = re.compile(r"^\[offset:\s*([+-]?[0-9]{1,9})\s*\]$", re.I | re.M)


class Cue(TypedDict):
    start: float
    end: float | None
    text: str


def matching_subtitles(root: Path, audio: Path) -> list[dict]:
    def name_key(value: str) -> str:
        return unicodedata.normalize("NFC", value).casefold()

    audio_name = name_key(audio.name)
    audio_stem = name_key(audio.stem)
    matches = {}

    def collect(path: Path, *, shared: bool = False) -> None:
        if path.name.startswith(".") or path.suffix.lower() not in SUBTITLE_EXTS:
            return
        stem = name_key(path.stem)
        if stem not in (audio_name, audio_stem) or path.resolve() != path or not path.is_file():
            return
        relative = path.relative_to(root).as_posix()
        priority = 2 if shared else int(stem != audio_name)
        matches.setdefault(relative, {"path": relative, "priority": priority})

    for path in audio.parent.iterdir():
        collect(path)
    for folder in (root / "Kikoeru.Extras" / "Subtitles", root / "Subtitles", root / "字幕"):
        if folder.resolve() != folder or not folder.is_dir():
            continue
        for directory, dirs, files in os.walk(folder):
            parent = Path(directory)
            dirs[:] = [name for name in dirs if not name.startswith(".")
                       and (parent / name).resolve() == parent / name]
            for name in files:
                collect(parent / name, shared=True)

    return sorted(matches.values(), key=lambda match: (match["priority"], match["path"].casefold()))


def _timestamp_seconds(value: str) -> float:
    parts = [float(part) for part in value.replace(",", ".").split(":")]
    return sum(part * 60**index for index, part in enumerate(reversed(parts)))


def _parse_vtt(text: str) -> list[Cue]:
    header, *blocks = _CUE_SEPARATOR.split(text.strip())
    if not re.match(r"^WEBVTT(?:[ \t]|\n|$)", header):
        raise ValueError("WebVTT 标头无效")
    return _parse_timed_blocks(blocks, _VTT_TIMING)


def _parse_timed_blocks(blocks: list[str], timing_pattern: re.Pattern[str]) -> list[Cue]:
    cues: list[Cue] = []
    for block in blocks:
        lines = block.splitlines()
        if not lines or re.match(r"^(NOTE|STYLE|REGION)(?:[ \t]|$)", lines[0]):
            continue
        timing_index = 0 if "-->" in lines[0] else 1
        if timing_index >= len(lines):
            continue
        timing = timing_pattern.fullmatch(lines[timing_index].strip())
        if timing is None:
            continue
        start, end = map(_timestamp_seconds, timing.groups())
        caption = html.unescape(re.sub(r"<[^>\n]*>", "", "\n".join(lines[timing_index + 1:]))).strip()
        if caption and end > start:
            cues.append({"start": start, "end": end, "text": caption})
    return sorted(cues, key=lambda cue: cue["start"])


def _parse_lrc(text: str) -> list[Cue]:
    offset_tag = _LRC_OFFSET.search(text)
    # A positive LRC offset advances the captions relative to playback.
    offset_ms = int(offset_tag[1]) if offset_tag else 0
    lines: dict[int, list[str]] = defaultdict(list)
    for line in text.splitlines():
        line = line.lstrip()
        tags = []
        pos = 0
        while (tag := _LRC_TIME.match(line, pos)) is not None:
            tags.append(tag)
            pos = tag.end()
            while pos < len(line) and line[pos].isspace():
                pos += 1
        caption = line[pos:].strip()
        for minutes, seconds, fraction in (tag.groups() for tag in tags):
            start_ms = (60 * int(minutes) + int(seconds)) * 1000 + int((fraction or "").ljust(3, "0"))
            captions = lines[start_ms - offset_ms]
            if caption and caption not in captions:
                captions.append(caption)
    times = sorted(lines)
    return [
        {"start": start / 1000, "end": times[index + 1] / 1000 if index + 1 < len(times) else None,
         "text": "\n".join(lines[start])}
        for index, start in enumerate(times) if lines[start]
    ]


def read_subtitle(path: Path) -> list[Cue]:
    kind = path.suffix.lower()
    if kind not in SUBTITLE_EXTS:
        raise ValueError("只支持 VTT、LRC 和 SRT 字幕")
    with path.open("rb") as stream:
        data = stream.read(MAX_SUBTITLE_BYTES + 1)
    if len(data) > MAX_SUBTITLE_BYTES:
        raise ValueError("字幕文件过大")
    if kind == ".srt" and data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            if kind == ".vtt":
                raise
            text = data.decode("gb18030")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if kind == ".lrc":
        return _parse_lrc(text)
    if kind == ".srt":
        return _parse_timed_blocks(_CUE_SEPARATOR.split(text.strip()), _SRT_TIMING)
    return _parse_vtt(text)
