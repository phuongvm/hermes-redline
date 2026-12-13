import errno
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('redline_security_api', ROOT / 'dashboard/plugin_api.py')
assert spec is not None and spec.loader is not None
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

SECURE_WRITES = os.name == 'nt' or (
    all(hasattr(os, flag) for flag in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK'))
    and {os.open, os.unlink, os.rename} <= os.supports_dir_fd
)


class SecureSidecar(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.source = self.directory / 'doc.md'
        self.source.write_text('source', encoding='utf-8')
        env = patch.dict(os.environ, {'REDLINE_WORKSPACE_ROOTS': str(self.directory),
                                      'REDLINE_SIDECAR_MODE': 'adjacent',
                                      'HERMES_HOME': str(self.directory / 'home')})
        env.start()
        self.addCleanup(env.stop)

    def save(self):
        return api.save_annotations({'path': str(self.source), 'items': [{'x': 1}]})

    @unittest.skipUnless(SECURE_WRITES, 'requires descriptor-relative writes')
    def test_save_and_read(self):
        self.assertEqual(api.get_annotations(str(self.source), None)['items'], [])
        reply = self.save()
        self.assertIs(reply['ok'], True)
        self.assertEqual(reply['count'], 1)
        self.assertEqual(api.get_annotations(str(self.source), None)['items'], [{'x': 1}])

    def test_missing_source(self):
        self.source.unlink()
        with self.assertRaises(HTTPException) as error:
            api.get_annotations(str(self.source))
        self.assertEqual(error.exception.status_code, 404)
        if SECURE_WRITES:
            with self.assertRaises(HTTPException) as error:
                self.save()
            self.assertEqual(error.exception.status_code, 404)

    @unittest.skipUnless(SECURE_WRITES, 'requires descriptor-relative writes')
    def test_disk_full_leaves_no_temporary_file(self):
        target, attr = (api.common.io, '_rename') if os.name == 'nt' else (api.os, 'replace')
        with patch.object(target, attr, side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(HTTPException) as error:
                self.save()
        self.assertEqual(error.exception.status_code, 500)
        self.assertEqual(list(self.directory.iterdir()), [self.source])

    def test_missing_primitives_fail_closed(self):
        unavailable = (patch.object(api.common.io._nt, 'NtCreateFile', side_effect=NotImplementedError)
                       if os.name == 'nt' else patch.object(api.os, 'supports_dir_fd', set()))
        with unavailable, self.assertRaises(HTTPException) as error:
            self.save()
        self.assertEqual(error.exception.status_code, 501)
        self.assertEqual(list(self.directory.iterdir()), [self.source])

    def test_replacement_error_preserves_previous_version(self):
        for mode in ('central', 'adjacent'):
            with self.subTest(mode=mode), patch.dict(os.environ, {'REDLINE_SIDECAR_MODE': mode}):
                path = Path(self.save()['sidecarPath'])
                original = path.read_bytes()
                target, attr = (api.common.io, '_rename') if os.name == 'nt' else (api.os, 'replace')
                with patch.object(target, attr, side_effect=OSError(errno.ENOSPC, 'disk full')):
                    with self.assertRaises(HTTPException) as error:
                        api.save_annotations({'path': str(self.source), 'items': []})
                self.assertEqual(error.exception.status_code, 500)
                self.assertEqual(path.read_bytes(), original)
                self.assertFalse(list(path.parent.glob('.*.tmp')))
