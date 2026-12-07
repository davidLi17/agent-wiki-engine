"""脱敏扫描脚本测试：工作区、已删除的历史内容和提交身份都要能扫到。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN = ROOT / "scripts" / "scan_sensitive.py"


class ScanSensitiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.keywords = Path(self.tmp.name) / "keywords.txt"
        self.keywords.write_text("# 注释\nacme-secret-project\n\n", encoding="utf-8")
        self.env = dict(os.environ, HOME=self.tmp.name)
        self.env.update(PYTHONPATH=str(ROOT / 'src'), PYTHONUTF8='1',
                        PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        self.git("init", "-q")
        self.git("config", "user.name", "tester")
        self.git("config", "user.email", "tester@example.com")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.repo), "-c", "core.hooksPath=/dev/null"] + list(args),
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def commit_file(self, name, text, message):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", message)

    def scan(self, *extra):
        cmd = [sys.executable, '-B', str(SCAN), "--repo", str(self.repo), "--keywords", str(self.keywords)]
        return subprocess.run(cmd + list(extra), capture_output=True, text=True, env=self.env)

    def test_clean_repo_passes(self):
        self.commit_file("README.md", "# demo\n", "init")
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("命中 0 处", result.stdout)

    def test_keyword_removed_from_worktree_is_still_found_in_history(self):
        self.commit_file("notes.md", "内部代号 ACME-Secret-Project\n", "add notes")
        (self.repo / "notes.md").unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "remove notes")

        self.assertEqual(self.scan("--no-history").returncode, 0)
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("关键词：acme-secret-project", result.stdout)
        self.assertIn("历史 blob", result.stdout)

    def test_secret_pattern_and_home_path_in_worktree(self):
        self.commit_file("README.md", "# demo\n", "init")
        (self.repo / "config.txt").write_text("key sk-" + "A" * 30 + "\npath " + "/Users" + "/someone/x\n", encoding="utf-8")
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("凭证：sk- 长串密钥", result.stdout)
        self.assertIn("macOS 家目录绝对路径", result.stdout)
        self.assertNotIn("A" * 30, result.stdout)

    def test_commit_identity_is_checked_unless_skipped(self):
        self.git("config", "user.email", "someone@acme-secret-project.example")
        self.commit_file("README.md", "# demo\n", "init")
        self.assertEqual(self.scan().returncode, 1)
        self.assertEqual(self.scan("--skip-commit-identity").returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
