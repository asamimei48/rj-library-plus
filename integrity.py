"""Read-only comparison of a local RJ folder with the cloud file tree."""

from __future__ import annotations

import os
import queue
import stat
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generator

import xxhash

from downloader import (
    WINDOWS_REPLACEMENTS, DownloadError, DownloadManager, RemoteRateLimited,
    file_stamp, repair_path, sanitize_name,
)


REMOTE_VERIFY_WORKERS = 2


_BROWSER_CONTROLS = str.maketrans({code: chr(0x2400 + code) for code in range(32)})


def _path_key(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(os.path.normcase(part) for part in parts)


def _local_files(root: Path) -> dict[tuple[str, ...], Path]:
    files = {}
    folders = [root]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    folders.append(path)
                elif stat.S_ISREG(info.st_mode):
                    files[_path_key(path.relative_to(root).parts)] = path
    return files


def _browser_name(name: str) -> str:
    return name.translate(WINDOWS_REPLACEMENTS).translate(_BROWSER_CONTROLS).replace("\u200c", "")


def _name_variants(name: str) -> tuple[str, str, str]:
    browser = _browser_name(name)
    return browser, browser.replace("~", "～"), sanitize_name(name)


def _match_files(
    remote_paths: list[tuple[str, ...]], local: dict[tuple[str, ...], Path]
) -> list[set[tuple[str, ...]]]:
    # ZIP keeps the original names. Native browser and Python downloads escape some characters.
    exact_keys = [_path_key(parts) for parts in remote_paths]
    reserved = set(exact_keys)
    matches = []
    for parts, exact in zip(remote_paths, exact_keys):
        if exact in local:
            matches.append({exact})
            continue
        candidates = {_path_key(variant) for variant in zip(*map(_name_variants, parts))}
        matches.append((candidates - reserved) & local.keys())
    return matches


def _local_digest(path: Path, expected_size: int) -> Generator[dict, None, tuple[str | None, str]]:
    # Recheck the file after reading so a concurrent edit cannot pass the check.
    with path.open("rb") as stream:
        initial = os.fstat(stream.fileno())
        if expected_size and initial.st_size != expected_size:
            return None, f"大小不同（本地 {initial.st_size:,} 字节，云端 {expected_size:,} 字节）"
        hasher = xxhash.xxh3_128()
        read = 0
        last_update = time.monotonic()
        yield {"type": "hashing", "bytesRead": read, "bytesTotal": initial.st_size}
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
            read += len(chunk)
            now = time.monotonic()
            if now - last_update >= 0.25:
                yield {"type": "hashing", "bytesRead": read, "bytesTotal": initial.st_size}
                last_update = now
        current = path.stat()
        if (
            read != initial.st_size or current.st_size != initial.st_size
            or current.st_mtime_ns != initial.st_mtime_ns or not os.path.samestat(initial, current)
        ):
            raise OSError("校验期间文件发生变化")
        return hasher.hexdigest(), ""


def _missing_destination(root: Path, parts: tuple[str, ...]) -> Path:
    # Prefer the spelling of an existing parent so repaired files stay alongside their siblings.
    variants = [parts, *zip(*map(_name_variants, parts))]
    for length in range(len(parts) - 1, 0, -1):
        prefixes = {
            root.joinpath(*variant[:length]) for variant in variants
            if all(part not in ("", ".", "..") and not any(c in part for c in "/\\:\0") for part in variant[:length])
        }
        existing = [path for path in prefixes if path.is_dir()]
        if len(existing) > 1:
            raise ValueError(f"有多个本地目录对应云端路径：{'/'.join(parts)}")
        if existing:
            return existing[0].joinpath(*(sanitize_name(part) for part in parts[length:]))
    return root.joinpath(*(sanitize_name(part) for part in parts))


def plan_repair(manager: DownloadManager, rj: str, root: Path, record: dict) -> tuple[str, list[dict]]:
    issues = {item["path"]: item["status"] for item in record["issues"] if item["status"] in ("missing", "mismatch")}
    base, remote = manager.fetch_catalog_files(rj)
    paths = [(*file["path"], file["name"]) for file in remote]
    labels = Counter("/".join(parts) for parts in paths)
    if any(labels[label] != 1 for label in issues):
        raise ValueError("云端文件列表已变化或存在重名，请重新校验后再修复")
    local = _local_files(root)
    matches = _match_files(paths, local)
    usage = Counter(key for candidates in matches for key in candidates)
    plan = []
    prospective = dict(local)
    destinations = set()
    for index, (file, parts, candidates) in enumerate(zip(remote, paths, matches)):
        status = issues.get("/".join(parts))
        if not status:
            continue
        if len(candidates) > 1 or any(usage[key] > 1 for key in candidates):
            raise ValueError(f"有多个文件对应同一路径：{'/'.join(parts)}")
        if candidates:
            if status == "missing":
                continue
            dest = local[next(iter(candidates))]
        else:
            dest = _missing_destination(root, parts)
        relative = list(dest.relative_to(root).parts)
        repair_path(root, relative)
        original = file_stamp(dest)
        if original is not None:
            if not candidates:
                raise ValueError(f"修复目标已存在，请重新校验：{dest.name}")
            with closing(_local_digest(dest, file["size"])) as events:
                try:
                    while True:
                        next(events)
                except StopIteration as done:
                    digest, _ = done.value
            if digest and manager.check_remote_hash(base, file["id"], digest):
                continue
            if file_stamp(dest) != original:
                raise ValueError(f"文件已变化，请重新校验：{dest.name}")
        if not file["id"]:
            raise ValueError(f"云端文件缺少校验 ID：{dest.name}")
        key = _path_key(tuple(relative))
        if key in destinations:
            raise ValueError(f"有多个云端文件对应同一修复目标：{dest.name}")
        destinations.add(key)
        prospective[key] = dest
        plan.append((index, key, {**file, "stageName": f"{index}.bin", "destination": relative, "original": original}))
    updated = _match_files(paths, prospective)
    usage = Counter(key for candidates in updated for key in candidates)
    if any(updated[index] != {key} or usage[key] != 1 for index, key, _ in plan):
        raise ValueError("云端文件与本地目标路径存在冲突，请重新校验")
    return base, [file for _, _, file in plan]


def verify_folder(manager: DownloadManager, rj: str, root: Path) -> Generator[dict, None, None]:
    yield {"type": "catalog"}
    base, remote = manager.fetch_catalog_files(rj)
    yield {"type": "inventory", "total": len(remote)}
    local = _local_files(root)
    paths = [(*item["path"], item["name"]) for item in remote]
    matches = _match_files(paths, local)
    usage = Counter(key for candidates in matches for key in candidates)
    extras = sorted(path.relative_to(root).as_posix() for key, path in local.items() if key not in usage)
    total = len(remote)
    if not total:
        yield {"type": "finished", "extras": extras}
        return

    remote_queue: queue.Queue[tuple[int, str, int, str] | None] = queue.Queue()
    event_queue: queue.Queue[dict | None] = queue.Queue()
    state_lock = threading.Lock()
    stop_event = threading.Event()
    slots: list[dict | None] = [None] * total
    next_commit = 0
    hashed = 0
    confirmed = 0
    pending_remote = 0
    hash_finished = False
    hash_path = ""
    hash_bytes_read = 0
    hash_bytes_total = 0
    remote_active: list[str] = []
    rate_limit = ""
    worker_error: BaseException | None = None

    def build_stage_event(prefer_remote: bool = False) -> dict:
        if (hash_finished or prefer_remote or not hash_path) and remote_active:
            stage_type = "remote"
            current_path = remote_active[0]
        elif hash_path:
            stage_type = "hashing"
            current_path = hash_path
        elif remote_active:
            stage_type = "remote"
            current_path = remote_active[0]
        else:
            stage_type = "progress"
            current_path = ""
        return {
            "type": stage_type,
            "path": current_path,
            "bytesRead": hash_bytes_read if stage_type == "hashing" else 0,
            "bytesTotal": hash_bytes_total if stage_type == "hashing" else 0,
            "hashed": hashed,
            "confirmed": confirmed,
            "remoteActive": len(remote_active),
            "hashDone": hash_finished,
            "hashPath": hash_path,
            "remotePath": remote_active[0] if remote_active else "",
        }

    def commit_slot_locked(index: int, label: str, status: str, reason: str) -> None:
        nonlocal next_commit, confirmed
        slots[index] = {"type": "result", "path": label, "status": status, "reason": reason}
        confirmed += 1
        while next_commit < total and slots[next_commit] is not None:
            event_queue.put(slots[next_commit])
            next_commit += 1

    def hash_worker() -> None:
        nonlocal hashed, pending_remote, hash_finished, hash_path, hash_bytes_read, hash_bytes_total, worker_error
        try:
            for index, (file, parts, candidates) in enumerate(zip(remote, paths, matches)):
                if stop_event.is_set():
                    break
                label = "/".join(parts)
                if not candidates:
                    with state_lock:
                        hashed += 1
                        commit_slot_locked(index, label, "missing", "")
                        event_queue.put(build_stage_event())
                    continue
                if len(candidates) > 1 or usage[next(iter(candidates))] > 1:
                    with state_lock:
                        hashed += 1
                        commit_slot_locked(index, label, "unverified", "有多个文件对应同一路径")
                        event_queue.put(build_stage_event())
                    continue

                status = ""
                reason = ""
                digest: str | None = None
                try:
                    path = local[next(iter(candidates))].resolve(strict=True)
                    if not path.is_relative_to(root):
                        raise PermissionError("文件已移出本地作品文件夹")
                    with state_lock:
                        hash_path = label
                        hash_bytes_read = 0
                        hash_bytes_total = int(file.get("size") or 0)
                        event_queue.put(build_stage_event())
                    with closing(_local_digest(path, file["size"])) as events:
                        try:
                            while True:
                                if stop_event.is_set():
                                    break
                                progress = next(events)
                                with state_lock:
                                    hash_path = label
                                    hash_bytes_read = progress.get("bytesRead", 0)
                                    hash_bytes_total = progress.get("bytesTotal", 0)
                                    event_queue.put(build_stage_event())
                        except StopIteration as done:
                            digest, reason = done.value
                    if stop_event.is_set():
                        break
                    if digest is None:
                        status = "mismatch"
                    elif not file["id"]:
                        status, reason = "unverified", "云端文件 ID 缺失"
                except FileNotFoundError:
                    status, reason = "missing", "校验时文件已不存在"
                except OSError as exc:
                    status, reason = "unverified", exc.strerror or str(exc)

                with state_lock:
                    hashed += 1
                    hash_path = ""
                    hash_bytes_read = 0
                    hash_bytes_total = 0
                    if status:
                        commit_slot_locked(index, label, status, reason)
                        event_queue.put(build_stage_event())
                    elif rate_limit:
                        commit_slot_locked(index, label, "unverified", rate_limit)
                        event_queue.put(build_stage_event())
                    else:
                        pending_remote += 1
                        remote_queue.put((index, label, file["id"], digest))
                        event_queue.put(build_stage_event())
        except BaseException as exc:
            worker_error = exc
            stop_event.set()
        finally:
            with state_lock:
                hash_finished = True
                hash_path = ""
                hash_bytes_read = 0
                hash_bytes_total = 0
                event_queue.put(build_stage_event(prefer_remote=True))
                if pending_remote == 0 or stop_event.is_set():
                    event_queue.put(None)
            for _ in range(REMOTE_VERIFY_WORKERS):
                remote_queue.put(None)

    def remote_worker() -> None:
        nonlocal pending_remote, rate_limit, worker_error
        while not stop_event.is_set():
            item = remote_queue.get()
            if item is None:
                return
            index, label, file_id, digest = item
            if stop_event.is_set():
                return
            with state_lock:
                limited = rate_limit
                if not limited:
                    remote_active.append(label)
                    event_queue.put(build_stage_event(prefer_remote=True))
            if limited:
                status, reason = "unverified", limited
            else:
                try:
                    matched = manager.check_remote_hash(base, file_id, digest)
                    status = "matched" if matched else "mismatch"
                    reason = "" if matched else "XXH3-128 哈希不同"
                except DownloadError as exc:
                    status, reason = "unverified", str(exc)
                    if isinstance(exc, RemoteRateLimited):
                        with state_lock:
                            rate_limit = reason
                except BaseException as exc:
                    with state_lock:
                        worker_error = exc
                        stop_event.set()
                        if label in remote_active:
                            remote_active.remove(label)
                        pending_remote -= 1
                        event_queue.put(None)
                    return

            with state_lock:
                if label in remote_active:
                    remote_active.remove(label)
                pending_remote -= 1
                commit_slot_locked(index, label, status, reason)
                event_queue.put(build_stage_event(prefer_remote=True))
                if hash_finished and pending_remote == 0:
                    event_queue.put(None)

    hash_thread = threading.Thread(target=hash_worker, daemon=True, name=f"rj-hash-{rj}")
    remote_threads = [
        threading.Thread(target=remote_worker, daemon=True, name=f"rj-remote-{rj}-{i}")
        for i in range(REMOTE_VERIFY_WORKERS)
    ]
    hash_thread.start()
    for worker in remote_threads:
        worker.start()

    try:
        while True:
            event = event_queue.get()
            if event is None:
                break
            yield event
        if worker_error is not None:
            raise worker_error
        yield {"type": "finished", "extras": extras}
    finally:
        stop_event.set()
        for _ in range(REMOTE_VERIFY_WORKERS):
            remote_queue.put(None)
        hash_thread.join(timeout=5)
        for worker in remote_threads:
            worker.join(timeout=5)


@dataclass
class IntegrityTask:
    rj: str
    root: Path
    scan_root: Path
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"
    total: int = 0
    hashed: int = 0
    confirmed: int = 0
    remote_active: int = 0
    path: str = ""
    hash_path: str = ""
    remote_path: str = ""
    event: dict = field(default_factory=lambda: {"type": "catalog"})
    results: list[dict] = field(default_factory=list)
    extras: list[str] = field(default_factory=list)
    record: dict | None = None
    error: str = ""

    def summary(self, position: int = 0) -> dict:
        return {
            "id": self.id, "rj": self.rj, "state": self.state, "position": position,
            "done": len(self.results), "hashed": self.hashed, "confirmed": self.confirmed,
            "remoteActive": self.remote_active, "total": self.total, "record": self.record,
        }


class IntegrityQueue:
    def __init__(
        self, manager: DownloadManager,
        save_record: Callable[[str, list[dict], list[str], str, Path], dict],
        log: Callable[[str, str], None],
    ):
        self._manager = manager
        self._save_record = save_record
        self._log = log
        self._lock = threading.Lock()
        self._pending: deque[IntegrityTask] = deque()
        self._recent: deque[IntegrityTask] = deque(maxlen=20)
        self._active: IntegrityTask | None = None
        self._worker: threading.Thread | None = None

    def enqueue(self, rj: str, root: Path, scan_root: Path) -> dict:
        with self._lock:
            if self._active and self._active.rj == rj:
                return {"task": self._active.summary(), "added": False}
            for position, task in enumerate(self._pending, 1):
                if task.rj == rj:
                    return {"task": task.summary(position), "added": False}

            waiting = bool(self._active or self._pending)
            task = IntegrityTask(rj, root, scan_root)
            self._pending.append(task)
            if self._worker is None:
                worker = threading.Thread(target=self._run, daemon=True, name="rj-integrity")
                try:
                    worker.start()
                except RuntimeError:
                    self._pending.pop()
                    raise
                self._worker = worker
            return {"task": task.summary(len(self._pending)), "added": True, "waiting": waiting}

    def snapshot(self, task_id: str = "", after_id: str = "", after: int = 0) -> dict:
        with self._lock:
            entries = list(enumerate(self._pending, 1))
            if self._active:
                entries.insert(0, (0, self._active))
            entries.extend((0, task) for task in self._recent)
            tasks = [task.summary(position) for position, task in entries]
            if not entries:
                return {"tasks": tasks, "detail": None}
            position, task = next((entry for entry in entries if entry[1].id == task_id), entries[0])
            offset = max(after, 0) if task.id == after_id else 0
            detail = {
                **task.summary(position), "path": task.path, "hashPath": task.hash_path,
                "remotePath": task.remote_path, "event": task.event,
                "results": task.results[offset:],
                "extras": task.extras[max(0, offset - len(task.results)):], "error": task.error,
            }
            return {"tasks": tasks, "detail": detail}

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._worker = None
                    return
                task = self._pending.popleft()
                task.state = "running"
                self._active = task

            record = None
            extras = []
            error = ""
            try:
                extras = self._verify(task)
                record = self._save_record(task.rj, task.results, extras, task.id, task.root)
                record = {key: value for key, value in record.items() if key not in ("issues", "extraPaths", "folder")}
            except (DownloadError, OSError) as exc:
                error = str(exc) or "云端校验失败"
            except Exception as exc:
                self._log(f"integrity rj={task.rj} failed: {exc}", "ERROR")
                error = "云端校验失败"

            with self._lock:
                task.state = "completed" if record is not None else "failed"
                task.record = record
                task.extras = extras
                task.error = error
                self._active = None
                self._recent.appendleft(task)

    def _verify(self, task: IntegrityTask) -> list[str]:
        root = task.root.resolve()
        if root != task.root or not root.is_relative_to(task.scan_root) or not root.is_dir():
            raise OSError("本地作品文件夹已不可用")
        for event in verify_folder(self._manager, task.rj, root):
            phase = event["type"]
            if phase == "finished":
                return event["extras"]
            with self._lock:
                if phase == "inventory":
                    task.event = event
                    task.total = event["total"]
                elif phase == "result":
                    task.results.append(event)
                else:
                    task.event = event
                    if "hashed" in event:
                        task.hashed = event["hashed"]
                    if "confirmed" in event:
                        task.confirmed = event["confirmed"]
                    if "remoteActive" in event:
                        task.remote_active = event["remoteActive"]
                    task.hash_path = event.get("hashPath", task.hash_path)
                    task.remote_path = event.get("remotePath", task.remote_path)
                    if event.get("path"):
                        task.path = event["path"]
        raise RuntimeError("校验提前结束")
