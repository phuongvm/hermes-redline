import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('redline_hooks_test', ROOT / '__init__.py')
assert spec is not None and spec.loader is not None
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)


class HookSuccessTest(unittest.TestCase):
    def setUp(self):
        self.skip_path = patch.object(hooks, 'skip_auto_card_path', return_value=False)
        self.skip_path.start()
        self.addCleanup(self.skip_path.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name).resolve() / 'report.md'
        home = patch.dict(os.environ, {'HERMES_HOME': str(self.path.parent / 'home')})
        home.start()
        self.addCleanup(home.stop)
        self.path.write_text('x' * 300)
        self.policy = hooks._policy_module()
        self.policy.clear_agent_paths()
        hooks._written.clear()

    def tearDown(self):
        self.policy.clear_agent_paths()
        hooks._written.clear()
        self.temp.cleanup()

    def test_denials(self):
        results = [None, '', 'not json', '{}', '{"error":"denied"}',
                   '{"success":false}', '{"success":true,"no_change":true}',
                   '{"success":true,"error":"failed"}']
        for result in results:
            with self.subTest(result=result):
                hooks._post_tool_call('patch', {'path': str(self.path)}, result, session_id='a', status='ok')
                self.assertFalse(self.policy.is_granted(self.path))
                self.assertFalse(hooks._written)
        for status in (None, 'error', 'blocked', 'unknown'):
            hooks._post_tool_call('write_file', {'path': str(self.path)}, json.dumps({'bytes_written': 300}), session_id='a', status=status)
            self.assertFalse(self.policy.is_granted(self.path))

    def test_success_and_session_release(self):
        for tool, result in [('write_file', {'bytes_written': 300, 'resolved_path': str(self.path)}), ('patch', {'success': True, 'files_modified': [str(self.path)], 'resolved_path': str(self.path)})]:
            with self.subTest(tool=tool):
                hooks._post_tool_call(tool, {'path': str(self.path)}, json.dumps(result), session_id='a', status='ok')
                self.assertTrue(self.policy.is_granted(self.path))
                directive_path = json.dumps(str(self.path), ensure_ascii=False)
                self.assertIn(directive_path, hooks._transform_llm_output('done', session_id='a', platform='desktop'))
                hooks._on_session_end('a')
                self.assertFalse(self.policy.is_granted(self.path))

    def test_v4a_does_not_grant_unverified_headers(self):
        other = self.path.parent / 'other.md'
        other.write_text('y' * 300)
        hooks._post_tool_call('patch', {'path': str(other), 'patch': '*** Begin Patch\n*** End Patch'}, json.dumps({'success': True, 'files_modified': [str(other), str(self.path)]}), session_id='a', status='ok')
        self.assertFalse(self.policy.is_granted(other))
        self.assertFalse(self.policy.is_granted(self.path))

    def test_per_turn_session_end_preserves_grant_until_session_finalize(self):
        hooks._post_tool_call(
            'write_file',
            {'path': str(self.path)},
            json.dumps({'bytes_written': 300, 'resolved_path': str(self.path)}),
            session_id='a',
            status='ok',
        )
        self.assertTrue(self.policy.is_granted(self.path))
        self.assertIn('a', hooks._written)

        hooks._on_session_end('a', turn_id='t1', completed=True, platform='desktop')
        self.assertNotIn('a', hooks._written)
        self.assertTrue(self.policy.is_granted(self.path))

        hooks._written['a'] = [str(self.path)]
        hooks._on_session_finalize('a')
        self.assertNotIn('a', hooks._written)
        self.assertFalse(self.policy.is_granted(self.path))

    def test_register_wires_session_lifecycle_hooks_and_manifest(self):
        registered = {}

        class FakeCtx:
            def register_hook(self, name, fn):
                registered[name] = fn

            def register_skill(self, *args, **kwargs):
                pass

        hooks.register(FakeCtx())
        for hook_name in ('on_session_finalize', 'on_session_reset', 'on_session_delete'):
            self.assertIs(registered.get(hook_name), hooks._on_session_finalize)
            hooks._post_tool_call(
                'write_file',
                {'path': str(self.path)},
                json.dumps({'bytes_written': 300, 'resolved_path': str(self.path)}),
                session_id='a',
                status='ok',
            )
            self.assertTrue(self.policy.is_granted(self.path))
            registered[hook_name]('a')
            self.assertFalse(self.policy.is_granted(self.path))

        manifest = (ROOT / 'plugin.yaml').read_text(encoding='utf-8')
        for hook_name in ('on_session_finalize', 'on_session_reset', 'on_session_delete'):
            self.assertIn(f'- {hook_name}', manifest)

    def test_unverified_directive_text_never_grants_file_access(self):
        untrusted = self.path.parent / 'untrusted.md'
        untrusted.write_text('z' * 300)
        hooks._transform_llm_output(f'::redline{{file={json.dumps(str(untrusted))}}}', session_id='a', platform='desktop')
        self.assertFalse(self.policy.is_granted(untrusted))


if __name__ == '__main__':
    unittest.main()
