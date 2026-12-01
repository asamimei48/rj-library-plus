from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import xxhash

import server
from downloader import DownloadManager
from integrity import plan_repair


class RepairManager(DownloadManager):
    def __init__(self, root):
        super().__init__(root / 'downloads.json', lambda: str(root), urllib.request.build_opener, lambda *_: None)
        self.downloaded = []
        self.ready = threading.Event()
        self.release = threading.Event()
        self.reject_once = True

    def fetch_catalog_files(self, _rj):
        return 'fixture', [
            {'id': file_id, 'key': f'{file_id}:{name}', 'path': ['Voice: bonus'], 'name': name, 'size': 4}
            for file_id, name in enumerate(['missing.wav', 'bad~.wav', 'unknown.wav', 'ok.wav', 'arrived.wav'], 1)
        ]

    def check_remote_hash(self, _base, file_id, digest):
        if file_id == 2 and self.reject_once and digest == xxhash.xxh3_128_hexdigest(b'good'):
            self.reject_once = False
            return False
        return digest == xxhash.xxh3_128_hexdigest(b'good')

    def _stream_ranges(self, task_id, file, part, remote_size, control):
        self.ready.set()
        if not self.release.wait(8):
            raise RuntimeError('Test did not release the download')
        self.downloaded.append(file['id'])
        part.write_bytes(b'good')


class IntegrityRepairTest(unittest.TestCase):
    def test_download_does_not_overwrite_a_file_changed_after_planning(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            voice = root / 'RJ000001' / 'Voice： bonus'
            voice.mkdir(parents=True)
            target = voice / 'bad～.wav'
            target.write_bytes(b'badd')
            record = {'issues': [{'path': 'Voice: bonus/bad~.wav', 'status': 'mismatch'}]}
            manager = RepairManager(root)
            manager.reject_once = False
            base, files = plan_repair(manager, 'RJ000001', voice.parent, record)
            created = manager.create_repair('RJ000001', base, files, voice.parent)['task']
            worker = manager.threads[created['id']]
            try:
                self.assertTrue(manager.ready.wait(3))
                target.write_bytes(b'edited after planning')
            finally:
                manager.release.set()
                worker.join(timeout=4)
            self.assertFalse(worker.is_alive())
            task = manager.list_tasks()['tasks'][0]
            self.assertEqual(task['state'], 'failed')
            self.assertIn('文件已变化', task['error'])
            self.assertEqual(target.read_bytes(), b'edited after planning')

    def test_legacy_record_repairs_only_missing_and_mismatched_files(self):
        with tempfile.TemporaryDirectory() as folder:
            scan = Path(folder).resolve()
            root = scan / 'Collection' / 'Title RJ000001'
            target = root / 'Voice： bonus'
            target.mkdir(parents=True)
            for name, content in {'bad～.wav': b'badd', 'unknown.wav': b'keep', 'ok.wav': b'good', 'arrived.wav': b'keep'}.items():
                (target / name).write_bytes(content)
            record = {'taskId': 'legacy-task', 'completedAt': 1, 'status': 'failed', 'missing': 2, 'mismatch': 1, 'unverified': 1,
                      'issues': [{'path': f'Voice: bonus/{name}', 'status': kind} for name, kind in [
                          ('missing.wav', 'missing'), ('bad~.wav', 'mismatch'), ('unknown.wav', 'unverified'), ('arrived.wav', 'missing'),
                      ]]}
            manager = RepairManager(scan)
            with (
                patch.object(server, 'config', {**server.DEFAULT_CONFIG, 'scan_dir': str(scan)}, create=True),
                patch.object(server, 'cache', {'works': {}}, create=True),
                patch.object(server, '_integrity', {'RJ000001': [record]}),
                patch.object(server, 'download_manager', manager),
                patch.object(server, 'log', lambda *_: None),
                server.RJHTTPServer(('127.0.0.1', 0), server.Handler) as httpd,
            ):
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f'http://127.0.0.1:{httpd.server_port}'

                def submit(record_id, path='/api/downloads'):
                    data = json.dumps({'rj': 'RJ000001', 'recordId': record_id}).encode()
                    req = urllib.request.Request(url + path, data, {'Content-Type': 'application/json'})
                    with opener.open(req, timeout=4) as response:
                        return response.status, json.load(response)

                def wait_for(state):
                    until = time.monotonic() + 4
                    while time.monotonic() < until:
                        task = manager.list_tasks()['tasks'][0]
                        if task['state'] == state:
                            return task
                        time.sleep(0.02)
                    self.fail(f'Expected {state}, last state {task["state"]}: {task["error"]}')

                try:
                    with self.assertRaises(urllib.error.HTTPError) as stale:
                        submit('stale')
                    with stale.exception as response:
                        self.assertEqual(response.code, 409)
                        self.assertEqual(response.headers.get('Connection'), 'close')
                    unknown = urllib.request.Request(url + '/api/missing', b'{}', {'Content-Type': 'application/json'})
                    with self.assertRaises(urllib.error.HTTPError) as missing:
                        opener.open(unknown, timeout=4)
                    with missing.exception as response:
                        self.assertEqual(response.code, 404)
                        self.assertEqual(response.headers.get('Connection'), 'close')
                    status, created = submit('legacy-task')
                    self.assertEqual(status, 201)
                    task = created['task']
                    self.assertTrue(manager.ready.wait(3))
                    self.assertTrue(task['repair'])
                    self.assertEqual(task['target'], str(root))
                    self.assertEqual(task['fileCount'], 2)
                    self.assertEqual(submit('legacy-task', '/api/integrity/repair')[1]['task']['id'], task['id'])
                    manager.release.set()

                    failed = wait_for('failed')
                    self.assertIn('XXH3-128', failed['error'])
                    self.assertEqual((target / 'bad～.wav').read_bytes(), b'badd')
                    self.assertFalse((target / 'missing.wav').exists())

                    manager.retry(task['id'])
                    wait_for('finished')
                    self.assertEqual((target / 'missing.wav').read_bytes(), b'good')
                    self.assertEqual((target / 'bad～.wav').read_bytes(), b'good')
                    self.assertEqual((target / 'arrived.wav').read_bytes(), b'keep')
                    self.assertEqual((target / 'unknown.wav').read_bytes(), b'keep')
                    self.assertEqual((target / 'ok.wav').read_bytes(), b'good')
                    self.assertFalse((target / 'bad~.wav').exists())
                    self.assertFalse((scan / 'RJ000001').exists())
                    self.assertEqual(sorted(manager.downloaded), [1, 2, 2])
                    self.assertIsNone(submit('legacy-task')[1]['task'])
                finally:
                    manager.release.set()
                    for worker in manager.threads.values():
                        worker.join(timeout=4)
                    httpd.shutdown()
                    thread.join(timeout=3)
