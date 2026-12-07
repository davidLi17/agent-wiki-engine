# Command reference

`agent-wiki` manages a separate data repository. Runtime code uses Python 3.10+ and its standard library. The engine checkout contains fictional sample rules; `init` creates a small data-only repository without copying the engine.

## Install

Standard package installation uses `pyproject.toml` and `setuptools.build_meta`:

```sh
python -B -m pip install .
# Editable development install:
python -B -m pip install -e .
```

The network-free launcher installer needs no build backend:

```sh
python -B scripts/install.py
# After package installation:
python -B -m agent_wiki install-bin
agent-wiki install-bin --status --json
```

It writes `~/.local/bin/agent-wiki.cmd` on Windows and `~/.local/bin/agent-wiki` elsewhere. The launcher points at the source package, so edits take effect immediately. Windows uses UTF-8, temporarily selects code page 65001, passes arguments through, restores the code page and returns the Python exit status. Unix uses an executable shell entry. `--bin-dir` overrides the directory. An unmanaged existing launcher requires `--force`. If the directory is missing from PATH, the result explains how to add it. The installer does not change permanent PATH settings.

## Data repository selection

The first configured source wins:

1. `--repo <path>`
2. `AGENT_WIKI_REPO`
3. `~/.config/agent-wiki/config.json`, written by `agent-wiki use <path>` (`XDG_CONFIG_HOME` supported)
4. Current directory, then its parents

A valid data repository has `CORE.md`, `INDEX.md` and `meta/policy.json`. An invalid higher-priority selection is an error; it does not silently fall back. `use` without a path shows the binding. Output paths are relative to `--home` (alias `--target-root`), `AGENT_WIKI_HOME`, or the actual user home, in that order.

```sh
agent-wiki init ./rules
git -C ./rules init
agent-wiki use ./rules
agent-wiki check --json
agent-wiki rule list --json
agent-wiki render --all --home ./preview --json
agent-wiki doctor --home ./preview --json
```

Initialize Git and configure its author before using default automatic commits.

## Commands

| Command | Behavior |
|---|---|
| `rule upsert --file topics/tools.md --anchor tools.cli --title Tools --body 'Read tool help.'` | Update or add one anchor, validate, commit only changed target files, synchronize |
| `rule list` | List active anchors and retired registrations |
| `rule retire --anchor tools.old --replacement tools.new --reason 'Replaced'` | Remove the section, register retirement, validate, commit and synchronize |
| `term list` | List the configured skill's terms and explanations |
| `term upsert --term vague --rule 'Name the actual action.'` | Update the entry in place, update configured declarations, validate, commit and synchronize |
| `render --all` / `render --client codex` | Generate client rules and managed skill directories |
| `check [--staged]` | Validate working data; also validate an exact Git index snapshot when requested |
| `doctor` | Inspect validation, dirty worktree, expected output and recorded ownership |
| `restore --latest` / `restore --backup <directory>` | Verify ownership and fingerprints, restore an explicit adoption backup |
| `dream-preview [--output <file>]` | Read-only capacity and review summary |
| `sync-bundle --out <file>` | Export committed rules as a Git bundle |
| `install-bin [--bin-dir <dir>] [--force] [--status]` | Install or inspect the editable launcher |

`upsert`, `term-list` and `term-upsert` are flat aliases. Rule body input is `--body` or UTF-8 `--body-file`; term explanation input is `--rule` or `--rule-file`. BOM-prefixed input files are accepted. Mutations accept `--message`, `--no-commit` and `--no-render`; `--commit` remains a message alias. Target files with existing edits are rejected before automatic commits. Other staged files remain staged. Failed Git commits leave the updated source available for recovery; a successful commit remains committed if later rendering fails. Error details include completed steps.

Retired anchors and registered `forbidden_phrases` are rejected in active rules and templates. `--force-revive` removes that anchor's retirement record in the same update. Invalid retirement registries stop processing. Both `<!-- allow-four-terms -->` and `<!-- allow-terms -->` exempt a declaration line from term checks.

`scripts/wiki.py` is a thin legacy text wrapper over the same engine. Its `upsert` keeps the old write-only default; `--commit <message>` enables commit and synchronization. Install the package or put `src` on PYTHONPATH when copying that wrapper alone. The wrapper preserves legacy clean commit markers and missing-file regeneration for existing callers; the new command marks dirty sources with `-dirty` and protects recorded deletions.

## Policy: managed skills and terms

```json
{
  "skills": {
    "plain-terms": {
      "source": "skills/plain-terms",
      "targets": [".agents/skills/plain-terms", ".codex/skills/plain-terms"]
    }
  },
  "terms": {
    "skill": "skills/plain-terms/SKILL.md",
    "defaults": [],
    "declarations": [
      {
        "file": "CORE.md",
        "pattern": "^Configured terms:.*$",
        "replacement": "Configured terms: {count} {terms} <!-- allow-terms -->"
      }
    ]
  }
}
```

All paths are relative to the data repository or output root. Skill names are user-defined. The optional term skill uses a flat YAML header with `name` and `description`, and a Markdown `## 按含义处理` section whose items are `- **term**：explanation`. Declarations are optional regex replacements; each must match exactly once. Available replacement fields are `{count}` and `{terms}`. Header strings containing special YAML syntax should use JSON quoting. `terms.defaults` controls checks without a skill; term editing requires `terms.skill`.

Managed skills require `SKILL.md`. All files are copied with relative paths, excluding Git metadata and Python bytecode. Each directory records both an overall hash and per-file fingerprints. Extra local files count as external edits. Targets must be distinct, non-nested and contained within the chosen output root. Symlinks and Windows directory junctions are rejected.

## State, backup and recovery

The engine reads the old `.local/render-state.json` and writes authoritative `.local/states/<home-hash>.json` records. It maintains a legacy state view for old tooling and honors `.local/disabled-clients.json`. Different output roots have separate records. Windows uses a one-byte `msvcrt` lock; Unix uses `fcntl`.

Ordinary synchronization creates **no backup directory**. It verifies all targets first and retains previous content in memory while updating. A caught write failure restores prior content. Abrupt process termination can require rerunning the command; several filesystem writes are not a single filesystem transaction.

Existing unowned or externally edited targets stop synchronization. Review `doctor` first. Explicit `render --all --adopt` backs up overwritten content once under the chosen home's `.agent-wiki-backups/<timestamp>`, including fingerprints and previous state. New targets and unchanged output need no backup. `restore` checks all saved and current fingerprints before replacing any target. Backups and local state belong outside version control.

## Automation output and hints

Interactive terminals default to readable text; redirected output defaults to JSON. Explicit `--json` or `--text` works at every command level; combining them is an error. Help also supports JSON. JSON success and errors go to stdout. Text errors use stderr with message, hint and next command.

```json
{
  "schema_version": "agent-wiki/1",
  "command": "check",
  "status": "ok",
  "ok": true,
  "checked": true
}
```

Errors use `status: "error"`, `ok: false` and `error: {code, message, hint, next_command, details}`. Business fields live at the top level. Doctor may return `status: "partial"`, `ok: true`, `healthy: false`, nonempty `issues` and exit 1; inspect both the result and process status.

| Exit | Codes |
|---|---|
| 0 | Success |
| 2 | `CLI_ARGS_MISSING`, `CLI_PARSE_ERROR`, `CLI_INPUT_ERROR` |
| 3 | `REPO_NOT_FOUND`, `FILE_NOT_FOUND`, `ANCHOR_NOT_FOUND`, `TERM_NOT_FOUND`, `BACKUP_NOT_FOUND`, `CONFIG_MISSING` |
| 4 | `CHECK_FAILED`, `RETIRED_ANCHOR`, `RETIRED_CONTENT`, `TARGET_CONFLICT`, `EXTERNAL_MODIFIED`, `WORKTREE_DIRTY` |
| 1 | `LOCK_TIMEOUT`, `GIT_ERROR`, `RENDER_ERROR`, `RESTORE_ERROR`, `INSTALL_ERROR`, `CLI_INTERNAL_ERROR` |

Spelling candidates use `difflib` with cutoff 0.6. A unique suggestion requires score at least 0.8 and a lead of at least 0.1 over the runner-up, using unrounded scores. Other candidates point to the relevant help. For `--hom=value`, a correction changes only the option name and preserves the entire `=value`. Commands quote for PowerShell on Windows and POSIX shells elsewhere, preserving explicit output flags. Suggestions never execute automatically.

## Verification and privacy

```sh
python -B -m unittest discover -s tests -v
python -B scripts/scan_sensitive.py
python -B scripts/scan_sensitive.py --keywords /path/to/private-keywords.txt
```

Tests keep output and default configuration in temporary homes. The original 38 behavior checks are retained; their subprocess launchers use `-B`, UTF-8 and resolved Windows paths. The scanner covers working files and all reachable Git history, including commit identities by default. It checks Windows, macOS and Linux user paths. External keyword files support user-specific checks without publishing the keywords. `--skip-commit-identity` is an explicit scope change. Review actual matches: technical size-unit words or public project references may match broad private keyword lists. Scanning does not inspect ignored files, unreachable objects or all binary metadata.
