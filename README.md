# agent-wiki

一份规则数据仓，统一生成 Codex、Claude Code、Antigravity 与 DSH 的全局规则，并同步自己维护的技能目录。引擎与个人数据分开管理，Python 3.10+，运行时只使用标准库。

## 安装与开始

```sh
python -B -m pip install .
# 或零网络安装可编辑的命令入口：
python -B scripts/install.py
agent-wiki --help
agent-wiki init ./my-rules
agent-wiki use ./my-rules
agent-wiki check --json
agent-wiki render --all --home ./preview --json
agent-wiki doctor --home ./preview --json
```

启动器默认安装到 `~/.local/bin`；目录不在 PATH 时会给出设置提示。Windows 使用 `.cmd` 并自动处理 UTF-8，macOS/Linux 使用可执行脚本。源码修改立即生效。标准包入口声明在 `pyproject.toml`，可由 pip、uv 或 pipx 安装。

数据仓查找顺序：`--repo` → `AGENT_WIKI_REPO` → `agent-wiki use` 保存的本机配置 → 当前目录向上查找。输出根目录通过 `--home` 指定，默认用户家目录；首次验证建议使用独立预览目录。

## 常用命令

```sh
agent-wiki rule list --json
agent-wiki rule upsert --file topics/tools.md --anchor tools.cli --title Tools --body-file ./body.txt
agent-wiki rule retire --anchor tools.old --replacement tools.new
agent-wiki term list --json
agent-wiki term upsert --term vague --rule-file ./explanation.txt
agent-wiki check --staged --json
agent-wiki render --all --json
agent-wiki doctor --json
agent-wiki restore --latest --json
```

规则与词表写入默认校验、只提交本次目标文件、同步客户端；支持 `--no-commit`、`--no-render` 和 `--message`。初始化的数据仓需先建立 Git 历史并配置作者。词表路径、默认词和关联声明由数据仓的 `meta/policy.json` 配置。

普通同步不生成备份目录。目标外部编辑或尚未登记时停止写入，核对后用显式 `--adopt` 接管，并保存一次可还原备份。技能目录逐文件核对指纹，多余本地文件同样受保护。

终端默认文本，重定向输出默认 JSON（JavaScript Object Notation，程序可读取的结构化文本）。所有命令可显式选择 `--json` / `--text`。失败包含稳定错误码、原因、处理提示与可复制的下一步命令；拼写建议保留 `--key=value` 的完整值。

完整说明：[命令、配置、输出与恢复](docs/cli.md)。

## 数据与源码

| 目录 | 用途 |
|---|---|
| `src/agent_wiki/` | 命令行、引擎、输出、提示、发现和安装 |
| `scripts/wiki.py` | 旧调用的薄兼容包装；默认只写入，显式 `--commit` 才提交与同步 |
| `scripts/install.py` | 无需构建依赖的入口安装 |
| `scripts/scan_sensitive.py` | 工作区和可达历史隐私扫描 |
| `CORE.md`、`INDEX.md`、`topics/`、`projects/`、`adapters/`、`meta/` | 虚构的示例数据，可独立于引擎维护 |
| `tests/` | 隔离临时目录中的原有行为与新增命令测试 |

## 验证

```sh
python -B -m unittest discover -s tests -v
python -B scripts/scan_sensitive.py
python -B scripts/scan_sensitive.py --keywords /path/to/private-keywords.txt
```

精简后的核心测试共 25 项，覆盖 check、upsert、render、CLI、init、脱敏扫描与关键失败保护。Windows 使用已安装的 Python 运行 Git 钩子；macOS/Linux 的安装脚本与文件锁分支需要在对应系统验证。

关键词表放在仓库外。扫描默认包含提交身份，可用 `--skip-commit-identity` 明确调整范围；报告应说明实际扫描范围与误报，不能用忽略选项掩盖尚未核实的命中。许可证：[MIT](LICENSE)。
