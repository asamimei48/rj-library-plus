#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RJ Library · local server
=========================
Scans top-level RJ folders (zip archives as fallback), caches metadata and
covers from asmr.one, and serves the local viewer.

- only the root of the configured folder is scanned
- metadata and covers live under data/ and work offline
- Python standard library only
"""

from __future__ import annotations

import argparse
import atexit
import codecs
import hashlib
import hmac
import json
import mimetypes
import os
import platform
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

from downloader import (
    DownloadConflict, DownloadError, DownloadManager,
    clamp_download_concurrency, clamp_file_concurrency, inspect_route,
)
from integrity import IntegrityQueue, plan_repair
from subtitles import SUBTITLE_EXTS, matching_subtitles, read_subtitle

# Windows 控制台可能不是 UTF-8，避免中文日志直接抛 UnicodeEncodeError。
for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream is not None:
            _stream.reconfigure(errors="replace")
    except Exception:
        pass

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"
DATA_DIR = APP_DIR / "data"
COVER_DIR = DATA_DIR / "covers"
CONFIG_PATH = DATA_DIR / "config.json"
CACHE_PATH = DATA_DIR / "cache.json"
AUTH_PATH = DATA_DIR / "auth.json"
DOWNLOADS_PATH = DATA_DIR / "downloads.json"
INTEGRITY_PATH = DATA_DIR / "integrity.json"
FAVORITES_PATH = DATA_DIR / "favorites.json"
DEVICE_COOKIE = "rj_device"
PIN_TTL = 10 * 60
DEVICE_TTL = 365 * 24 * 3600

API_BASE = "https://api.asmr-200.com"
RJ_RE = re.compile(r"(?i)(?<![a-z0-9])rj[\s_-]?(\d{6,8})(?!\d)")
RJ_FULL_RE = re.compile(r"(?i)^rj\d{6,8}$")
ARCHIVE_EXTS = {".zip", ".7z", ".rar"}
AUDIO_EXTS = {
    ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus",
    ".wma", ".aiff", ".aif", ".alac", ".mp4",
}
AUDIO_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wma": "audio/x-ms-wma",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
    ".alac": "audio/mp4",
    ".mp4": "audio/mp4",
}
PREVIEW_MIME = {
    ".txt": "text/plain",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".jfif": "image/jpeg",
    ".png": "image/png", ".apng": "image/apng", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".ico": "image/x-icon",
    ".avif": "image/avif", ".svg": "image/svg+xml", ".tif": "image/tiff", ".tiff": "image/tiff",
}
META_TTL = 7 * 24 * 3600
FAIL_TTL = 6 * 3600
COVER_RETRY_TTL = 30.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_CONFIG = {
    "scan_dir": str(Path.home() / "Downloads"),
    "proxy": "auto",       # auto = 跟随系统代理；none = 直连；manual = 手动
    "proxy_url": "",
    "download_proxy": "inherit",  # inherit = 跟随主代理；auto / none / manual
    "download_proxy_url": "",
    "download_concurrency": 2,    # 全局下载并发连接上限（1-99）
    "download_file_concurrency": 1,  # 单文件分段并发数（1-99）
    "scan_nested": True,   # 递归查找 RJ，但进入 RJ 文件夹后停止
    "scan_sizes": False,   # 关闭时不遍历 RJ 内部，大小/文件数显示为未知
}

_lock = threading.RLock()              # 保护 config / cache
_work_locks: dict[str, threading.RLock] = {}
_scan_lock = threading.RLock()
_scan_cache = {"dir": None, "at": 0.0, "data": None}
_folder_stats_cache: dict[str, tuple[float, tuple[int, int, float]]] = {}
SCAN_TTL = 300.0
PREFETCH_WORKERS = 2
PREFETCH_DELAY = 0.35
_prefetch_lock = threading.RLock()
_prefetch = {
    "queue": [],
    "queued": set(),
    "current": set(),
    "running": 0,
    "total": 0,
    "done": 0,
    "failed": 0,
    "startedAt": 0.0,
}
_last_save = 0.0
_dirty = False
download_manager: DownloadManager | None = None
integrity_queue: IntegrityQueue | None = None
_integrity_lock = threading.RLock()
_integrity: dict[str, list[dict]] = {}
_cover_prefetch_inflight: set[str] = set()


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def dir_size(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def load_json(path: Path, default):
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def save_config() -> None:
    with _lock:
        data = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write(CONFIG_PATH, data)


_favorites_lock = threading.RLock()
_favorites: list[dict] = []


def _clean_favorite_path(raw: str) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    if not text or text.startswith("/"):
        raise ValueError("音频路径不能为空")
    parts = PurePosixPath(text).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError("音频路径不合法")
    return "/".join(parts)


def load_favorites() -> None:
    global _favorites
    data = load_json(FAVORITES_PATH, {})
    raw = data.get("items") if isinstance(data, dict) else []
    if not isinstance(raw, list):
        raw = []
    seen: set[tuple[str, str]] = set()
    clean: list[dict] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        rj = str(row.get("rj") or "").strip().upper()
        if not RJ_FULL_RE.fullmatch(rj):
            continue
        try:
            rel_path = _clean_favorite_path(str(row.get("path") or ""))
        except ValueError:
            continue
        key = (rj, rel_path)
        if key in seen:
            continue
        seen.add(key)
        name = str(row.get("name") or PurePosixPath(rel_path).name).strip()
        clean.append({
            "rj": rj,
            "path": rel_path,
            "name": name or PurePosixPath(rel_path).name,
            "addedAt": int(row.get("addedAt") or 0),
        })
    with _favorites_lock:
        _favorites = clean


def save_favorites() -> None:
    with _favorites_lock:
        payload = {"version": 1, "items": list(_favorites)}
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write(FAVORITES_PATH, data)


def public_favorites(page: int = 1, page_size: int = 24) -> dict:
    with _favorites_lock:
        items = [dict(item) for item in _favorites]

    grouped: dict[str, list[dict]] = {}
    latest_by_rj: dict[str, int] = {}
    for item in items:
        rj = item["rj"]
        grouped.setdefault(rj, []).append(item)
        latest_by_rj[rj] = max(latest_by_rj.get(rj, 0), int(item.get("addedAt") or 0))

    works: list[dict] = []
    for rj, tracks in grouped.items():
        folder = rj_folder(rj)
        with _lock:
            rec = (globals().get("cache") or {}).get("works", {}).get(rj)
        meta = slim_meta(rec.get("meta")) if isinstance(rec, dict) else None
        title = (meta or {}).get("title") or rj
        circle = ((meta or {}).get("circle") or {}).get("name") or ""
        cover = _cover_url_for(rj)
        works.append({
            "rj": rj,
            "title": title,
            "circle": circle,
            "cover": cover,
            "available": folder is not None,
            "meta": {"title": title, "circle": {"name": circle}},
            "latestAt": latest_by_rj.get(rj, 0),
            "_folder": folder,
            "_tracks": sorted(tracks, key=lambda row: natural_sort_key(row["path"])),
        })

    works.sort(key=lambda w: (w["latestAt"], w["rj"]), reverse=True)

    try:
        page = int(page or 1)
        page_size = int(page_size or 24)
    except (TypeError, ValueError):
        page, page_size = 1, 24
    page_size = max(1, min(100, page_size))
    pages = max(1, (len(works) + page_size - 1) // page_size)
    page = max(1, min(page, pages))
    start = (page - 1) * page_size
    page_works = works[start:start + page_size]

    # Only touch the filesystem for tracks on the requested page.
    for work in page_works:
        folder = work.pop("_folder")
        ordered = work.pop("_tracks")
        enriched_tracks = []
        for row in ordered:
            rel_path = row["path"]
            parent = PurePosixPath(rel_path).parent.as_posix()
            folder_label = "" if parent == "." else parent
            exists = bool(folder and (folder / PurePosixPath(rel_path)).is_file())
            enriched_tracks.append({
                "rj": work["rj"],
                "path": rel_path,
                "name": row.get("name") or PurePosixPath(rel_path).name,
                "folder": folder_label,
                "addedAt": int(row.get("addedAt") or 0),
                "exists": exists,
                "url": "/api/stream?" + urllib.parse.urlencode({"rj": work["rj"], "path": rel_path}),
            })
        work["tracks"] = enriched_tracks

    return {
        "ok": True,
        "count": len(items),
        "items": items,
        "works": page_works,
        "pagination": {
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "total": len(works),
            "totalTracks": len(items),
        },
    }


def toggle_favorite(
    rj: str,
    path: str,
    name: str = "",
    favorite: bool | None = None,
    page: int = 1,
    page_size: int = 24,
) -> dict:
    rj_norm = str(rj or "").strip().upper()
    if not RJ_FULL_RE.fullmatch(rj_norm):
        raise ValueError("RJ 号格式不正确")
    rel_path = _clean_favorite_path(path)
    track_name = str(name or "").strip() or PurePosixPath(rel_path).name

    with _favorites_lock:
        idx = next(
            (i for i, item in enumerate(_favorites) if item["rj"] == rj_norm and item["path"] == rel_path),
            None,
        )
        want = (idx is None) if favorite is None else bool(favorite)
        if want and idx is None:
            _favorites.append({
                "rj": rj_norm,
                "path": rel_path,
                "name": track_name,
                "addedAt": int(time.time()),
            })
        elif not want and idx is not None:
            _favorites.pop(idx)
        save_favorites()
    log(f"favorite {'added' if want else 'removed'} rj={rj_norm} path={rel_path}")
    return {"favorited": want, **public_favorites(page, page_size)}


def load_integrity() -> None:
    global _integrity
    data = load_json(INTEGRITY_PATH, {})
    raw = data.get("records") if isinstance(data, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    clean: dict[str, list[dict]] = {}
    for key, rows in raw.items():
        rj = str(key or "").strip().upper()
        if not RJ_FULL_RE.fullmatch(rj) or not isinstance(rows, list):
            continue
        clean[rj] = [row for row in rows if isinstance(row, dict)]
    _integrity = clean


def integrity_history(rj: str) -> list[dict]:
    with _integrity_lock:
        rows = list(reversed(_integrity.get(str(rj).upper()) or []))
    rows.sort(key=lambda row: int(row.get("completedAt") or 0), reverse=True)
    return rows


def latest_integrity(rj: str) -> dict | None:
    rows = integrity_history(rj)
    return rows[0] if rows else None


def integrity_folder(rj: str) -> tuple[Path, Path]:
    scan = scan_folder(config.get("scan_dir") or "", with_sizes=False)
    if scan.get("error"):
        raise ValueError(scan["error"])
    group = scan["groups"].get(rj) or {}
    folders = [item for item in group.get("files", []) if item["kind"] == "folder"]
    if len(folders) != 1:
        raise ValueError("存在多个本地文件夹，无法校验" if folders else "请先解压到 RJ 文件夹，再进行云端校验")
    scan_root = Path(scan["dir"])
    root = Path(folders[0]["path"]).resolve()
    if not root.is_relative_to(scan_root) or not root.is_dir():
        raise ValueError("本地作品文件夹已不可用")
    return root, scan_root


def save_integrity_record(rj: str, results: list[dict], extras: list[str], task_id: str, folder: Path) -> dict:
    now = int(time.time())
    counts = {"matched": 0, "missing": 0, "mismatch": 0, "unverified": 0}
    issues = []
    for item in results:
        status = str(item.get("status") or "unverified")
        counts[status] = counts.get(status, 0) + 1
        if status != "matched":
            issues.append({
                "path": str(item.get("path") or ""),
                "status": status,
                "reason": str(item.get("reason") or ""),
            })
    errors = counts["missing"] + counts["mismatch"] + counts["unverified"]
    state = "failed" if errors else ("warning" if extras else "passed")
    record = {
        "taskId": task_id,
        "folder": str(folder),
        "completedAt": now,
        "status": state,
        "total": len(results),
        "matched": counts["matched"],
        "missing": counts["missing"],
        "mismatch": counts["mismatch"],
        "unverified": counts["unverified"],
        "extras": len(extras),
        "issues": issues,
        "extraPaths": list(extras),
    }
    key = rj.upper()
    with _integrity_lock:
        rows = [*_integrity.get(key, []), record]
        payload = {"version": 1, "records": {**_integrity, key: rows}}
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        atomic_write(INTEGRITY_PATH, data)
        _integrity[key] = rows
    log(
        f"integrity saved rj={rj} status={state} matched={record['matched']} "
        f"errors={errors} extras={len(extras)}"
    )
    return record


# ---------------------------------------------------------------------------
# 设备配对 / 登录
# ---------------------------------------------------------------------------

_auth_lock = threading.RLock()
_auth: dict = {"devices": {}, "pin": {}}
_pin_plain = ""
_pair_failures: dict[str, list[float]] = {}


def load_auth() -> None:
    global _auth
    data = load_json(AUTH_PATH, {})
    if not isinstance(data, dict):
        data = {}
    devices = data.get("devices")
    if not isinstance(devices, dict):
        devices = {}
    pin = data.get("pin")
    if not isinstance(pin, dict):
        pin = {}
    _auth = {"devices": devices, "pin": pin}


def save_auth() -> None:
    with _auth_lock:
        data = json.dumps(_auth, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write(AUTH_PATH, data)


def _pin_digest(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), bytes.fromhex(salt), 120_000
    ).hex()


def issue_pin(force: bool = False) -> dict:
    global _pin_plain
    now = time.time()
    with _auth_lock:
        rec = _auth.get("pin") or {}
        if not force and _pin_plain and rec.get("expires", 0) > now:
            return {"pin": _pin_plain, "expires": int(rec["expires"])}
        pin = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_hex(16)
        _auth["pin"] = {
            "salt": salt,
            "hash": _pin_digest(pin, salt),
            "created": int(now),
            "expires": int(now + PIN_TTL),
        }
        _pin_plain = pin
        save_auth()
    log(f"pairing pin {pin} (valid 10 min)")
    return {"pin": pin, "expires": int(now + PIN_TTL)}


def verify_pin(pin: str) -> bool:
    if not re.fullmatch(r"\d{6}", pin or ""):
        return False
    with _auth_lock:
        rec = _auth.get("pin") or {}
        if rec.get("expires", 0) <= time.time():
            return False
        expected = _pin_digest(pin, rec.get("salt", ""))
        return hmac.compare_digest(expected, rec.get("hash", ""))


def pair_allowed(ip: str) -> bool:
    now = time.time()
    with _auth_lock:
        recent = [t for t in _pair_failures.get(ip, []) if now - t < 300]
        _pair_failures[ip] = recent
        return len(recent) < 8


def pair_failed(ip: str) -> None:
    with _auth_lock:
        _pair_failures.setdefault(ip, []).append(time.time())


def add_device(name: str, ip: str) -> str:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = int(time.time())
    with _auth_lock:
        _auth.setdefault("devices", {})[digest] = {
            "name": (name or "Unknown device")[:80],
            "ip": ip,
            "created": now,
            "last_seen": now,
        }
        save_auth()
    return token


def device_for_token(token: str) -> dict | None:
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = int(time.time())
    with _auth_lock:
        rec = (_auth.get("devices") or {}).get(digest)
        if not rec:
            return None
        if now - int(rec.get("last_seen") or 0) > DEVICE_TTL:
            return None
        rec["last_seen"] = now
        return rec


def revoke_device(digest: str) -> bool:
    with _auth_lock:
        devices = _auth.setdefault("devices", {})
        if digest not in devices:
            return False
        del devices[digest]
        save_auth()
    return True


def device_list() -> list[dict]:
    with _auth_lock:
        return [
            {
                "id": key,
                "name": value.get("name", ""),
                "ip": value.get("ip", ""),
                "created": value.get("created", 0),
                "lastSeen": value.get("last_seen", 0),
            }
            for key, value in (_auth.get("devices") or {}).items()
        ]



def save_cache(force: bool = False) -> None:
    global _last_save, _dirty
    with _lock:
        if not force and (not _dirty or time.time() - _last_save < 2):
            return
        data = json.dumps(cache, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _dirty = False
        _last_save = time.time()
    try:
        atomic_write(CACHE_PATH, data)
    except Exception as exc:
        log(f"cache write failed: {console_reason(exc)}", "ERROR")


def mark_dirty() -> None:
    global _dirty
    with _lock:
        _dirty = True


def _cover_version(path: Path, fetched_at: float = 0.0) -> int:
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        mtime = 0
    return max(mtime, int(float(fetched_at or 0)))


def _cover_url_for(rj: str) -> str | None:
    rj = str(rj or "").strip().upper()
    if not RJ_FULL_RE.fullmatch(rj):
        return None
    with _lock:
        works = (globals().get("cache") or {}).get("works") or {}
        rec = works.get(rj)
        if isinstance(rec, dict):
            cover = rec.get("cover")
            cover_path = (COVER_DIR / str(cover)) if cover else None
            if cover_path is not None and cover_path.is_file():
                ver = _cover_version(cover_path, float(rec.get("fetchedAt") or 0))
                return f"/api/cover/{rj}.jpg?v={ver}"
    dest = cover_target({"rj": rj})
    if dest is not None and dest.is_file() and dest.stat().st_size > 1000:
        return f"/api/cover/{rj}.jpg?v={_cover_version(dest)}"
    return None


def _prefetch_download_cover(rj: str) -> bool:
    rj = str(rj or "").strip().upper()
    if not RJ_FULL_RE.fullmatch(rj):
        return False
    if download_manager is None or download_manager.state_path != DOWNLOADS_PATH:
        return False
    if _cover_url_for(rj):
        return False
    now = time.time()
    force_retry = False
    with _lock:
        works = (globals().get("cache") or {}).get("works") or {}
        rec = works.get(rj)
        if isinstance(rec, dict) and not rec.get("meta"):
            err_at = float(rec.get("errorAt") or 0)
            err_msg = str(rec.get("error") or "")
            ttl = FAIL_TTL if "没有收录" in err_msg else COVER_RETRY_TTL
            if err_at and now - err_at < ttl:
                return False
            if err_at:
                force_retry = True
        if rj in _cover_prefetch_inflight:
            return True
        _cover_prefetch_inflight.add(rj)

    def _run() -> None:
        try:
            ensure_work(rj, force=True) if force_retry else ensure_work(rj)
        except Exception:
            pass
        finally:
            with _lock:
                _cover_prefetch_inflight.discard(rj)

    threading.Thread(target=_run, daemon=True, name=f"rj-dl-cover-{rj}").start()
    return True


def _cached_title_for(rj: str) -> str:
    rj = str(rj or "").strip().upper()
    if not RJ_FULL_RE.fullmatch(rj):
        return ""
    with _lock:
        works = (globals().get("cache") or {}).get("works") or {}
        rec = works.get(rj)
        if isinstance(rec, dict):
            meta = rec.get("meta")
            if isinstance(meta, dict):
                return str(meta.get("title") or "").strip()
    return ""


def _decorate_download_task(task: dict | None) -> dict | None:
    if not isinstance(task, dict):
        return task
    rj = str(task.get("rj") or "").strip().upper()
    title = str(task.get("title") or "").strip()
    if not title or title.upper() == rj:
        cached_title = _cached_title_for(rj)
        if cached_title:
            title = cached_title
    cover = _cover_url_for(rj)
    pending = False if cover else _prefetch_download_cover(rj)
    updated = {**task, "cover": cover, "coverPending": pending}
    if title:
        updated["title"] = title
    return updated


def _decorate_download_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return payload
    if isinstance(payload.get("tasks"), list):
        return {**payload, "tasks": [_decorate_download_task(t) for t in payload["tasks"]]}
    if "task" in payload:
        return {**payload, "task": _decorate_download_task(payload.get("task"))}
    return payload


def download_completed(rj: str) -> None:
    """Make a freshly completed cloud download visible to the library."""
    with _scan_lock:
        _scan_cache.update({"dir": None, "at": 0.0, "data": None})
    log(f"download imported rj={rj}")


def finished_download_times() -> dict[str, float]:
    """Import time for works completed by the built-in download manager."""
    manager = download_manager
    if manager is None:
        return {}
    result: dict[str, float] = {}
    for task in list(getattr(manager, "tasks", {}).values()):
        if task.get("state") != "finished":
            continue
        rj = str(task.get("rj") or "").upper()
        stamp = float(task.get("finishedAt") or task.get("updatedAt") or 0)
        if rj and stamp > result.get(rj, 0):
            result[rj] = stamp
    return result


def log(message: str, level: str = "INFO") -> None:
    stamp = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
    line = f"[{stamp}] {level:<5} {message}"
    try:
        print(line, flush=True)
    except Exception:
        pass


def work_lock(rj: str) -> threading.RLock:
    with _lock:
        lock = _work_locks.get(rj)
        if lock is None:
            lock = threading.RLock()
            _work_locks[rj] = lock
        return lock


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return "asmr.one 没有收录这个 RJ 号"
        if exc.code in (401, 403):
            return f"接口拒绝访问（HTTP {exc.code}），可能需要登录或换网络"
        if exc.code == 400:
            return "RJ 号不被接口接受"
        return f"接口返回 HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "连接超时，请检查网络或代理"
        return "连不上 asmr.one，请检查网络或代理"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "连接超时，请检查网络或代理"
    if isinstance(exc, LookupError):
        return str(exc)
    if isinstance(exc, ValueError):
        return "接口返回了无法解析的数据"
    return f"请求失败：{exc}"


def console_reason(exc: BaseException) -> str:
    """English one-liner for the developer console (the UI keeps Chinese)."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} {exc.reason or ''}".strip()
    if isinstance(exc, urllib.error.URLError):
        return f"URLError {getattr(exc, 'reason', exc)!r}"
    if isinstance(exc, LookupError):
        return "RJ not found on asmr.one"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    return f"{type(exc).__name__}: {exc}"



# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------

def _build_opener_for(mode: str, url: str) -> urllib.request.OpenerDirector:
    if mode == "none":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if mode == "manual":
        clean = url.strip()
        if clean:
            return urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": clean, "https": clean})
            )
    return urllib.request.build_opener()  # 自动读取系统代理


def make_opener(scope: str = "api") -> urllib.request.OpenerDirector:
    if scope == "download":
        mode = config.get("download_proxy", "inherit")
        if mode == "inherit":
            return _build_opener_for(
                str(config.get("proxy", "auto") or "auto"),
                str(config.get("proxy_url") or ""),
            )
        return _build_opener_for(
            str(mode or "inherit"),
            str(config.get("download_proxy_url") or ""),
        )
    return _build_opener_for(
        str(config.get("proxy", "auto") or "auto"),
        str(config.get("proxy_url") or ""),
    )


def http_get(url: str, timeout: float = 25.0, accept: str = "*/*") -> tuple[bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://asmr.one/",
            "Origin": "https://asmr.one",
            "Accept": accept,
            "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
        },
    )
    with make_opener().open(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def fetch_json(path: str) -> dict:
    data, _ = http_get(API_BASE + path, accept="application/json")
    return json.loads(data.decode("utf-8"))


def fetch_meta(rj: str) -> dict:
    """workInfo 为主，404 时用 search 兜底。"""
    try:
        data = fetch_json(f"/api/workInfo/{urllib.parse.quote(rj)}")
        if isinstance(data, dict) and data.get("title"):
            return data
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 404):
            raise
    except ValueError:
        raise

    found = None
    try:
        result = fetch_json(f"/api/search/{urllib.parse.quote(rj)}")
        for work in result.get("works") or []:
            if str(work.get("source_id") or "").upper() == rj.upper():
                found = work
                break
    except Exception:
        found = None

    if not found:
        raise LookupError("asmr.one 没有收录这个 RJ 号")
    if found.get("id"):
        detail = fetch_json(f"/api/workInfo/{found['id']}")
        if isinstance(detail, dict) and detail.get("title"):
            return detail
    return found


def cover_target(rec: dict) -> Path | None:
    meta = rec.get("meta") or {}
    wid = meta.get("id")
    if wid is None:
        digits = re.sub(r"\D", "", str(rec.get("rj") or ""))
        wid = digits.lstrip("0") or digits
    if wid is None:
        return None
    return COVER_DIR / f"{wid}.jpg"


def ensure_cover(rec: dict) -> str | None:
    dest = cover_target(rec)
    if dest is None:
        return None
    if dest.is_file() and dest.stat().st_size > 1000:
        rec["cover"] = dest.name
        return dest.name

    meta = rec.get("meta") or {}
    url = meta.get("mainCoverUrl")
    if not url:
        rec["cover"] = None
        return None
    try:
        data, ctype = http_get(url, timeout=35)
    except Exception as exc:
        log(f"cover download failed rj={rec.get('rj')} field=mainCoverUrl: {console_reason(exc)}", "WARN")
        rec["cover"] = None
        return None
    if len(data) > 1000 and (not ctype or ctype.startswith("image/")):
        try:
            atomic_write(dest, data)
        except Exception as exc:
            log(f"cover write failed rj={rec.get('rj')}: {console_reason(exc)}", "ERROR")
            rec["cover"] = None
            return None
        rec["cover"] = dest.name
        log(f"cover cached rj={rec.get('rj')} file={dest.name} bytes={len(data)}")
        return dest.name
    rec["cover"] = None
    return None


def slim_meta(meta: dict | None) -> dict | None:
    if not meta:
        return None
    circle = meta.get("circle") or {}
    age = str(meta.get("age_category_string") or "").lower()
    if age in ("r18", "r18g", "adult", "nsfw"):
        age = "r18"
    elif age in ("r15", "r-15"):
        age = "r15"
    return {
        "id": meta.get("id"),
        "title": meta.get("title") or "",
        "circle": {
            "id": circle.get("id") or meta.get("circle_id"),
            "name": circle.get("name") or meta.get("name") or "",
        },
        "release": meta.get("release") or meta.get("create_date"),
        "nsfw": bool(meta.get("nsfw")),
        "age_category": age,
        "tags": [t.get("name") for t in (meta.get("tags") or []) if t.get("name")],
        "vas": [v.get("name") for v in (meta.get("vas") or []) if v.get("name")],
        "duration": meta.get("duration") or 0,
        "dl_count": meta.get("dl_count") or 0,
        "rate": meta.get("rate_average_2dp"),
        "rate_count": meta.get("rate_count") or 0,
        "has_subtitle": bool(meta.get("has_subtitle")),
        "source_url": meta.get("source_url"),
    }


def ensure_work(rj: str, force: bool = False) -> dict:
    rj = rj.upper()
    lock = work_lock(rj)
    with lock:
        with _lock:
            rec = cache["works"].get(rj)
            ts = time.time()
            if (
                not force
                and rec
                and rec.get("meta")
                and ts - float(rec.get("fetchedAt") or 0) < META_TTL
            ):
                if not rec.get("cover") or not (COVER_DIR / str(rec.get("cover"))).is_file():
                    ensure_cover(rec)
                    mark_dirty()
                log(f"meta rj={rj} source=cache age={(ts - float(rec.get('fetchedAt') or 0)) / 86400:.1f}d")
                return json.loads(json.dumps(rec))
            if (
                not force
                and rec
                and not rec.get("meta")
                and ts - float(rec.get("errorAt") or 0) < FAIL_TTL
            ):
                log(f"meta rj={rj} source=cache state=error retry_after={FAIL_TTL / 3600:.0f}h")
                return json.loads(json.dumps(rec))

        started = time.perf_counter()
        log(f"meta rj={rj} fetch=start")
        try:
            meta = fetch_meta(rj)
        except Exception as exc:
            message = describe_error(exc)
            log(f"meta rj={rj} fetch=failed {console_reason(exc)}", "ERROR")
            with _lock:
                rec = cache["works"].setdefault(
                    rj, {"rj": rj, "meta": None, "fetchedAt": 0.0, "cover": None}
                )
                rec["error"] = message
                rec["errorAt"] = time.time()
                mark_dirty()
            save_cache()
            return json.loads(json.dumps(rec))

        with _lock:
            old = cache["works"].get(rj) or {}
            rec = {
                "rj": rj,
                "meta": meta,
                "fetchedAt": time.time(),
                "error": None,
                "errorAt": 0.0,
                "cover": old.get("cover"),
            }
            cache["works"][rj] = rec
            mark_dirty()

        try:
            ensure_cover(rec)
        except Exception as exc:
            log(f"cover rj={rj} failed {console_reason(exc)}", "ERROR")
        mark_dirty()
        save_cache()
        log(
            f"meta rj={rj} fetch=ok elapsed={time.perf_counter() - started:.2f}s "
            f"title={(meta.get('title') or '')[:52]!r}"
        )
        return json.loads(json.dumps(rec))


# ---------------------------------------------------------------------------
# 扫描（只扫顶层）
# ---------------------------------------------------------------------------

def folder_stats(folder: Path, force: bool = False) -> tuple[int, int, float]:
    """统计一个 RJ 文件夹的总大小、文件数和最新文件时间。"""
    key = str(folder)
    try:
        folder_mtime = float(folder.stat().st_mtime)
    except OSError:
        folder_mtime = 0.0
    cached = _folder_stats_cache.get(key)
    if not force and cached and cached[0] == folder_mtime:
        return cached[1]

    total = 0
    count = 0
    newest = 0.0
    skip = {"node_modules", "__pycache__", ".git", "$recycle.bin", "system volume information"}
    stack = [folder]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                children = list(iterator)
        except OSError:
            continue
        for entry in children:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not entry.name.startswith(".") and entry.name.lower() not in skip:
                        stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    stat = entry.stat(follow_symlinks=False)
                    total += int(stat.st_size)
                    count += 1
                    newest = max(newest, float(stat.st_mtime))
            except OSError:
                continue
    result = (total, count, newest)
    _folder_stats_cache[key] = (folder_mtime, result)
    return result


def scan_folder(dir_str: str, force: bool = False, *, with_sizes: bool | None = None) -> dict:
    root = Path(os.path.expandvars(os.path.expanduser(str(dir_str)))).resolve()
    result = {
        "dir": str(root),
        "exists": root.is_dir(),
        "error": None,
        "groups": {},
        "scannedAt": time.time(),
        "count": 0,
    }
    if not result["exists"]:
        result["error"] = "文件夹不存在，请重新选择"
        return result

    if force:
        _folder_stats_cache.clear()

    nested = bool(config.get("scan_nested", True))
    if with_sizes is None:
        with_sizes = bool(config.get("scan_sizes", False))
    groups: dict[str, dict] = {}
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError as exc:
            if current == root:
                result["error"] = f"无法读取文件夹：{exc}"
            continue

        for entry in entries:
            result["count"] += 1
            name = entry.name
            if name.startswith(".") or name.startswith("$"):
                continue
            match = RJ_RE.search(name)

            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            if match:
                # Stop at the RJ folder: nested folders are never treated as works.
                if is_dir:
                    if with_sizes:
                        total, file_count, newest = folder_stats(Path(entry.path), force=force)
                        known = True
                    else:
                        total, file_count, newest = 0, 0, float(stat.st_mtime)
                        known = False
                    item = {
                        "name": name,
                        "path": str(Path(entry.path)),
                        "kind": "folder",
                        "size": total,
                        "fileCount": file_count,
                        "newestMtime": newest,
                        "mtime": float(stat.st_mtime),
                        "sizeKnown": known,
                        "fileCountKnown": known,
                    }
                elif is_file and Path(name).suffix.lower() in ARCHIVE_EXTS:
                    item = {
                        "name": name,
                        "path": str(Path(entry.path)),
                        "kind": Path(name).suffix.lower().lstrip("."),
                        "size": int(stat.st_size),
                        "fileCount": 1,
                        "newestMtime": float(stat.st_mtime),
                        "mtime": float(stat.st_mtime),
                        "sizeKnown": True,
                        "fileCountKnown": True,
                    }
                else:
                    continue

                rj = "RJ" + match.group(1)
                group = groups.setdefault(
                    rj, {"rj": rj, "files": [], "size": 0, "mtime": 0.0, "newestMtime": 0.0}
                )
                group["files"].append(item)
                group["size"] += int(item["size"])
                group["mtime"] = max(group["mtime"], float(item["mtime"]))
                group["newestMtime"] = max(
                    group["newestMtime"], float(item.get("newestMtime") or item["mtime"])
                )
                continue

            if nested and is_dir:
                stack.append(Path(entry.path))

    for group in groups.values():
        files = sorted(group["files"], key=lambda f: f["mtime"], reverse=True)
        group["allFiles"] = list(files)
        group["duplicateCount"] = len(files)
        group["duplicateNames"] = [str(item.get("name") or "") for item in files]
        folders = [item for item in files if item["kind"] == "folder"]
        if folders:
            group["files"] = folders
            group["size"] = sum(int(item.get("size") or 0) for item in folders)
            group["mtime"] = max(float(item.get("mtime") or 0) for item in folders)
        else:
            group["files"] = files
        group["sizeKnown"] = all(bool(item.get("sizeKnown", True)) for item in group["files"])
        group["fileCountKnown"] = all(bool(item.get("fileCountKnown", True)) for item in group["files"])
        group["fileCount"] = sum(int(item.get("fileCount") or 0) for item in group["files"])
        group["hasFolder"] = bool(group["files"] and group["files"][0]["kind"] == "folder")
        group["files"].sort(key=lambda f: f["mtime"], reverse=True)

    result["groups"] = groups
    return result


def check_download_local(rj: str) -> None:
    scan = scan_folder(config.get("scan_dir") or "", with_sizes=False)
    if scan.get("error"):
        raise DownloadConflict(scan["error"])
    number = int(rj[2:])
    if any(int(local_rj[2:]) == number for local_rj in scan["groups"]):
        raise DownloadConflict(f"{rj} 已存在于本地收藏，禁止重复下载")


def get_scan(force: bool = False) -> dict:
    dir_str = config.get("scan_dir") or ""
    with _scan_lock:
        data = _scan_cache["data"]
        if (
            not force
            and data
            and _scan_cache["dir"] == dir_str
            and time.time() - _scan_cache["at"] < SCAN_TTL
        ):
            return data
        started = time.perf_counter()
        data = scan_folder(dir_str, force=force)
        _scan_cache.update({"dir": dir_str, "at": time.time(), "data": data})
        groups = data.get("groups") or {}
        duplicates = [rj for rj, group in groups.items() if int(group.get("duplicateCount") or 0) > 1]
        if data.get("error"):
            log(f"scan dir={dir_str} failed exists={data['exists']}", "ERROR")
        else:
            log(
                f"scan dir={data['dir']} entries={data['count']} works={len(groups)} "
                f"duplicates={len(duplicates)} elapsed={(time.perf_counter() - started) * 1000:.1f}ms"
            )
        if duplicates:
            log(f"scan duplicate rj={', '.join(duplicates)}", "WARN")
        return data


def prefetch_status() -> dict:
    works = list(cache.get("works", {}).values())
    cached = sum(1 for rec in works if rec.get("meta"))
    known = len(works)
    with _prefetch_lock:
        queue = _prefetch["queue"]
        current = _prefetch["current"]
        done = int(_prefetch["done"])
        failed = int(_prefetch["failed"])
        return {
            "running": bool(_prefetch["running"]),
            "workers": int(_prefetch["running"]),
            "pending": len(queue) + len(current),
            "total": int(_prefetch["total"]),
            "done": done,
            "failed": failed,
            "current": sorted(current)[:4],
            "cached": cached,
            "known": known,
        }


def _start_prefetch_workers(count: int) -> None:
    for _ in range(count):
        with _prefetch_lock:
            _prefetch["running"] += 1
        threading.Thread(target=_prefetch_worker, daemon=True, name="rj-prefetch").start()


def _prefetch_worker() -> None:
    while True:
        with _prefetch_lock:
            if not _prefetch["queue"]:
                _prefetch["running"] = max(0, _prefetch["running"] - 1)
                return
            rj = _prefetch["queue"].pop(0)
            _prefetch["queued"].discard(rj)
            _prefetch["current"].add(rj)
        try:
            rec = ensure_work(rj)
            with _prefetch_lock:
                if rec.get("meta"):
                    _prefetch["done"] += 1
                else:
                    _prefetch["failed"] += 1
        except Exception as exc:
            log(f"prefetch rj={rj} failed {console_reason(exc)}", "ERROR")
            with _prefetch_lock:
                _prefetch["failed"] += 1
        finally:
            with _prefetch_lock:
                _prefetch["current"].discard(rj)
        time.sleep(PREFETCH_DELAY)


def enqueue_prefetch(scan: dict | None = None) -> None:
    if scan is None:
        scan = get_scan()
    pending: list[tuple[float, str]] = []
    now = time.time()
    with _lock:
        for rj, group in (scan.get("groups") or {}).items():
            rec = cache["works"].get(rj) or {}
            if rec.get("meta"):
                continue
            if float(rec.get("errorAt") or 0) > 0 and now - float(rec["errorAt"]) < FAIL_TTL:
                continue
            pending.append((float(group.get("mtime") or 0), rj))
    pending.sort(reverse=True)

    start = 0
    with _prefetch_lock:
        if _prefetch["running"] == 0 and not _prefetch["queue"] and not _prefetch["current"]:
            _prefetch.update({"total": 0, "done": 0, "failed": 0, "startedAt": now})
        for _, rj in pending:
            if rj in _prefetch["queued"] or rj in _prefetch["current"]:
                continue
            _prefetch["queue"].append(rj)
            _prefetch["queued"].add(rj)
            _prefetch["total"] += 1
        if _prefetch["running"] == 0 and _prefetch["queue"]:
            start = min(PREFETCH_WORKERS, len(_prefetch["queue"]))
    if start:
        _start_prefetch_workers(start)


def prefetch_bootstrap() -> None:
    time.sleep(1.0)
    try:
        enqueue_prefetch()
    except Exception as exc:
        log(f"prefetch bootstrap failed {console_reason(exc)}", "ERROR")


def public_work(group: dict, rec: dict | None) -> dict:
    rec = rec or {}
    meta = slim_meta(rec.get("meta"))
    ts = time.time()
    error_at = float(rec.get("errorAt") or 0)
    meta_at = float(rec.get("fetchedAt") or 0)
    cover = rec.get("cover")
    cover_path = (COVER_DIR / str(cover)) if cover else None
    has_cover = bool(cover_path is not None and cover_path.is_file())
    return {
        "rj": group["rj"],
        "files": group["files"],
        "allFiles": list(group.get("allFiles") or group["files"]),
        "size": group["size"],
        "mtime": group["mtime"],
        "newestMtime": float(group.get("newestMtime") or group["mtime"]),
        "fileCount": int(group.get("fileCount") or 0),
        "fileCountKnown": bool(group.get("fileCountKnown", True)),
        "hasFolder": bool(group.get("hasFolder")),
        "sizeKnown": bool(group.get("sizeKnown", True)),
        "duplicateCount": int(group.get("duplicateCount") or len(group.get("files") or [])),
        "duplicateNames": list(group.get("duplicateNames") or []),
        "meta": meta,
        "fetchedAt": meta_at,
        "hasCover": has_cover,
        "cover": (
            f"/api/cover/{group['rj']}.jpg?v={_cover_version(cover_path, meta_at)}"
            if has_cover and cover_path is not None
            else None
        ),
        "error": rec.get("error"),
        "needsFetch": not meta and not (error_at and ts - error_at < FAIL_TTL),
        "integrity": latest_integrity(group["rj"]),
        "integrityHistory": integrity_history(group["rj"]),
    }


def catalog_entry(group: dict, rec: dict | None) -> dict:
    """Lightweight row used for filtering/facets without serializing every file."""
    rec = rec or {}
    meta = slim_meta(rec.get("meta"))
    return {
        "rj": group["rj"],
        "size": group["size"],
        "mtime": group["mtime"],
        "newestMtime": float(group.get("newestMtime") or group["mtime"]),
        "fileNames": [item.get("name") or "" for item in group.get("files") or []],
        "hasFolder": bool(group.get("hasFolder")),
        "fileCount": int(group.get("fileCount") or 0),
        "fileCountKnown": bool(group.get("fileCountKnown", True)),
        "sizeKnown": bool(group.get("sizeKnown", True)),
        "duplicateCount": int(group.get("duplicateCount") or len(group.get("files") or [])),
        "duplicateNames": list(group.get("duplicateNames") or []),
        "meta": meta,
        "error": rec.get("error"),
        "needsFetch": not meta and not (
            rec.get("errorAt") and time.time() - float(rec["errorAt"]) < FAIL_TTL
        ),
        "integrity": latest_integrity(group["rj"]),
    }


def build_library(
    force_scan: bool = False,
    page: int = 1,
    page_size: int = 24,
    query: str = "",
    sort: str = "mtime",
    circle: str = "all",
    tag: str = "all",
) -> dict:
    scan = get_scan(force=force_scan)
    enqueue_prefetch(scan)
    finished_times = finished_download_times()
    entries = []
    with _lock:
        for group in scan["groups"].values():
            entry = catalog_entry(group, cache["works"].get(group["rj"]))
            downloaded_at = finished_times.get(group["rj"], 0)
            entry["downloadedAt"] = downloaded_at
            entry["sortTime"] = max(
                downloaded_at,
                float(entry.get("newestMtime") or 0),
                float(entry.get("mtime") or 0),
            )
            entries.append(entry)

    all_entries = list(entries)
    circle_counts: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    for work in all_entries:
        meta = work.get("meta") or {}
        name = (meta.get("circle") or {}).get("name")
        if name:
            circle_counts[name] = circle_counts.get(name, 0) + 1
        for item in meta.get("tags") or []:
            tag_counts[item] = tag_counts.get(item, 0) + 1

    filtered = all_entries
    if circle != "all":
        filtered = [
            w for w in filtered
            if ((w.get("meta") or {}).get("circle") or {}).get("name") == circle
        ]
    if tag != "all":
        filtered = [
            w for w in filtered
            if tag in ((w.get("meta") or {}).get("tags") or [])
        ]
    needle = query.strip().casefold()
    if needle:
        def matches(work):
            meta = work.get("meta") or {}
            haystack = "\n".join([
                work.get("rj", ""),
                str(meta.get("title") or ""),
                str((meta.get("circle") or {}).get("name") or ""),
                " ".join(meta.get("tags") or []),
                " ".join(str(name or "") for name in work.get("fileNames") or []),
            ]).casefold()
            return needle in haystack
        filtered = [w for w in filtered if matches(w)]

    sorters = {
        "mtime": lambda w: (w.get("sortTime") or 0, w.get("rj") or ""),
        "release": lambda w: (
            str(((w.get("meta") or {}).get("release") or "")),
            w.get("sortTime") or 0,
        ),
        "title": lambda w: str(((w.get("meta") or {}).get("title") or w.get("rj") or "")).casefold(),
        "size": lambda w: w.get("size") or 0,
    }
    if sort not in sorters:
        sort = "mtime"
    reverse = sort in ("mtime", "release", "size")
    filtered.sort(key=sorters[sort], reverse=reverse)

    page_size = max(1, min(100, int(page_size or 24)))
    pages = max(1, (len(filtered) + page_size - 1) // page_size)
    page = max(1, min(int(page or 1), pages))
    start = (page - 1) * page_size
    page_entries = filtered[start:start + page_size]
    with _lock:
        page_works = [
            public_work(scan["groups"][entry["rj"]], cache["works"].get(entry["rj"]))
            for entry in page_entries
        ]
    circles = set(circle_counts)
    return {
        "ok": True,
        "scan": {
            "dir": scan["dir"],
            "exists": scan["exists"],
            "error": scan["error"],
            "scannedAt": scan["scannedAt"],
            "count": scan["count"],
        },
        "config": {
            "scan_dir": config.get("scan_dir"),
            "proxy": config.get("proxy"),
            "proxy_url": config.get("proxy_url"),
            "download_proxy": config.get("download_proxy", "inherit"),
            "download_proxy_url": config.get("download_proxy_url", ""),
            "download_concurrency": int(config.get("download_concurrency") or 2),
            "download_file_concurrency": int(config.get("download_file_concurrency") or 1),
            "scan_nested": bool(config.get("scan_nested", True)),
            "scan_sizes": bool(config.get("scan_sizes", False)),
        },
        "dataDir": str(DATA_DIR),
        "dataSize": dir_size(DATA_DIR),
        "works": page_works,
        "prefetch": prefetch_status(),
        "pagination": {
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "total": len(filtered),
        },
        "facets": {
            "circles": [
                {"name": name, "count": count}
                for name, count in sorted(
                    circle_counts.items(), key=lambda item: (-item[1], item[0].casefold())
                )
            ],
            "tags": [
                {"name": name, "count": count}
                for name, count in sorted(
                    tag_counts.items(), key=lambda item: (-item[1], item[0].casefold())
                )
            ],
        },
        "stats": {
            "total": len(all_entries),
            "circles": len(circles),
            "size": sum(w["size"] for w in all_entries),
            "sizeKnown": sum(1 for w in all_entries if w.get("sizeKnown", True)),
            "fileCountKnown": sum(1 for w in all_entries if w.get("fileCountKnown", True)),
            "cached": sum(1 for w in all_entries if w["meta"]),
        },
    }


# ---------------------------------------------------------------------------
# Local files / media
# ---------------------------------------------------------------------------

def rj_folder(rj: str) -> Path | None:
    group = get_scan()["groups"].get(rj.upper())
    if not group:
        return None
    for item in group["files"]:
        if item.get("kind") == "folder":
            folder = Path(item["path"]).resolve()
            if folder.is_dir():
                return folder
    return None


def safe_child(base: Path, rel: str) -> Path:
    if "\x00" in rel:
        raise ValueError("invalid path")
    target = (base / rel.replace("\\", "/")).resolve()
    if target != base and base not in target.parents:
        raise PermissionError("path escapes collection folder")
    return target


_NATURAL_CHUNK_RE = re.compile(r"(\d+)")


def natural_sort_key(text: str) -> tuple:
    parts = _NATURAL_CHUNK_RE.split(str(text or ""))
    return tuple(
        (0, int(part), len(part)) if part.isdigit() else (1, part.casefold(), 0)
        for part in parts if part
    )


def list_files(rj: str, rel: str = "") -> dict:
    base = rj_folder(rj)
    if base is None:
        return {"ok": False, "error": "这个作品只有压缩包，解压成 RJ 文件夹后才能浏览文件"}
    try:
        target = safe_child(base, rel)
    except (ValueError, PermissionError):
        return {"ok": False, "error": "路径不合法"}
    if not target.is_dir():
        return {"ok": False, "error": "文件夹不存在"}

    entries = []
    try:
        with os.scandir(target) as iterator:
            children = list(iterator)
    except OSError as exc:
        return {"ok": False, "error": f"无法读取文件夹：{exc}"}

    for entry in children:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_symlink():
                continue
            is_dir = entry.is_dir(follow_symlinks=False)
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        path = Path(entry.path).resolve()
        try:
            item_rel = path.relative_to(base).as_posix()
        except ValueError:
            continue
        ext = "" if is_dir else Path(entry.name).suffix.lower()
        is_audio = (not is_dir) and ext in AUDIO_EXTS
        file_query = urllib.parse.urlencode({"rj": rj.upper(), "path": item_rel})
        entries.append({
            "name": entry.name,
            "path": item_rel,
            "kind": "folder" if is_dir else ("audio" if is_audio else "file"),
            "size": None if is_dir else int(stat.st_size),
            "mtime": float(stat.st_mtime),
            "ext": ext.lstrip("."),
            "url": "/api/stream?" + file_query if is_audio else None,
            "previewUrl": "/api/preview?" + file_query if ext in PREVIEW_MIME else None,
        })

    entries.sort(key=lambda item: (item["kind"] != "folder", natural_sort_key(item["name"])))
    current = target.relative_to(base).as_posix()
    if current == ".":
        current = ""
    parent = ""
    if current:
        parent = "/".join(current.split("/")[:-1])
    return {
        "ok": True,
        "rj": rj.upper(),
        "base": base.name,
        "path": current,
        "parent": parent,
        "entries": entries,
    }


def text_preview_charset(path: Path) -> str:
    with path.open("rb") as stream:
        sample = stream.read(32768)
    if sample.startswith(codecs.BOM_UTF16_LE):
        return "utf-16le"
    if sample.startswith(codecs.BOM_UTF16_BE):
        return "utf-16be"
    for decoder, charset in (("utf-8", "utf-8"), ("cp932", "shift_jis"), ("gb18030", "gb18030")):
        try:
            codecs.getincrementaldecoder(decoder)().decode(sample, final=len(sample) < 32768)
        except UnicodeDecodeError:
            continue
        return charset
    return "utf-8"


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header:
        return 0, max(0, size - 1)
    match = re.match(r"bytes=(\d*)-(\d*)$", header.strip())
    if not match:
        return None
    first, last = match.group(1), match.group(2)
    if not first and not last:
        return None
    if first:
        start = int(first)
        end = int(last) if last else size - 1
    else:
        suffix = int(last)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        end = size - 1
    if start >= size or start > end:
        return None
    return start, min(end, size - 1)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class RJHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = "RJLibrary/1.0"
    protocol_version = "HTTP/1.1"

    def parse_request(self):
        self._request_started = None
        ok = super().parse_request()
        # Start the handler timer after the request line/headers are read.
        # Starting it in handle_one_request() would include keep-alive idle
        # time and make trivial API calls look like they take seconds.
        self._request_started = time.perf_counter()
        return ok

    def log_request(self, code="-", size="-"):
        try:
            status = int(code.value) if isinstance(code, HTTPStatus) else int(code)
        except Exception:
            status = 0
        path = getattr(self, "path", "")
        if status < 400 and (path.startswith("/vendor/") or path.startswith("/node_modules/")):
            return
        if status < 400 and self.command == "GET" and path.split("?", 1)[0] == "/api/integrity":
            return
        started = getattr(self, "_request_started", None)
        elapsed = (time.perf_counter() - started) * 1000 if started else 0.0
        client = f" client={self.client_address[0]}" if path.startswith("/api/downloads") else ""
        referer = self.headers.get("Referer", "") if path.startswith("/api/downloads") else ""
        source = f" referer={referer}" if referer else ""
        log(f"HTTP {getattr(self, 'command', '?')} {path} -> {status} ({elapsed:.1f}ms){client}{source}")

    def _send(self, data: bytes, ctype: str, status: int = 200,
              cache_control: str = "no-store", extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if self.command == "POST" and status >= 400:
            # Rejections can happen before the body has been read.
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, data, status: int = 200, extra: dict | None = None) -> None:
        self._send(json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", status, extra=extra)

    def _error(self, message: str, status: int = 500) -> None:
        self._json({"ok": False, "error": message}, status)

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(DEVICE_COOKIE)
            return morsel.value if morsel else ""
        except Exception:
            return ""

    def _device_cookie(self, token: str, max_age: int = DEVICE_TTL) -> str:
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return (
            f"{DEVICE_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={max_age}{secure}"
        )

    def _authorized(self) -> bool:
        return self._is_local() or device_for_token(self._cookie_token()) is not None

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._error("这台设备还没有配对", 401)
        return False

    def _is_public_api(self, path: str) -> bool:
        return path in {
            "/api/ping",
            "/api/auth/status",
            "/api/auth/pair",
            "/api/auth/logout",
        }


    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ValueError("request body too large")
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def _auth_status(self) -> None:
        device = device_for_token(self._cookie_token())
        pin = _auth.get("pin") or {}
        self._json({
            "ok": True,
            "paired": self._is_local() or device is not None,
            "local": self._is_local(),
            "device": {"name": device.get("name", "")} if device else None,
            "pairing": bool(pin and pin.get("expires", 0) > time.time()),
        })

    def _auth_pin(self) -> None:
        if not self._is_local():
            self._error("配对码只显示在主机上", 403)
            return
        data = issue_pin()
        self._json({"ok": True, "pin": data["pin"], "expires": data["expires"]})

    def _auth_new_pin(self) -> None:
        if not self._is_local():
            self._error("配对码只显示在主机上", 403)
            return
        data = issue_pin(force=True)
        self._json({"ok": True, "pin": data["pin"], "expires": data["expires"]})

    def _auth_devices(self) -> None:
        if not self._is_local():
            self._error("设备列表只允许在主机上查看", 403)
            return
        current = hashlib.sha256(self._cookie_token().encode("utf-8")).hexdigest()
        devices = device_list()
        for device in devices:
            device["current"] = bool(current) and hmac.compare_digest(device["id"], current)
        self._json({"ok": True, "devices": devices})

    def _auth_pair(self) -> None:
        ip = self.client_address[0]
        if not pair_allowed(ip):
            self._error("配对尝试过多，请稍后再试", 429)
            return
        data = self._read_json()
        pin = str(data.get("pin") or "").strip()
        if not verify_pin(pin):
            pair_failed(ip)
            self._error("配对码错误或已过期", 403)
            return
        name = str(data.get("name") or "").strip()
        if not name:
            name = "Unknown device"
        token = add_device(name, ip)
        self._json(
            {"ok": True, "device": {"name": name}},
            extra={"Set-Cookie": self._device_cookie(token)},
        )

    def _auth_logout(self) -> None:
        token = self._cookie_token()
        if token:
            revoke_device(hashlib.sha256(token.encode("utf-8")).hexdigest())
        self._json(
            {"ok": True},
            extra={"Set-Cookie": self._device_cookie("", max_age=0)},
        )

    def _auth_revoke(self) -> None:
        if not self._is_local():
            self._error("设备管理只允许在主机上操作", 403)
            return
        data = self._read_json()
        digest = str(data.get("id") or "")
        self._json({"ok": revoke_device(digest)})

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/auth/status":
                self._auth_status()
                return
            if path == "/api/auth/pin":
                self._auth_pin()
                return
            if path == "/api/auth/devices":
                self._auth_devices()
                return
            if path.startswith("/api/") and not self._is_public_api(path):
                if not self._require_auth():
                    return

            if path == "/api/ping":
                self._json({"ok": True, "app": "rj-library"})
            elif path == "/api/prefetch":
                self._json({"ok": True, **prefetch_status()})
            elif path in ("/api/downloads", "/api/downloads/completed"):
                if download_manager is None:
                    self._error("下载管理器尚未启动", 503)
                elif path == "/api/downloads/completed":
                    self._json({"ok": True, **download_manager.completion_snapshot()})
                else:
                    try:
                        page = int(query.get("page", ["1"])[0])
                        page_size = int(query.get("page_size", ["24"])[0])
                    except ValueError:
                        page, page_size = 1, 24
                    self._json(_decorate_download_payload(
                        download_manager.list_tasks(page, page_size)
                    ))
            elif path == "/api/integrity":
                if integrity_queue is None:
                    self._error("云端校验服务尚未启动", 503)
                else:
                    try:
                        after = int(query.get("after", ["0"])[0])
                    except ValueError:
                        after = 0
                    self._json(integrity_queue.snapshot(
                        query.get("id", [""])[0], query.get("afterId", [""])[0], after,
                    ))
            elif path == "/api/remote/tracks":
                if download_manager is None:
                    self._error("下载管理器尚未启动", 503)
                else:
                    rj = query.get("rj", [""])[0].strip().upper()
                    force = query.get("force", ["0"])[0] in ("1", "true", "yes")
                    try:
                        if not RJ_FULL_RE.fullmatch(rj):
                            raise ValueError("RJ 号格式不正确")
                        check_download_local(rj)
                        download_manager.check_active_conflict(rj)
                        catalog = download_manager.fetch_catalog(rj, force=force)
                        if isinstance(catalog, dict) and (not catalog.get("title") or str(catalog.get("title")).upper() == rj):
                            cached_title = _cached_title_for(rj)
                            if cached_title:
                                catalog = {**catalog, "title": cached_title}
                        self._json(catalog)
                    except ValueError as exc:
                        self._error(str(exc), 400)
                    except DownloadConflict as exc:
                        self._error(str(exc), 409)
                    except DownloadError as exc:
                        self._error(str(exc), 502)
            elif path == "/api/config":
                self._json({
                    "ok": True,
                    "config": config,
                    "dataDir": str(DATA_DIR),
                    "dataSize": dir_size(DATA_DIR),
                })
            elif path == "/api/library":
                force = query.get("scan", ["0"])[0] in ("1", "true", "yes")
                try:
                    page = int(query.get("page", ["1"])[0])
                    page_size = int(query.get("page_size", ["24"])[0])
                except ValueError:
                    page, page_size = 1, 24
                self._json(build_library(
                    force_scan=force,
                    page=page,
                    page_size=page_size,
                    query=query.get("q", [""])[0],
                    sort=query.get("sort", ["mtime"])[0],
                    circle=query.get("circle", ["all"])[0],
                    tag=query.get("tag", ["all"])[0],
                ))
            elif path == "/api/files":
                self._serve_files(query)
            elif path == "/api/subtitles":
                self._serve_subtitles(query)
            elif path == "/api/favorites":
                try:
                    page = int(query.get("page", ["1"])[0])
                    page_size = int(query.get("page_size", ["24"])[0])
                except ValueError:
                    page, page_size = 1, 24
                self._json(public_favorites(page, page_size))
            elif path == "/api/stream":
                self._serve_stream(query)
            elif path == "/api/preview":
                self._serve_stream(query, preview=True)
            elif path.startswith("/api/work/"):
                rj = path[len("/api/work/"):].strip("/").upper()
                if not RJ_FULL_RE.match(rj):
                    self._error("RJ 号格式不正确", 400)
                    return
                force = query.get("force", ["0"])[0] in ("1", "true", "yes")
                rec = ensure_work(rj, force=force)
                self._json({
                    "ok": bool(rec.get("meta")),
                    "work": public_work(
                        {"rj": rj, "files": [], "size": 0, "mtime": 0}, rec
                    ),
                    "error": rec.get("error"),
                })
            elif path.startswith("/api/cover/"):
                self._serve_cover(path)
            elif path == "/api/test":
                self._serve_test()
            else:
                self._serve_static(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            log(f"GET {self.path} failed: {console_reason(exc)}", "ERROR")
            traceback.print_exc()
            try:
                self._error(f"服务器内部错误：{exc}", 500)
            except Exception:
                pass

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        try:
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path == "/api/auth/pair":
                self._auth_pair()
                return
            if path == "/api/auth/pin":
                self._auth_new_pin()
                return
            if path == "/api/auth/logout":
                self._auth_logout()
                return
            if path == "/api/auth/revoke":
                self._auth_revoke()
                return
            if path.startswith("/api/") and not self._is_public_api(path):
                if not self._require_auth():
                    return
            if path == "/api/config":
                self._update_config()
            elif path == "/api/downloads":
                self._create_download()
            elif path == "/api/downloads/control":
                self._control_download()
            elif path == "/api/integrity":
                self._verify_integrity()
            elif path == "/api/integrity/repair":
                self._create_download(repair=True)
            elif path == "/api/favorites":
                self._toggle_favorite()
            elif path == "/api/reveal":
                self._reveal()
            elif path == "/api/test":
                self._serve_test()
            else:
                self._error("接口不存在", 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            log(f"POST {self.path} failed: {console_reason(exc)}", "ERROR")
            traceback.print_exc()
            try:
                self._error(f"服务器内部错误：{exc}", 500)
            except Exception:
                pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, HEAD, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_cover(self, path: str):
        name = path[len("/api/cover/"):]
        if name.lower().endswith(".jpg"):
            name = name[:-4]
        rj = urllib.parse.unquote(name).strip().upper()
        if not RJ_FULL_RE.match(rj):
            self._error("RJ 号格式不正确", 400)
            return
        with _lock:
            rec = cache["works"].get(rj)
        cover: str | None = None
        if rec and rec.get("meta"):
            with work_lock(rj):
                cover = ensure_cover(rec)
                save_cache()
        else:
            direct = cover_target({"rj": rj})
            if direct is not None and direct.is_file() and direct.stat().st_size > 1000:
                cover = direct.name
            else:
                self._error("没有这个 RJ 的元数据", 404)
                return
        if not cover:
            self._error("封面不存在", 404)
            return
        target = (COVER_DIR / str(cover)).resolve()
        if COVER_DIR.resolve() not in target.parents or not target.is_file():
            self._error("封面不存在", 404)
            return
        try:
            self._send(target.read_bytes(), "image/jpeg",
                       cache_control="public, max-age=604800")
        except OSError:
            self._error("封面读取失败", 500)

    def _serve_files(self, query: dict):
        rj = (query.get("rj", [""])[0] or "").strip().upper()
        if not RJ_FULL_RE.match(rj):
            self._error("RJ 号格式不正确", 400)
            return
        rel = (query.get("path", [""])[0] or "").strip()
        self._json(list_files(rj, rel))

    def _serve_subtitles(self, query: dict):
        rj = (query.get("rj", [""])[0] or "").strip().upper()
        if not RJ_FULL_RE.fullmatch(rj):
            self._error("RJ 号格式不正确", 400)
            return
        root = rj_folder(rj)
        if root is None:
            self._error("这个作品没有可浏览的文件夹", 404)
            return
        reading = "subtitle" in query
        rel = query.get("subtitle" if reading else "audio", [""])[0]
        try:
            path = safe_child(root, rel)
        except (ValueError, PermissionError, RuntimeError):
            self._error("路径不合法", 403)
            return
        extensions = SUBTITLE_EXTS if reading else AUDIO_EXTS
        if path.suffix.lower() not in extensions:
            self._error("不支持此文件类型", 400)
            return
        if not path.is_file():
            self._error("文件不存在", 404)
            return
        try:
            result = {"cues": read_subtitle(path)} if reading else {"tracks": matching_subtitles(root, path)}
        except UnicodeError:
            self._error("无法识别字幕编码", 422)
            return
        except ValueError as exc:
            self._error(str(exc), 422)
            return
        except OSError:
            self._error("无法读取字幕文件", 404)
            return
        self._json(result)

    def _serve_stream(self, query: dict, *, preview: bool = False):
        rj = (query.get("rj", [""])[0] or "").strip().upper()
        rel = query.get("path", [""])[0]
        if not RJ_FULL_RE.match(rj):
            self._error("RJ 号格式不正确", 400)
            return
        base = rj_folder(rj)
        if base is None:
            self._error("这个作品没有可浏览的文件夹", 404)
            return
        try:
            target = safe_child(base, rel)
        except (ValueError, PermissionError):
            self._error("路径不合法", 403)
            return
        if not target.is_file():
            self._error("文件不存在", 404)
            return
        ext = target.suffix.lower()
        mime = (PREVIEW_MIME if preview else AUDIO_MIME).get(ext)
        if mime is None:
            self._error("只允许预览 TXT 和图片" if preview else "只允许播放音频文件", 403)
            return
        if ext == ".txt":
            mime += "; charset=" + text_preview_charset(target)

        size = target.stat().st_size
        rng = parse_range(self.headers.get("Range"), size)
        if rng is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end = rng
        partial = bool(self.headers.get("Range")) and size > 0
        length = max(0, end - start + 1)

        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ext == ".svg":
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header(
            "Content-Disposition",
            f"inline; filename*=UTF-8''{urllib.parse.quote(target.name)}",
        )
        self.end_headers()
        if self.command == "HEAD" or length == 0:
            return
        try:
            with target.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _serve_test(self):
        api_started = time.time()
        api_res: dict[str, object]
        api_route = inspect_route(f"{API_BASE}/api/workInfo/RJ331601", make_opener("api"))
        media_url = ""
        try:
            meta = fetch_meta("RJ331601")
            api_res = {
                "ok": True,
                "ms": int((time.time() - api_started) * 1000),
                "title": meta.get("title"),
                "route": api_route,
            }
            if download_manager is not None:
                try:
                    _, files = download_manager.fetch_catalog_files("RJ331601")
                    if files:
                        media_url = str(files[0].get("url") or "")
                except Exception:
                    pass
        except Exception as exc:
            api_res = {
                "ok": False,
                "error": describe_error(exc),
                "ms": int((time.time() - api_started) * 1000),
                "route": api_route,
            }

        dl_started = time.time()
        dl_res: dict[str, object]
        test_url = media_url or "https://raw.kiko-play-niptan.one/"
        dl_opener = make_opener("download")
        dl_route = inspect_route(test_url, dl_opener)
        headers = {
            "User-Agent": USER_AGENT,
            "Origin": "https://asmr.one",
            "Referer": "https://asmr.one/",
            "Accept": "*/*",
        }
        if media_url:
            headers["Range"] = "bytes=0-0"
        req = urllib.request.Request(test_url, headers=headers, method="GET" if media_url else "HEAD")
        try:
            with dl_opener.open(req, timeout=15) as resp:
                if media_url:
                    resp.read(1)
            dl_res = {"ok": True, "ms": int((time.time() - dl_started) * 1000), "route": dl_route}
        except urllib.error.HTTPError as exc:
            if not media_url and exc.code < 500:
                dl_res = {"ok": True, "ms": int((time.time() - dl_started) * 1000), "route": dl_route}
            else:
                dl_res = {
                    "ok": False,
                    "error": describe_error(exc),
                    "ms": int((time.time() - dl_started) * 1000),
                    "route": dl_route,
                }
        except Exception as exc:
            dl_res = {
                "ok": False,
                "error": describe_error(exc),
                "ms": int((time.time() - dl_started) * 1000),
                "route": dl_route,
            }

        log(
            f"test api={'ok' if api_res['ok'] else 'err'} via={api_route['summary']} | "
            f"download={'ok' if dl_res['ok'] else 'err'} via={dl_route['summary']}"
        )

        self._json({
            "ok": bool(api_res["ok"] and dl_res["ok"]),
            "ms": api_res.get("ms", 0),
            "title": api_res.get("title"),
            "error": api_res.get("error") or dl_res.get("error") or "",
            "api": api_res,
            "download": dl_res,
        })

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _update_config(self):
        if not self._is_local():
            self._error("设置只允许在运行服务的主机上修改", 403)
            return
        data = self._read_json()
        new = {
            "scan_dir": str(data.get("scan_dir", config.get("scan_dir")) or "").strip(),
            "proxy": str(data.get("proxy", config.get("proxy")) or "auto"),
            "proxy_url": str(data.get("proxy_url", config.get("proxy_url")) or "").strip(),
            "download_proxy": str(data.get("download_proxy", config.get("download_proxy", "inherit")) or "inherit"),
            "download_proxy_url": str(data.get("download_proxy_url", config.get("download_proxy_url", "")) or "").strip(),
            "download_concurrency": clamp_download_concurrency(
                data.get("download_concurrency", config.get("download_concurrency", 2))
            ),
            "download_file_concurrency": clamp_file_concurrency(
                data.get("download_file_concurrency", config.get("download_file_concurrency", 1))
            ),
            "scan_nested": bool(data.get("scan_nested", config.get("scan_nested", True))),
            "scan_sizes": bool(data.get("scan_sizes", config.get("scan_sizes", False))),
        }
        if not new["scan_dir"]:
            self._error("文件夹不能为空", 400)
            return
        if new["proxy"] not in ("auto", "none", "manual"):
            self._error("代理模式不正确", 400)
            return
        if new["download_proxy"] not in ("inherit", "auto", "none", "manual"):
            self._error("下载代理模式不正确", 400)
            return
        proxy_changed = (
            new["proxy"] != config.get("proxy")
            or new["proxy_url"] != config.get("proxy_url")
        )
        concurrency_changed = (
            new["download_concurrency"] != config.get("download_concurrency")
            or new["download_file_concurrency"] != config.get("download_file_concurrency")
        )
        with _lock:
            config.clear()
            config.update(new)
            _scan_cache.update({"dir": None, "at": 0.0, "data": None})
            if proxy_changed:
                cleared = False
                for rec in (cache.get("works") or {}).values():
                    if isinstance(rec, dict) and not rec.get("meta") and "没有收录" not in str(rec.get("error") or ""):
                        if rec.get("error") or rec.get("errorAt"):
                            rec["error"] = None
                            rec["errorAt"] = 0.0
                            cleared = True
                if cleared:
                    mark_dirty()
        save_config()
        if proxy_changed:
            save_cache()
        if concurrency_changed and download_manager is not None:
            download_manager.notify_concurrency_change()
        log(
            f"config updated scan_dir={new['scan_dir']} proxy={new['proxy']} "
            f"download_proxy={new['download_proxy']} download_concurrency={new['download_concurrency']} "
            f"download_file_concurrency={new['download_file_concurrency']}"
        )
        self._json({"ok": True, "config": config})

    def _verify_integrity(self):
        queue = integrity_queue
        if queue is None:
            self._error("云端校验服务尚未启动", 503)
            return
        data = self._read_json()
        rj = str(data.get("rj") or "").strip().upper() if isinstance(data, dict) else ""
        if not RJ_FULL_RE.fullmatch(rj):
            self._error("RJ 号格式不正确", 400)
            return
        try:
            root, scan_root = integrity_folder(rj)
        except ValueError as exc:
            self._error(str(exc), 409)
            return
        result = queue.enqueue(rj, root, scan_root)
        self._json(result, 202 if result["added"] else 200)

    def _repair_integrity(self, manager: DownloadManager, data: dict):
        rj = str(data.get("rj") or "").strip().upper()
        if not RJ_FULL_RE.fullmatch(rj):
            self._error("RJ 号格式不正确", 400)
            return
        record = latest_integrity(rj)
        if not record or record["status"] != "failed" or not (record.get("missing") or record.get("mismatch")):
            self._error("最新校验记录没有可下载修复的文件", 409)
            return
        if (record.get("taskId") or str(record["completedAt"])) != data.get("recordId"):
            self._error("校验记录已更新，请打开最新记录后再修复", 409)
            return
        if existing := manager.active_repair(rj):
            self._json({"ok": True, "task": existing, "existing": True})
            return
        try:
            root, _ = integrity_folder(rj)
            if record.get("folder") and Path(record["folder"]) != root:
                raise ValueError("本地作品文件夹已变化，请重新校验后再修复")
            base, files = plan_repair(manager, rj, root, record)
            if latest_integrity(rj) is not record:
                raise ValueError("校验记录已更新，请打开最新记录后再修复")
            if not files:
                self._json({"ok": True, "task": None})
                return
            title = (cache["works"].get(rj, {}).get("meta") or {}).get("title")
            result = manager.create_repair(rj, base, files, root, title or rj)
        except (ValueError, OSError) as exc:
            self._error(str(exc), 409)
            return
        except DownloadError as exc:
            self._error(str(exc), 502)
            return
        self._json(_decorate_download_payload(result), 200 if result.get("existing") else 201)

    def _create_download(self, *, repair: bool = False):
        if not self._is_local():
            self._error("云端下载只允许在运行服务的主机上操作", 403)
            return
        manager = download_manager
        if manager is None:
            self._error("下载管理器尚未启动", 503)
            return
        data = self._read_json()
        if not isinstance(data, dict):
            self._error("下载请求格式不正确", 400)
            return
        if repair or "recordId" in data:
            self._repair_integrity(manager, data)
            return
        selected = data.get("selected") or []
        if not isinstance(selected, list):
            self._error("文件选择格式不正确", 400)
            return
        rj = str(data.get("rj") or "").strip().upper()
        if not RJ_FULL_RE.fullmatch(rj):
            self._error("RJ 号格式不正确", 400)
            return
        try:
            result = manager.create_task(
                rj,
                [str(value) for value in selected],
                str(data.get("title") or ""),
                check_local=check_download_local,
            )
        except ValueError as exc:
            self._error(str(exc), 400)
            return
        except DownloadConflict as exc:
            self._error(str(exc), 409)
            return
        except DownloadError as exc:
            self._error(str(exc), 502)
            return
        self._json(_decorate_download_payload(result), 201)

    def _control_download(self):
        if not self._is_local():
            self._error("下载任务只允许在运行服务的主机上操作", 403)
            return
        if download_manager is None:
            self._error("下载管理器尚未启动", 503)
            return
        data = self._read_json()
        action = str(data.get("action") or "").lower()
        try:
            if action in ("pause_all", "resume_all"):
                result = download_manager.control_all(action)
            else:
                result = download_manager.control(
                    str(data.get("id") or ""),
                    action,
                )
        except KeyError as exc:
            self._error(str(exc).strip("'"), 404)
            return
        except ValueError as exc:
            self._error(str(exc), 400)
            return
        self._json(_decorate_download_payload(result))

    def _toggle_favorite(self):
        data = self._read_json()
        if not isinstance(data, dict):
            self._error("请求格式不正确", 400)
            return
        favorite = data.get("favorite")
        if favorite is not None:
            favorite = bool(favorite)
        try:
            page = int(data.get("page") or 1)
            page_size = int(data.get("page_size") or 24)
        except (TypeError, ValueError):
            page, page_size = 1, 24
        try:
            result = toggle_favorite(
                str(data.get("rj") or ""),
                str(data.get("path") or ""),
                str(data.get("name") or ""),
                favorite=favorite,
                page=page,
                page_size=page_size,
            )
        except ValueError as exc:
            self._error(str(exc), 400)
            return
        self._json(result)

    def _reveal(self):
        if not self._is_local():
            self._error("在文件夹中显示只允许在运行服务的主机上使用", 403)
            return
        data = self._read_json()
        target = str(data.get("target") or "")
        rj = str(data.get("rj") or "").upper()
        path: Path | None = None

        if target == "data":
            path = DATA_DIR
        elif target == "scan":
            path = Path(config["scan_dir"]).expanduser()
        elif rj:
            requested_path = str(data.get("path") or "")
            group = get_scan()["groups"].get(rj)
            if group:
                candidates = list(group.get("allFiles") or group.get("files") or [])
                if requested_path:
                    match = next((item for item in candidates if item.get("path") == requested_path), None)
                    if match and Path(match["path"]).exists():
                        path = Path(match["path"])
                else:
                    for item in group["files"]:
                        candidate = Path(item["path"])
                        if candidate.exists():
                            path = candidate
                            break
        if path is None or not path.exists():
            self._error("路径不存在", 404)
            return
        try:
            if os.name == "nt":
                if path.is_dir():
                    subprocess.Popen(["explorer", str(path)])
                else:
                    subprocess.Popen(["explorer", "/select,", str(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(path)] if path.is_file() else ["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path if path.is_dir() else path.parent)])
            self._json({"ok": True})
        except Exception as exc:
            self._error(f"无法打开文件夹：{exc}", 500)

    def _serve_static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        target = (WEB_DIR / rel).resolve()
        web_root = WEB_DIR.resolve()
        if target != web_root and web_root not in target.parents:
            self._error("Not found", 404)
            return
        if not target.is_file():
            if "." not in Path(rel).name:
                target = web_root / "index.html"
            if not target.is_file():
                self._error("Not found", 404)
                return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        try:
            data = target.read_bytes()
        except OSError:
            self._error("Not found", 404)
            return
        if rel.startswith(("vendor/", "node_modules/")):
            if target.suffix in {".js", ".css"}:
                cache_control = "no-cache"
            else:
                cache_control = "public, max-age=31536000, immutable"
        elif rel.startswith(("favicon", "apple-touch-icon", "icon-")) or rel == "manifest.webmanifest":
            cache_control = "no-store"
        else:
            cache_control = (
                "no-cache" if target.suffix in {".html", ".css", ".js"} else "public, max-age=3600"
            )
        self._send(data, ctype, cache_control=cache_control)


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------

def instance_running(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/ping", timeout=1) as resp:
            return json.loads(resp.read().decode("utf-8")).get("app") == "rj-library"
    except Exception:
        return False


def lan_ipv4s() -> list[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.3)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if not ip.startswith("127."):
            ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


def main() -> int:
    global config, cache, download_manager, integrity_queue

    parser = argparse.ArgumentParser(description="RJ 音声库本地服务")
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--lan", action="store_true", help="bind 0.0.0.0 for LAN access")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()

    host = "0.0.0.0" if args.lan else args.host
    local_url_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVER_DIR.mkdir(parents=True, exist_ok=True)
    load_auth()
    load_integrity()
    load_favorites()

    config = dict(DEFAULT_CONFIG)
    loaded = load_json(CONFIG_PATH, {})
    if isinstance(loaded, dict):
        for key in DEFAULT_CONFIG:
            if key in loaded:
                config[key] = loaded[key]

    cache = load_json(CACHE_PATH, {})
    if not isinstance(cache, dict) or not isinstance(cache.get("works"), dict):
        cache = {"version": 1, "works": {}}
    cache.setdefault("version", 1)
    cache.setdefault("works", {})

    download_manager = DownloadManager(
        DOWNLOADS_PATH,
        lambda: str(config.get("scan_dir") or ""),
        make_opener,
        log,
        download_completed,
        download_opener_factory=lambda: make_opener("download"),
        download_concurrency_getter=lambda: int(config.get("download_concurrency") or 2),
        file_concurrency_getter=lambda: int(config.get("download_file_concurrency") or 1),
    )

    atexit.register(save_cache, True)
    atexit.register(download_manager.save, True)

    if instance_running(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        log(f"server already running url={url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0

    issue_pin()
    threading.Thread(target=prefetch_bootstrap, daemon=True, name="rj-prefetch-boot").start()

    httpd = None
    port = args.port
    for candidate in range(args.port, args.port + 20):
        try:
            httpd = RJHTTPServer((host, candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        log(f"no free port in range {args.port}-{args.port + 19}", "ERROR")
        return 1

    integrity_queue = IntegrityQueue(download_manager, save_integrity_record, log)

    local_url = f"http://{local_url_host}:{port}/"
    log("=" * 64)
    log("RJ LIBRARY / local asmr index")
    log(f"python    {platform.python_version()} ({sys.platform})")
    log(f"pid       {os.getpid()}")
    log(f"bind      {host}:{port}")
    log(f"url       {local_url}")
    if host in ("0.0.0.0", "::"):
        for ip in lan_ipv4s():
            log(f"lan       http://{ip}:{port}/")
    log(f"scan_dir  {config['scan_dir']}")
    log(f"data_dir  {DATA_DIR}")
    log(f"cache     {len(cache['works'])} works")
    log(f"downloads {len(download_manager.tasks)} tasks")
    for task in download_manager.tasks.values():
        if task.get("state") not in ("cancelled",):
            _prefetch_download_cover(task.get("rj", ""))
    log("logging   HTTP / scan / meta / cover / media / downloads")
    log("=" * 64)
    if not Path(config["scan_dir"]).expanduser().is_dir():
        log(f"scan_dir does not exist: {config['scan_dir']}", "WARN")

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(local_url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("server stopped (ctrl+c)")
    finally:
        httpd.server_close()
        download_manager.save(force=True)
        save_cache(force=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
