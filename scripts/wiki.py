#!/usr/bin/env python3
"""agent-wiki 工具：校验、渲染多端入口、原位更新、遗忘预览与离线同步。

只依赖 Python 3 标准库。所有路径都可覆盖，便于单测、演示与跨机渲染：

- 规则库根目录：--repo 或 AGENT_WIKI_REPO，默认是本脚本所在的仓库；
- 渲染根目录：--target-root（别名 --home）或 AGENT_WIKI_HOME，默认是用户家目录；
- 各客户端入口落在渲染根目录下的哪个相对路径：meta/policy.json 的 render.targets；
- 单个客户端的入口上限：meta/policy.json 的 render.clients.<客户端名>，未设置时用全局上限。
"""

import argparse
from contextlib import contextmanager
import datetime as _dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FOUR_TERMS = ("边界", "口径", "契约", "门禁")
ALLOW_MARK = "<!-- allow-four-terms -->"

DEFAULT_POLICY = {
    "version": 1,
    "limits": {
        "core": {"lines": 45, "bytes": 4608},
        "index": {"lines": 30, "bytes": 3584},
        "topic": {"lines": 95, "bytes": 9728},
        "project": {"lines": 120, "bytes": 12288},
        "total": {"lines": 1000, "bytes": 102400},
    },
    "review": {"default_days": 90, "items": []},
    "staged": {"max_file_bytes": 1048576},
    "render": {
        "entry_max_lines": 104,
        "entry_max_bytes": 6144,
        # 客户端名 -> 渲染根目录下的相对路径；模板固定为 adapters/<客户端名>.tmpl。
        "targets": {
            "codex": ".codex/AGENTS.md",
            "claude": ".claude/CLAUDE.md",
            "agy": ".gemini/config/rules/agent-wiki-core.md",
            "dsh": ".dsh/AGENTS.md",
        },
        # 客户端名 -> {"entry_max_lines", "entry_max_bytes"}，覆盖上面的全局入口上限。
        "clients": {},
    },
}

DEFAULT_REPO = Path(__file__).resolve().parents[1]
CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

SECRET_PATTERNS = (
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "sk- 长串密钥"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}"), "Bearer 长串"),
    (re.compile(r"ANTHROPIC_API_KEY\s*=\s*\S+"), "ANTHROPIC_API_KEY 明文"),
    (re.compile(r"x-api-key\s*[:=]\s*[A-Za-z0-9._\-]{16,}", re.IGNORECASE), "x-api-key 明文长串"),
    (re.compile(r"Cookie\s*[:=]\s*[^\s]{16,}", re.IGNORECASE), "Cookie 明文长串"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "JWT"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "private key"),
    (re.compile(r"[\w.+-]+@(?:qq\.com|gmail\.com|163\.com)"), "personal email"),
    (re.compile(r'''["']?(?:api[_-]?key|access[_-]?token|password)["']?\s*[:=]\s*["'][A-Za-z0-9._-]{16,}["']''', re.IGNORECASE), "credential assignment"),
)

ANCHOR_RE = re.compile(r"^###\s+([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:·|$)")
HEADING_RE = re.compile(r"^#{1,3}\s")

def eprint(*args):
    print(*args, file=sys.stderr)


def deep_merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value


def load_policy(repo, override=None):
    policy = json.loads(json.dumps(DEFAULT_POLICY))
    path = Path(override) if override else repo / "meta" / "policy.json"
    if path.exists():
        try:
            user = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit("policy.json 解析失败：%s" % exc)
        if isinstance(user, dict):
            deep_merge(policy, user)
            # render.targets 以用户配置为准整体替换，便于只渲染部分客户端。
            user_render = user.get("render")
            if isinstance(user_render, dict) and isinstance(user_render.get("targets"), dict):
                policy["render"]["targets"] = dict(user_render["targets"])
    return policy


def run_git(repo, args, text=True, check=False):
    cmd = ["git", "-C", str(repo)] + list(args)
    return subprocess.run(cmd, capture_output=True, text=text, check=check)


def git_ok(repo, args):
    return run_git(repo, args).returncode == 0


def head_short_sha(repo):
    result = run_git(repo, ["rev-parse", "--short", "HEAD"])
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "working-tree"


def head_timestamp(repo):
    result = run_git(repo, ["log", "-1", "--format=%ct"])
    if result.returncode == 0 and result.stdout.strip():
        try:
            return int(result.stdout.strip())
        except ValueError:
            return None
    return None


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def count_lines(text):
    if text == "":
        return 0
    return len(text.splitlines())


def byte_len(text):
    return len(text.encode("utf-8"))


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".wiki-", suffix=".swap")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def kind_for(rel):
    rel = rel.replace(os.sep, "/")
    if rel == "CORE.md":
        return "core"
    if rel == "INDEX.md":
        return "index"
    if rel.startswith("topics/") and rel.endswith(".md"):
        return "topic"
    if rel.startswith("projects/") and rel.endswith(".md"):
        return "project"
    return None


def active_entries(repo):
    entries = []
    for name in ("CORE.md", "INDEX.md"):
        path = repo / name
        if path.exists():
            entries.append({"rel": name, "path": path, "kind": kind_for(name)})
    for pattern in ("topics/**/*.md", "projects/**/*.md"):
        for path in sorted(repo.glob(pattern)):
            if path.is_file():
                rel = path.relative_to(repo).as_posix()
                entries.append({"rel": rel, "path": path, "kind": kind_for(rel)})
    return entries


def check_terms(text, rel):
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARK in line:
            continue
        for term in FOUR_TERMS:
            if term in line:
                errors.append("%s:%d 含禁用词「%s」；确需说明规则本身时在该行加 %s" % (rel, number, term, ALLOW_MARK))
        if "拆" in line or re.search(r"不是.{0,100}而是|不只是.{0,100}更是", line):
            errors.append("%s:%d 表达检查未通过" % (rel, number))
    return errors


def check_secrets(text, rel):
    errors = []
    for pattern, label in SECRET_PATTERNS:
        if pattern.search(text):
            errors.append("%s 疑似泄露凭证：%s" % (rel, label))
    return errors


def anchors_in(text):
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        match = ANCHOR_RE.match(line)
        if match:
            found.append((match.group(1), number))
    return found


def index_references(text):
    refs = set()
    for match in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", text):
        refs.add(match.group(1))
    for match in re.finditer(r"(?<![\w/])((?:topics|projects)/[A-Za-z0-9._/\-]+\.md)", text):
        refs.add(match.group(1))
    cleaned = set()
    for ref in refs:
        if ref.startswith(("http://", "https://", "#", "mailto:")):
            continue
        ref = ref.split("#", 1)[0].strip()
        if ref.startswith(("topics/", "projects/")) and ref.endswith(".md"):
            cleaned.add(ref)
    return cleaned


def limit_for(policy, kind):
    limits = policy.get("limits", {})
    return limits.get(kind, {})


def validate(repo, policy, overlay=None, staged=False):
    overlay = overlay or {}
    errors = []
    entries = active_entries(repo)
    known = {entry["rel"] for entry in entries}
    for rel in overlay:
        if rel not in known:
            entries.append({"rel": rel, "path": repo / rel, "kind": kind_for(rel)})

    total_lines = 0
    total_bytes = 0
    anchor_map = {}
    index_text = None

    for entry in entries:
        rel = entry["rel"]
        kind = entry["kind"]
        if kind is None:
            continue
        if rel in overlay:
            text = overlay[rel]
        elif entry["path"].exists():
            text = read_text(entry["path"])
        else:
            continue
        lines = count_lines(text)
        size = byte_len(text)
        total_lines += lines
        total_bytes += size
        limit = limit_for(policy, kind)
        if limit:
            if lines > int(limit.get("lines", 10**9)):
                errors.append("%s 行数 %d 超过上限 %s" % (rel, lines, limit.get("lines")))
            if size > int(limit.get("bytes", 10**9)):
                errors.append("%s 体积 %d 字节超过上限 %s" % (rel, size, limit.get("bytes")))
        errors.extend(check_secrets(text, rel))
        errors.extend(check_terms(text, rel))
        if entry["path"].is_symlink():
            errors.append("活动文件不得是软链：%s" % rel)
        if kind in ("core", "index", "topic", "project"):
            for anchor, number in anchors_in(text):
                if anchor in anchor_map:
                    errors.append("锚点 %s 重复：%s:%d 与 %s:%d" % (anchor, anchor_map[anchor][0], anchor_map[anchor][1], rel, number))
                else:
                    anchor_map[anchor] = (rel, number)
        if rel == "INDEX.md":
            index_text = text

    total_limit = policy.get("limits", {}).get("total", {})
    if total_limit:
        if total_lines > int(total_limit.get("lines", 10**9)):
            errors.append("全库活动正文 %d 行超过上限 %s" % (total_lines, total_limit.get("lines")))
        if total_bytes > int(total_limit.get("bytes", 10**9)):
            errors.append("全库活动正文 %d 字节超过上限 %s" % (total_bytes, total_limit.get("bytes")))

    if index_text is not None:
        for ref in sorted(index_references(index_text)):
            if not (repo / ref).exists():
                errors.append("INDEX.md 指向不存在的文件：%s" % ref)

    if staged:
        errors.extend(staged_errors(repo, policy))
    return errors


def staged_errors(repo, policy):
    errors = []
    result = run_git(repo, ["ls-files", "-s", "-z"], text=False)
    if result.returncode != 0:
        return ["无法读取暂存区：%s" % result.stderr.decode("utf-8", "replace").strip()]
    records = [name for name in result.stdout.decode("utf-8", "replace").split("\x00") if name]
    names = []
    overlay = {}
    for record in records:
        metadata, name = record.split("\t", 1)
        if metadata.split()[0] == "120000":
            errors.append("暂存区不接受软链：%s" % name)
        names.append(name)
    max_bytes = int(policy.get("staged", {}).get("max_file_bytes", 1048576))
    for name in names:
        if name.startswith(".local/"):
            errors.append("暂存区含 .local/ 文件：%s" % name)
        if name.endswith(".bak"):
            errors.append("暂存区含备份文件：%s" % name)
        if name.endswith(".jsonl"):
            errors.append("暂存区含会话流水：%s" % name)
        size_result = run_git(repo, ["cat-file", "-s", ":%s" % name])
        if size_result.returncode == 0 and size_result.stdout.strip().isdigit():
            size = int(size_result.stdout.strip())
            if size > max_bytes:
                errors.append("暂存区文件 %s 体积 %d 超过上限 %d" % (name, size, max_bytes))
        blob = run_git(repo, ["cat-file", "-p", ":%s" % name], text=False)
        if blob.returncode == 0 and b"\x00" in blob.stdout[:8192]:
            errors.append("暂存区含二进制文件：%s" % name)
        if blob.returncode == 0:
            try:
                text = blob.stdout.decode("utf-8")
            except UnicodeDecodeError:
                errors.append("暂存区含非 UTF-8 文件：%s" % name)
                continue
            errors.extend(check_secrets(text, name))
            if kind_for(name):
                overlay[name] = text
    for entry in active_entries(repo):
        if entry["rel"] not in names:
            overlay[entry["rel"]] = ""
    errors.extend(validate(repo, policy, overlay=overlay, staged=False))
    return errors


def template_values(repo, sha, core, index):
    return {
        "{{WIKI_ROOT}}": str(repo),
        "{{SHA}}": sha,
        "{{CORE}}": core.rstrip() + "\n",
        "{{INDEX}}": index.rstrip() + "\n",
        "{{CORE_LINES}}": str(count_lines(core)),
        "{{INDEX_LINES}}": str(count_lines(index)),
    }


def apply_template(template, values):
    text = template
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def render_targets(policy):
    """读取 render.targets，返回 {客户端名: 相对路径}；路径必须落在渲染根目录内。"""
    targets = policy.get("render", {}).get("targets") or {}
    if not isinstance(targets, dict) or not targets:
        raise SystemExit("policy.json 的 render.targets 为空或格式不对")
    out = {}
    for client, rel in targets.items():
        if not CLIENT_NAME_RE.match(str(client)):
            raise SystemExit("渲染目标名不合法：%s" % client)
        text = str(rel or "").strip()
        rel_path = Path(text)
        if not text or text.startswith("~") or rel_path.is_absolute() or ".." in rel_path.parts:
            raise SystemExit("渲染目标 %s 必须是渲染根目录下的相对路径：%r" % (client, rel))
        out[str(client)] = rel_path
    return out


def output_path(home, rel):
    return Path(home) / rel


def entry_limits(policy, client):
    """返回某个客户端入口的 (行数上限, 字节上限)：render.clients.<客户端名> 优先，其次是全局值。"""
    render_policy = policy.get("render", {})
    client_policy = (render_policy.get("clients") or {}).get(client) or {}
    lines = client_policy.get("entry_max_lines", render_policy.get("entry_max_lines", 104))
    size = client_policy.get("entry_max_bytes", render_policy.get("entry_max_bytes", 6144))
    return int(lines), int(size)


@contextmanager
def mutation_lock(repo):
    if os.environ.get("AGENT_WIKI_LOCK_HELD") == "1":
        yield
        return
    path = repo / ".local" / "lock" / "wiki.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def render(repo, home, policy, client="all", quiet=False, adopt_existing=False):
    with mutation_lock(repo):
        return render_locked(repo, home, policy, client, quiet, adopt_existing)


def render_locked(repo, home, policy, client="all", quiet=False, adopt_existing=False):
    core_path = repo / "CORE.md"
    index_path = repo / "INDEX.md"
    if not core_path.exists() or not index_path.exists():
        raise SystemExit("渲染失败：CORE.md 或 INDEX.md 不存在")
    core = read_text(core_path)
    index = read_text(index_path)
    sha = head_short_sha(repo)
    values = template_values(repo, sha, core, index)
    targets = render_targets(policy)
    if client == "all":
        clients = list(targets)
    elif client in targets:
        clients = [client]
    else:
        raise SystemExit("未知客户端 %s；render.targets 中可选：%s" % (client, ", ".join(targets)))
    disabled_path = repo / ".local" / "disabled-clients.json"
    disabled = set(json.loads(disabled_path.read_text())) if disabled_path.exists() else set()
    clients = [name for name in clients if name not in disabled]
    state_path = repo / ".local" / "render-state.json"
    state = {"version": 1, "clients": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {"version": 1, "clients": {}}
    state.setdefault("clients", {})
    state.setdefault("targets", {})

    rendered = {}
    for name in clients:
        template_path = repo / "adapters" / ("%s.tmpl" % name)
        if not template_path.exists():
            raise SystemExit("渲染失败：缺少模板 %s" % template_path)
        text = apply_template(read_text(template_path), values)
        line_limit, byte_limit = entry_limits(policy, name)
        if count_lines(text) > line_limit:
            raise SystemExit("渲染失败：%s 入口 %d 行超过上限 %d" % (name, count_lines(text), line_limit))
        if byte_len(text) > byte_limit:
            raise SystemExit("渲染失败：%s 入口体积 %d 字节超过上限 %d" % (name, byte_len(text), byte_limit))
        rendered[name] = text

    # 先逐个核对全部目标，任何一个不安全就整体放弃，保证各端要么一起更新、要么都不动。
    for name, text in rendered.items():
        target = output_path(home, targets[name])
        if not target.exists():
            continue
        record = state["targets"].get(str(target))
        if record is None:
            previous = state["clients"].get(name)
            if previous and previous.get("path") == str(target):
                record = previous
        if record is not None:
            if file_sha256(target) != record.get("sha256"):
                raise SystemExit("客户端入口被其他进程修改，请先核对：%s" % target)
        elif not adopt_existing and read_text(target) != text:
            raise SystemExit("目标文件已存在且没有本工具的渲染记录，先备份再加 --adopt-existing 接管：%s" % target)
    for name, text in rendered.items():
        target = output_path(home, targets[name])
        atomic_write(target, text)
        record = {
            "path": str(target),
            "sha256": file_sha256(target),
            "rendered_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        state["clients"][name] = record
        state["targets"][str(target)] = dict(record, client=name)
        if not quiet:
            print("rendered %s -> %s" % (name, target))

    state["source_sha"] = sha
    state["updated_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return state


def load_retired(repo):
    path = repo / "meta" / "retired.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    items = data.get("retired", data) if isinstance(data, dict) else data
    out = {}
    if isinstance(items, dict):
        for anchor, value in items.items():
            out[anchor] = value if isinstance(value, dict) else {"replacement": str(value)}
    elif isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("anchor"):
                out[item["anchor"]] = item
    return out


def replace_section(text, anchor, title, body):
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        match = ANCHOR_RE.match(line)
        if match and match.group(1) == anchor:
            start = index
            break
    body_lines = body.splitlines()
    if start is None:
        block = ["### %s · %s" % (anchor, title)] + body_lines
        if text.strip():
            return text.rstrip() + "\n\n" + "\n".join(block) + "\n"
        return "\n".join(block) + "\n"
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if HEADING_RE.match(lines[index]):
            end = index
            break
    # 标题行一并刷新，锚点不变、标题跟随最新一次 upsert。
    heading = "### %s · %s" % (anchor, title)
    merged = lines[:start] + [heading] + body_lines + [""] + lines[end:]
    return "\n".join(merged).rstrip() + "\n"


def upsert(repo, policy, rel, anchor, title, body, commit=None, force_revive=False):
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", anchor):
        raise SystemExit("锚点只允许字母、数字、点、下划线、短横线，且以字母或数字开头：%s" % anchor)
    if kind_for(rel) is None:
        raise SystemExit("不支持的文件路径：%s（仅 CORE.md、INDEX.md、topics/**.md、projects/**.md）" % rel)
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise SystemExit("文件路径必须位于仓库内：%s" % rel)

    lock_dir = repo / ".local" / "lock"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "wiki.lock"
    with open(lock_path, "w", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        retired = load_retired(repo)
        if anchor in retired and not force_revive:
            replacement = retired[anchor].get("replacement") or retired[anchor].get("replaced_by") or "未记录"
            raise SystemExit("锚点 %s 已标记退役，替代条目：%s；确需恢复请加 --force-revive" % (anchor, replacement))

        target = repo / rel
        current = read_text(target) if target.exists() else ""
        updated = replace_section(current, anchor, title, body)
        if updated == current:
            print("unchanged %s#%s" % (rel, anchor))
            return 0
        if commit and run_git(repo, ["status", "--porcelain"]).stdout.strip():
            raise SystemExit("提交前存在未提交改动，请先保留并处理现场")
        errors = validate(repo, policy, overlay={rel: updated})
        if errors:
            raise SystemExit("写入被拒绝：\n- " + "\n- ".join(errors))
        atomic_write(target, updated)
        print("upserted %s#%s" % (rel, anchor))

        if commit:
            add = run_git(repo, ["add", "--", rel])
            if add.returncode != 0:
                raise SystemExit("git add 失败：%s" % add.stderr.strip())
            env = os.environ.copy()
            env["AGENT_WIKI_LOCK_HELD"] = "1"
            committed = subprocess.run(["git", "-C", str(repo), "commit", "-m", commit],
                                       capture_output=True, text=True, env=env)
            if committed.returncode != 0:
                raise SystemExit("git commit 失败：%s" % (committed.stderr.strip() or committed.stdout.strip()))
            print("committed: %s" % commit)
    return 0


def side_channel_paths(home):
    home = Path(home)
    paths = [
        home / ".codex" / "memories" / "MEMORY.md",
        home / ".codex" / "memories" / "extensions" / "ad_hoc" / "notes",
        home / ".codex" / "memories" / "memory_summary.md",
        home / ".codex" / "memories" / "raw_memories.md",
        home / ".claude" / "rules",
        home / ".claude" / "references",
    ]
    projects = home / ".claude" / "projects"
    if projects.exists():
        for memory_dir in sorted(projects.glob("*/memory")):
            if memory_dir.is_dir():
                paths.append(memory_dir)
    agy_rules = home / ".gemini" / "config" / "rules"
    if agy_rules.exists():
        paths.extend(agy_rules.glob("codex-memory-*.md"))
        if (agy_rules / "delivery-checklists.md").exists():
            paths.append(agy_rules / "delivery-checklists.md")
    return paths


def side_channel_report(home, baseline_ts):
    rows = []
    for path in side_channel_paths(home):
        if not path.exists():
            continue
        if path.is_file():
            mtime = path.stat().st_mtime
            rows.append((str(path), 1, mtime, baseline_ts is not None and mtime > baseline_ts))
        else:
            files = [p for p in path.rglob("*") if p.is_file()]
            newest = max((p.stat().st_mtime for p in files), default=0)
            rows.append((str(path), len(files), newest, baseline_ts is not None and newest > baseline_ts))
    return rows


def agent_sessions_summary():
    exe = shutil.which("agent-sessions")
    if not exe:
        return "未安装或不在 PATH，已跳过"
    try:
        result = subprocess.run(
            [exe, "doctor", "--json"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except subprocess.TimeoutExpired:
        return "调用超时（8 秒），已降级跳过"
    except Exception as exc:  # noqa: BLE001
        return "调用失败：%s" % exc
    if result.returncode != 0:
        return "返回码 %d，已降级跳过" % result.returncode
    try:
        data = json.loads(result.stdout)
    except Exception:  # noqa: BLE001
        return "输出不是 JSON，已降级跳过"
    if isinstance(data, dict):
        if isinstance(data.get("platforms"), list):
            return "；".join("%s=%s%s" % (b.get("platform"), "ok" if b.get("ok") else "failed",
                              " (历史记录有缺项)" if b.get("partial") else "") for b in data["platforms"])
        if isinstance(data.get("backends"), list):
            return "；".join("%s=%s" % (b.get("platform"), b.get("status")) for b in data["backends"])
        platforms = data.get("platforms") or data.get("results") or data
        if isinstance(platforms, dict):
            parts = []
            for name, value in platforms.items():
                if isinstance(value, dict):
                    state = value.get("status") or value.get("ok") or value.get("state")
                    parts.append("%s=%s" % (name, state))
                else:
                    parts.append("%s=%s" % (name, value))
            return "；".join(parts) if parts else "已连通，未返回平台明细"
    return "已连通"


def dream_preview(repo, home, policy, days=30, output=None):
    lines = ["# agent-wiki 体检与待整理摘要", ""]
    lines.append("- 生成时间：%s" % _dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    lines.append("- 仓库：%s" % repo)
    lines.append("- 复核窗口：近 %d 天" % days)
    lines.append("")

    lines.append("## 一、容量占用")
    lines.append("")
    lines.append("| 文件 | 行数 / 上限 | 体积 / 上限 | 占用率 |")
    lines.append("|---|---:|---:|---:|")
    for entry in active_entries(repo):
        if entry["kind"] is None:
            continue
        text = read_text(entry["path"])
        limit = limit_for(policy, entry["kind"])
        line_limit = int(limit.get("lines", 1))
        byte_limit = int(limit.get("bytes", 1))
        line_ratio = count_lines(text) / line_limit if line_limit else 0
        byte_ratio = byte_len(text) / byte_limit if byte_limit else 0
        ratio = max(line_ratio, byte_ratio)
        lines.append(
            "| `%s` | %d / %d | %d / %d | %.0f%% |"
            % (entry["rel"], count_lines(text), line_limit, byte_len(text), byte_limit, ratio * 100)
        )
    lines.append("")

    lines.append("## 二、待复核条目")
    lines.append("")
    items = policy.get("review", {}).get("items", [])
    if not items:
        lines.append("- 未登记待复核条目。")
    else:
        today = _dt.date.today()
        for item in items:
            anchor = item.get("anchor", "?")
            verified = item.get("verified_at")
            review_days = int(item.get("review_days", policy.get("review", {}).get("default_days", 90)))
            overdue = False
            if verified:
                try:
                    overdue = (today - _dt.date.fromisoformat(verified)).days > review_days
                except ValueError:
                    overdue = True
            flag = "已超期" if overdue else "未超期"
            lines.append("- `%s`（%s，核验日 %s，周期 %d 天）：%s" % (anchor, item.get("file", "?"), verified or "未记录", review_days, flag))
    lines.append("")

    lines.append("## 三、旧旁路目录写入")
    lines.append("")
    baseline = head_timestamp(repo)
    rows = side_channel_report(home, baseline)
    if not rows:
        lines.append("- 未发现旧旁路目录。")
    else:
        for path, count, newest, fresh in rows:
            newest_text = _dt.datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M") if newest else "无文件"
            if baseline is None:
                mark = "首次扫描，未建立参照"
            else:
                mark = "上次提交后有新写入" if fresh else "无新写入"
            lines.append("- `%s`：%d 个文件，最新 %s，%s" % (path, count, newest_text, mark))
    lines.append("")

    lines.append("## 四、五端会话状态")
    lines.append("")
    lines.append("- %s" % agent_sessions_summary())
    lines.append("")

    lines.append("## 五、下一步")
    lines.append("")
    lines.append("- 本预览只读，不删改任何正文。")
    lines.append("- 需要整理时，在临时分支生成删减合并草案，先给用户看一屏摘要与 `git diff`，确认后再提交单个 `dream(YYYY-MM-DD): ...`。")
    text = "\n".join(lines) + "\n"

    if output:
        atomic_write(Path(output), text)
        print("preview written: %s" % output)
    else:
        print(text)
    return 0


def sync_bundle(repo, out):
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    if not git_ok(repo, ["rev-parse", "--verify", "HEAD"]):
        raise SystemExit("同步失败：仓库还没有任何 commit")
    result = run_git(repo, ["bundle", "create", str(out), "HEAD"])
    if result.returncode != 0:
        raise SystemExit("git bundle 失败：%s" % result.stderr.strip())
    print("bundle written: %s" % out)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="agent-wiki 校验、渲染、更新与遗忘预览工具")
    parser.add_argument("--repo", default=os.environ.get("AGENT_WIKI_REPO") or str(DEFAULT_REPO),
                        help="规则库根目录，默认是本脚本所在的仓库")
    parser.add_argument("--target-root", "--home", dest="home",
                        default=os.environ.get("AGENT_WIKI_HOME") or os.path.expanduser("~"),
                        help="渲染根目录，render.targets 的相对路径都落在它下面；默认是用户家目录")
    parser.add_argument("--policy", default=None, help="覆盖 meta/policy.json 的路径")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="校验容量、凭证、禁用词、锚点与索引")
    check.add_argument("--staged", action="store_true", help="额外检查暂存区")

    render_cmd = sub.add_parser("render", help="渲染各客户端入口")
    render_cmd.add_argument("--client", default="all", help="render.targets 中的客户端名，或 all")
    render_cmd.add_argument("--all", action="store_true", help="与 --client all 等价")
    render_cmd.add_argument("--quiet", action="store_true")
    render_cmd.add_argument("--adopt-existing", action="store_true",
                            help="首次渲染时接管已存在、但没有渲染记录的目标文件（会覆盖，先自行备份）")

    upsert_cmd = sub.add_parser("upsert", help="原位新增或更新一个稳定锚点")
    upsert_cmd.add_argument("--file", required=True)
    upsert_cmd.add_argument("--anchor", required=True)
    upsert_cmd.add_argument("--title", required=True)
    group = upsert_cmd.add_mutually_exclusive_group(required=True)
    group.add_argument("--body")
    group.add_argument("--body-file")
    upsert_cmd.add_argument("--commit")
    upsert_cmd.add_argument("--force-revive", action="store_true")

    preview = sub.add_parser("dream-preview", help="只读体检与待整理摘要")
    preview.add_argument("--days", type=int, default=30)
    preview.add_argument("--output")

    bundle = sub.add_parser("sync-bundle", help="导出已提交正文的 git bundle")
    bundle.add_argument("--out", required=True)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    home = Path(args.home).expanduser().resolve()
    policy = load_policy(repo, args.policy)

    if args.command == "check":
        errors = validate(repo, policy, staged=args.staged)
        if errors:
            eprint("检查未通过（%d 项）：" % len(errors))
            for error in errors:
                eprint("- " + error)
            return 1
        print("check ok")
        return 0

    if args.command == "render":
        client = "all" if args.all else args.client
        render(repo, home, policy, client=client, quiet=args.quiet, adopt_existing=args.adopt_existing)
        return 0

    if args.command == "upsert":
        if args.body_file:
            body = read_text(Path(args.body_file).expanduser())
        else:
            body = args.body
        return upsert(repo, policy, args.file, args.anchor, args.title, body, args.commit, args.force_revive)

    if args.command == "dream-preview":
        return dream_preview(repo, home, policy, args.days, args.output)

    if args.command == "sync-bundle":
        return sync_bundle(repo, Path(args.out).expanduser())

    parser.error("未知命令")
    return 2


if __name__ == "__main__":
    sys.exit(main())
