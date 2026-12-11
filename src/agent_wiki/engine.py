#!/usr/bin/env python3
"""agent-wiki 工具：校验、渲染多端入口、原位更新、遗忘预览与离线同步。

只依赖 Python 3 标准库。所有路径都可覆盖，便于单测、演示与跨机渲染：

- 规则库根目录：--repo 或 AGENT_WIKI_REPO，默认是本脚本所在的仓库；
- 渲染根目录：--target-root（别名 --home）或 AGENT_WIKI_HOME，默认是用户家目录；
- 各客户端入口落在渲染根目录下的哪个相对路径：meta/policy.json 的 render.targets；
- 单个客户端的入口上限：meta/policy.json 的 render.clients.<客户端名>，未设置时用全局上限。
"""

from contextlib import contextmanager, nullcontext
import datetime as _dt
import fnmatch
import time
from pathlib import PureWindowsPath
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FOUR_TERMS = ("边界", "口径", "契约", "门禁", "原语", "冒烟")
ALLOW_MARK = "<!-- allow-terms -->"

DEFAULT_POLICY = {
    "version": 1,
    "limits": {
        "core": {"lines": 840, "bytes": 98304},
        "index": {"lines": 200, "bytes": 20480},
        "topic": {"lines": 680, "bytes": 65536},
        "project": {"lines": 800, "bytes": 81920},
        "total": {"lines": 8000, "bytes": 819200},
    },
    "checks": {"ignore": [".DS_Store", ".local/**", "_preview_home/**", "__pycache__/**", "**/__pycache__/**", "*.pyc", "*.swap"], "binary_assets": []},
    "review": {"default_days": 90, "items": []},
    "staged": {"max_file_bytes": 1048576},
    "render": {
        "entry_max_lines": 1120,
        "entry_max_bytes": 122880,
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

DEFAULT_REPO = Path.cwd()
LEGACY_MODE = False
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
# Term storage and declarations are configured by the data repository.
TERM_ITEM_RE = re.compile(r'^- \*\*(.+?)\*\*：[ \t]*(.*)$', re.M)


def skill_fields(text):
    """Validate the managed skill's flat YAML strings without extra dependencies.

    Accept plain scalars and JSON-quoted strings (a YAML subset). Fail closed
    on unsupported YAML syntax, so malformed headers never reach disk.
    """
    match = re.match(r'\A---\n(.*?)\n---(?:\n|$)', text, re.S)
    if not match:
        raise ValueError('技能缺少完整 YAML 头部')
    fields = {}
    allowed = {'name', 'description', 'license', 'allowed-tools', 'metadata'}
    for line in match[1].splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        entry = re.fullmatch(r'([a-z-]+):[ \t]+(.+)', line)
        if not entry or entry[1] not in allowed or entry[1] in fields:
            raise ValueError('技能 YAML 字段不支持、重复或格式错误')
        value = entry[2]
        if value.startswith('"'):
            value = json.loads(value)
        elif value.startswith("'"):
            if not re.fullmatch(r"'(?:[^']|'')*'", value):
                raise ValueError('技能 YAML 单引号字符串错误')
            value = value[1:-1].replace("''", "'")
        elif (value[0] in '{}[]&*!|>@`%#-?:' or ': ' in value or ' #' in value
              or value.lower() in ('null', 'true', 'false', '~') or value.isdecimal()):
            raise ValueError('技能 YAML 需要普通字符串或带引号的字符串')
        if not isinstance(value, str) or not value.strip():
            raise ValueError('技能 YAML 字段须为非空字符串')
        fields[entry[1]] = value
    if not fields.get('name') or not fields.get('description'):
        raise ValueError('技能 name 或 description 缺失或错误')
    description = fields['description']
    if len(description) > 1024 or '<' in description or '>' in description:
        raise ValueError('技能 description 长度或字符不符合要求')
    return fields


def term_section(text):
    match = re.search(r'^## 按含义处理\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    if not match:
        raise ValueError('技能缺少按含义处理清单')
    return match


def term_entries(text):
    skill_fields(text)
    section = term_section(text)
    matches = list(TERM_ITEM_RE.finditer(section[1]))
    rows = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(section[1])
        rule = section[1][match.start(2):end].strip()
        term = match[1].strip()
        if not term or not rule or any(row['term'] == term for row in rows):
            raise ValueError('词表条目为空或重复')
        rows.append({'term': term, 'rule': rule})
    if not rows:
        raise ValueError('技能词表为空')
    return rows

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
    options = {'encoding': 'utf-8', 'errors': 'replace'} if text else {}
    return subprocess.run(cmd, capture_output=True, text=text, check=check, env=child_env(), **options)


def git_ok(repo, args):
    return run_git(repo, args).returncode == 0


def head_short_sha(repo):
    result = run_git(repo, ["rev-parse", "--short", "HEAD"])
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip() + ("-dirty" if not LEGACY_MODE and run_git(repo, ["status", "--porcelain"]).stdout.strip() else "")
    return "working-tree-dirty"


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


def check_terms(text, rel, terms=FOUR_TERMS):
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARK in line or '<!-- allow-four-terms -->' in line:
            continue
        for term in terms:
            if term in line:
                errors.append("%s:%d 含禁用词「%s」；确需说明规则本身时在该行加 %s" % (rel, number, term, ALLOW_MARK))
        if "拆" in line or re.search(r"不是.{0,100}而是|而不是|不只是.{0,100}更是|not\s*\.\.\.\s*but", line, re.I):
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
    terms = tuple(policy.get('terms', {}).get('defaults', FOUR_TERMS))
    term_skill = policy.get('terms', {}).get('skill')
    skill = output_path(repo, term_skill) if term_skill else None
    if skill and (skill.exists() or term_skill in overlay):
        try:
            terms = tuple(row['term'] for row in term_entries(
                overlay[term_skill] if term_skill in overlay else read_text(skill)))
        except ValueError as exc:
            errors.append('%s 校验失败：%s' % (term_skill, exc))
    retired = parse_retired(overlay['meta/retired.json']) if 'meta/retired.json' in overlay else load_retired(repo)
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
        errors.extend(check_terms(text, rel, terms))
        for anchor, info in retired.items():
            if anchor in dict(anchors_in(text)) or any(phrase in text for phrase in info.get('forbidden_phrases', [])):
                errors.append('退役规则回流：%s -> %s' % (rel, anchor))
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

    for rel, path in source_files(repo, policy):
        if is_link(path):
            errors.append('源文件不得是链接：%s' % rel)
            continue
        if binary_asset(rel, policy):
            continue
        raw = overlay[rel].encode('utf-8') if rel in overlay else path.read_bytes()
        if len(raw) > int(policy.get('staged', {}).get('max_file_bytes', 1048576)):
            errors.append('文件超过体积上限：%s' % rel)
        try:
            text = overlay.get(rel, raw.decode('utf-8'))
        except UnicodeDecodeError:
            errors.append('未登记的二进制或非 UTF-8 文件：%s' % rel)
            continue
        if b'\x00' in raw:
            errors.append('未登记的二进制文件：%s' % rel)
        errors.extend(check_secrets(text, rel))
        if rel.startswith('adapters/') and rel.endswith('.tmpl'):
            errors.extend(check_terms(text, rel, terms))
        if kind_for(rel) or (rel.startswith('adapters/') and rel.endswith('.tmpl')):
            for anchor, info in retired.items():
                if anchor in dict(anchors_in(text)) or any(phrase in text for phrase in info.get('forbidden_phrases', [])):
                    errors.append('退役规则回流：%s -> %s' % (rel, anchor))
    for required in ('CORE.md', 'INDEX.md'):
        if not (repo / required).is_file():
            errors.append('缺少必需正文：%s' % required)
    for client in render_targets(policy):
        if not (repo / 'adapters' / (client + '.tmpl')).is_file():
            errors.append('缺少客户端模板：%s' % client)
    for name, item in policy.get('skills', {}).items():
        source = output_path(repo, item['source'])
        if 'SKILL.md' not in tree_files(source, exclude=True):
            errors.append('技能入口缺失：%s' % name)
        for rel in item['targets']:
            output_path(repo, rel)
    if staged:
        errors.extend(staged_errors(repo, policy))
    return list(dict.fromkeys(errors))


def staged_errors(repo, policy):
    result = run_git(repo, ['ls-files', '-s', '-z'], text=False)
    if result.returncode:
        return ['无法读取暂存区']
    errors = []
    temp_root = repo / '.local/staged-check'
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp_root) as temp:
        snapshot = Path(temp)
        for entry in result.stdout.decode('utf-8').split('\0'):
            if not entry:
                continue
            metadata, name = entry.split('\t', 1)
            mode, obj, stage = metadata.split()
            if stage != '0' or mode in ('120000', '160000'):
                errors.append('暂存区含冲突、链接或子模块：%s' % name)
                continue
            if name.startswith(('.local/', '_preview_home/')) or name.endswith(('.bak', '.jsonl')):
                errors.append('暂存区含本地状态、预览或历史流水：%s' % name)
                continue
            blob = run_git(repo, ['cat-file', 'blob', obj], text=False)
            if blob.returncode:
                errors.append('无法读取暂存对象：%s' % name)
                continue
            target = output_path(snapshot, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob.stdout)
        staged_policy = load_policy(snapshot)
        errors.extend(validate(snapshot, staged_policy))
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
    base = Path(home).resolve()
    raw = str(rel).replace('\\', '/')
    candidate = Path(raw)
    if (not raw or raw.startswith(('~', '/')) or candidate.is_absolute()
            or PureWindowsPath(raw).drive or '..' in candidate.parts):
        raise SystemExit('目标必须是根目录下的相对路径：%s' % rel)
    target = base / candidate
    if target == base or not target.resolve().is_relative_to(base):
        raise SystemExit('目标超出指定根目录：%s' % target)
    for path in [target, *target.parents]:
        if path == base:
            break
        if is_link(path):
            raise SystemExit('拒绝写入目录链接或软链：%s' % path)
    return target


def entry_limits(policy, client):
    """返回某个客户端入口的 (行数上限, 字节上限)：render.clients.<客户端名> 优先，其次是全局值。"""
    render_policy = policy.get("render", {})
    client_policy = (render_policy.get("clients") or {}).get(client) or {}
    lines = client_policy.get("entry_max_lines", render_policy.get("entry_max_lines", 104))
    size = client_policy.get("entry_max_bytes", render_policy.get("entry_max_bytes", 6144))
    return int(lines), int(size)



def is_link(path):
    return path.is_symlink() or (path.exists() and bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400))


@contextmanager
def file_lock(path, timeout=30):
    """One-byte Windows lock or POSIX flock, released even on failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+b') as handle:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b'\0')
            handle.flush()
        deadline = time.monotonic() + timeout
        if os.name == 'nt':
            import msvcrt
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise SystemExit('等待文件锁超时：%s' % path)
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise SystemExit('等待文件锁超时：%s' % path)
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def mutation_lock(repo):
    if os.environ.get('AGENT_WIKI_LOCK_HELD') == '1':
        yield
        return
    with file_lock(repo / '.local/lock/wiki.lock'):
        yield


def ignored(rel, policy):
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in policy.get('checks', {}).get('ignore', []))


def source_files(repo, policy):
    # Do not traverse ignored local state, preview data or Git internals.
    for folder, dirs, names in os.walk(repo):
        parent = Path(folder)
        dirs[:] = [d for d in dirs if d != '.git' and not ignored((parent / d).relative_to(repo).as_posix() + '/', policy)
                   and not is_link(parent / d)]
        for name in names:
            path = parent / name
            rel = path.relative_to(repo).as_posix()
            if not ignored(rel, policy):
                yield rel, path


def binary_asset(rel, policy):
    # Explicit registrations only; text files and credentials are still scanned.
    return rel in policy.get('checks', {}).get('binary_assets', [])


def tree_files(root, exclude=False):
    if not root.is_dir() or is_link(root):
        raise SystemExit('技能源须为普通目录：%s' % root)
    out = {}
    for folder, dirs, names in os.walk(root):
        base = Path(folder)
        if exclude:
            dirs[:] = [d for d in dirs if d not in ('.git', '__pycache__')]
        for name in dirs + names:
            if is_link(base / name):
                raise SystemExit('技能目录含链接，拒绝同步：%s' % (base / name))
        for name in names:
            if exclude and name.endswith(('.pyc', '.pyo')):
                continue
            path = base / name
            out[path.relative_to(root).as_posix()] = file_sha256(path)
    return dict(sorted(out.items()))


def tree_digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def fingerprint(path):
    if is_link(path):
        raise SystemExit('拒绝接管链接：%s' % path)
    if not path.exists():
        return None
    if path.is_file():
        return {'kind': 'file', 'sha256': file_sha256(path)}
    files = tree_files(path)
    return {'kind': 'directory', 'sha256': tree_digest(files), 'files': files}


def state_file(repo, home):
    key = hashlib.sha256(os.path.normcase(str(home.resolve())).encode('utf-8')).hexdigest()[:24]
    return repo / '.local/states' / (key + '.json')


def load_state(repo, home):
    path = state_file(repo, home)
    if not path.exists():
        return legacy_state(repo, home)
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if value['version'] != 2 or value['home'] != str(home.resolve()) or not isinstance(value['targets'], dict):
            raise ValueError('invalid state schema or home')
        return value
    except (ValueError, KeyError) as exc:
        raise SystemExit('状态文件损坏，停止写入：%s (%s)' % (path, exc))


def build_plan(repo, home, policy, client, overlay=None):
    overlay = overlay or {}
    errors = validate(repo, policy, overlay=overlay)
    if errors:
        raise SystemExit('渲染前检查失败：\n- ' + '\n- '.join(errors))
    targets = render_targets(policy)
    clients = list(targets) if client == 'all' else [client]
    if any(name not in targets for name in clients):
        raise SystemExit('未知客户端：%s' % client)
    disabled_path = repo / '.local/disabled-clients.json'
    disabled = set(json.loads(disabled_path.read_text(encoding='utf-8'))) if disabled_path.exists() else set()
    clients = [name for name in clients if name not in disabled]
    sha = head_short_sha(repo)
    values = template_values(repo, sha, overlay.get('CORE.md', read_text(repo / 'CORE.md')),
                             overlay.get('INDEX.md', read_text(repo / 'INDEX.md')))
    term_skill = policy.get('terms', {}).get('skill')
    skill = overlay.get(term_skill, read_text(repo / term_skill)) if term_skill and (repo / term_skill).exists() else None
    terms = tuple(row['term'] for row in term_entries(skill)) if skill else tuple(policy.get('terms', {}).get('defaults', FOUR_TERMS))
    plan = []
    for name in clients:
        text = apply_template(read_text(repo / 'adapters' / (name + '.tmpl')), values)
        errors = check_terms(text, name, terms) + check_secrets(text, name)
        lines, size = entry_limits(policy, name)
        if count_lines(text) > lines:
            errors.append('%s 入口 %d 行超过上限 %d' % (name, count_lines(text), lines))
        if byte_len(text) > size:
            errors.append('%s 入口体积 %d 字节超过上限 %d' % (name, byte_len(text), size))
        if '{{' in text:
            errors.append('%s 模板含未替换占位符' % name)
        if errors:
            raise SystemExit('\n'.join(errors))
        data = text.encode('utf-8')
        plan.append({'name': name, 'rel': str(targets[name]).replace('\\', '/'), 'kind': 'file', 'data': data,
                     'expected': {'kind': 'file', 'sha256': hashlib.sha256(data).hexdigest()}})
    # A selected client renders its configured shared skill copies; --all includes .agents.
    for name, entry in policy.get('skills', {}).items():
        source = output_path(repo, entry['source'])
        files = tree_files(source, exclude=True)
        if 'SKILL.md' not in files:
            raise SystemExit('技能缺少 SKILL.md：%s' % name)
        for rel in entry['targets']:
            if any(str(rel).startswith(str(targets[c]).replace('\\', '/').split('/')[0] + '/') for c in disabled if c in targets):
                continue
            if client != 'all' and not any(str(rel).startswith(str(targets[c]).replace('\\', '/').split('/')[0] + '/') for c in clients):
                continue
            plan.append({'name': name, 'rel': rel, 'kind': 'directory', 'source': source,
                         'expected': {'kind': 'directory', 'sha256': tree_digest(files), 'files': files}})
    paths = []
    for item in plan:
        item['path'] = output_path(home, item['rel'])
        if any(item['path'] == p or item['path'].is_relative_to(p) or p.is_relative_to(item['path']) for p in paths):
            raise SystemExit('输出目标重复或嵌套：%s' % item['path'])
        paths.append(item['path'])
    return sha, plan


def safe_remove(home, rel):
    path = output_path(home, rel)
    if path.is_dir():
        # Inspect recursively before deleting: never follow a nested junction.
        tree_files(path)
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def install_item(home, item):
    target = output_path(home, item['rel'])
    target.parent.mkdir(parents=True, exist_ok=True)
    if item['kind'] == 'file':
        if target.is_dir():
            safe_remove(home, item['rel'])
        fd, temp = tempfile.mkstemp(prefix='.wiki-', suffix='.swap', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(item['data'])
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    else:
        safe_remove(home, item['rel'])
        shutil.copytree(item['source'], target, ignore=shutil.ignore_patterns('.git', '__pycache__', '*.pyc', '*.pyo'))


def backup_changes(repo, home, changed, state):
    stamp = _dt.datetime.now().astimezone().strftime('%Y%m%d-%H%M%S-%f')
    folder = output_path(home, '.agent-wiki-backups/' + stamp)
    folder.mkdir(parents=True)
    records = []
    for item in changed:
        old = item['before']
        if old is not None:
            dest = output_path(folder / 'files', item['rel'])
            dest.parent.mkdir(parents=True, exist_ok=True)
            if old['kind'] == 'directory':
                shutil.copytree(item['path'], dest)
            else:
                shutil.copy2(item['path'], dest)
            if fingerprint(dest) != old:
                raise SystemExit('备份校验失败：%s' % dest)
        records.append({'rel': item['rel'], 'before': old, 'after': item['expected']})
    manifest = {'version': 1, 'home': str(home.resolve()), 'repo': str(repo.resolve()),
                'status': 'prepared', 'items': records, 'previous_state': state}
    atomic_write(folder / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return folder, manifest


def restore_files(home, folder, manifest):
    for record in reversed(manifest['items']):
        safe_remove(home, record['rel'])
        if record['before'] is not None:
            source = output_path(folder / 'files', record['rel'])
            target = output_path(home, record['rel'])
            target.parent.mkdir(parents=True, exist_ok=True)
            if record['before']['kind'] == 'directory':
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        if fingerprint(output_path(home, record['rel'])) != record['before']:
            raise SystemExit('还原后指纹不匹配：%s' % record['rel'])


def render(repo, home, policy, client='all', quiet=False, adopt_existing=False, _lock_held=False):
    with nullcontext() if _lock_held else mutation_lock(repo):
        sha, plan = build_plan(repo, home, policy, client)
        state = load_state(repo, home)
        changed = []
        for item in plan:
            current = fingerprint(item['path'])
            item['before'] = current
            recorded = state['targets'].get(item['rel'])
            drifted = recorded is not None and current != recorded['fingerprint'] and not (LEGACY_MODE and current is None)
            foreign = recorded is None and current is not None and current != item['expected']
            if (drifted or foreign) and not adopt_existing:
                raise SystemExit('目标存在外部改动（被其他进程修改）或尚未接管，请先核对，再显式加 --adopt（别名 --adopt-existing）：%s' % item['path'])
            if current != item['expected']:
                changed.append(item)
        folder = manifest = None
        previous = {}
        if changed and adopt_existing and any(item['before'] is not None for item in changed):
            folder, manifest = backup_changes(repo, home, changed, state)
        elif changed:
            # Ordinary updates keep rollback data in memory; no backup directory.
            for item in changed:
                path = item['path']
                old = item['before']
                files = None if old is None else (
                    {'': path.read_bytes()} if old['kind'] == 'file' else
                    {rel: (path / rel).read_bytes() for rel in old['files']})
                previous[item['rel']] = (old, files)
        for item in plan:
            if fingerprint(item['path']) != item['before']:
                raise SystemExit('准备期间目标发生变化，停止写入：%s' % item['path'])
        new_state = json.loads(json.dumps(state))
        state_paths = (state_file(repo, home), repo / '.local/render-state.json')
        original_states = {path: path.read_bytes() if path.exists() else None for path in state_paths}
        try:
            for item in changed:
                install_item(home, item)
            for item in plan:
                if fingerprint(item['path']) != item['expected']:
                    raise OSError('生成后指纹校验失败：%s' % item['path'])
                new_state['targets'][item['rel']] = {'name': item['name'], 'path': str(item['path']), 'fingerprint': item['expected']}
            new_state['source_sha'] = sha
            if folder:
                new_state['last_backup'] = str(folder)
                manifest['status'] = 'applied'
                atomic_write(folder / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
            new_state['clients'] = {item['name']: {'path': str(item['path']), 'sha256': item['expected']['sha256']} for item in plan if item['kind'] == 'file'}
            if new_state != state:
                atomic_write(state_file(repo, home), json.dumps(new_state, ensure_ascii=False, indent=2) + '\n')
                write_legacy_state(repo, new_state)
        except BaseException:
            if folder:
                restore_files(home, folder, manifest)
                atomic_write(state_file(repo, home), json.dumps(state, ensure_ascii=False, indent=2) + '\n')
                manifest['status'] = 'rolled-back'
                atomic_write(folder / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
            else:
                for rel, (old, files) in reversed(list(previous.items())):
                    safe_remove(home, rel)
                    if old is not None:
                        target = output_path(home, rel)
                        if old['kind'] == 'directory':
                            target.mkdir(parents=True, exist_ok=True)
                        for name, data in files.items():
                            path = output_path(target, name) if name else target
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_bytes(data)
                    if fingerprint(output_path(home, rel)) != old:
                        raise OSError('恢复校验失败：%s' % rel)
            for path, data in original_states.items():
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, data.decode('utf-8'))
            raise
        if not quiet:
            for item in plan:
                print('%s %s -> %s' % ('rendered' if item in changed else 'unchanged', item['name'], item['path']))
            if folder:
                print('backup: %s' % folder)
            print('state: %s' % state_file(repo, home))
        return new_state


def restore_backup(repo, home, backup):
    with mutation_lock(repo):
        root = output_path(home, '.agent-wiki-backups')
        folder = Path(backup).expanduser().resolve()
        if not folder.is_relative_to(root.resolve()) or folder == root:
            raise SystemExit('备份必须位于指定 home 的备份目录内')
        folder = output_path(home, folder.relative_to(home.resolve()))
        manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
        if manifest.get('home') != str(home.resolve()) or manifest.get('repo') != str(repo.resolve()):
            raise SystemExit('备份所属 home 或总仓不匹配')
        if manifest.get('status') not in ('applied', 'prepared'):
            raise SystemExit('备份已还原或状态不适用')
        # Check all source backups and current files before restoring any target.
        for record in manifest['items']:
            current = fingerprint(output_path(home, record['rel']))
            if current not in (record['before'], record['after']):
                raise SystemExit('接管后目标又有改动，请先处理：%s' % record['rel'])
            if record['before'] is not None and fingerprint(output_path(folder / 'files', record['rel'])) != record['before']:
                raise SystemExit('备份内容指纹不匹配：%s' % record['rel'])
        restore_files(home, folder, manifest)
        atomic_write(state_file(repo, home), json.dumps(manifest['previous_state'], ensure_ascii=False, indent=2) + '\n')
        manifest['status'] = 'restored'
        atomic_write(folder / 'manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
        print('restored: %s' % folder)
        return 0



def parse_retired(text):
    try:
        data = json.loads(text)
        items = data['retired']
        if isinstance(items, list):
            if not all(isinstance(v, dict) and isinstance(v.get('anchor'), str) for v in items):
                raise ValueError('invalid retired entries')
            if len({v['anchor'] for v in items}) != len(items):
                raise ValueError('duplicate retired anchor')
            items = {v['anchor']: v for v in items}
        if not isinstance(items, dict) or not all(
            isinstance(k, str) and isinstance(v, dict) and
            isinstance(v.get('replacement'), str) and v['replacement'] and
            isinstance(v.get('forbidden_phrases', []), list) and
            all(isinstance(p, str) and p for p in v.get('forbidden_phrases', []))
            for k, v in items.items()
        ):
            raise ValueError('invalid retired registry schema')
        return items
    except (ValueError, KeyError, TypeError) as exc:
        raise SystemExit('退役登记读取失败，停止操作：%s' % exc)


def load_retired(repo):
    path = repo / 'meta/retired.json'
    return parse_retired(path.read_text(encoding='utf-8')) if path.exists() else {}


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


def apply_updates(repo, policy, updates, home, message, no_commit, no_render):
    """Caller holds the lock across validation, write, commit and render."""
    changed = {rel: text for rel, text in updates.items()
               if not output_path(repo, rel).exists() or read_text(output_path(repo, rel)) != text}
    errors = validate(repo, policy, overlay=updates)
    if errors:
        raise SystemExit('写入被拒绝：\n- ' + '\n- '.join(errors))
    if not no_render:
        # Check generated entry capacities against proposed text before any write.
        _, proposed = build_plan(repo, home, policy, 'all', overlay=updates)
        state = load_state(repo, home)
        for item in proposed:
            current = fingerprint(item['path'])
            recorded = state['targets'].get(item['rel'])
            if recorded and current != recorded['fingerprint']:
                if not (LEGACY_MODE and current is None):
                    raise SystemExit('目标存在外部改动，请先核对再同步：%s' % item['path'])
            elif not recorded and current is not None and current != item['expected']:
                raise SystemExit('目标尚未接管且存在外部改动，请先核对：%s' % item['path'])
    if changed and not no_commit:
        status = run_git(repo, ['status', '--porcelain', '-z', '--untracked-files=all', '--', *changed])
        if status.returncode or status.stdout:
            raise SystemExit('目标文件已有未提交改动或 Git 不可用，请先处理这些文件：%s' % '、'.join(changed))
    original = {rel: output_path(repo, rel).read_bytes() if output_path(repo, rel).exists() else None
                for rel in changed}
    try:
        for rel, text in changed.items():
            atomic_write(output_path(repo, rel), text)
    except BaseException:
        for rel, data in original.items():
            target = output_path(repo, rel)
            if data is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(data)
        raise
    if changed:
        print('updated: %s' % '、'.join(changed))
    else:
        print('unchanged')
    if changed and not no_commit:
        added = run_git(repo, ['add', '--', *changed])
        if added.returncode:
            raise SystemExit('git add 失败：%s' % added.stderr.strip())
        env = child_env()
        env['AGENT_WIKI_LOCK_HELD'] = '1'
        # --only excludes unrelated staged changes and preserves their index state.
        committed = subprocess.run(['git', '-C', str(repo), 'commit', '--only', '-m', message, '--', *changed],
                                   capture_output=True, text=True, encoding='utf-8', errors='replace', env=env)
        if committed.returncode:
            raise SystemExit('git commit 失败，已保留本次文件供处理；修复后提交并重新运行同步：%s' %
                             (committed.stderr.strip() or committed.stdout.strip()))
        print('committed: %s' % head_short_sha(repo))
    if not no_render:
        render(repo, home, policy, _lock_held=True)
    return 0


def upsert(repo, policy, rel, anchor, title, body, commit=None, force_revive=False,
           *, home=None, no_commit=False, no_render=False):
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", anchor):
        raise SystemExit("锚点只允许字母、数字、点、下划线、短横线，且以字母或数字开头：%s" % anchor)
    if kind_for(rel) is None:
        raise SystemExit("不支持的文件路径：%s（仅 CORE.md、INDEX.md、topics/**.md、projects/**.md）" % rel)
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise SystemExit("文件路径必须位于仓库内：%s" % rel)

    with mutation_lock(repo):
        retired = load_retired(repo)
        if anchor in retired and not force_revive:
            replacement = retired[anchor].get("replacement") or retired[anchor].get("replaced_by") or "未记录"
            raise SystemExit("锚点 %s 已标记退役，替代条目：%s；确需恢复请加 --force-revive" % (anchor, replacement))

        target = output_path(repo, rel)
        current = read_text(target) if target.exists() else ""
        updated = replace_section(current, anchor, title, body)
        updates = {rel: updated}
        if anchor in retired and force_revive:
            del retired[anchor]
            updates['meta/retired.json'] = json.dumps({'version': 1, 'retired': retired}, ensure_ascii=False, indent=2) + '\n'
        print('upserted %s#%s' % (rel, anchor))
        return apply_updates(repo, policy, updates, Path(home) if home else Path.home(),
                             commit or '更新长期规则：%s · %s' % (anchor, title), no_commit, no_render)


def term_upsert(repo, policy, term, rule, home, message=None, no_commit=False, no_render=False):
    term = term.strip()
    if not term or re.search(r'[\r\n*：、<>\x00-\x1f]', term):
        raise SystemExit('词语须为非空单行文本，不能含清单分隔符或格式标记')
    rule = rule.strip()
    prefix = re.compile(r'^-\s*\*\*' + re.escape(term) + r'\*\*\s*[：:]\s*')
    while prefix.match(rule):
        rule = prefix.sub('', rule, count=1).strip()
    if not rule or '\x00' in rule or re.search(r'^#{1,2}\s|^- \*\*.+?\*\*：', rule, re.M):
        raise SystemExit('替换说明须为非空正文，不能注入其他词条或章节')
    config = policy.get('terms', {})
    term_skill = config.get('skill')
    if not term_skill:
        raise SystemExit('CONFIG_MISSING: configure terms.skill in meta/policy.json')
    with mutation_lock(repo):
        target = output_path(repo, term_skill)
        text = target.read_text(encoding='utf-8')
        try:
            rows = term_entries(text)
            section = term_section(text)
            matches = list(TERM_ITEM_RE.finditer(section[1]))
            found = next((i for i, row in enumerate(rows) if row['term'] == term), None)
            block = '- **%s**：%s' % (term, rule)
            if found is None:
                content = section[1].rstrip() + '\n' + block + '\n\n'
            else:
                start = matches[found].start()
                end = matches[found + 1].start() if found + 1 < len(matches) else len(section[1])
                content = section[1][:start] + block + ('\n\n' if found + 1 == len(matches) else '\n') + section[1][end:]
            updated = text[:section.start(1)] + content + text[section.end(1):]
            terms = [row['term'] for row in term_entries(updated)]
            updates = {term_skill: updated}
            for declaration in config.get('declarations', []):
                rel = declaration['file']
                source = updates.get(rel, read_text(output_path(repo, rel)))
                replacement = declaration['replacement'].format(
                    terms='、'.join(terms), count=len(terms))
                source, count = re.subn(declaration['pattern'], lambda m: replacement,
                                        source, flags=re.M)
                if count != 1:
                    raise ValueError('declaration must match exactly once: %s' % rel)
                updates[rel] = source
            term_entries(updates[term_skill])
        except ValueError as exc:
            raise SystemExit('词表写入被拒绝：%s' % exc)
        return apply_updates(repo, policy, updates, home,
                             message or '更新个人禁用词：%s' % term, no_commit, no_render)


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
    lines.append("- %s" % '会话状态由各客户端自己的诊断命令提供。')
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



def child_env():
    return dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')


def legacy_state(repo, home):
    state = {'version': 2, 'home': str(home.resolve()), 'targets': {}}
    path = repo / '.local/render-state.json'
    if not path.exists():
        return state
    try:
        old = json.loads(path.read_text(encoding='utf-8'))
        records = dict(old.get('clients', {}))
        records.update(old.get('targets', {}))
        for key, record in records.items():
            target = Path(record['path'])
            if target.is_absolute() and target.is_relative_to(home.resolve()):
                rel = target.relative_to(home.resolve()).as_posix()
                state['targets'][rel] = {'path': str(target), 'name': record.get('client', key),
                                         'fingerprint': {'kind': 'file', 'sha256': record['sha256']}}
        if 'source_sha' in old:
            state['source_sha'] = old['source_sha']
        return state
    except (ValueError, KeyError, TypeError) as exc:
        raise SystemExit('状态文件损坏，停止写入：%s' % exc)


def write_legacy_state(repo, state):
    # Compatibility view only. Scoped v2 records remain the authority for mutations.
    view = {'version': 1, 'source_sha': state['source_sha'], 'clients': state['clients'], 'targets': {}}
    for rel, record in state['targets'].items():
        if record['fingerprint']['kind'] == 'file':
            view['targets'][record['path']] = {'path': record['path'], 'client': record['name'],
                                              'sha256': record['fingerprint']['sha256']}
    atomic_write(repo / '.local/render-state.json', json.dumps(view, ensure_ascii=False, indent=2) + '\n')
