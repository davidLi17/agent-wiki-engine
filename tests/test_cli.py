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

    def test_unknown_command_confident(self):
        error = self.error('CLI_PARSE_ERROR', 'rendr')
        self.assertEqual(error['details']['suggestion'], 'render')

    def test_missing_arguments(self):
        self.error('CLI_ARGS_MISSING', 'rule', 'upsert')

    def test_non_tty_defaults_json(self):
        result, _ = self.cli('check', text=True)
        self.assertEqual(json.loads(result.stdout)['status'], 'ok')

    def test_init_pure_data_and_conflict(self):
        new = self.base / 'new'
        self.ok('init', str(new), repo=False)
        self.assertFalse((new / 'scripts').exists())
        self.error('TARGET_CONFLICT', 'init', str(new), repo=False)

    def test_use_and_config_discovery(self):
        self.ok('use', str(self.repo), repo=False)
        self.assertEqual(self.ok('use', repo=False)['repo'], str(self.repo))
        self.ok('check', repo=False)

    def test_check_render_doctor_and_no_backup(self):
        self.ok('render', '--all')
        self.ok('render', '--all')
        data = self.ok('doctor')
        self.assertTrue(data['healthy'])
        self.assertEqual(data['healthy_targets'], 4)
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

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

    def test_retire_reject_return_and_explicit_revive(self):
        self.ok('rule', 'retire', '--anchor', 'example.help', '--replacement', 'example.new')
        self.assertNotIn('example.help', [r['anchor'] for r in self.ok('rule', 'list')['rules']])
        proc, data = self.upsert()
        self.assertEqual(data['error']['code'], 'RETIRED_ANCHOR')
        proc, data = self.upsert('--force-revive')
        self.assertEqual(proc.returncode, 0, data)
        self.ok('check')

    def test_skills_terms_and_declarations(self):
        self.skills()
        self.ok('render')
        self.assertEqual(self.ok('doctor')['healthy_targets'], 5)
        self.ok('term', 'upsert', '--term', '新词', '--rule', 'Use an exact action.')
        rows = self.ok('term', 'list')['terms']
        self.assertEqual([r['term'] for r in rows], ['模糊词', '新词'])
        self.assertIn('Configured terms: 2 模糊词、新词', (self.repo / 'CORE.md').read_text(encoding='utf-8'))
        self.assertFalse((self.home / '.agent-wiki-backups').exists())

    def test_missing_term_configuration(self):
        self.error('CONFIG_MISSING', 'term', 'list')

    def test_installer_unicode_path_status_and_exit(self):
        folder = self.base / '命令 with spaces'
        data = self.ok('install-bin', '--bin-dir', str(folder))
        self.assertTrue(self.ok('install-bin', '--bin-dir', str(folder), '--status')['installed'])
        launcher = Path(data['path'])
        command = [str(launcher), 'rendr', '--json']
        result = subprocess.run(command, env=self.env, cwd=self.base, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)['error']['code'], 'CLI_PARSE_ERROR')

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


if __name__ == '__main__':
    unittest.main()
