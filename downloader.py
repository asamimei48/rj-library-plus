#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Persistent asmr.one downloader used by RJ Library.

The remote catalogue and integrity flow intentionally follow asmr.one:

* ``/api/tracks/<id>?v=2`` supplies the directory tree and media URLs.
* files are read with HTTP Range requests, two files at a time.
* completed files are hashed with XXH3-128 and verified by the API.

Unlike the browser downloader, data is streamed to ``.part`` files and task
state is persisted, so an interrupted download can continue after a restart.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import heapq
import ipaddress
import itertools
import json
import os
import re
import secrets
import shutil
import socket
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable

import xxhash


API_BASES = (
    "https://api.asmr-300.com",
    "https://api.asmr.one",
    "https://api.asmr-200.com",
)
ORIGIN = "https://asmr.one"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)
INVALID_WINDOWS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_REPLACEMENTS = str.maketrans({
    '<': '＜', '>': '＞', ':': '：', '"': '＂', '/': '／',
    '\\': '＼', '|': '｜', '?': '？', '*': '＊',
})
RESERVED_WINDOWS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
TERMINAL_TASK_STATES = {"finished", "failed", "cancelled"}
DEFAULT_DOWNLOAD_CONCURRENCY = 2
MIN_DOWNLOAD_CONCURRENCY = 1
MAX_DOWNLOAD_CONCURRENCY = 99
DEFAULT_FILE_CONCURRENCY = 1
MIN_FILE_CONCURRENCY = 1
MAX_FILE_CONCURRENCY = 99
MIN_SEGMENT_BYTES = 128 * 1024
REMOTE_VERIFY_SLOT = threading.Lock()


def clamp_download_concurrency(value: object) -> int:
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_DOWNLOAD_CONCURRENCY
    return max(MIN_DOWNLOAD_CONCURRENCY, min(MAX_DOWNLOAD_CONCURRENCY, num))


def clamp_file_concurrency(value: object) -> int:
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_FILE_CONCURRENCY
    return max(MIN_FILE_CONCURRENCY, min(MAX_FILE_CONCURRENCY, num))


class DownloadError(RuntimeError):
    pass


class DownloadConflict(DownloadError):
    pass


class RemoteRateLimited(DownloadError):
    pass


class HashMismatch(DownloadError):
    pass


class DownloadPaused(Exception):
    pass


class DownloadCancelled(Exception):
    pass


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def sanitize_name(value: str) -> str:
    name = str(value).translate(WINDOWS_REPLACEMENTS)
    name = INVALID_WINDOWS.sub(lambda match: f"␀{ord(match.group(0)):02x}", name)
    name = name.replace("\r", "␍").replace("\n", "␊").replace("\t", "␉")
    name = name.rstrip(" .") or "unnamed"
    stem = name.split(".", 1)[0].upper()
    if stem in RESERVED_WINDOWS:
        name = f"_{name}"
    return name[:240]


def repair_path(root: Path, parts: list[str]) -> Path:
    """Check each component before using a path from a repair task."""
    if not root.is_dir() or root.resolve() != root:
        raise ValueError("本地作品文件夹已不可用")
    path = root
    for index, part in enumerate(parts):
        if part in ("", ".", "..") or Path(part).name != part or any(char in part for char in "/\\:\0"):
            raise ValueError("修复目标路径不正确")
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        expected = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"修复路径不是普通文件或文件夹：{path.name}")
    return path


def file_stamp(path: Path) -> list[int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def website_segment_size(size: int) -> int:
    """Match the chunk strategy currently used by asmr.one."""
    kib = 1024
    mib = 1024 * kib
    if size <= 512 * kib:
        return max(1, size)
    if size <= 8 * mib:
        return max(512 * kib, (size + 7) // 8)
    if size <= 450 * mib:
        return (size + 15) // 16
    if size <= 1000 * mib:
        return 500 * mib
    return 1000 * mib


def effective_file_segments(remote_size: int, file_concurrency: int) -> int:
    conc = clamp_file_concurrency(file_concurrency)
    if conc <= 1 or remote_size <= 0:
        return 1
    return max(1, min(conc, remote_size // MIN_SEGMENT_BYTES))


def build_file_segments(remote_size: int, count: int) -> list[dict]:
    base_len, rem = divmod(remote_size, count)
    offset = 0
    segments: list[dict] = []
    for idx in range(count):
        length = base_len + (1 if idx < rem else 0)
        segments.append({
            "index": idx,
            "start": offset,
            "end": offset + length - 1,
            "downloaded": 0,
            "status": "pending",
        })
        offset += length
    return segments


def format_error(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, TimeoutError):
        return "连接超时"
    return str(exc) or type(exc).__name__


_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def _is_fake_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in _FAKE_IP_NET
    except ValueError:
        return False


def inspect_route(url: str, opener: urllib.request.OpenerDirector | None = None) -> dict:
    """Inspect effective HTTP proxy, DNS resolution, and local egress IP for a URL."""
    parsed = urllib.parse.urlsplit(str(url or ""))
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)

    proxy_url = ""
    for handler in getattr(opener, "handlers", ()):
        if isinstance(handler, urllib.request.ProxyHandler):
            proxies = getattr(handler, "proxies", {}) or {}
            proxy_url = str(proxies.get(scheme) or proxies.get("https") or proxies.get("http") or "").strip()
            if proxy_url:
                break

    if proxy_url:
        p = urllib.parse.urlsplit(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        p_host = p.hostname or proxy_url
        p_port = f":{p.port}" if p.port else ""
        label = "本地代理" if p_host in ("127.0.0.1", "::1", "localhost") else "代理"
        return {
            "host": host,
            "ip": "",
            "egressIp": "",
            "proxy": proxy_url,
            "fakeIp": False,
            "mode": "proxy",
            "summary": f"{label} {p_host}{p_port}",
        }

    resolved_ip = ""
    if host:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            for family, _, _, _, sockaddr in infos:
                if family == socket.AF_INET:
                    resolved_ip = sockaddr[0]
                    break
            if not resolved_ip and infos:
                resolved_ip = infos[0][4][0]
        except OSError:
            resolved_ip = ""

    egress_ip = ""
    if resolved_ip:
        try:
            family = socket.AF_INET6 if ":" in resolved_ip else socket.AF_INET
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((resolved_ip, port))
                egress_ip = sock.getsockname()[0]
        except OSError:
            egress_ip = ""

    fake_ip = _is_fake_ip(resolved_ip) or _is_fake_ip(egress_ip)
    if fake_ip:
        detail = f"Fake-IP {resolved_ip}" if resolved_ip else ""
        if egress_ip:
            detail = f"{detail}, 出口 {egress_ip}".lstrip(", ")
        return {
            "host": host,
            "ip": resolved_ip,
            "egressIp": egress_ip,
            "proxy": "",
            "fakeIp": True,
            "mode": "tun",
            "summary": f"TUN 虚拟网卡 ({detail})" if detail else "TUN 虚拟网卡",
        }

    if resolved_ip or egress_ip:
        parts = [p for p in (resolved_ip, f"出口 {egress_ip}" if egress_ip else "") if p]
        return {
            "host": host,
            "ip": resolved_ip,
            "egressIp": egress_ip,
            "proxy": "",
            "fakeIp": False,
            "mode": "direct",
            "summary": f"直连 ({', '.join(parts)})",
        }

    return {
        "host": host,
        "ip": "",
        "egressIp": "",
        "proxy": "",
        "fakeIp": False,
        "mode": "direct",
        "summary": "直连（DNS 未解析）",
    }


class DownloadManager:
    def __init__(
        self,
        state_path: Path,
        scan_dir_getter: Callable[[], str],
        opener_factory: Callable[[], urllib.request.OpenerDirector],
        logger: Callable[[str, str], None],
        on_complete: Callable[[str], None] | None = None,
        download_opener_factory: Callable[[], urllib.request.OpenerDirector] | None = None,
        download_concurrency_getter: Callable[[], int] | None = None,
        file_concurrency_getter: Callable[[], int] | None = None,
    ) -> None:
        self.state_path = state_path
        self.scan_dir_getter = scan_dir_getter
        self.opener_factory = opener_factory
        self.download_opener_factory = download_opener_factory or opener_factory
        self.download_concurrency_getter = download_concurrency_getter or (lambda: DEFAULT_DOWNLOAD_CONCURRENCY)
        self.file_concurrency_getter = file_concurrency_getter or (lambda: DEFAULT_FILE_CONCURRENCY)
        self.logger = logger
        self.on_complete = on_complete
        self.lock = threading.RLock()
        self.queue_cond = threading.Condition(self.lock)
        self.tasks: dict[str, dict] = {}
        self.threads: dict[str, threading.Thread] = {}
        self.controls: dict[str, dict] = {}
        self.active_responses: dict[str, set] = {}
        self.catalog_cache: dict[str, tuple[float, dict]] = {}
        self.catalog_files: dict[str, list[dict]] = {}
        self.tokens: dict[str, tuple[float, str]] = {}
        self._download_queue: list[tuple] = []
        self._verify_queue: deque[tuple[str, dict, str, int, str]] = deque()
        self._remote_verify_queue: deque[tuple[str, dict, str, int, str]] = deque()
        self._queue_seq = itertools.count()
        self._worker_seq = itertools.count(1)
        self._task_gen: dict[str, int] = {}
        self._queued_download_keys: dict[str, set[str]] = {}
        self._queued_verify_keys: dict[str, set[str]] = {}
        self._queued_remote_verify_keys: dict[str, set[str]] = {}
        self._active_downloads: dict[str, set[str]] = {}
        self._active_verifies: dict[str, set[str]] = {}
        self._logged_routes: dict[tuple[str, str], str] = {}
        self._download_workers: set[threading.Thread] = set()
        self._verify_worker_started = False
        self._remote_verify_workers_started = False
        self._thread_local = threading.local()
        self.last_save = 0.0
        self._load()

    def download_concurrency(self) -> int:
        try:
            raw = self.download_concurrency_getter()
        except Exception:
            raw = DEFAULT_DOWNLOAD_CONCURRENCY
        return clamp_download_concurrency(raw)

    def file_concurrency(self) -> int:
        try:
            raw = self.file_concurrency_getter()
        except Exception:
            raw = DEFAULT_FILE_CONCURRENCY
        return clamp_file_concurrency(raw)

    def notify_concurrency_change(self) -> None:
        with self.lock:
            self._ensure_workers()
            self.queue_cond.notify_all()

    # ------------------------------------------------------------------
    # Persistence and public state
    # ------------------------------------------------------------------

    def _load(self) -> None:
        removed_cancelled = False
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            rows = raw.get("tasks", []) if isinstance(raw, dict) else []
        except Exception:
            rows = []
        now = time.time()
        with self.lock:
            for task in rows:
                if not isinstance(task, dict) or not task.get("id"):
                    continue
                if task.get("state") == "cancelled":
                    self._cleanup_task_stage(task)
                    removed_cancelled = True
                    continue
                if task.get("state") not in TERMINAL_TASK_STATES:
                    task["state"] = "paused"
                    task["error"] = "服务重新启动，任务已暂停，可继续下载"
                    for file in task.get("files", []):
                        if file.get("status") not in ("finished", "cancelled"):
                            size = max(0, int(file.get("size") or 0))
                            segments = file.get("segments")
                            if isinstance(segments, list) and segments:
                                done_sum = 0
                                for seg in segments:
                                    seg_len = max(0, int(seg.get("end", 0)) - int(seg.get("start", 0)) + 1)
                                    seg_done = max(0, min(seg_len, int(seg.get("downloaded") or 0)))
                                    seg["downloaded"] = seg_done
                                    done_sum += seg_done
                                    if seg.get("status") == "finished" and seg_done == seg_len:
                                        continue
                                    seg["status"] = "pending"
                                file["downloaded"] = done_sum
                            downloaded = max(0, int(file.get("downloaded") or 0))
                            if file.get("status") in ("verify_queued", "verifying", "remote_verifying") or (size > 0 and downloaded >= size):
                                file["status"] = "verify_queued"
                                file["verifyPhase"] = "remote" if file.get("xxh3") and file.get("hashStamp") else ""
                            else:
                                file["status"] = "pending"
                                file["verifyPhase"] = ""
                            if file["verifyPhase"] != "remote":
                                file["verifyBytesRead"] = 0
                                file["verifyBytesTotal"] = 0
                            file["error"] = ""
                task["speed"] = 0
                task["updatedAt"] = now
                self.tasks[task["id"]] = task
        if removed_cancelled:
            self.save(force=True)

    def save(self, force: bool = False) -> None:
        with self.lock:
            now = time.time()
            if not force and now - self.last_save < 0.8:
                return
            payload = {
                "version": 1,
                "tasks": [task for task in self.tasks.values() if task.get("state") != "cancelled"],
            }
            atomic_json(self.state_path, payload)
            self.last_save = now

    def list_tasks(self, page: int | None = None, page_size: int | None = None) -> dict:
        with self.lock:
            tasks = [
                self._public_task(task)
                for task in self.tasks.values()
                if task.get("state") != "cancelled"
            ]
        tasks.sort(key=lambda item: item.get("createdAt", 0), reverse=True)
        running = sum(
            1 for task in tasks if task["state"] in ("queued", "downloading")
        )
        paused = sum(1 for task in tasks if task["state"] == "paused")
        completed = sum(1 for task in tasks if task["state"] == "finished")
        failed = sum(1 for task in tasks if task["state"] == "failed")
        total = len(tasks)
        result = {
            "ok": True,
            "tasks": tasks,
            "active": running,
            "stats": {
                "total": total,
                "running": running,
                "paused": paused,
                "completed": completed,
                "failed": failed,
                "speed": sum(int(task.get("speed") or 0) for task in tasks),
            },
        }
        if page is None and page_size is None:
            return result
        try:
            page = int(page or 1)
            page_size = int(page_size or 24)
        except (TypeError, ValueError):
            page, page_size = 1, 24
        page_size = max(1, min(100, page_size))
        pages = max(1, (total + page_size - 1) // page_size)
        page = max(1, min(page, pages))
        start = (page - 1) * page_size
        result["tasks"] = tasks[start:start + page_size]
        result["pagination"] = {
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "total": total,
        }
        return result

    def completion_snapshot(self) -> dict:
        with self.lock:
            completed = [
                {"id": task["id"], "rj": task["rj"]}
                for task in self.tasks.values()
                if task.get("state") == "finished" and not task.get("repair") and task.get("rj")
            ]
            active = sum(
                1 for task in self.tasks.values()
                if task.get("state") in ("queued", "downloading")
            )
        return {"tasks": completed, "active": active}

    def _public_task(self, task: dict) -> dict:
        files = task.get("files", [])
        total = sum(max(0, int(file.get("size") or 0)) for file in files)
        downloaded = sum(
            min(max(0, int(file.get("downloaded") or 0)), max(0, int(file.get("size") or 0)))
            for file in files
        )
        counts: dict[str, int] = {}
        for file in files:
            status = file.get("status", "pending")
            counts[status] = counts.get(status, 0) + 1
        active_downloading = (
            task.get("state") == "downloading"
            and any(file.get("status") == "downloading" for file in files)
        )
        speed = int(task.get("speed") or 0) if active_downloading else 0
        sample_at = float((task.get("_speedSample") or {}).get("at") or 0)
        if speed and time.time() - sample_at > 3.0:
            speed = 0
        return {
            "id": task["id"],
            "repair": bool(task.get("repair")),
            "rj": task.get("rj", ""),
            "title": task.get("title", ""),
            "state": task.get("state", "paused"),
            "error": task.get("error", ""),
            "createdAt": task.get("createdAt", 0),
            "updatedAt": task.get("updatedAt", 0),
            "finishedAt": task.get("finishedAt", 0),
            "totalBytes": total,
            "downloadedBytes": downloaded,
            "progress": (downloaded / total) if total else 0,
            "speed": speed,
            "fileCount": len(files),
            "counts": counts,
            "target": task.get("target", ""),
            "integrity": "XXH3-128 + asmr.one",
            "files": [
                {
                    "key": file.get("key"),
                    "name": file.get("name"),
                    "path": file.get("path", []),
                    "size": file.get("size", 0),
                    "downloaded": file.get("downloaded", 0),
                    "status": file.get("status", "pending"),
                    "verifyPhase": file.get("verifyPhase", ""),
                    "verifyBytesRead": file.get("verifyBytesRead", 0),
                    "verifyBytesTotal": file.get("verifyBytesTotal", 0),
                    "error": file.get("error", ""),
                    "segments": [
                        {
                            "index": int(seg.get("index", idx)),
                            "start": int(seg.get("start", 0)),
                            "end": int(seg.get("end", 0)),
                            "size": max(0, int(seg.get("end", 0)) - int(seg.get("start", 0)) + 1),
                            "downloaded": max(0, int(seg.get("downloaded") or 0)),
                            "status": seg.get("status", "pending"),
                        }
                        for idx, seg in enumerate(file.get("segments") or [])
                    ],
                }
                for file in files
            ],
        }

    # ------------------------------------------------------------------
    # Remote catalogue
    # ------------------------------------------------------------------

    def fetch_catalog(self, rj: str, force: bool = False) -> dict:
        rj = str(rj or "").strip().upper()
        cached = self.catalog_cache.get(rj)
        if not force and cached and time.time() - cached[0] < 300:
            cached_catalog = cached[1]
            if cached_catalog.get("title") and cached_catalog.get("title") != rj:
                return cached_catalog

        base, files = self.fetch_catalog_files(rj)
        title = self._fetch_work_title(base, str(int(rj[2:])), rj)
        catalog = {
            "ok": True,
            "rj": rj,
            "title": title,
            "apiBase": base,
            "fileCount": len(files),
            "totalBytes": sum(file["size"] for file in files),
            "extensions": self._extension_stats(files),
            "files": [self._public_catalog_file(file) for file in files],
        }
        self.catalog_files[rj] = files
        self.catalog_cache[rj] = (time.time(), catalog)
        return catalog

    def fetch_catalog_files(self, rj: str) -> tuple[str, list[dict]]:
        match = re.fullmatch(r"RJ(\d{6,8})", rj)
        if not match:
            raise ValueError("RJ 号格式不正确")
        numeric_id = str(int(match.group(1)))
        last_error: BaseException | None = None
        for base in API_BASES:
            try:
                req = urllib.request.Request(
                    f"{base}/api/tracks/{numeric_id}?v=2",
                    headers=self._headers("application/json"),
                )
                with self.opener_factory().open(req, timeout=30) as response:
                    tree = json.loads(response.read().decode("utf-8"))
                if not isinstance(tree, list):
                    raise DownloadError("音轨接口返回了未知格式")
                files: list[dict] = []
                self._flatten_tracks(tree, [], files)
                if not files:
                    raise DownloadError("这个作品没有可核对的云端文件")
                for file in files:
                    file["key"] = self._file_key(file)
                return base, files
            except Exception as exc:
                last_error = exc
        raise DownloadError(f"无法读取云端文件列表：{format_error(last_error or DownloadError('unknown'))}")

    def _fetch_work_title(self, base: str, numeric_id: str, rj: str) -> str:
        bases = [base, *(item for item in API_BASES if item != base)]
        for candidate in bases:
            for endpoint in (f"/api/workInfo/{numeric_id}", f"/api/work/{numeric_id}"):
                try:
                    req = urllib.request.Request(
                        f"{candidate}{endpoint}",
                        headers=self._headers("application/json"),
                    )
                    with self.opener_factory().open(req, timeout=20) as response:
                        work = json.loads(response.read().decode("utf-8"))
                    title = str((work or {}).get("title") or "").strip() if isinstance(work, dict) else ""
                    if title:
                        return title
                except Exception:
                    continue
        return rj

    def _flatten_tracks(self, nodes: list, path: list[str], files: list[dict]) -> None:
        for node in nodes:
            if not isinstance(node, dict):
                continue
            kind = str(node.get("type") or "")
            title = str(node.get("title") or "unnamed")
            if kind == "folder":
                self._flatten_tracks(node.get("children") or [], path + [title], files)
                continue
            url = str(node.get("mediaDownloadUrl") or "")
            if not url.startswith(("https://", "http://")):
                continue
            raw_hash = str(node.get("hash") or "")
            try:
                file_id = int(raw_hash.rsplit("/", 1)[-1])
            except ValueError:
                file_id = int(node.get("id") or 0)
            files.append({
                "id": file_id,
                "name": title,
                "path": list(path),
                "url": url,
                "size": max(0, int(node.get("size") or 0)),
                "ext": Path(title).suffix.lower().lstrip(".") or "file",
            })

    @staticmethod
    def _file_key(file: dict) -> str:
        return f"{file.get('id', 0)}:" + "/".join(file.get("path", []) + [file.get("name", "")])

    @staticmethod
    def _public_catalog_file(file: dict) -> dict:
        return {
            "key": file["key"],
            "name": file["name"],
            "path": file["path"],
            "size": file["size"],
            "ext": file["ext"],
        }

    @staticmethod
    def _extension_stats(files: list[dict]) -> list[dict]:
        values: dict[str, dict] = {}
        for file in files:
            item = values.setdefault(file["ext"], {"ext": file["ext"], "count": 0, "bytes": 0})
            item["count"] += 1
            item["bytes"] += file["size"]
        return sorted(values.values(), key=lambda item: (-item["count"], item["ext"]))

    # ------------------------------------------------------------------
    # Task lifecycle
    # ------------------------------------------------------------------

    def check_active_conflict(self, rj: str) -> None:
        rj_num = self._normalized_rj(rj)
        with self.lock:
            if any(
                self._normalized_rj(other.get("rj", "")) == rj_num
                and other.get("state") not in TERMINAL_TASK_STATES
                for other in self.tasks.values()
            ):
                raise DownloadConflict(f"{rj} 已在下载队列中，请在下载管理中查看")

    def create_task(
        self, rj: str, selected_keys: list[str], title: str = "",
        *, check_local: Callable[[str], None] | None = None,
    ) -> dict:
        selected = set(str(key) for key in selected_keys)
        if not selected:
            raise ValueError("至少选择一个文件")
        self.check_active_conflict(rj)
        if check_local:
            check_local(rj)
        catalog = self.fetch_catalog(rj, force=True)
        remote = self._catalog_private(catalog["rj"])
        files = [file for file in remote if file["key"] in selected]
        if len(files) != len(selected):
            raise ValueError("文件列表已经变化，请重新打开下载窗口")

        scan_dir = Path(self.scan_dir_getter()).expanduser().resolve()
        if not scan_dir.is_dir():
            raise ValueError("收藏文件夹不存在，请先在设置中选择有效目录")
        with self.lock:
            self.check_active_conflict(catalog["rj"])
            if check_local:
                check_local(rj)
            return self._create_task(catalog["rj"], catalog["apiBase"], files, scan_dir / catalog["rj"], title or catalog.get("title"))

    def active_repair(self, rj: str) -> dict | None:
        with self.lock:
            return next((self._public_task(task) for task in self.tasks.values()
                         if task["rj"] == rj and task.get("repair") and task["state"] not in TERMINAL_TASK_STATES), None)

    def create_repair(self, rj: str, base: str, files: list[dict], target: Path, title: str = "") -> dict:
        return self._create_task(rj, base, files, target, title, repair=True)

    def _create_task(
        self, rj: str, base: str, files: list[dict], target: Path, title: str | None, *, repair: bool = False,
    ) -> dict:
        task_id = secrets.token_hex(6)
        stage = target.parent / ".rj-library-downloading" / task_id / "payload"
        now = time.time()
        task = {
            "id": task_id,
            "rj": rj,
            "title": str(title or rj).strip(),
            "apiBase": base,
            "state": "queued",
            "error": "",
            "createdAt": now,
            "updatedAt": now,
            "finishedAt": 0,
            "stage": str(stage),
            "target": str(target),
            "speed": 0,
            "files": [
                {**file, "status": "pending", "downloaded": 0, "error": "", "xxh3": ""}
                for file in files
            ],
        }
        if repair:
            task["repair"] = True
        with self.lock:
            if repair and (existing := self.active_repair(rj)):
                return {"ok": True, "task": existing, "existing": True}
            if not repair and any(
                other.get("rj", "")[2:].lstrip("0") == rj[2:].lstrip("0")
                and other["state"] not in TERMINAL_TASK_STATES for other in self.tasks.values()
            ):
                raise DownloadConflict(f"{rj} 已有下载任务，请在下载管理中查看")
            self._check_repair_conflict(task)
            self.tasks[task_id] = task
            try:
                self.save(force=True)
            except OSError:
                self.tasks.pop(task_id)
                raise
            self.resume(task_id)
            return {"ok": True, "task": self._public_task(task)}

    @staticmethod
    def _normalized_rj(rj: str) -> str:
        return str(rj or "").strip().upper()[2:].lstrip("0")

    def _check_repair_conflict(self, task: dict) -> None:
        rj_num = self._normalized_rj(task["rj"])
        for other in self.tasks.values():
            if other is task or other["state"] in TERMINAL_TASK_STATES:
                continue
            if self._normalized_rj(other.get("rj", "")) != rj_num:
                continue
            if task.get("repair") or other.get("repair"):
                raise ValueError("这个作品已有下载或修复任务，请先处理该任务")

    def _catalog_private(self, rj: str) -> list[dict]:
        files = self.catalog_files.get(rj)
        if files is None:
            self.fetch_catalog(rj, force=True)
            files = self.catalog_files.get(rj)
        if files is None:
            raise DownloadError("云端文件列表不可用")
        return files

    def control(self, task_id: str, action: str) -> dict:
        action = str(action or "").lower()
        if action == "pause":
            self.pause(task_id)
        elif action == "resume":
            self.resume(task_id)
        elif action == "cancel":
            self.cancel(task_id)
            return {"ok": True, "removed": True}
        elif action == "retry":
            self.retry(task_id)
        else:
            raise ValueError("不支持的任务操作")
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError("任务不存在")
            return {"ok": True, "task": self._public_task(task)}

    def control_all(self, action: str) -> dict:
        action = str(action or "").lower()
        if action == "pause_all":
            paused_ids: list[str] = []
            with self.lock:
                for task_id in list(self.tasks):
                    if self._pause_locked(task_id):
                        paused_ids.append(task_id)
                if paused_ids:
                    self.queue_cond.notify_all()
            for task_id in paused_ids:
                self._close_task_responses(task_id)
            if paused_ids:
                self.save(force=True)
            return {"ok": True, "affected": len(paused_ids), **self.list_tasks()}
        if action == "resume_all":
            with self.lock:
                paused_ids = [
                    task_id for task_id, task in self.tasks.items()
                    if task.get("state") == "paused"
                ]
            resumed = 0
            for task_id in paused_ids:
                try:
                    self.resume(task_id)
                    resumed += 1
                except (KeyError, ValueError):
                    continue
            return {"ok": True, "affected": resumed, **self.list_tasks()}
        raise ValueError("不支持的批量任务操作")

    def _control_for(self, task_id: str) -> dict:
        control = self.controls.get(task_id)
        if control is None:
            control = {
                "run": threading.Event(),
                "cancel": threading.Event(),
                "rescan": False,
                "exiting": False,
            }
            control["run"].set()
            self.controls[task_id] = control
        return control

    def _ensure_workers(self) -> None:
        with self.lock:
            if not self._verify_worker_started:
                self._verify_worker_started = True
                threading.Thread(
                    target=self._verify_worker,
                    daemon=True,
                    name="rj-verify-worker",
                ).start()
            if not self._remote_verify_workers_started:
                self._remote_verify_workers_started = True
                threading.Thread(
                    target=self._remote_verify_worker,
                    daemon=True,
                    name="rj-remote-verify-worker",
                ).start()
            target = self.download_concurrency()
            while len(self._download_workers) < target:
                worker_num = next(self._worker_seq)
                worker = threading.Thread(
                    target=self._download_worker,
                    daemon=True,
                    name=f"rj-dl-worker-{worker_num}",
                )
                self._download_workers.add(worker)
                worker.start()

    @staticmethod
    def _file_track_key(file: dict, index: int = 0) -> str:
        return str(file.get("key") or f"#{index}:{file.get('id', 0)}:{file.get('name', '')}")

    def _file_paths(self, task: dict, file: dict) -> tuple[Path, Path]:
        stage = Path(task["stage"])
        if task.get("repair"):
            target = self._repair_stage_file(stage, file["stageName"])
            part = self._repair_stage_file(stage, file["stageName"] + ".part")
        else:
            path_parts = [sanitize_name(part) for part in file.get("path", [])]
            target = stage.joinpath(*path_parts, sanitize_name(file["name"]))
            part = target.with_name(target.name + ".part")
        return target, part

    @staticmethod
    def _segment_part_path(part: Path, seg_idx: int) -> Path:
        return part.with_name(f"{part.name}.s{seg_idx}")

    @staticmethod
    def _cleanup_segment_parts(part: Path) -> None:
        parent = part.parent
        if not parent.is_dir():
            return
        prefix = f"{part.name}.s"
        assemble_name = f"{part.name}.assemble"
        for entry in parent.iterdir():
            if entry.name == assemble_name or (entry.name.startswith(prefix) and entry.name[len(prefix):].isdigit()):
                entry.unlink(missing_ok=True)

    def _assemble_segments(
        self,
        part: Path,
        segments: list[dict],
        remote_size: int,
        control: dict | None = None,
    ) -> int:
        ordered = sorted(segments, key=lambda item: int(item.get("index", 0)))
        seg_paths = [self._segment_part_path(part, int(seg["index"])) for seg in ordered]
        for seg, seg_path in zip(ordered, seg_paths):
            seg_len = max(0, int(seg["end"]) - int(seg["start"]) + 1)
            actual_seg = seg_path.stat().st_size if seg_path.exists() else 0
            if actual_seg != seg_len:
                raise DownloadError(f"分段文件不完整：{seg_path.name} ({actual_seg}/{seg_len})")
        tmp = part.with_name(part.name + ".assemble")
        try:
            with tmp.open("wb") as out:
                for seg_path in seg_paths:
                    with seg_path.open("rb") as src:
                        while True:
                            if control is not None:
                                self._check_control_now(control)
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, part)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        for seg_path in seg_paths:
            seg_path.unlink(missing_ok=True)
        actual = part.stat().st_size if part.exists() else 0
        if remote_size and actual != remote_size:
            part.unlink(missing_ok=True)
            raise DownloadError(f"合并后文件大小不一致：{actual} / {remote_size}")
        return actual

    def _prepare_file_plan(
        self,
        target: Path,
        part: Path,
        remote_size: int,
        file: dict | None = None,
    ) -> tuple[str, int, list[dict] | None]:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and (not remote_size or target.stat().st_size == remote_size):
            return "verify_target", target.stat().st_size, None

        if not remote_size and file and file.get("xxh3") and (stamp := file.get("hashStamp")):
            if stamp == file_stamp(part):
                return "verify_part", stamp[2], None

        segments = file.get("segments") if isinstance(file, dict) else None
        if isinstance(segments, list) and segments:
            seg_paths = [self._segment_part_path(part, int(seg["index"])) for seg in segments]
            has_seg_parts = any(path.exists() for path in seg_paths)
            if remote_size > 0 and part.exists() and part.stat().st_size == remote_size and not has_seg_parts:
                done_total = 0
                for seg in segments:
                    seg_len = max(0, int(seg["end"]) - int(seg["start"]) + 1)
                    seg["downloaded"] = seg_len
                    seg["status"] = "finished"
                    done_total += seg_len
                return "verify_part", remote_size, None

            part.unlink(missing_ok=True)
            done_total = 0
            all_done = True
            for seg, seg_path in zip(segments, seg_paths):
                seg_len = max(0, int(seg["end"]) - int(seg["start"]) + 1)
                disk_bytes = seg_path.stat().st_size if seg_path.exists() else 0
                if disk_bytes > seg_len:
                    seg_path.unlink(missing_ok=True)
                    disk_bytes = 0
                seg["downloaded"] = disk_bytes
                seg["status"] = "finished" if disk_bytes == seg_len else "pending"
                done_total += disk_bytes
                if disk_bytes != seg_len:
                    all_done = False
            if all_done and done_total == remote_size:
                assembled = self._assemble_segments(part, segments, remote_size)
                return "verify_part", assembled, None
            if done_total > 0:
                return "download_segmented", done_total, None
            # No segment bytes written on disk yet; allow re-planning to current file_concurrency.
        self._cleanup_segment_parts(part)

        if part.exists() and remote_size and part.stat().st_size > remote_size:
            part.unlink()
        part_size = part.stat().st_size if part.exists() else 0
        if remote_size > 0 and part_size == remote_size:
            return "verify_part", part_size, None

        if part_size == 0:
            seg_count = effective_file_segments(remote_size, self.file_concurrency())
            if seg_count > 1:
                return "download_segmented", 0, build_file_segments(remote_size, seg_count)

        return "download", part_size, None

    def _prepare_file_action(self, target: Path, part: Path, remote_size: int) -> tuple[str, int]:
        action, size_on_disk, _ = self._prepare_file_plan(target, part, remote_size)
        if action == "download_segmented":
            return "download", size_on_disk
        return action, size_on_disk

    def _close_task_responses(self, task_id: str) -> None:
        with self.lock:
            responses = list(self.active_responses.get(task_id, set()))
        for response in responses:
            try:
                response.close()
            except Exception:
                pass

    def resume(self, task_id: str) -> None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError("任务不存在")
            if task.get("state") == "finished":
                return
            self._check_repair_conflict(task)
            self._ensure_workers()
            control = self._control_for(task_id)
            control["cancel"].clear()
            control["run"].set()
            control["rescan"] = True
            self._task_gen[task_id] = self._task_gen.get(task_id, 0) + 1
            self._queued_download_keys.pop(task_id, None)
            self._queued_verify_keys.pop(task_id, None)
            self._queued_remote_verify_keys.pop(task_id, None)
            task["state"] = "queued"
            task["error"] = ""
            task["updatedAt"] = time.time()
            for file in task.get("files", []):
                if file.get("status") in ("failed", "cancelled"):
                    file["status"] = "pending"
                if file.get("status") != "finished":
                    for seg in file.get("segments") or []:
                        if seg.get("status") != "finished":
                            seg["status"] = "pending"
                    file["error"] = ""
                    file["verifyPhase"] = "remote" if (file.get("status") == "verify_queued" and file.get("xxh3")) else ""
                    if file["verifyPhase"] != "remote":
                        file["verifyBytesRead"] = 0
                        file["verifyBytesTotal"] = 0
            old_thread = self.threads.get(task_id)
            if old_thread and old_thread.is_alive() and not control.get("exiting"):
                task["state"] = "downloading"
                self.queue_cond.notify_all()
                self.save(force=True)
                return
            control["exiting"] = False
            control["rescan"] = False
            wait_for = old_thread if (old_thread and old_thread.is_alive()) else None
            thread = threading.Thread(
                target=self._run_task,
                args=(task_id, wait_for),
                daemon=True,
                name=f"rj-download-{task_id}",
            )
            self.threads[task_id] = thread
            thread.start()
        self.save(force=True)

    def _pause_locked(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task:
            raise KeyError("任务不存在")
        if task.get("state") in TERMINAL_TASK_STATES or task.get("state") == "paused":
            return False
        control = self._control_for(task_id)
        control["run"].clear()
        control["rescan"] = False
        self._task_gen[task_id] = self._task_gen.get(task_id, 0) + 1
        self._queued_download_keys.pop(task_id, None)
        self._queued_verify_keys.pop(task_id, None)
        self._queued_remote_verify_keys.pop(task_id, None)
        task["state"] = "paused"
        task["updatedAt"] = time.time()
        task["speed"] = 0
        return True

    def pause(self, task_id: str) -> None:
        with self.lock:
            changed = self._pause_locked(task_id)
            if not changed:
                return
            self.queue_cond.notify_all()
        self._close_task_responses(task_id)
        self.save(force=True)

    def cancel(self, task_id: str) -> None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError("任务不存在")
            if task.get("state") in TERMINAL_TASK_STATES:
                return
            control = self._control_for(task_id)
            control["cancel"].set()
            control["run"].set()
            control["rescan"] = False
            self._task_gen[task_id] = self._task_gen.get(task_id, 0) + 1
            self._queued_download_keys.pop(task_id, None)
            self._queued_verify_keys.pop(task_id, None)
            self._queued_remote_verify_keys.pop(task_id, None)
            task["state"] = "cancelled"
            task["error"] = ""
            task["updatedAt"] = time.time()
            task["speed"] = 0
            thread = self.threads.get(task_id)
            self.queue_cond.notify_all()
        self._close_task_responses(task_id)
        self.save(force=True)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self.lock:
            active = bool(self._active_downloads.get(task_id) or self._active_verifies.get(task_id))
        if (not thread or not thread.is_alive()) and not active:
            self._discard_cancelled_task(task_id)

    def retry(self, task_id: str) -> None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError("任务不存在")
            for file in task.get("files", []):
                if file.get("status") != "finished":
                    for seg in file.get("segments") or []:
                        if seg.get("status") != "finished":
                            seg["status"] = "pending"
                    file["status"] = "pending"
                    file["error"] = ""
                    file["verifyPhase"] = ""
                    file["verifyBytesRead"] = 0
                    file["verifyBytesTotal"] = 0
            task["error"] = ""
        self.resume(task_id)

    # ------------------------------------------------------------------
    # Download execution
    # ------------------------------------------------------------------

    def _run_task(self, task_id: str, wait_for: threading.Thread | None = None) -> None:
        if wait_for is not None and wait_for is not threading.current_thread():
            wait_for.join()
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            control = self._control_for(task_id)
            cancelled_before_start = control["cancel"].is_set()
            if not cancelled_before_start:
                task["state"] = "downloading"
                task["updatedAt"] = time.time()
                self._ensure_workers()
        if cancelled_before_start:
            self._discard_cancelled_task(task_id)
            return
        self.logger(f"download start task={task_id} rj={task['rj']} files={len(task['files'])}", "INFO")
        self.save(force=True)

        while True:
            candidates: list[tuple[int, dict, str, Path, Path, int]] = []
            with self.lock:
                task = self.tasks.get(task_id)
                if not task:
                    return
                control = self._control_for(task_id)
                control["rescan"] = False
                if control["cancel"].is_set() or task.get("state") == "cancelled":
                    while self._active_downloads.get(task_id) or self._active_verifies.get(task_id):
                        self.queue_cond.wait(timeout=0.5)
                    control["exiting"] = True
                    break
                if not control["run"].is_set():
                    while (
                        (self._active_downloads.get(task_id) or self._active_verifies.get(task_id))
                        and not control["run"].is_set()
                        and not control["cancel"].is_set()
                    ):
                        self.queue_cond.wait(timeout=0.5)
                    if control["cancel"].is_set():
                        continue
                    if control["run"].is_set():
                        task["state"] = "downloading"
                        continue
                    control["exiting"] = True
                    break

                active_dl = self._active_downloads.get(task_id, set())
                active_vf = self._active_verifies.get(task_id, set())
                queued_dl = self._queued_download_keys.get(task_id, set())
                queued_vf = self._queued_verify_keys.get(task_id, set())
                queued_rv = self._queued_remote_verify_keys.get(task_id, set())
                gen = self._task_gen.get(task_id, 0)
                for index, file in enumerate(task.get("files", [])):
                    if file.get("status") in ("finished", "failed", "cancelled"):
                        continue
                    key = self._file_track_key(file, index)
                    seg_prefix = f"{key}#seg:"
                    if (
                        key in active_dl
                        or key in active_vf
                        or key in queued_dl
                        or key in queued_vf
                        or key in queued_rv
                        or any(item_key.startswith(seg_prefix) for item_key in active_dl)
                        or any(item_key.startswith(seg_prefix) for item_key in queued_dl)
                    ):
                        continue
                    target, part = self._file_paths(task, file)
                    candidates.append((index, file, key, target, part, int(file.get("size") or 0)))

            prepared: list[tuple[int, dict, str, str, int, list[dict] | None]] = []
            for index, file, key, target, part, remote_size in candidates:
                try:
                    action, size_on_disk, new_segments = self._prepare_file_plan(target, part, remote_size, file)
                except Exception as exc:
                    prepared.append((index, file, key, f"error:{format_error(exc)}", 0, None))
                else:
                    prepared.append((index, file, key, action, size_on_disk, new_segments))

            with self.lock:
                task = self.tasks.get(task_id)
                if not task:
                    return
                control = self._control_for(task_id)
                if control["cancel"].is_set() or not control["run"].is_set() or self._task_gen.get(task_id, 0) != gen:
                    continue
                segments_assigned = False
                if prepared:
                    priority_tier = 0 if task.get("repair") else 1
                    created_at = float(task.get("createdAt") or 0)
                    for index, file, key, action, size_on_disk, new_segments in prepared:
                        if file.get("status") in ("finished", "failed", "cancelled"):
                            continue
                        if action.startswith("error:"):
                            file["status"] = "failed"
                            file["error"] = action[6:]
                        elif action in ("verify_target", "verify_part"):
                            source_kind = "target" if action == "verify_target" else "part"
                            file["downloaded"] = size_on_disk
                            file["status"] = "verify_queued"
                            file["error"] = ""
                            self._queued_verify_keys.setdefault(task_id, set()).add(key)
                            self._verify_queue.append((task_id, file, source_kind, gen, key))
                        elif action == "download_segmented":
                            if new_segments is not None:
                                file["segments"] = new_segments
                                segments_assigned = True
                            segments = file.get("segments") or []
                            file["downloaded"] = sum(int(seg.get("downloaded") or 0) for seg in segments)
                            file["status"] = "pending"
                            file["error"] = ""
                            for seg in segments:
                                seg_len = max(0, int(seg["end"]) - int(seg["start"]) + 1)
                                if seg.get("status") == "finished" and int(seg.get("downloaded") or 0) >= seg_len:
                                    continue
                                seg_idx = int(seg["index"])
                                seg_key = f"{key}#seg:{seg_idx}"
                                seg["status"] = "pending"
                                self._queued_download_keys.setdefault(task_id, set()).add(seg_key)
                                heapq.heappush(
                                    self._download_queue,
                                    (priority_tier, created_at, task_id, index, seg_idx, next(self._queue_seq), file, gen, key, seg_idx),
                                )
                        else:
                            file.pop("segments", None)
                            file["downloaded"] = size_on_disk
                            file["status"] = "pending"
                            file["error"] = ""
                            self._queued_download_keys.setdefault(task_id, set()).add(key)
                            heapq.heappush(
                                self._download_queue,
                                (priority_tier, created_at, task_id, index, -1, next(self._queue_seq), file, gen, key, -1),
                            )
                    if segments_assigned:
                        self.save(force=True)
                    self.queue_cond.notify_all()

                has_work = bool(
                    self._active_downloads.get(task_id)
                    or self._active_verifies.get(task_id)
                    or self._queued_download_keys.get(task_id)
                    or self._queued_verify_keys.get(task_id)
                    or self._queued_remote_verify_keys.get(task_id)
                    or control.get("rescan")
                )
                if not has_work:
                    control["exiting"] = True
                    break
                self.queue_cond.wait(timeout=0.5)

        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            control = self._control_for(task_id)
            if control["cancel"].is_set() or task.get("state") == "cancelled":
                cancelled = True
                state = "cancelled"
                rj = task["rj"]
            else:
                cancelled = False
                if not control["run"].is_set():
                    task["state"] = "paused"
                elif all(file.get("status") == "finished" for file in task["files"]):
                    try:
                        self._finalize(task)
                        task["state"] = "finished"
                        task["finishedAt"] = time.time()
                        task["error"] = ""
                    except Exception as exc:
                        task["state"] = "failed"
                        task["error"] = f"整理文件失败：{format_error(exc)}"
                else:
                    task["state"] = "failed"
                    failed = next((file.get("error") for file in task["files"] if file.get("error")), "下载失败")
                    task["error"] = failed
                task["speed"] = 0
                task["updatedAt"] = time.time()
                state = task["state"]
                rj = task["rj"]
        if cancelled:
            self._discard_cancelled_task(task_id)
            self.logger(f"download end task={task_id} rj={rj} state=cancelled", "INFO")
            return
        self.save(force=True)
        self.logger(f"download end task={task_id} rj={rj} state={state}", "INFO")
        with self.lock:
            self._logged_routes.pop((task_id, "download"), None)
            self._logged_routes.pop((task_id, "verify"), None)
        if state == "finished" and self.on_complete:
            try:
                self.on_complete(rj)
            except Exception:
                pass

    def _discard_cancelled_task(self, task_id: str) -> None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task or task.get("state") != "cancelled":
                return
            stage = task.get("stage")

        if stage:
            self._cleanup_task_stage(task)

        with self.lock:
            task = self.tasks.get(task_id)
            if not task or task.get("state") != "cancelled":
                return
            self.tasks.pop(task_id, None)
            self.controls.pop(task_id, None)
            self.active_responses.pop(task_id, None)
            self._task_gen.pop(task_id, None)
            self._queued_download_keys.pop(task_id, None)
            self._queued_verify_keys.pop(task_id, None)
            self._queued_remote_verify_keys.pop(task_id, None)
            self._active_downloads.pop(task_id, None)
            self._active_verifies.pop(task_id, None)
            self._logged_routes.pop((task_id, "download"), None)
            self._logged_routes.pop((task_id, "verify"), None)
            if not self.threads.get(task_id) or not self.threads[task_id].is_alive():
                self.threads.pop(task_id, None)
            self.save(force=True)

    def _cleanup_task_stage(self, task: dict) -> None:
        task_id = str(task.get("id") or "")
        raw_stage = task.get("stage")
        if not task_id or not raw_stage:
            return
        try:
            stage = Path(raw_stage).resolve()
            task_dir = stage.parent
            if stage.name != "payload" or task_dir.name != task_id:
                return
            if task_dir.parent.name != ".rj-library-downloading":
                return
            shutil.rmtree(task_dir, ignore_errors=False)
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.logger(f"download cleanup failed task={task_id}: {format_error(exc)}", "WARN")

    def _download_worker(self) -> None:
        thread = threading.current_thread()
        while True:
            with self.lock:
                while not self._download_queue:
                    if len(self._download_workers) > self.download_concurrency():
                        self._download_workers.discard(thread)
                        return
                    self.queue_cond.wait()
                if len(self._download_workers) > self.download_concurrency():
                    self._download_workers.discard(thread)
                    return
                _, _, task_id, _, _, _, file, gen, key, seg_idx = heapq.heappop(self._download_queue)
                task = self.tasks.get(task_id)
                control = self.controls.get(task_id)
                queued = self._queued_download_keys.get(task_id)
                work_key = f"{key}#seg:{seg_idx}" if seg_idx >= 0 else key
                if (
                    not task
                    or not control
                    or self._task_gen.get(task_id, 0) != gen
                    or control["cancel"].is_set()
                    or not control["run"].is_set()
                    or not queued
                    or work_key not in queued
                    or file.get("status") in ("finished", "failed", "cancelled")
                ):
                    if queued:
                        queued.discard(work_key)
                    self.queue_cond.notify_all()
                    continue
                queued.discard(work_key)
                self._active_downloads.setdefault(task_id, set()).add(work_key)
                file["status"] = "downloading"
                if seg_idx >= 0:
                    segments = file.get("segments") or []
                    if 0 <= seg_idx < len(segments):
                        segments[seg_idx]["status"] = "downloading"
                file["error"] = ""
                file["verifyPhase"] = ""
                task["updatedAt"] = time.time()
            if seg_idx >= 0:
                self._run_segment_item(task_id, file, seg_idx, gen, key, work_key)
            else:
                self._run_download_item(task_id, file, gen, key)

    def _verify_worker(self) -> None:
        while True:
            with self.lock:
                while not self._verify_queue:
                    self.queue_cond.wait()
                task_id, file, source_kind, gen, key = self._verify_queue.popleft()
                task = self.tasks.get(task_id)
                control = self.controls.get(task_id)
                queued = self._queued_verify_keys.get(task_id)
                if (
                    not task
                    or not control
                    or self._task_gen.get(task_id, 0) != gen
                    or control["cancel"].is_set()
                    or not control["run"].is_set()
                    or not queued
                    or key not in queued
                ):
                    if queued:
                        queued.discard(key)
                    self.queue_cond.notify_all()
                    continue
                queued.discard(key)
                self._active_verifies.setdefault(task_id, set()).add(key)
            self._run_hash_item(task_id, file, source_kind, gen, key)

    def _remote_verify_worker(self) -> None:
        while True:
            with self.lock:
                while not self._remote_verify_queue:
                    self.queue_cond.wait()
                task_id, file, source_kind, gen, key = self._remote_verify_queue.popleft()
                task = self.tasks.get(task_id)
                control = self.controls.get(task_id)
                queued = self._queued_remote_verify_keys.get(task_id)
                current_generation = self._task_gen.get(task_id, 0) == gen
                if (
                    not task
                    or not control
                    or not current_generation
                    or control["cancel"].is_set()
                    or not control["run"].is_set()
                    or not queued
                    or key not in queued
                ):
                    if queued and current_generation:
                        queued.discard(key)
                    self.queue_cond.notify_all()
                    continue
                queued.discard(key)
                self._active_verifies.setdefault(task_id, set()).add(key)
            self._run_remote_verify_item(task_id, file, source_kind, gen, key)

    def _run_download_item(self, task_id: str, file: dict, gen: int, key: str) -> None:
        with self.lock:
            task = self.tasks[task_id]
            control = self._control_for(task_id)
            target, part = self._file_paths(task, file)
            remote_size = int(file.get("size") or 0)

        try:
            action, size_on_disk = self._prepare_file_action(target, part, remote_size)
            if action in ("verify_target", "verify_part"):
                source_kind = "target" if action == "verify_target" else "part"
                with self.lock:
                    self._active_downloads.get(task_id, set()).discard(key)
                    if control["cancel"].is_set():
                        file["status"] = "cancelled"
                    else:
                        file["downloaded"] = size_on_disk
                        file["status"] = "verify_queued"
                        file["error"] = ""
                        task["updatedAt"] = time.time()
                        if control["run"].is_set() and self._task_gen.get(task_id, 0) == gen:
                            self._queued_verify_keys.setdefault(task_id, set()).add(key)
                            self._verify_queue.append((task_id, file, source_kind, gen, key))
                    self.queue_cond.notify_all()
                self.save()
                return

            with self.lock:
                file.pop("hashStamp", None)
                file["xxh3"] = ""
                file["sha256"] = ""
                file["downloaded"] = size_on_disk
            self.save()
            self._stream_ranges(task_id, file, part, remote_size, control)
            self._check_control_now(control)
            actual = part.stat().st_size
            if remote_size and actual != remote_size:
                raise DownloadError(f"文件大小不一致：{actual} / {remote_size}")
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(key)
                if control["cancel"].is_set():
                    file["status"] = "cancelled"
                else:
                    file["downloaded"] = actual
                    file["status"] = "verify_queued"
                    file["error"] = ""
                    task["updatedAt"] = time.time()
                    if control["run"].is_set() and self._task_gen.get(task_id, 0) == gen:
                        self._queued_verify_keys.setdefault(task_id, set()).add(key)
                        self._verify_queue.append((task_id, file, "part", gen, key))
                self.queue_cond.notify_all()
            self.save()
        except DownloadCancelled:
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(key)
                file["status"] = "cancelled"
                self.queue_cond.notify_all()
        except DownloadPaused:
            part_size = part.stat().st_size if part.exists() else 0
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(key)
                file["downloaded"] = part_size
                file["status"] = "verify_queued" if (remote_size > 0 and part_size == remote_size) else "pending"
                self.queue_cond.notify_all()
        except Exception as exc:
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(key)
                file["status"] = "failed"
                file["error"] = format_error(exc)
                task["updatedAt"] = time.time()
                self.queue_cond.notify_all()
            self.save(force=True)
            self.logger(f"download file failed task={task_id}: {format_error(exc)}", "WARN")

    def _run_segment_item(
        self,
        task_id: str,
        file: dict,
        seg_idx: int,
        gen: int,
        key: str,
        work_key: str,
    ) -> None:
        with self.lock:
            task = self.tasks[task_id]
            control = self._control_for(task_id)
            target, part = self._file_paths(task, file)
            remote_size = int(file.get("size") or 0)
            segments = file.get("segments") or []
            seg = segments[seg_idx]
            seg_start = int(seg["start"])
            seg_end = int(seg["end"])
        seg_len = seg_end - seg_start + 1
        seg_part = self._segment_part_path(part, seg_idx)

        try:
            seg_part.parent.mkdir(parents=True, exist_ok=True)
            disk_done = seg_part.stat().st_size if seg_part.exists() else 0
            if disk_done > seg_len:
                seg_part.unlink(missing_ok=True)
                disk_done = 0
            with self.lock:
                file.pop("hashStamp", None)
                file["xxh3"] = ""
                file["sha256"] = ""
                seg["downloaded"] = disk_done
                file["downloaded"] = sum(int(item.get("downloaded") or 0) for item in (file.get("segments") or []))

            slice_unit = website_segment_size(remote_size)
            while True:
                self._wait_control(control)
                with self.lock:
                    if control["cancel"].is_set():
                        raise DownloadCancelled()
                    if file.get("status") in ("failed", "cancelled") or self._task_gen.get(task_id, 0) != gen:
                        raise DownloadPaused() if file.get("status") not in ("failed", "cancelled") else DownloadCancelled()
                disk_done = seg_part.stat().st_size if seg_part.exists() else 0
                if disk_done >= seg_len:
                    break
                cur_start = seg_start + disk_done
                cur_end = min(seg_end, cur_start + slice_unit - 1)
                self._download_segment_slice(task_id, file, seg, seg_part, cur_start, cur_end, remote_size, control)

            self._check_control_now(control)
            seg_actual = seg_part.stat().st_size if seg_part.exists() else 0
            if seg_actual != seg_len:
                raise DownloadError(f"分段大小不一致：{seg_actual} / {seg_len}")

            with self.lock:
                seg["status"] = "finished"
                seg["downloaded"] = seg_len
                segments = file.get("segments") or []
                file["downloaded"] = sum(int(item.get("downloaded") or 0) for item in segments)
                all_done = bool(segments) and all(
                    item.get("status") == "finished"
                    and int(item.get("downloaded") or 0) >= (int(item["end"]) - int(item["start"]) + 1)
                    for item in segments
                )
                if not all_done:
                    self._active_downloads.get(task_id, set()).discard(work_key)
                    self.queue_cond.notify_all()
            if not all_done:
                self.save()
                return

            actual = self._assemble_segments(part, segments, remote_size, control)
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(work_key)
                if file.get("status") not in ("failed", "cancelled", "verify_queued", "verifying", "finished"):
                    if control["cancel"].is_set():
                        file["status"] = "cancelled"
                    else:
                        file["downloaded"] = actual
                        file["status"] = "verify_queued"
                        file["error"] = ""
                        task["updatedAt"] = time.time()
                        if control["run"].is_set() and self._task_gen.get(task_id, 0) == gen:
                            self._queued_verify_keys.setdefault(task_id, set()).add(key)
                            self._verify_queue.append((task_id, file, "part", gen, key))
                self.queue_cond.notify_all()
            self.save(force=True)
        except DownloadCancelled:
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(work_key)
                if seg.get("status") != "finished":
                    seg["status"] = "cancelled"
                if control["cancel"].is_set():
                    file["status"] = "cancelled"
                self.queue_cond.notify_all()
        except DownloadPaused:
            disk_done = seg_part.stat().st_size if seg_part.exists() else 0
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(work_key)
                if seg.get("status") != "finished":
                    seg["downloaded"] = min(seg_len, disk_done)
                    seg["status"] = "pending"
                file["downloaded"] = sum(int(item.get("downloaded") or 0) for item in (file.get("segments") or []))
                if file.get("status") not in ("finished", "failed", "cancelled", "verify_queued"):
                    file["status"] = "pending"
                self.queue_cond.notify_all()
            self.save()
        except Exception as exc:
            disk_done = seg_part.stat().st_size if seg_part.exists() else 0
            with self.lock:
                self._active_downloads.get(task_id, set()).discard(work_key)
                if seg.get("status") != "finished":
                    seg["downloaded"] = min(seg_len, disk_done)
                    seg["status"] = "failed"
                file["downloaded"] = sum(int(item.get("downloaded") or 0) for item in (file.get("segments") or []))
                file["status"] = "failed"
                file["error"] = format_error(exc)
                task["updatedAt"] = time.time()
                self.queue_cond.notify_all()
            self.save(force=True)
            self.logger(f"download segment failed task={task_id} seg={seg_idx}: {format_error(exc)}", "WARN")

    def _handle_verify_error(
        self,
        task_id: str,
        file: dict,
        part: Path,
        verify_path: Path,
        source_kind: str,
        key: str,
        control: dict,
        exc: BaseException,
        *,
        clear_hash_on_pause: bool = False,
    ) -> None:
        if isinstance(exc, DownloadCancelled):
            with self.lock:
                self._active_verifies.get(task_id, set()).discard(key)
                file["status"] = "cancelled"
                file["verifyPhase"] = ""
                self.queue_cond.notify_all()
            return

        if isinstance(exc, DownloadPaused):
            with self.lock:
                self._active_verifies.get(task_id, set()).discard(key)
                file["status"] = "verify_queued"
                if clear_hash_on_pause:
                    file["verifyPhase"] = ""
                    file["verifyBytesRead"] = 0
                    file["verifyBytesTotal"] = 0
                else:
                    file["verifyPhase"] = "remote" if file.get("xxh3") else ""
                self.queue_cond.notify_all()
            return

        if isinstance(exc, RemoteRateLimited):
            reason = format_error(exc)
            with self.lock:
                task = self.tasks[task_id]
                self._active_verifies.get(task_id, set()).discard(key)
                file["status"] = "verify_queued"
                file["verifyPhase"] = "remote" if file.get("xxh3") else ""
                file["error"] = reason
                control["run"].clear()
                control["rescan"] = False
                self._task_gen[task_id] = self._task_gen.get(task_id, 0) + 1
                self._queued_download_keys.pop(task_id, None)
                self._queued_verify_keys.pop(task_id, None)
                self._queued_remote_verify_keys.pop(task_id, None)
                task["state"] = "paused"
                task["error"] = f"{reason}，任务已自动暂停"
                task["speed"] = 0
                task["updatedAt"] = time.time()
                self.queue_cond.notify_all()
            self._close_task_responses(task_id)
            self.save(force=True)
            self.logger(f"verify rate limited task={task_id}: {reason}", "WARN")
            return

        if isinstance(exc, HashMismatch):
            verify_path.unlink(missing_ok=True)
            with self.lock:
                task = self.tasks[task_id]
                self._active_verifies.get(task_id, set()).discard(key)
                file.pop("segments", None)
                file.pop("hashStamp", None)
                file["downloaded"] = 0
                file["xxh3"] = ""
                file["sha256"] = ""
                file["verifyPhase"] = ""
                file["verifyBytesRead"] = 0
                file["verifyBytesTotal"] = 0
                if source_kind == "target" and not control["cancel"].is_set() and control["run"].is_set():
                    file["status"] = "pending"
                    file["error"] = ""
                else:
                    file["status"] = "failed"
                    file["error"] = format_error(exc)
                task["updatedAt"] = time.time()
                self.queue_cond.notify_all()
            self._cleanup_segment_parts(part)
            self.save(force=True)
            if source_kind != "target":
                self.logger(f"verify file failed task={task_id}: {format_error(exc)}", "WARN")
            return

        with self.lock:
            task = self.tasks[task_id]
            self._active_verifies.get(task_id, set()).discard(key)
            file["status"] = "failed"
            file["verifyPhase"] = ""
            file["error"] = format_error(exc)
            task["updatedAt"] = time.time()
            self.queue_cond.notify_all()
        self.save(force=True)
        self.logger(f"verify file failed task={task_id}: {format_error(exc)}", "WARN")

    def _run_hash_item(self, task_id: str, file: dict, source_kind: str, gen: int, key: str) -> None:
        with self.lock:
            task = self.tasks[task_id]
            control = self._control_for(task_id)
            target, part = self._file_paths(task, file)
        verify_path = target if source_kind == "target" else part

        try:
            self._check_control_now(control)
            if not verify_path.is_file():
                if source_kind == "part" and target.is_file():
                    verify_path = target
                    source_kind = "target"
                else:
                    raise DownloadError(f"暂存文件不存在：{file.get('name')}")
            stamp = file_stamp(verify_path)
            with self.lock:
                reusable = (
                    bool(file.get("xxh3"))
                    and stamp is not None
                    and file.get("hashStamp") == stamp
                )
                digest = str(file.get("xxh3") or "") if reusable else ""
                sha_digest = str(file.get("sha256") or "") if reusable else ""
            if reusable:
                total = stamp[2]
            else:
                digest, sha_digest, total = self._hash_local_file(task, file, verify_path, control=control)
                if stamp is None or stamp != file_stamp(verify_path):
                    raise DownloadError("文件在哈希计算期间发生变化")
            with self.lock:
                file["xxh3"] = digest
                file["sha256"] = sha_digest
                file["hashStamp"] = stamp
                file["verifyBytesRead"] = total
                file["verifyBytesTotal"] = total
                if control["cancel"].is_set():
                    file["status"] = "cancelled"
                    file["verifyPhase"] = ""
                else:
                    file["status"] = "verify_queued"
                    file["verifyPhase"] = "remote"
                task["updatedAt"] = time.time()
                self._active_verifies.get(task_id, set()).discard(key)
                # Keep completed local hashes across a forced service restart.
                if not reusable and file["status"] != "cancelled":
                    self.save(force=True)
                if (file["status"] == "verify_queued" and control["run"].is_set()
                        and self._task_gen.get(task_id, 0) == gen):
                    self._queued_remote_verify_keys.setdefault(task_id, set()).add(key)
                    self._remote_verify_queue.append((task_id, file, source_kind, gen, key))
                self.queue_cond.notify_all()
        except Exception as exc:
            self._handle_verify_error(
                task_id, file, part, verify_path, source_kind, key, control, exc, clear_hash_on_pause=True
            )

    def _run_remote_verify_item(self, task_id: str, file: dict, source_kind: str, gen: int, key: str) -> None:
        with self.lock:
            task = self.tasks[task_id]
            control = self._control_for(task_id)
            target, part = self._file_paths(task, file)
            api_base = task.get("apiBase") or API_BASES[0]
            file_id = int(file.get("id") or 0)
            digest = str(file.get("xxh3") or "")
        verify_path = target if source_kind == "target" else part
        acquired = False

        try:
            self._check_control_now(control)
            if not verify_path.is_file():
                if source_kind == "part" and target.is_file():
                    verify_path = target
                    source_kind = "target"
                else:
                    raise DownloadError(f"暂存文件不存在：{file.get('name')}")
            if not digest:
                digest, sha_digest, total = self._hash_local_file(task, file, verify_path, control=control)
                stamp = file_stamp(verify_path)
                with self.lock:
                    file["xxh3"] = digest
                    file["sha256"] = sha_digest
                    if stamp is not None:
                        file["hashStamp"] = stamp
                    file["verifyBytesRead"] = total
                    file["verifyBytesTotal"] = total
            while not acquired:
                self._check_control_now(control)
                acquired = REMOTE_VERIFY_SLOT.acquire(timeout=0.1)
            with self.lock:
                self._check_control_now(control)
                if self._task_gen.get(task_id, 0) != gen:
                    raise DownloadPaused()
                file["status"] = "remote_verifying"
                file["verifyPhase"] = "remote"
                task["updatedAt"] = time.time()
            prev_task_id = getattr(self._thread_local, "task_id", None)
            self._thread_local.task_id = task_id
            try:
                self._verify_remote_hash(api_base, file_id, digest)
            except Exception:
                self._check_control_now(control)
                raise
            finally:
                self._thread_local.task_id = prev_task_id
            self._check_control_now(control)
            if source_kind == "part":
                os.replace(part, target)
            final_size = target.stat().st_size
            with self.lock:
                self._active_verifies.get(task_id, set()).discard(key)
                file["downloaded"] = final_size
                file["status"] = "finished"
                file["verifyPhase"] = ""
                file["error"] = ""
                task["updatedAt"] = time.time()
                self.queue_cond.notify_all()
            self.save(force=True)
        except Exception as exc:
            self._handle_verify_error(
                task_id, file, part, verify_path, source_kind, key, control, exc, clear_hash_on_pause=False
            )
        finally:
            if acquired:
                REMOTE_VERIFY_SLOT.release()

    def _stream_ranges(self, task_id: str, file: dict, part: Path, remote_size: int, control: dict) -> None:
        if remote_size <= 0:
            self._download_unknown_size(task_id, file, part, control)
            return
        segment = website_segment_size(remote_size)
        while True:
            self._wait_control(control)
            offset = part.stat().st_size if part.exists() else 0
            if offset >= remote_size:
                return
            end = min(remote_size - 1, offset + segment - 1)
            self._download_range(task_id, file, part, offset, end, remote_size, control)

    def _download_range(self, task_id: str, file: dict, part: Path, start: int, end: int, remote_size: int, control: dict) -> None:
        last_error: BaseException | None = None
        for attempt in range(6):
            self._wait_control(control)
            if attempt:
                time.sleep(min(20, 2 ** attempt))
            req = urllib.request.Request(
                file["url"],
                headers={**self._headers("*/*"), "Range": f"bytes={start}-{end}"},
            )
            response = None
            try:
                opener = self.download_opener_factory()
                self._log_route(task_id, "download", file["url"], opener)
                response = opener.open(req, timeout=45)
                self._register_response(task_id, response)
                status = int(getattr(response, "status", response.getcode()))
                if status == 200 and start > 0:
                    response.close()
                    part.unlink(missing_ok=True)
                    with self.lock:
                        file["downloaded"] = 0
                    return
                if status not in (200, 206):
                    raise DownloadError(f"HTTP {status}")
                mode = "ab" if status == 206 and start > 0 else "wb"
                with part.open(mode) as out:
                    while True:
                        self._check_control_now(control)
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        self._record_bytes(task_id, file, len(chunk))
                    out.flush()
                    os.fsync(out.fileno())
                self._check_control_now(control)
                if status == 206:
                    expected = end - start + 1
                    actual = part.stat().st_size - start
                    if actual != expected:
                        raise DownloadError(f"分段大小不一致：{actual} / {expected}")
                elif part.stat().st_size < remote_size:
                    raise DownloadError("服务器忽略 Range，但返回内容不完整")
                return
            except (DownloadCancelled, DownloadPaused):
                raise
            except urllib.error.HTTPError as exc:
                self._check_control_now(control)
                last_error = exc
                if exc.code not in (408, 416, 429) and exc.code < 500:
                    raise
                if exc.code == 416 and part.exists() and part.stat().st_size >= remote_size:
                    return
            except Exception as exc:
                self._check_control_now(control)
                last_error = exc
                if part.exists() and part.stat().st_size > start:
                    with part.open("r+b") as fh:
                        fh.truncate(start)
                    with self.lock:
                        file["downloaded"] = start
            finally:
                if response is not None:
                    self._unregister_response(task_id, response)
                    try:
                        response.close()
                    except Exception:
                        pass
        raise DownloadError(f"重试后仍无法下载：{format_error(last_error or DownloadError('unknown'))}")

    def _download_segment_slice(
        self,
        task_id: str,
        file: dict,
        seg: dict,
        seg_part: Path,
        slice_start: int,
        slice_end: int,
        remote_size: int,
        control: dict,
    ) -> None:
        seg_start = int(seg["start"])
        seg_len = int(seg["end"]) - seg_start + 1
        last_error: BaseException | None = None
        for attempt in range(6):
            self._wait_control(control)
            if attempt:
                time.sleep(min(20, 2 ** attempt))
            disk_before = seg_part.stat().st_size if seg_part.exists() else 0
            if disk_before > seg_len:
                seg_part.unlink(missing_ok=True)
                disk_before = 0
            with self.lock:
                if file.get("status") in ("failed", "cancelled"):
                    raise DownloadPaused() if file.get("status") == "failed" else DownloadCancelled()
                seg["downloaded"] = disk_before
            cur_start = max(slice_start, seg_start + disk_before)
            if cur_start > slice_end:
                return
            expected = slice_end - cur_start + 1
            req = urllib.request.Request(
                file["url"],
                headers={**self._headers("*/*"), "Range": f"bytes={cur_start}-{slice_end}"},
            )
            response = None
            range_unsupported = False
            try:
                opener = self.download_opener_factory()
                self._log_route(task_id, "download", file["url"], opener)
                response = opener.open(req, timeout=45)
                self._register_response(task_id, response)
                status = int(getattr(response, "status", response.getcode()))
                if status == 200 and (cur_start > 0 or slice_end < remote_size - 1):
                    range_unsupported = True
                    raise DownloadError("服务器不支持 Range 分段请求")
                if status not in (200, 206):
                    raise DownloadError(f"HTTP {status}")
                mode = "ab" if disk_before > 0 else "wb"
                written = 0
                with seg_part.open(mode) as out:
                    while written < expected:
                        self._check_control_now(control)
                        with self.lock:
                            if file.get("status") in ("failed", "cancelled"):
                                raise DownloadPaused() if file.get("status") == "failed" else DownloadCancelled()
                        chunk = response.read(min(256 * 1024, expected - written))
                        if not chunk:
                            break
                        out.write(chunk)
                        written += len(chunk)
                        self._record_bytes(task_id, file, len(chunk), seg=seg)
                    out.flush()
                    os.fsync(out.fileno())
                self._check_control_now(control)
                if written != expected:
                    raise DownloadError(f"分段大小不一致：{written} / {expected}")
                return
            except (DownloadCancelled, DownloadPaused):
                raise
            except urllib.error.HTTPError as exc:
                self._check_control_now(control)
                last_error = exc
                if exc.code not in (408, 416, 429) and exc.code < 500:
                    raise
            except Exception as exc:
                if range_unsupported:
                    raise
                self._check_control_now(control)
                last_error = exc
                actual_disk = seg_part.stat().st_size if seg_part.exists() else 0
                if actual_disk > seg_len:
                    seg_part.unlink(missing_ok=True)
                    actual_disk = 0
                with self.lock:
                    seg["downloaded"] = actual_disk
                    file["downloaded"] = sum(int(item.get("downloaded") or 0) for item in (file.get("segments") or []))
            finally:
                if response is not None:
                    self._unregister_response(task_id, response)
                    try:
                        response.close()
                    except Exception:
                        pass
        raise DownloadError(f"重试后仍无法下载：{format_error(last_error or DownloadError('unknown'))}")

    def _download_unknown_size(self, task_id: str, file: dict, part: Path, control: dict) -> None:
        offset = part.stat().st_size if part.exists() else 0
        headers = self._headers("*/*")
        if offset:
            headers["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(file["url"], headers=headers)
        try:
            opener = self.download_opener_factory()
            self._log_route(task_id, "download", file["url"], opener)
            response = opener.open(req, timeout=45)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and offset > 0:
                return
            raise
        self._register_response(task_id, response)
        try:
            status = int(getattr(response, "status", response.getcode()))
            mode = "ab" if offset and status == 206 else "wb"
            if mode == "wb":
                with self.lock:
                    file["downloaded"] = 0
            with part.open(mode) as out:
                while True:
                    self._check_control_now(control)
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    self._record_bytes(task_id, file, len(chunk))
                out.flush()
                os.fsync(out.fileno())
            self._check_control_now(control)
        except (DownloadCancelled, DownloadPaused):
            raise
        except Exception:
            self._check_control_now(control)
            raise
        finally:
            self._unregister_response(task_id, response)
            response.close()

    @staticmethod
    def _check_control_now(control: dict) -> None:
        if control["cancel"].is_set():
            raise DownloadCancelled()
        if not control["run"].is_set():
            raise DownloadPaused()

    @staticmethod
    def _wait_control(control: dict) -> None:
        if control["cancel"].is_set():
            raise DownloadCancelled()
        while not control["run"].wait(timeout=0.4):
            if control["cancel"].is_set():
                raise DownloadCancelled()

    def _advance_transfer_speed(self, task: dict, count: int, now: float) -> None:
        sample = task.setdefault("_speedSample", {"at": now, "bytes": 0})
        sample["bytes"] += count
        elapsed = now - sample["at"]
        if elapsed >= 0.8:
            instant = sample["bytes"] / elapsed
            previous = float(task.get("speed") or 0)
            task["speed"] = int(instant if not previous else previous * 0.35 + instant * 0.65)
            sample["at"] = now
            sample["bytes"] = 0
        task["updatedAt"] = now

    def _record_bytes(self, task_id: str, file: dict, count: int, seg: dict | None = None) -> None:
        now = time.time()
        with self.lock:
            task = self.tasks[task_id]
            if seg is not None:
                seg_len = max(0, int(seg["end"]) - int(seg["start"]) + 1)
                seg["downloaded"] = min(seg_len, int(seg.get("downloaded") or 0) + count)
                file["downloaded"] = sum(
                    int(item.get("downloaded") or 0) for item in (file.get("segments") or [])
                )
            else:
                file["downloaded"] = int(file.get("downloaded") or 0) + count
            self._advance_transfer_speed(task, count, now)
        self.save()

    def _hash_local_file(
        self,
        task: dict,
        file: dict,
        path: Path,
        *,
        control: dict | None = None,
    ) -> tuple[str, str, int]:
        hasher = xxhash.xxh3_128()
        sha = hashlib.sha256()
        total = path.stat().st_size
        with self.lock:
            file["status"] = "verifying"
            file["verifyPhase"] = "hashing"
            file["verifyBytesRead"] = 0
            file["verifyBytesTotal"] = total
            task["updatedAt"] = time.time()
        with path.open("rb") as fh:
            while True:
                if control is not None:
                    self._check_control_now(control)
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
                sha.update(chunk)
                with self.lock:
                    file["verifyBytesRead"] += len(chunk)
                    task["updatedAt"] = time.time()
        if control is not None:
            self._check_control_now(control)
        return hasher.hexdigest(), sha.hexdigest(), total

    def _verify_file(self, task: dict, file: dict, path: Path, *, control: dict | None = None) -> None:
        digest, sha_digest, total = self._hash_local_file(task, file, path, control=control)
        stamp = file_stamp(path)
        with self.lock:
            file["verifyBytesRead"] = total
            file["verifyPhase"] = "remote"
            file["status"] = "verify_queued"
            file["xxh3"] = digest
            file["sha256"] = sha_digest
            if stamp is not None:
                file["hashStamp"] = stamp
            task["updatedAt"] = time.time()
        self.save()
        task_id = task.get("id")
        prev_task_id = getattr(self._thread_local, "task_id", None)
        self._thread_local.task_id = task_id
        with REMOTE_VERIFY_SLOT:
            with self.lock:
                file["status"] = "remote_verifying"
            try:
                self._verify_remote_hash(task.get("apiBase") or API_BASES[0], int(file.get("id") or 0), digest)
            except Exception:
                if control is not None:
                    self._check_control_now(control)
                raise
            finally:
                self._thread_local.task_id = prev_task_id
        if control is not None:
            self._check_control_now(control)

    def _verify_remote_hash(self, base: str, file_id: int, digest: str) -> None:
        if not self.check_remote_hash(base, file_id, digest):
            raise HashMismatch("XXH3-128 校验失败，文件可能已损坏")

    def _log_route(self, task_id: str | None, kind: str, url: str, opener: urllib.request.OpenerDirector) -> None:
        if not task_id:
            return
        route = inspect_route(url, opener)
        summary = route["summary"]
        key = (task_id, kind)
        with self.lock:
            if self._logged_routes.get(key) == summary:
                return
            self._logged_routes[key] = summary
        host = route["host"] or "-"
        self.logger(f"{kind} route task={task_id} host={host} via={summary}", "INFO")

    def _open_remote(self, req: urllib.request.Request, timeout: int):
        task_id = getattr(self._thread_local, "task_id", None)
        opener = self.opener_factory()
        self._log_route(task_id, "verify", getattr(req, "full_url", ""), opener)
        response = opener.open(req, timeout=timeout)
        if task_id:
            self._register_response(task_id, response)
        return response

    def _close_remote(self, response) -> None:
        task_id = getattr(self._thread_local, "task_id", None)
        if task_id and response is not None:
            self._unregister_response(task_id, response)
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def check_remote_hash(self, base: str, file_id: int, digest: str) -> bool:
        if not file_id:
            raise DownloadError("文件 ID 缺失，无法校验")
        body = json.dumps({
            "fileId": file_id,
            "hash": digest,
            "processorName": "RJ Library Python",
            "UA": USER_AGENT,
        }).encode("utf-8")
        last_error: BaseException | None = None
        candidates = [base, *(item for item in API_BASES if item != base)]
        task_id = getattr(self._thread_local, "task_id", None)
        control = self.controls.get(task_id) if task_id else None
        for index, candidate in enumerate(candidates):
            if control is not None:
                self._check_control_now(control)
            if index:
                time.sleep(min(index * 2, 5))
                if control is not None:
                    self._check_control_now(control)
            response = None
            try:
                token = self._guest_token(candidate)
                headers = self._headers("application/json")
                headers["Content-Type"] = "application/json"
                headers["Authorization"] = f"Bearer {token}"
                req = urllib.request.Request(
                    f"{candidate}/api/media/verify-workfile-hash",
                    data=body,
                    headers=headers,
                    method="POST",
                )
                response = self._open_remote(req, timeout=30)
                result = json.loads(response.read().decode("utf-8"))
                verdict = result.get("result") if isinstance(result, dict) else None
                if not isinstance(verdict, (bool, int)) or verdict not in (0, 1):
                    raise ValueError("网站未返回有效的哈希校验结果")
                return bool(verdict)
            except (DownloadCancelled, DownloadPaused, DownloadError):
                raise
            except Exception as exc:
                if control is not None:
                    self._check_control_now(control)
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    raise RemoteRateLimited("云端校验请求过于频繁，请稍后再试（HTTP 429）") from exc
                last_error = exc
                self.tokens.pop(candidate, None)
            finally:
                self._close_remote(response)
        raise DownloadError(f"无法完成网站哈希校验：{format_error(last_error or DownloadError('unknown'))}")

    def _guest_token(self, base: str) -> str:
        cached = self.tokens.get(base)
        if cached and cached[0] > time.time():
            return cached[1]
        body = json.dumps({"name": "guest", "password": "guest"}).encode("utf-8")
        headers = self._headers("application/json")
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{base}/api/auth/me", data=body, headers=headers, method="POST")
        response = self._open_remote(req, timeout=30)
        try:
            result = json.loads(response.read().decode("utf-8"))
        finally:
            self._close_remote(response)
        token = str(result.get("token") or "")
        if not token:
            raise DownloadError("无法获取文件校验凭据")
        self.tokens[base] = (time.time() + 6 * 3600, token)
        return token

    def _finalize(self, task: dict) -> None:
        if task.get("repair"):
            self._finalize_repair(task)
            return
        stage = Path(task["stage"])
        target = Path(task["target"])
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            os.replace(stage, target)
        else:
            for source in sorted(stage.rglob("*")):
                if not source.is_file():
                    continue
                rel = source.relative_to(stage)
                destination = target / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    if destination.stat().st_size == source.stat().st_size:
                        source.unlink()
                        continue
                    destination = self._conflict_path(destination)
                os.replace(source, destination)
            for folder in sorted((p for p in stage.rglob("*") if p.is_dir()), reverse=True):
                try:
                    folder.rmdir()
                except OSError:
                    pass
            try:
                stage.rmdir()
            except OSError:
                pass
        parent = stage.parent
        while parent.name and parent.name != ".rj-library-downloading":
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent

    def _finalize_repair(self, task: dict) -> None:
        stage = Path(task["stage"])
        root = Path(task["target"])
        pending = []
        for file in task["files"]:
            source = self._repair_stage_file(stage, file["stageName"])
            dest = repair_path(root, file["destination"])
            stamp = file_stamp(dest)
            if not source.exists():
                if stamp and file.get("sha256"):
                    digest = hashlib.sha256()
                    with dest.open("rb") as fh:
                        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest() == file["sha256"]:
                        continue
                raise DownloadError(f"暂存文件已丢失：{dest.name}")
            if stamp != file["original"]:
                raise DownloadError(f"下载期间文件已变化，请重新校验：{dest.name}")
            pending.append((source, dest, file))

        for source, dest, file in pending:
            dest.parent.mkdir(parents=True, exist_ok=True)
            repair_path(root, file["destination"])
            if file_stamp(dest) != file["original"]:
                raise DownloadError(f"下载期间文件已变化，请重新校验：{dest.name}")
            if file["original"] is not None:
                os.replace(source, dest)
            elif os.name == "nt":
                os.rename(source, dest)
            else:
                os.link(source, dest)
                source.unlink()
        self._cleanup_task_stage(task)

    @staticmethod
    def _repair_stage_file(stage: Path, name: str) -> Path:
        parent = stage.parents[2]
        return repair_path(parent, [*stage.relative_to(parent).parts, name])

    @staticmethod
    def _conflict_path(path: Path) -> Path:
        for index in range(1, 1000):
            suffix = " (cloud)" if index == 1 else f" (cloud {index})"
            candidate = path.with_name(f"{path.stem}{suffix}{path.suffix}")
            if not candidate.exists():
                return candidate
        raise DownloadError(f"无法为重复文件生成名称：{path.name}")

    def _register_response(self, task_id: str, response) -> None:
        with self.lock:
            self.active_responses.setdefault(task_id, set()).add(response)

    def _unregister_response(self, task_id: str, response) -> None:
        with self.lock:
            self.active_responses.setdefault(task_id, set()).discard(response)

    @staticmethod
    def _headers(accept: str) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Origin": ORIGIN,
            "Referer": f"{ORIGIN}/",
            "Accept": accept,
            "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
        }

