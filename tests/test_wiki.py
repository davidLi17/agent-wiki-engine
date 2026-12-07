import json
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


def strip_generated_line(text):
    lines = [
        line
        for line in text.splitlines()
        if not line.startswith("<!-- GENERATED FROM ~/.agent-wiki @")
    ]
    return "\n".join(lines)


class WikiTestCase(unittest.TestCase):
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
        shutil.copytree(STAGING / ".githooks", self.repo / ".githooks")
        (self.repo / "scripts" / "wiki.py").chmod(0o755)
        for hook in (self.repo / ".githooks").iterdir():
            hook.chmod(0o755)

        (self.repo / ".gitignore").write_text(".local/\n*.bak\n*.jsonl\n__pycache__/\n", encoding="utf-8")
        (self.repo / "CORE.md").write_text(
            "# 核心\n\n- 结论先行。\n- 首版可用即交付。\n", encoding="utf-8"
        )
        (self.repo / "INDEX.md").write_text(
            "# 路由\n\n- [前端](topics/web-frontend.md)\n- [项目](projects/notelet/notes.md)\n",
            encoding="utf-8",
        )
        (self.repo / "topics").mkdir()
        (self.repo / "topics" / "web-frontend.md").write_text(
            "# 前端\n\n### frontend.log-prefix · 日志前缀\n\n- 调试日志使用 `[notelet]` 前缀。\n",
            encoding="utf-8",
        )
        (self.repo / "projects" / "notelet").mkdir(parents=True)
        (self.repo / "projects" / "notelet" / "notes.md").write_text(
            "# 项目\n\n### notelet.tool-default · 工具默认\n\n- 调用命令行工具前先读当前帮助。\n",
            encoding="utf-8",
        )

        self.proc_env = os.environ.copy()
        self.proc_env.update(PYTHONPATH=str(STAGING / 'src'), PYTHONUTF8='1',
                             PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        self.proc_env["AGENT_WIKI_HOME"] = str(self.home)
        # 子进程（含 git hook）的 HOME 也指向临时目录，任何默认路径都写不到真实家目录。
        self.proc_env["HOME"] = str(self.home)

        self.git("init", "-q")
        self.git("config", "user.email", "tester@example.com")
        self.git("config", "user.name", "tester")
        self.git("config", "core.hooksPath", ".githooks")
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
        return result

    def wiki(self, *args):
        return run_wiki(["--repo", str(self.repo), "--home", str(self.home)] + list(args), env=self.proc_env)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def read(self, rel):
        return (self.repo / rel).read_text(encoding="utf-8")

    def render_state(self):
        return json.loads((self.repo / ".local" / "render-state.json").read_text(encoding="utf-8"))

    def set_topic_line_limit(self, limit):
        policy_path = self.repo / "meta" / "policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy["limits"]["topic"]["lines"] = limit
        policy_path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- render ----------

    def test_render_three_clients(self):
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)

        codex = (self.home / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
        claude = (self.home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        agy = (self.home / ".gemini" / "config" / "rules" / "agent-wiki-core.md").read_text(encoding="utf-8")

        self.assertTrue(codex.startswith("<!-- GENERATED FROM ~/.agent-wiki @ "))
        self.assertFalse(codex.startswith("---\ntrigger:"))
        self.assertTrue(claude.startswith("<!-- GENERATED FROM ~/.agent-wiki @ "))
        self.assertFalse(claude.startswith("---\ntrigger:"))
        self.assertTrue(agy.startswith("---\ntrigger: always_on\n"))
        self.assertIn("description: 全局核心偏好与 ~/.agent-wiki 按需知识库导航入口", agy)

        for text in (codex, claude, agy):
            self.assertIn(str(self.repo), text)
            self.assertIn("结论先行。", text)
            self.assertIn("topics/web-frontend.md", text)

        state = self.render_state()
        self.assertEqual(set(state["clients"]), {"codex", "claude", "agy", "dsh"})
        dsh = (self.home / ".dsh" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("# 全局规则（DSH）", dsh)
        self.assertIn("topics/web-frontend.md", dsh)
        self.assertEqual(state["source_sha"], self.git("rev-parse", "--short", "HEAD").stdout.strip())

    def test_render_single_client(self):
        shutil.rmtree(self.home / ".codex", ignore_errors=True)
        shutil.rmtree(self.home / ".claude", ignore_errors=True)
        shutil.rmtree(self.home / ".gemini", ignore_errors=True)
        shutil.rmtree(self.home / ".dsh", ignore_errors=True)
        result = self.wiki("render", "--client", "agy", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")
        self.assertTrue((self.home / ".gemini" / "config" / "rules" / "agent-wiki-core.md").exists())
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())
        self.assertFalse((self.home / ".claude" / "CLAUDE.md").exists())
        self.assertFalse((self.home / ".dsh" / "AGENTS.md").exists())

    def test_render_max_core_and_index(self):
        core = ["# 核心"] + ["- 规则 %d" % i for i in range(1, 22)]
        index = ["# 路由"] + ["- [页 %d](topics/p%d.md)" % (i, i) for i in range(1, 16)]
        self.write("CORE.md", "\n".join(core) + "\n")
        self.write("INDEX.md", "\n".join(index) + "\n")
        for i in range(1, 30):
            self.write("topics/p%d.md" % i, "# p\n")
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_render_is_all_or_nothing(self):
        shutil.rmtree(self.home / ".codex", ignore_errors=True)
        shutil.rmtree(self.home / ".claude", ignore_errors=True)
        shutil.rmtree(self.home / ".gemini", ignore_errors=True)
        shutil.rmtree(self.home / ".dsh", ignore_errors=True)
        policy_path = self.repo / "meta" / "policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy["render"]["entry_max_lines"] = 5
        policy_path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
        result = self.wiki("render", "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())
        self.assertFalse((self.home / ".claude" / "CLAUDE.md").exists())
        self.assertFalse((self.home / ".gemini" / "config" / "rules" / "agent-wiki-core.md").exists())
        self.assertFalse((self.home / ".dsh" / "AGENTS.md").exists())

    def test_render_rejects_missing_core(self):
        (self.repo / "CORE.md").unlink()
        result = self.wiki("render", "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CORE.md", result.stderr)

    # ---------- check ----------

    def test_check_valid_repo(self):
        result = self.wiki("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("check ok", result.stdout)

    def test_check_rejects_banned_word_and_allows_exemption(self):
        path = self.repo / "topics" / "web-frontend.md"
        original = path.read_text(encoding="utf-8")
        path.write_text(original + "\n- 这里出现禁用词 边界。\n", encoding="utf-8")
        result = self.wiki("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("禁用词", result.stderr)

        path.write_text(original + "\n- 规则说明本身出现 边界 <!-- allow-four-terms -->\n", encoding="utf-8")
        result = self.wiki("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_check_rejects_secret(self):
        path = self.repo / "CORE.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n- ANTHROPIC_" + "API_KEY=dummy-for-test\n", encoding="utf-8")
        result = self.wiki("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("凭证", result.stderr)

    def test_check_rejects_duplicate_anchor(self):
        path = self.repo / "projects" / "notelet" / "notes.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n### frontend.log-prefix · 重复锚点\n", encoding="utf-8")
        result = self.wiki("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("重复", result.stderr)

    def test_check_rejects_dangling_index(self):
        path = self.repo / "INDEX.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n- [缺失](topics/missing.md)\n", encoding="utf-8")
        result = self.wiki("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("topics/missing.md", result.stderr)

    def test_check_rejects_over_capacity(self):
        self.set_topic_line_limit(2)
        result = self.wiki("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("超过上限", result.stderr)

    def test_staged_rejects_local_bak_jsonl_binary(self):
        (self.repo / ".local").mkdir(exist_ok=True)
        (self.repo / ".local" / "x.md").write_text("x\n", encoding="utf-8")
        (self.repo / "a.bak").write_text("x\n", encoding="utf-8")
        (self.repo / "b.jsonl").write_text("x\n", encoding="utf-8")
        (self.repo / "bin.dat").write_bytes(b"\x00\x01\x02")
        add = self.git("add", "-f", ".local/x.md", "a.bak", "b.jsonl", "bin.dat")
        self.assertEqual(add.returncode, 0, add.stderr)
        result = self.wiki("check", "--staged")
        self.assertNotEqual(result.returncode, 0)
        for fragment in (".local/", "a.bak", "b.jsonl", "二进制"):
            self.assertIn(fragment, result.stderr)

    # ---------- upsert ----------

    def test_upsert_add_and_update(self):
        path = self.repo / "topics" / "web-frontend.md"
        before = len(path.read_text(encoding="utf-8").splitlines())

        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.ahooks",
            "--title", "ahooks 选型", "--body", "- 已装 ahooks 时优先 useRequest。",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("### frontend.ahooks"), 1)
        self.assertIn("优先 useRequest", text)
        after_add = len(text.splitlines())
        self.assertGreater(after_add, before)

        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.ahooks",
            "--title", "ahooks 选型", "--body", "- 已装 ahooks 时优先 useMemoizedFn。",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("### frontend.ahooks"), 1)
        self.assertIn("优先 useMemoizedFn", text)
        self.assertNotIn("优先 useRequest", text)
        self.assertEqual(len(text.splitlines()), after_add)

    def test_upsert_refreshes_title(self):
        path = self.repo / "topics" / "web-frontend.md"
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.log-prefix",
            "--title", "调试日志前缀", "--body", "- 调试日志使用 `[notelet]` 前缀，提交前清理。",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        text = path.read_text(encoding="utf-8")
        self.assertIn("### frontend.log-prefix · 调试日志前缀\n", text)
        self.assertNotIn("· 日志前缀", text)
        self.assertEqual(text.count("### frontend.log-prefix"), 1)
        self.assertIn("提交前清理", text)

        # 正文不变、只改标题，也算一次更新。
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.log-prefix",
            "--title", "日志前缀", "--body", "- 调试日志使用 `[notelet]` 前缀，提交前清理。",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("upserted", result.stdout)
        text = path.read_text(encoding="utf-8")
        self.assertIn("### frontend.log-prefix · 日志前缀\n", text)
        self.assertNotIn("调试日志前缀", text)

    def test_upsert_retired_and_force_revive(self):
        (self.repo / "meta" / "retired.json").write_text(
            json.dumps({"version": 1, "retired": [{"anchor": "frontend.old", "replacement": "frontend.new"}]}, ensure_ascii=False),
            encoding="utf-8",
        )
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.old",
            "--title", "旧条目", "--body", "- 旧内容。",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("frontend.new", result.stderr)

        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.old",
            "--title", "旧条目", "--body", "- 旧内容。", "--force-revive",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("### frontend.old", (self.repo / "topics" / "web-frontend.md").read_text(encoding="utf-8"))

    def test_upsert_rejects_oversize(self):
        self.set_topic_line_limit(4)
        path = self.repo / "topics" / "web-frontend.md"
        before = path.read_text(encoding="utf-8")
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.big",
            "--title", "大段", "--body", "\n".join("- 第 %d 行" % i for i in range(10)),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("超过上限", result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_upsert_rejects_secret(self):
        path = self.repo / "topics" / "web-frontend.md"
        before = path.read_text(encoding="utf-8")
        result = self.wiki(
            "upsert", "--file", "topics/web-frontend.md", "--anchor", "frontend.secret",
            "--title", "密钥", "--body", "- sk-" + "A" * 30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("凭证", result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_upsert_rejects_unknown_path(self):
        result = self.wiki(
            "upsert", "--file", "notes/other.md", "--anchor", "other.x",
            "--title", "其他", "--body", "- 内容。",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不支持的文件路径", result.stderr)

    # ---------- git 联动 ----------

    def test_commit_and_revert_rerender(self):
        self.assertEqual(self.wiki("render", "--all").returncode, 0)
        codex_path = self.home / ".codex" / "AGENTS.md"
        agy_path = self.home / ".gemini" / "config" / "rules" / "agent-wiki-core.md"
        claude_path = self.home / ".claude" / "CLAUDE.md"
        before = {
            "codex": strip_generated_line(codex_path.read_text(encoding="utf-8")),
            "agy": strip_generated_line(agy_path.read_text(encoding="utf-8")),
            "claude": strip_generated_line(claude_path.read_text(encoding="utf-8")),
        }

        result = self.wiki(
            "upsert", "--file", "CORE.md", "--anchor", "core.commit-test",
            "--title", "提交联动", "--body", "- 提交后三端自动刷新。",
            "--commit", "remember(core): commit-test",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in (codex_path, agy_path, claude_path):
            self.assertIn("提交后三端自动刷新", path.read_text(encoding="utf-8"))

        head_after_commit = self.git("rev-parse", "--short", "HEAD").stdout.strip()
        self.assertEqual(self.render_state()["source_sha"], head_after_commit)

        revert = self.git("revert", "--no-edit", "HEAD")
        self.assertEqual(revert.returncode, 0, revert.stderr + revert.stdout)

        for key, path in (("codex", codex_path), ("agy", agy_path), ("claude", claude_path)):
            after = strip_generated_line(path.read_text(encoding="utf-8"))
            self.assertEqual(after, before[key])
            self.assertNotIn("提交后三端自动刷新", after)

        head_after_revert = self.git("rev-parse", "--short", "HEAD").stdout.strip()
        self.assertEqual(self.render_state()["source_sha"], head_after_revert)
        self.assertNotEqual(head_after_commit, head_after_revert)

    # ---------- preview 与 bundle ----------

    def test_dream_preview(self):
        (self.home / ".codex" / "memories" / "extensions" / "ad_hoc" / "notes").mkdir(parents=True)
        (self.home / ".codex" / "memories" / "MEMORY.md").write_text("# 旧记忆\n", encoding="utf-8")
        (self.home / ".codex" / "memories" / "extensions" / "ad_hoc" / "notes" / "a.md").write_text("x\n", encoding="utf-8")
        (self.home / ".claude" / "projects" / "p" / "memory").mkdir(parents=True)
        (self.home / ".claude" / "projects" / "p" / "memory" / "a.md").write_text("x\n", encoding="utf-8")

        out = self.root / "preview.md"
        result = self.wiki("dream-preview", "--days", "30", "--output", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        text = out.read_text(encoding="utf-8")
        self.assertIn("容量占用", text)
        self.assertIn("旧旁路目录", text)
        self.assertIn("MEMORY.md", text)
        self.assertIn("五端会话状态", text)

    def test_dream_preview_stdout(self):
        result = self.wiki("dream-preview")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("# agent-wiki 体检与待整理摘要", result.stdout)

    def test_sync_bundle(self):
        out = self.root / "wiki.bundle"
        result = self.wiki("sync-bundle", "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.exists())
        self.assertGreater(out.stat().st_size, 0)

    def test_rollback_disables_client_render(self):
        old = self.home / ".codex" / "AGENTS.md"
        old.write_text("restored original")
        (self.repo / ".local" / "disabled-clients.json").write_text('["codex"]')
        self.assertEqual(self.wiki("render", "--all").returncode, 0)
        self.assertEqual(old.read_text(), "restored original")

    def test_staged_blob_secret_with_clean_working_copy(self):
        path = self.repo / "CORE.md"
        before = path.read_text()
        path.write_text(before + "\n- sk-" + "A" * 30 + "\n")
        self.git("add", "CORE.md")
        path.write_text(before)
        self.assertNotEqual(self.wiki("check", "--staged").returncode, 0)

    def test_existing_entry_changed_by_user_is_preserved(self):
        target = self.home / ".claude" / "CLAUDE.md"
        target.write_text("user edited entry")
        other = (self.home / ".codex" / "AGENTS.md").read_bytes()
        self.assertNotEqual(self.wiki("render", "--all").returncode, 0)
        self.assertEqual(target.read_text(), "user edited entry")
        self.assertEqual((self.home / ".codex" / "AGENTS.md").read_bytes(), other)


if __name__ == "__main__":
    unittest.main(verbosity=2)
