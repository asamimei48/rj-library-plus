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
from downloader import DownloadManager


class CatalogManager(DownloadManager):
    def __init__(self, root):
        super().__init__(root / 'downloads.json', lambda: str(root), urllib.request.build_opener, lambda *_: None)
        self.root = root
        self.lookups = []
        self.add_local_during_lookup = False

    def fetch_catalog(self, rj, force=False):
        self.lookups.append(rj)
        if self.add_local_during_lookup:
            (self.root / rj).mkdir()
        self.catalog_files[rj] = [{'key': 'clip', 'name': 'clip.wav', 'size': 4}]
        return {'rj': rj, 'title': rj, 'apiBase': 'fixture'}

    def resume(self, task_id):
        # Leave tasks queued to exercise duplicate submission without downloading anything.
        pass


class DuplicateDownloadTest(unittest.TestCase):
    def test_query_and_create_reject_local_folders_and_archives(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'Collection' / 'Title rj_000001').mkdir(parents=True)
            (root / 'RJ000002.7z').touch()
            manager = CatalogManager(root)
            with (
                patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(root)}, create=True),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'log', lambda *_: None),
                server.RJHTTPServer(('127.0.0.1', 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f'http://127.0.0.1:{httpd.server_port}'

                def request(path, data=None):
                    body = json.dumps(data).encode() if data is not None else None
                    req = urllib.request.Request(url + path, body, {'Content-Type': 'application/json'})
                    try:
                        response = opener.open(req, timeout=4)
                    except urllib.error.HTTPError as exc:
                        response = exc
                    with response:
                        return response.status, json.load(response)

                def query(rj):
                    return request(f'/api/remote/tracks?rj={rj}')

                def create(rj):
                    return request('/api/downloads', {'rj': rj, 'selected': ['clip']})

                try:
                    for rj in ('RJ000001', 'RJ000002', 'RJ00000001'):
                        for response in (query(rj), create(rj)):
                            self.assertEqual(response[0], 409)
                            self.assertIn('已存在于本地收藏', response[1]['error'])
                    self.assertEqual(manager.lookups, [])
                    self.assertEqual(manager.list_tasks()['tasks'], [])

                    self.assertEqual(query('RJ000003')[0], 200)
                    manager.add_local_during_lookup = True
                    self.assertEqual(create('RJ000003')[0], 409)
                    self.assertEqual(manager.list_tasks()['tasks'], [])

                    manager.add_local_during_lookup = False
                    self.assertEqual(create('RJ000004')[0], 201)
                    self.assertEqual(create('RJ000004')[0], 409)
                    self.assertEqual(len(manager.list_tasks()['tasks']), 1)
                finally:
                    httpd.shutdown()
                    thread.join(timeout=3)

    def test_scan_and_public_work_expose_all_local_paths_for_duplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            folder_a = root / 'GroupA' / 'RJ000010'
            folder_b = root / 'GroupB' / 'RJ000010'
            archive = root / 'RJ000010.zip'
            folder_a.mkdir(parents=True)
            folder_b.mkdir(parents=True)
            (folder_a / 'a.wav').write_bytes(b'1234')
            (folder_b / 'b.wav').write_bytes(b'5678')
            archive.write_bytes(b'zip')
            with patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(root), 'scan_nested': True, 'scan_sizes': True}, create=True):
                scan = server.scan_folder(str(root), force=True)
                group = scan['groups']['RJ000010']
                work = server.public_work(group, {})
                all_paths = {item['path'] for item in work['allFiles']}
                self.assertEqual(work['duplicateCount'], 3)
                self.assertEqual(all_paths, {str(folder_a), str(folder_b), str(archive)})

    def test_download_payload_attaches_cached_cover_and_prefetches_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            covers = root / 'covers'
            covers.mkdir()
            cover_file = covers / '344976.jpg'
            cover_file.write_bytes(b'\xff\xd8\xff' + b'0' * 1200)
            downloads_path = root / 'downloads.json'
            manager = CatalogManager(root)
            fetched: list[str] = []

            def fake_ensure_work(rj):
                fetched.append(rj)
                (covers / '999999.jpg').write_bytes(b'\xff\xd8\xff' + b'1' * 1200)
                return {'rj': rj, 'cover': '999999.jpg', 'fetchedAt': 100.0}

            with (
                patch.object(server, 'COVER_DIR', covers),
                patch.object(server, 'DOWNLOADS_PATH', downloads_path),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'cache', {'works': {}}, create=True),
                patch.object(server, 'ensure_work', side_effect=fake_ensure_work),
            ):
                payload = server._decorate_download_payload({
                    'ok': True,
                    'tasks': [
                        {'id': 't1', 'rj': 'RJ344976'},
                        {'id': 't2', 'rj': 'RJ999999'},
                    ],
                })
                self.assertTrue(payload['tasks'][0]['cover'].startswith('/api/cover/RJ344976.jpg?v='))
                self.assertIsNone(payload['tasks'][1]['cover'])
                deadline = __import__('time').time() + 3
                while __import__('time').time() < deadline and not fetched:
                    __import__('time').sleep(0.02)
                self.assertEqual(fetched, ['RJ999999'])
                deadline = __import__('time').time() + 3
                while __import__('time').time() < deadline and not (covers / '999999.jpg').exists():
                    __import__('time').sleep(0.02)
                refreshed = server._decorate_download_payload({'ok': True, 'tasks': [{'id': 't2', 'rj': 'RJ999999'}]})
                self.assertTrue(refreshed['tasks'][0]['cover'].startswith('/api/cover/RJ999999.jpg?v='))

    def test_query_and_create_reject_active_download_queue_duplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manager = CatalogManager(root)
            with (
                patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(root)}, create=True),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'log', lambda *_: None),
                server.RJHTTPServer(('127.0.0.1', 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f'http://127.0.0.1:{httpd.server_port}'

                def request(path, data=None):
                    body = json.dumps(data).encode() if data is not None else None
                    req = urllib.request.Request(url + path, body, {'Content-Type': 'application/json'})
                    try:
                        response = opener.open(req, timeout=4)
                    except urllib.error.HTTPError as exc:
                        response = exc
                    with response:
                        return response.status, json.load(response)

                try:
                    status, created = request('/api/downloads', {'rj': 'RJ000004', 'selected': ['clip']})
                    self.assertEqual(status, 201)
                    self.assertEqual(created['task']['state'], 'queued')
                    lookups_after_create = list(manager.lookups)

                    for duplicate_rj in ('RJ000004', 'rj000004', 'RJ00000004'):
                        q_status, q_body = request(f'/api/remote/tracks?rj={duplicate_rj}')
                        self.assertEqual(q_status, 409)
                        self.assertIn('已在下载队列中', q_body['error'])
                    self.assertEqual(manager.lookups, lookups_after_create)

                    d_status, d_body = request('/api/downloads', {'rj': 'RJ00000004', 'selected': ['clip']})
                    self.assertEqual(d_status, 409)
                    self.assertIn('已在下载队列中', d_body['error'])
                finally:
                    httpd.shutdown()
                    thread.join(timeout=2)

    def test_list_files_uses_natural_numeric_sort(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            work_dir = root / 'RJ000020'
            work_dir.mkdir(parents=True)
            for subdir in ('Disk 10', 'Disk 2'):
                (work_dir / subdir).mkdir()
            for filename in ('12.wav', '2.wav', '11.wav', '1.wav', 'Track 10.mp3', 'Track 3.mp3'):
                (work_dir / filename).write_bytes(b'0')

            with (
                patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(root), 'scan_nested': True}, create=True),
                patch.object(server, '_scan_cache', {**server._scan_cache}, create=True),
            ):
                server.get_scan(force=True)
                listing = server.list_files('RJ000020')
                self.assertEqual(
                    [entry['name'] for entry in listing['entries']],
                    ['Disk 2', 'Disk 10', '1.wav', '2.wav', '11.wav', '12.wav', 'Track 3.mp3', 'Track 10.mp3'],
                )

    def test_download_cover_prefetch_retries_transient_error_after_short_ttl(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            covers = root / 'covers'
            covers.mkdir()
            downloads_path = root / 'downloads.json'
            manager = CatalogManager(root)
            calls = []
            now = __import__('time').time()

            def fake_ensure_work(rj, force=False):
                calls.append((rj, force))
                (covers / '888888.jpg').write_bytes(b'\xff\xd8\xff' + b'1' * 1200)
                return {'rj': rj, 'cover': '888888.jpg', 'fetchedAt': now}

            cache_data = {
                'works': {
                    'RJ888888': {
                        'rj': 'RJ888888',
                        'meta': None,
                        'error': '连不上 asmr.one，请检查网络或代理',
                        'errorAt': now - (server.COVER_RETRY_TTL + 5),
                    },
                    'RJ777777': {
                        'rj': 'RJ777777',
                        'meta': None,
                        'error': 'asmr.one 没有收录这个 RJ 号',
                        'errorAt': now - (server.COVER_RETRY_TTL + 5),
                    },
                }
            }
            with (
                patch.object(server, 'COVER_DIR', covers),
                patch.object(server, 'DOWNLOADS_PATH', downloads_path),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'cache', cache_data, create=True),
                patch.object(server, 'ensure_work', side_effect=fake_ensure_work),
            ):
                payload = server._decorate_download_payload({
                    'ok': True,
                    'tasks': [
                        {'id': 't1', 'rj': 'RJ888888'},
                        {'id': 't2', 'rj': 'RJ777777'},
                    ],
                })
                self.assertTrue(payload['tasks'][0]['coverPending'])
                self.assertFalse(payload['tasks'][1]['coverPending'])
                deadline = __import__('time').time() + 3
                while __import__('time').time() < deadline and (
                    not (covers / '888888.jpg').exists() or 'RJ888888' in server._cover_prefetch_inflight
                ):
                    __import__('time').sleep(0.02)
                self.assertEqual(calls, [('RJ888888', True)])
                refreshed = server._decorate_download_payload({
                    'ok': True,
                    'tasks': [{'id': 't1', 'rj': 'RJ888888'}],
                })
                self.assertTrue(refreshed['tasks'][0]['cover'].startswith('/api/cover/RJ888888.jpg?v='))
                self.assertFalse(refreshed['tasks'][0]['coverPending'])

    def test_decorate_download_payload_fills_missing_title_from_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            covers = root / 'covers'
            covers.mkdir()
            (covers / '248133.jpg').write_bytes(b'\xff\xd8\xff' + b'1' * 1200)
            manager = CatalogManager(root)
            cache_data = {
                'works': {
                    'RJ248133': {
                        'rj': 'RJ248133',
                        'cover': '248133.jpg',
                        'fetchedAt': 100.0,
                        'meta': {'title': '猫耳少女同栖语音'},
                    }
                }
            }
            with (
                patch.object(server, 'COVER_DIR', covers),
                patch.object(server, 'DOWNLOADS_PATH', root / 'downloads.json'),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'cache', cache_data, create=True),
            ):
                payload = server._decorate_download_payload({
                    'ok': True,
                    'tasks': [
                        {'id': 't1', 'rj': 'RJ248133', 'title': 'RJ248133'},
                        {'id': 't2', 'rj': 'RJ248133', 'title': '已有标题'},
                    ],
                })
                self.assertEqual(payload['tasks'][0]['title'], '猫耳少女同栖语音')
                self.assertEqual(payload['tasks'][1]['title'], '已有标题')

    def test_ensure_cover_never_falls_back_to_sam_cover(self):
        with tempfile.TemporaryDirectory() as folder:
            covers = Path(folder).resolve() / 'covers'
            covers.mkdir()
            calls: list[str] = []

            def fake_http_get(url, timeout=25.0, accept='*/*'):
                calls.append(url)
                if 'type=main' in url:
                    raise TimeoutError('main cover timed out')
                return b'\xff\xd8\xff' + b'2' * 1500, 'image/jpeg'

            rec = {
                'rj': 'RJ194060',
                'meta': {
                    'id': 194060,
                    'mainCoverUrl': 'https://api.asmr-200.com/api/cover/194060.jpg?type=main',
                    'samCoverUrl': 'https://api.asmr-200.com/api/cover/194060.jpg?type=sam',
                    'thumbnailCoverUrl': 'https://api.asmr-200.com/api/cover/194060.jpg?type=240x240',
                },
                'cover': None,
            }
            with (
                patch.object(server, 'COVER_DIR', covers),
                patch.object(server, 'http_get', side_effect=fake_http_get),
                patch.object(server, 'log', lambda *_: None),
            ):
                self.assertIsNone(server.ensure_cover(rec))
                self.assertIsNone(rec['cover'])
                self.assertEqual(calls, ['https://api.asmr-200.com/api/cover/194060.jpg?type=main'])
                self.assertFalse((covers / '194060.jpg').exists())

    def test_cover_url_bumps_version_when_cover_file_mtime_advances(self):
        with tempfile.TemporaryDirectory() as folder:
            covers = Path(folder).resolve() / 'covers'
            covers.mkdir()
            cover_path = covers / '194060.jpg'
            cover_path.write_bytes(b'\xff\xd8\xff' + b'0' * 1500)
            os_module = __import__('os')
            os_module.utime(cover_path, (1000.0, 1000.0))
            cache_data = {'works': {'RJ194060': {'rj': 'RJ194060', 'cover': '194060.jpg', 'fetchedAt': 1000.0}}}
            with (
                patch.object(server, 'COVER_DIR', covers),
                patch.object(server, 'cache', cache_data, create=True),
            ):
                before = server._cover_url_for('RJ194060')
                self.assertEqual(before, '/api/cover/RJ194060.jpg?v=1000')
                os_module.utime(cover_path, (1250.0, 1250.0))
                after = server._cover_url_for('RJ194060')
                self.assertEqual(after, '/api/cover/RJ194060.jpg?v=1250')

    def test_download_control_all_pause_and_resume(self):
        class BulkCatalogManager(CatalogManager):
            def __init__(self, root):
                super().__init__(root)
                self.resumed_ids = []

            def resume(self, task_id):
                self.resumed_ids.append(task_id)
                with self.lock:
                    if task_id in self.tasks and self.tasks[task_id]['state'] != 'finished':
                        self.tasks[task_id]['state'] = 'queued'

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            manager = BulkCatalogManager(root)
            with (
                patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(root)}, create=True),
                patch.object(server, 'cache', {'works': {}}, create=True),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'log', lambda *_: None),
                server.RJHTTPServer(('127.0.0.1', 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f'http://127.0.0.1:{httpd.server_port}/api/downloads/control'

                def post(path, body):
                    req = urllib.request.Request(
                        f'http://127.0.0.1:{httpd.server_port}{path}',
                        json.dumps(body).encode(),
                        {'Content-Type': 'application/json'},
                    )
                    with opener.open(req, timeout=4) as response:
                        return response.status, json.load(response)

                try:
                    t1 = post('/api/downloads', {'rj': 'RJ000010', 'selected': ['clip']})[1]['task']['id']
                    t2 = post('/api/downloads', {'rj': 'RJ000011', 'selected': ['clip']})[1]['task']['id']
                    t3 = post('/api/downloads', {'rj': 'RJ000012', 'selected': ['clip']})[1]['task']['id']
                    with manager.lock:
                        manager.tasks[t2]['state'] = 'downloading'
                        manager.tasks[t3]['state'] = 'finished'

                    status, paused = post('/api/downloads/control', {'action': 'pause_all'})
                    self.assertEqual(status, 200)
                    self.assertEqual(paused['affected'], 2)
                    states = {t['id']: t['state'] for t in paused['tasks']}
                    self.assertEqual(states, {t1: 'paused', t2: 'paused', t3: 'finished'})

                    manager.resumed_ids.clear()
                    status, resumed = post('/api/downloads/control', {'action': 'resume_all'})
                    self.assertEqual(status, 200)
                    self.assertEqual(resumed['affected'], 2)
                    self.assertEqual(manager.resumed_ids, [t1, t2])
                    states_after = {t['id']: t['state'] for t in resumed['tasks']}
                    self.assertEqual(states_after, {t1: 'queued', t2: 'queued', t3: 'finished'})
                finally:
                    httpd.shutdown()
                    thread.join(timeout=2)
