#!/usr/bin/env python3
"""公开仓库前的脱敏扫描：凭证正则 + 关键词表，覆盖工作区和全部 git 历史。

扫描范围：
- 工作区：已跟踪文件和未被 .gitignore 忽略的新文件，检查文件路径和内容；
- git 历史（默认开启）：所有引用可达的提交、标签、树路径和每个历史版本的文件内容。

规则来源：
- 凭证正则直接复用 wiki.py 的 SECRET_PATTERNS，与 `wiki.py check` 保持一致；
- 额外检查个人家目录绝对路径；
- 关键词表由 --keywords 或环境变量 SCAN_KEYWORDS_FILE 指定，每行一个，`#` 开头为注释，
  不区分大小写按子串匹配。真实关键词表请放在仓库外，避免关键词本身随仓库公开。

零命中时退出码为 0，有命中时为 1。只读，不改动仓库。
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wiki import SECRET_PATTERNS  # noqa: E402

EXTRA_PATTERNS = (
    (re.compile(r"[A-Za-z]:[\\/]Users[\\/][^\\/\s]+", re.IGNORECASE), "Windows 家目录绝对路径"),
    (re.compile(r"/Users/[A-Za-z0-9._-]+/"), "macOS 家目录绝对路径"),
    (re.compile(r"/home/[a-z0-9._-]+/"), "Linux 家目录绝对路径"),
)
IDENTITY_PREFIXES = (b"author ", b"committer ", b"tagger ")


def load_keywords(paths):
    words = []
    for path in paths:
        for raw in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
            word = raw.strip()
            if word and not word.startswith("#"):
                words.append(word)
    return sorted(set(words), key=str.casefold)


def excerpt(text, start, end, mask):
    left = max(0, start - 20)
    right = min(len(text), end + 20)
    hit = text[start:end]
    if mask and len(hit) > 8:
        hit = hit[:4] + "…" + hit[-2:]
    snippet = text[left:start] + "【" + hit + "】" + text[end:right]
    return snippet.replace("\n", " ⏎ ")


def scan_text(text, where, keywords, hits):
    for pattern, label in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((where, "凭证：" + label, excerpt(text, match.start(), match.end(), True)))
    for pattern, label in EXTRA_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((where, label, excerpt(text, match.start(), match.end(), False)))
    folded = text.casefold()
    for word in keywords:
        key = word.casefold()
        start = folded.find(key)
        while start != -1:
            hits.append((where, "关键词：" + word, excerpt(text, start, start + len(key), False)))
            start = folded.find(key, start + len(key))


def decode(data):
    if b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def git(repo, *args, data=None):
    result = subprocess.run(["git", "-C", str(repo)] + list(args), input=data, capture_output=True)
    if result.returncode != 0:
        raise SystemExit("git %s 失败：%s" % (" ".join(args), result.stderr.decode("utf-8", "replace").strip()))
    return result.stdout


def is_git_repo(repo):
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-dir"], capture_output=True)
    return result.returncode == 0


def worktree_files(repo):
    if is_git_repo(repo):
        out = git(repo, "ls-files", "-z", "-co", "--exclude-standard")
        return [name for name in out.decode("utf-8", "replace").split("\x00") if name]
    names = []
    for path in sorted(repo.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(repo).parts:
            names.append(path.relative_to(repo).as_posix())
    return names


def scan_worktree(repo, keywords, hits):
    names = worktree_files(repo)
    for name in names:
        scan_text(name, "工作区路径 %s" % name, keywords, hits)
        path = repo / name
        if not path.is_file():
            continue
        text = decode(path.read_bytes())
        if text is not None:
            scan_text(text, "工作区 %s" % name, keywords, hits)
    return len(names)


def scan_history(repo, keywords, hits, skip_identity):
    if not is_git_repo(repo) or subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"],
                                               capture_output=True).returncode != 0:
        return 0
    listing = git(repo, "rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines()
    paths = {}
    for line in listing:
        sha, _, path = line.partition(" ")
        paths.setdefault(sha, set())
        if path:
            paths[sha].add(path)
            scan_text(path, "历史路径 %s" % path, keywords, hits)
    if not paths:
        return 0
    batch = git(repo, "cat-file", "--batch", data=("\n".join(paths) + "\n").encode())
    offset = 0
    count = 0
    while offset < len(batch):
        newline = batch.index(b"\n", offset)
        sha, kind, size = batch[offset:newline].decode().split()
        start = newline + 1
        body = batch[start:start + int(size)]
        offset = start + int(size) + 1
        count += 1
        if kind == "tree":
            continue
        if kind in ("commit", "tag") and skip_identity:
            body = b"\n".join(line for line in body.split(b"\n") if not line.startswith(IDENTITY_PREFIXES))
        text = decode(body)
        if text is None:
            continue
        label = ",".join(sorted(paths.get(sha) or [])) or kind
        scan_text(text, "历史 %s %s %s" % (kind, sha[:10], label), keywords, hits)
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description="脱敏扫描：凭证正则 + 关键词表，覆盖工作区和 git 历史")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]), help="要扫描的仓库，默认是本仓库")
    parser.add_argument("--keywords", action="append", default=[], help="关键词表文件，可重复传入")
    parser.add_argument("--no-history", action="store_true", help="只扫描工作区")
    parser.add_argument("--skip-commit-identity", action="store_true",
                        help="不检查提交和标签里的作者、提交者身份行")
    args = parser.parse_args(argv)

    repo = Path(args.repo).expanduser().resolve()
    keyword_files = list(args.keywords)
    env_files = os.environ.get("SCAN_KEYWORDS_FILE")
    if env_files:
        keyword_files.extend(p for p in env_files.split(os.pathsep) if p)
    keywords = load_keywords(keyword_files)

    hits = []
    files = scan_worktree(repo, keywords, hits)
    objects = 0 if args.no_history else scan_history(repo, keywords, hits, args.skip_commit_identity)

    for where, label, snippet in hits:
        print("[%s] %s：%s" % (label, where, snippet))
    print("扫描完成：工作区 %d 个文件，历史 %d 个对象，关键词 %d 个，凭证正则 %d 条，命中 %d 处"
          % (files, objects, len(keywords), len(SECRET_PATTERNS) + len(EXTRA_PATTERNS), len(hits)))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
