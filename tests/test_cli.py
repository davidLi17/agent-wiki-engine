"""Isolated command, lifecycle and failure tests; never write the actual home."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from agent_wiki import engine
from agent_wiki.cli import init_repo
from agent_wiki.hints import public_command
from agent_wiki.output import WikiError


class CliTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.repo, self.home = self.base / 'data', self.base / 'home'
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('AGENT_WIKI_')}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / '.config'), PYTHONUTF8='1',
                        PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1',
                        PYTHONPATH=str(ROOT / 'src'))
        init_repo(self.repo)
        self.git('init', '-q')
        self.git('config', 'user.name', 'tester')
        self.git('config', 'user.email', 'tester@example.com')
        self.git('config', 'core.hooksPath', '.no-hooks')
        self.commit()

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        result = subprocess.run(['git', '-C', str(self.repo), *args], env=self.env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'fixture')

    def cli(self, *args, repo=True, env=None, text=False):
        argv = ['--repo', str(self.repo)] if repo else []
        argv += list(args)
        if '--json' not in args and '--text' not in args and not text:
            argv += ['--json']
        result = subprocess.run([sys.executable, '-B', '-m', 'agent_wiki', *argv],
                                cwd=self.base, env=env or self.env, capture_output=True,
                                text=True, encoding='utf-8')
        return result, None if text else json.loads(result.stdout)

    def ok(self, *args, **kwargs):
        proc, data = self.cli(*args, **kwargs)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(data['ok'])
        self.assertEqual(data['schema_version'], 'agent-wiki/1')
        self.assertEqual(proc.stderr, '')
        return data

    def error(self, code, *args, **kwargs):
        proc, data = self.cli(*args, **kwargs)
        self.assertEqual(data['error']['code'], code, data)
        self.assertEqual(proc.returncode, WikiError(code, '').exit_code)
        self.assertFalse(data['ok'])
        self.assertTrue(data['error']['hint'])
        self.assertTrue(data['error']['next_command'])
        self.assertEqual(proc.stderr, '')
        return data['error']

    def policy(self, mutate):
        path = self.repo / 'meta/policy.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        mutate(data)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def skills(self):
        skill = self.repo / 'skills/plain-terms'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: plain-terms\ndescription: Use specific wording.\n---\n\n# Terms\n\n## 按含义处理\n\n- **模糊词**：写明动作。\n', encoding='utf-8')
        (skill / 'guide.txt').write_text('guide\n', encoding='utf-8')
        self.policy(lambda p: p.update(
            skills={'plain-terms': {'source': 'skills/plain-terms', 'targets': ['.agents/skills/plain-terms']}},
            terms={'skill': 'skills/plain-terms/SKILL.md', 'defaults': [], 'declarations': [
                {'file': 'CORE.md', 'pattern': '^Configured terms:.*$',
                 'replacement': 'Configured terms: {count} {terms} <!-- allow-terms -->'}]}))
        with (self.repo / 'CORE.md').open('a', encoding='utf-8') as handle:
            handle.write('Configured terms: 1 模糊词 <!-- allow-terms -->\n')
        self.commit()

    def upsert(self, *extra):
        return self.cli('rule', 'upsert', '--file', 'topics/example.md', '--anchor', 'example.help',
                        '--title', 'Updated', '--body', 'New rule.', *extra)

    def test_help_json_and_nested_text(self):
        self.assertIn('help', self.ok('rule', '--help'))
        result, _ = self.cli('rule', '--help', '--text', text=True)
        self.assertIn('upsert', result.stdout)

    def test_unknown_command_confident(self):
        error = self.error('CLI_PARSE_ERROR', 'rendr')
        self.assertEqual(error['details']['suggestion'], 'render')

    def test_unknown_option_preserves_equal_value(self):
        error = self.error('CLI_PARSE_ERROR', 'render', '--hom=C:\\tmp')
        self.assertEqual(error['details']['suggestion'], '--home')
        self.assertIn('--home=C:\\tmp', error['next_command'])
        self.assertTrue(error['next_command'].endswith('--json'))

    def test_unknown_option_all_preserves_equal_value(self):
        error = self.error('CLI_PARSE_ERROR', 'render', '--al=1')
        self.assertIn('--all=1', error['next_command'])

    def test_low_confidence_suggestions_use_help(self):
        error = self.error('CLI_PARSE_ERROR', 'rl')
        self.assertNotIn('suggestion', error['details'])
        self.assertTrue(error['details']['suggestions'])
        self.assertIn('--help', error['next_command'])

    def test_missing_arguments(self):
        self.error('CLI_ARGS_MISSING', 'rule', 'upsert')

    def test_format_conflict(self):
        error = self.error('CLI_PARSE_ERROR', 'check', '--text', '--json')
        self.assertNotIn('--text', error['next_command'])

    def test_text_errors_stderr_and_explicit_format(self):
        result, _ = self.cli('rendr', '--text', text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, '')
        self.assertEqual(len(result.stderr.splitlines()), 3)
        self.assertIn('--text', result.stderr)

    def test_windows_quote_special_arguments(self):
        command = public_command(['rule', "a b's;$(evil)", '--text'], windows=True)
        self.assertIn("'a b''s;$(evil)'", command)

    def test_non_tty_defaults_json(self):
        result, _ = self.cli('check', text=True)
        self.assertEqual(json.loads(result.stdout)['status'], 'ok')

    def test_use_and_config_discovery(self):
        self.ok('use', str(self.repo), repo=False)
        self.assertEqual(self.ok('use', repo=False)['repo'], str(self.repo))
        self.ok('check', repo=False)

    def test_env_overrides_config_and_explicit_overrides_env(self):
        self.ok('use', str(self.repo), repo=False)
        env = dict(self.env, AGENT_WIKI_REPO=str(self.base / 'missing'))
        self.error('REPO_NOT_FOUND', 'check', repo=False, env=env)
        self.ok('check', env=env)

    def test_upward_discovery(self):
        sub = self.repo / 'topics/deeper'
        sub.mkdir()
        proc = subprocess.run([sys.executable, '-B', '-m', 'agent_wiki', 'check', '--json'],
                              env=self.env, cwd=sub, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_missing_repo_and_doctor(self):
        self.error('REPO_NOT_FOUND', 'check', repo=False)
        proc, data = self.cli('doctor', repo=False)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(data['healthy'])
        self.assertTrue(data['issues'])

    def test_init_pure_data_and_conflict(self):
        new = self.base / 'new'
        self.ok('init', str(new), repo=False)
        self.assertFalse((new / 'scripts').exists())
        self.error('TARGET_CONFLICT', 'init', str(new), repo=False)

    def test_check_render_doctor_and_no_backup(self):
        self.ok('render', '--all')
        self.ok('render', '--all')
        data = self.ok('doctor')
        self.assertTrue(data['healthy'])
        self.assertEqual(data['healthy_targets'], 4)
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_doctor_drift_nonzero(self):
        self.ok('render', '--all')
        (self.home / '.codex/AGENTS.md').write_text('edited', encoding='utf-8')
        proc, data = self.cli('doctor')
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(data['healthy'])
        self.assertIn('--adopt', data['next_command'])

    def test_adopt_restore_and_no_ordinary_backup(self):
        target = self.home / '.codex/AGENTS.md'
        target.parent.mkdir()
        target.write_text('original\n', encoding='utf-8')
        self.error('EXTERNAL_MODIFIED', 'render', '--all')
        self.ok('render', '--all', '--adopt')
        self.assertEqual(len(list((self.home / '.agent-wiki-backups').iterdir())), 1)
        self.ok('render', '--all')
        self.assertEqual(len(list((self.home / '.agent-wiki-backups').iterdir())), 1)
        self.ok('restore', '--latest')
        self.assertEqual(target.read_text(encoding='utf-8'), 'original\n')

    def test_restore_rejects_tampered_backup(self):
        target = self.home / '.codex/AGENTS.md'
        target.parent.mkdir()
        target.write_text('original\n', encoding='utf-8')
        self.ok('render', '--adopt')
        backup = next((self.home / '.agent-wiki-backups').iterdir())
        (backup / 'files/.codex/AGENTS.md').write_text('tampered', encoding='utf-8')
        proc, _ = self.cli('restore', '--latest')
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotEqual(target.read_text(encoding='utf-8'), 'tampered')

    def test_missing_backup(self):
        self.error('BACKUP_NOT_FOUND', 'restore', '--latest')

    def test_scoped_state_and_legacy_migration(self):
        self.ok('render', '--all')
        state = engine.state_file(self.repo, self.home)
        state.unlink()
        self.ok('render', '--all')
        self.assertTrue(state.exists())
        another = self.base / 'other'
        self.ok('render', '--all', '--home', str(another))
        self.assertNotEqual(state, engine.state_file(self.repo, another))
        self.assertFalse((another / '.agent-wiki-backups').exists())

    def test_skills_terms_and_declarations(self):
        self.skills()
        self.ok('render')
        self.assertEqual(self.ok('doctor')['healthy_targets'], 5)
        self.ok('term', 'upsert', '--term', '新词', '--rule', 'Use an exact action.')
        rows = self.ok('term', 'list')['terms']
        self.assertEqual([r['term'] for r in rows], ['模糊词', '新词'])
        self.assertIn('Configured terms: 2 模糊词、新词', (self.repo / 'CORE.md').read_text(encoding='utf-8'))
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_term_update_position_and_aliases(self):
        self.skills()
        self.ok('term-upsert', '--term', '模糊词', '--rule', 'Updated.', '--no-commit', '--no-render')
        self.assertEqual(self.ok('term-list')['terms'], [{'term': '模糊词', 'rule': 'Updated.'}])

    def test_missing_term_configuration(self):
        self.error('CONFIG_MISSING', 'term', 'list')

    def test_skill_extra_file_drift_is_protected(self):
        self.skills()
        self.ok('render')
        extra = self.home / '.agents/skills/plain-terms/extra.txt'
        extra.write_text('local edit', encoding='utf-8')
        self.error('EXTERNAL_MODIFIED', 'render')
        self.assertTrue(extra.exists())

    def test_skill_source_update_syncs_without_backup(self):
        self.skills()
        self.ok('render')
        (self.repo / 'skills/plain-terms/guide.txt').write_text('new guide', encoding='utf-8')
        self.commit()
        self.ok('render')
        self.assertEqual((self.home / '.agents/skills/plain-terms/guide.txt').read_text(encoding='utf-8'), 'new guide')
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_default_upsert_commits_only_target(self):
        unrelated = self.repo / 'unrelated.txt'
        unrelated.write_text('unrelated', encoding='utf-8')
        self.git('add', 'unrelated.txt')
        proc, data = self.upsert()
        self.assertEqual(proc.returncode, 0, data)
        self.assertEqual(self.git('show', '--pretty=format:', '--name-only', 'HEAD'), 'topics/example.md')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertIn('New rule.', (self.repo / 'topics/example.md').read_text(encoding='utf-8'))
        self.assertTrue((self.home / '.codex/AGENTS.md').is_file())

    def test_no_commit_no_render_and_dirty_marker(self):
        head = self.git('rev-parse', 'HEAD')
        proc, data = self.upsert('--no-commit', '--no-render')
        self.assertEqual(proc.returncode, 0, data)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertFalse((self.home / '.codex').exists())
        self.assertTrue(self.ok('render')['source_sha'].endswith('-dirty'))

    def test_dirty_target_rejected_before_write(self):
        target = self.repo / 'topics/example.md'
        target.write_text(target.read_text(encoding='utf-8') + 'local change\n', encoding='utf-8')
        before = target.read_bytes()
        proc, data = self.upsert()
        self.assertEqual(data['error']['code'], 'WORKTREE_DIRTY')
        self.assertEqual(proc.returncode, 4)
        self.assertEqual(target.read_bytes(), before)

    def test_drift_preflight_keeps_source_and_commit(self):
        self.ok('render')
        (self.home / '.codex/AGENTS.md').write_text('edited', encoding='utf-8')
        before = (self.repo / 'topics/example.md').read_bytes()
        head = self.git('rev-parse', 'HEAD')
        proc, data = self.upsert()
        self.assertEqual(data['error']['code'], 'EXTERNAL_MODIFIED')
        self.assertEqual(proc.returncode, 4)
        self.assertEqual((self.repo / 'topics/example.md').read_bytes(), before)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_retire_reject_return_and_explicit_revive(self):
        self.ok('rule', 'retire', '--anchor', 'example.help', '--replacement', 'example.new')
        self.assertNotIn('example.help', [r['anchor'] for r in self.ok('rule', 'list')['rules']])
        proc, data = self.upsert()
        self.assertEqual(data['error']['code'], 'RETIRED_ANCHOR')
        proc, data = self.upsert('--force-revive')
        self.assertEqual(proc.returncode, 0, data)
        self.ok('check')

    def test_retired_content_and_corrupt_registry(self):
        self.ok('rule', 'retire', '--anchor', 'example.help', '--replacement', 'example.new', '--forbidden-phrase', 'Retired sentence')
        with (self.repo / 'topics/example.md').open('a', encoding='utf-8') as handle:
            handle.write('Retired sentence\n')
        self.error('RETIRED_CONTENT', 'check')
        (self.repo / 'meta/retired.json').write_text('{bad', encoding='utf-8')
        self.error('CHECK_FAILED', 'check')

    def test_missing_anchor(self):
        self.error('ANCHOR_NOT_FOUND', 'rule', 'retire', '--anchor', 'missing', '--replacement', 'new')

    def test_missing_body_file(self):
        self.error('FILE_NOT_FOUND', 'upsert', '--file', 'CORE.md', '--anchor', 'core.new', '--title', 'New', '--body-file', str(self.base / 'missing'))

    def test_ordinary_render_rolls_back_in_memory(self):
        policy = engine.load_policy(self.repo)
        with contextlib.redirect_stdout(io.StringIO()):
            engine.render(self.repo, self.home, policy)
        before = {p: p.read_bytes() for p in self.home.rglob('*.md')}
        core = self.repo / 'CORE.md'
        core.write_text(core.read_text(encoding='utf-8') + 'new content\n', encoding='utf-8')
        real = engine.install_item
        count = 0
        def failing(home, item):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('injected write failure')
            return real(home, item)
        with mock.patch.object(engine, 'install_item', side_effect=failing):
            with self.assertRaises(OSError):
                engine.render(self.repo, self.home, policy)
        self.assertTrue(all(p.read_bytes() == data for p, data in before.items()))
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_lock_timeout_and_release(self):
        with engine.file_lock(self.repo / '.local/lock/test.lock'):
            with self.assertRaises(SystemExit) as cm:
                with engine.file_lock(self.repo / '.local/lock/test.lock', timeout=0.05):
                    pass
            self.assertIn('超时', str(cm.exception))
        with engine.file_lock(self.repo / '.local/lock/test.lock', timeout=0.05):
            pass

    def test_state_write_failure_restores_files_and_records(self):
        policy = engine.load_policy(self.repo)
        with contextlib.redirect_stdout(io.StringIO()):
            engine.render(self.repo, self.home, policy)
        paths = [*self.home.rglob('*.md'), engine.state_file(self.repo, self.home),
                 self.repo / '.local/render-state.json']
        before = {path: path.read_bytes() for path in paths}
        core = self.repo / 'CORE.md'
        core.write_text(core.read_text(encoding='utf-8') + 'new content\n', encoding='utf-8')
        real = engine.atomic_write
        failed = False
        def failing(path, text):
            nonlocal failed
            if path.name == 'render-state.json' and not failed:
                failed = True
                raise OSError('injected state write failure')
            return real(path, text)
        with mock.patch.object(engine, 'atomic_write', side_effect=failing):
            with self.assertRaises(OSError):
                engine.render(self.repo, self.home, policy)
        self.assertTrue(all(path.read_bytes() == data for path, data in before.items()))
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_installer_unicode_path_status_and_exit(self):
        folder = self.base / '命令 with spaces'
        data = self.ok('install-bin', '--bin-dir', str(folder))
        self.assertTrue(self.ok('install-bin', '--bin-dir', str(folder), '--status')['installed'])
        launcher = Path(data['path'])
        if os.name == 'nt':
            self.assertNotIn('chcp', launcher.read_text(encoding='utf-8').lower())
        command = [str(launcher), 'rendr', '--json']
        result = subprocess.run(command, env=self.env, cwd=self.base, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)['error']['code'], 'CLI_PARSE_ERROR')

    def test_installer_unmanaged_conflict(self):
        folder = self.base / 'bin'
        folder.mkdir()
        (folder / ('agent-wiki.cmd' if os.name == 'nt' else 'agent-wiki')).write_text('unmanaged', encoding='utf-8')
        self.error('TARGET_CONFLICT', 'install-bin', '--bin-dir', str(folder))

    def test_windows_user_path_privacy_scan(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        from scan_sensitive import scan_text
        hits = []
        scan_text('C:' + '\\' + 'Users' + '\\' + 'sample-user' + '\\file.txt', 'fixture', [], hits)
        self.assertTrue(any('Windows' in hit[1] for hit in hits))


if __name__ == '__main__':
    unittest.main()
