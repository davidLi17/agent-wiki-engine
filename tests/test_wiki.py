"""Legacy scripts/wiki.py wrapper: writes only by default, commits and renders on --commit."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STAGING = Path(__file__).resolve().parents[1]
WIKI = STAGING / "scripts" / "wiki.py"


def run_wiki(args, env=None):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, '-B', str(WIKI)] + list(args),
        capture_output=True,
        text=True,
        env=merged,
    )


class LegacyWrapperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "wiki"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()

        shutil.copytree(STAGING / "scripts", self.repo / "scripts")
        shutil.copytree(STAGING / "adapters", self.repo / "adapters")
        shutil.copytree(STAGING / "meta", self.repo / "meta")

        (self.repo / ".gitignore").write_text(".local/\n__pycache__/\n", encoding="utf-8")
        (self.repo / "CORE.md").write_text("# 核心\n\n- 结论先行。\n", encoding="utf-8")
        (self.repo / "INDEX.md").write_text(
            "# 路由\n\n- [前端](topics/web-frontend.md)\n", encoding="utf-8"
        )
        (self.repo / "topics").mkdir()
        (self.repo / "topics" / "web-frontend.md").write_text(
            "# 前端\n\n### frontend.log-prefix · 日志前缀\n\n- 调试日志使用 `[notelet]` 前缀。\n",
            encoding="utf-8",
        )

        self.proc_env = os.environ.copy()
        self.proc_env.update(PYTHONPATH=str(STAGING / 'src'), PYTHONUTF8='1',
                             PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        self.proc_env["AGENT_WIKI_HOME"] = str(self.home)
        self.proc_env["HOME"] = str(self.home)

        self.git("init", "-q")
        self.git("config", "user.email", "tester@example.com")
        self.git("config", "user.name", "tester")
        self.git("config", "core.hooksPath", "/dev/null")
        self.git("add", ".")
        self.commit("init")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo)] + list(args),
            capture_output=True,
            text=True,
            env=self.proc_env,
        )

    def commit(self, message):
        result = self.git("commit", "-m", message)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def wiki(self, *args):
        return run_wiki(["--repo", str(self.repo), "--home", str(self.home)] + list(args), env=self.proc_env)

    def test_legacy_upsert_writes_only_by_default(self):
        head = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.ahooks",
            "--title", "ahooks 选型", "--body", "- 已装 ahooks 时优先 useRequest。",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.repo / "topics/web-frontend.md").read_text(encoding="utf-8")
        self.assertIn("优先 useRequest", text)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.strip(), head)
        self.assertFalse((self.home / ".codex").exists())

    def test_legacy_upsert_commit_renders(self):
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.ahooks",
            "--title", "ahooks 选型", "--body", "- 已装 ahooks 时优先 useRequest。",
            "--commit", "remember: ahooks",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("优先 useRequest", (self.repo / "topics/web-frontend.md").read_text(encoding="utf-8"))
        self.assertTrue((self.home / ".codex" / "AGENTS.md").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
