"""端到端测试：用仓库自带的示例正文，渲染到临时目录并核对四端产物。

所有子进程的 HOME 都指向临时目录，渲染根目录用 --target-root 显式传入，
测试最后还会确认临时 HOME 里没有被写入任何文件。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIKI = ROOT / "scripts" / "wiki.py"
COPY_ITEMS = ("CORE.md", "INDEX.md", "topics", "projects", "meta", "adapters", "scripts", ".githooks")
DEFAULT_TARGETS = {
    "codex": Path(".codex") / "AGENTS.md",
    "claude": Path(".claude") / "CLAUDE.md",
    "agy": Path(".gemini") / "config" / "rules" / "agent-wiki-core.md",
    "dsh": Path(".dsh") / "AGENTS.md",
}
DSH_SECTION = "## DSH 工具使用提示（每轮注入，DSH 专用）"


class EndToEndRenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "wiki"
        self.target_root = self.root / "target"
        self.fake_home = self.root / "home"
        self.repo.mkdir()
        self.fake_home.mkdir()

        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for item in COPY_ITEMS:
            src = ROOT / item
            if src.is_dir():
                shutil.copytree(src, self.repo / item, ignore=ignore)
            else:
                shutil.copy2(src, self.repo / item)
        (self.repo / ".gitignore").write_text(".local/\n__pycache__/\n", encoding="utf-8")

        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_WIKI_")}
        self.env.update(PYTHONPATH=str(ROOT / 'src'), PYTHONUTF8='1',
                        PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        self.env["HOME"] = str(self.fake_home)
        self.git("init", "-q")
        self.git("config", "user.email", "tester@example.com")
        self.git("config", "user.name", "tester")
        self.git("add", ".")
        result = self.git("-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "init")
        self.assertEqual(result.returncode, 0, result.stderr)

    def tearDown(self):
        # 无论渲染成功与否，默认家目录都不应被写入。
        self.assertEqual(list(self.fake_home.rglob("*")), [])
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo)] + list(args),
                              capture_output=True, text=True, env=self.env)

    def wiki(self, *args):
        cmd = [sys.executable, '-B', str(WIKI), "--repo", str(self.repo), "--target-root", str(self.target_root)]
        return subprocess.run(cmd + list(args), capture_output=True, text=True, env=self.env)

    def snapshot(self):
        return {name: (self.target_root / rel).read_bytes() for name, rel in DEFAULT_TARGETS.items()}

    def policy(self):
        return json.loads((self.repo / "meta" / "policy.json").read_text(encoding="utf-8"))

    def save_policy(self, policy):
        path = self.repo / "meta" / "policy.json"
        path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")

    def set_targets(self, targets):
        policy = self.policy()
        policy["render"]["targets"] = targets
        self.save_policy(policy)

    def limits_for(self, name):
        render = self.policy()["render"]
        own = render.get("clients", {}).get(name, {})
        return (own.get("entry_max_lines", render["entry_max_lines"]),
                own.get("entry_max_bytes", render["entry_max_bytes"]))

    def assert_nothing_written(self):
        written = [p for p in self.target_root.rglob("*") if p.is_file()] if self.target_root.exists() else []
        self.assertEqual(written, [])

    def test_example_corpus_passes_check(self):
        result = self.wiki("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("check ok", result.stdout)

    def test_render_four_clients_to_temp_root(self):
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        sha = self.git("rev-parse", "--short", "HEAD").stdout.strip()

        written = sorted(p.relative_to(self.target_root) for p in self.target_root.rglob("*") if p.is_file())
        self.assertEqual(written, sorted(DEFAULT_TARGETS.values()))

        for name, rel in DEFAULT_TARGETS.items():
            text = (self.target_root / rel).read_text(encoding="utf-8")
            self.assertIn("@ %s |" % sha, text)
            self.assertIn(str(self.repo), text)
            self.assertIn("### core.style · 沟通方式", text)
            self.assertIn("| 部署、容器、数据库迁移、备份、密钥、监控 | topics/ship-and-ops.md |", text)
            line_limit, byte_limit = self.limits_for(name)
            self.assertLessEqual(len(text.splitlines()), line_limit, name)
            self.assertLessEqual(len(text.encode("utf-8")), byte_limit, name)
            # 只有 DSH 入口带固定的工具使用提示段落。
            self.assertEqual(DSH_SECTION in text, name == "dsh", name)
        agy = (self.target_root / DEFAULT_TARGETS["agy"]).read_text(encoding="utf-8")
        self.assertTrue(agy.startswith("---\ntrigger: always_on\n"))
        dsh = (self.target_root / DEFAULT_TARGETS["dsh"]).read_text(encoding="utf-8")
        self.assertIn("# 全局规则（DSH）", dsh)
        self.assertLess(dsh.index("### core.memory"), dsh.index(DSH_SECTION))
        self.assertLess(dsh.index(DSH_SECTION), dsh.index("### index.routing"))

        state = json.loads((self.repo / ".local" / "render-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["source_sha"], sha)
        self.assertEqual(set(state["targets"]), {str(self.target_root / rel) for rel in DEFAULT_TARGETS.values()})

    def test_second_render_is_identical(self):
        self.assertEqual(self.wiki("render", "--all").returncode, 0)
        first = self.snapshot()
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.snapshot(), first)

    def test_refuses_overwrite_after_external_edit(self):
        self.assertEqual(self.wiki("render", "--all").returncode, 0)
        before = self.snapshot()
        claude = self.target_root / DEFAULT_TARGETS["claude"]
        claude.write_text(claude.read_text(encoding="utf-8") + "\n- 手工追加的一行\n", encoding="utf-8")
        edited = claude.read_bytes()

        # 源正文有新提交，渲染结果会变化；即便如此也不能覆盖被外部改过的文件。
        core = self.repo / "CORE.md"
        core.write_text(core.read_text(encoding="utf-8") + "- 新增一条核心规则。\n", encoding="utf-8")
        self.git("add", "CORE.md")
        self.git("-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "update core")

        result = self.wiki("render", "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("被其他进程修改", result.stderr)
        self.assertIn(str(claude), result.stderr)
        self.assertEqual(claude.read_bytes(), edited)
        after = self.snapshot()
        for name in ("codex", "agy", "dsh"):
            self.assertEqual(after[name], before[name], name)

    def test_first_render_keeps_existing_foreign_file_until_adopted(self):
        claude = self.target_root / DEFAULT_TARGETS["claude"]
        claude.parent.mkdir(parents=True)
        claude.write_text("我自己写的规则\n", encoding="utf-8")

        result = self.wiki("render", "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--adopt-existing", result.stderr)
        self.assertEqual(claude.read_text(encoding="utf-8"), "我自己写的规则\n")
        self.assertFalse((self.target_root / DEFAULT_TARGETS["codex"]).exists())

        result = self.wiki("render", "--all", "--adopt-existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("### core.style", claude.read_text(encoding="utf-8"))

    def test_client_limit_exceeded_rejects_render(self):
        for key, value, fragment in (("entry_max_lines", 10, "dsh 入口"), ("entry_max_bytes", 200, "dsh 入口体积")):
            policy = self.policy()
            policy["render"]["clients"] = {"dsh": {key: value}}
            self.save_policy(policy)
            result = self.wiki("render", "--all")
            self.assertNotEqual(result.returncode, 0, key)
            self.assertIn(fragment, result.stderr)
            self.assertIn("超过上限 %d" % value, result.stderr)
            # 一个入口超限，四个入口都不写。
            self.assert_nothing_written()

    def test_client_limit_overrides_global_limit(self):
        # 先按示例配置渲染一次，量出各入口实际体积。
        self.assertEqual(self.wiki("render", "--all").returncode, 0)
        sizes = {name: len(data) for name, data in self.snapshot().items()}
        shared_max = max(size for name, size in sizes.items() if name != "dsh")
        self.assertGreater(sizes["dsh"], shared_max, "DSH 入口多一段工具提示，应比其他入口大")
        shutil.rmtree(self.target_root)
        (self.repo / ".local" / "render-state.json").unlink()

        policy = self.policy()
        policy["render"]["entry_max_bytes"] = shared_max
        policy["render"]["clients"] = {}
        self.save_policy(policy)
        result = self.wiki("render", "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dsh 入口体积 %d 字节超过上限 %d" % (sizes["dsh"], shared_max), result.stderr)
        self.assert_nothing_written()

        policy["render"]["clients"] = {"dsh": {"entry_max_bytes": sizes["dsh"]}}
        self.save_policy(policy)
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({name: len(data) for name, data in self.snapshot().items()}, sizes)

    def test_custom_targets_from_policy(self):
        self.set_targets({"claude": "agents/claude/CLAUDE.md"})
        result = self.wiki("render", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        written = [p.relative_to(self.target_root) for p in self.target_root.rglob("*") if p.is_file()]
        self.assertEqual(written, [Path("agents/claude/CLAUDE.md")])

        result = self.wiki("render", "--client", "codex")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("未知客户端", result.stderr)

    def test_rejects_target_outside_root(self):
        for bad in ("../escape.md", "/tmp/escape.md", "~/escape.md"):
            self.set_targets({"claude": bad})
            result = self.wiki("render", "--all")
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertIn("相对路径", result.stderr)
        self.assertFalse((self.root / "escape.md").exists())
        self.assertFalse(self.target_root.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
