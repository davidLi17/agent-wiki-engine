# agent-wiki-engine

一份规则源正文，渲染成多个 AI 编程客户端各自的常驻规则入口。目前内置 Codex、Claude Code、Antigravity、DSH 四端模板，只依赖 Python 3 标准库。

仓库里的 `CORE.md`、`INDEX.md`、`topics/`、`projects/` 是一套虚构的「独立开发者 Agent 规则库」，用来演示各项机制；接入自己的客户端时换成你的规则即可。

## 它解决什么问题

同时用几个 Agent 客户端，每个客户端都有自己的规则文件：Codex 读 `~/.codex/AGENTS.md`，Claude Code 读 `~/.claude/CLAUDE.md`，Antigravity 读 `~/.gemini/config/rules/` 下的规则，DSH（[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)，DeepSeek 开源的 Agent 框架，命令行叫 `dsh`）读 `~/.dsh/AGENTS.md`。用上几个月，通常会遇到三件事：

1. **互相矛盾**：在 Claude Code 里纠正过的习惯，Codex 还按旧规则做；几份文件各改各的，没人知道哪份是最新的。
2. **越写越长**：每次「记住这条」都往文件末尾追加，常驻入口膨胀到几百行，每轮对话都要背着它，真正重要的规则反而被淹没。
3. **旧规则回流**：删掉的规则又被某个客户端的私有记忆、或一次顺手的复制粘贴带回来。

agent-wiki-engine 的做法：规则只在一个 git 仓库里维护一份，按锚点原位更新；常驻入口只放核心规则和路由表，专题细则留在原处按需读取；四端入口全部由模板生成，并用指纹防止覆盖别人改过的文件。

## 实际效果

以下数字来自作者把自己三个客户端的规则迁移到本工具时的实施报告（报告含私人内容，留在作者本机，未随仓库公开）：

| 指标 | 迁移前 | 迁移后 |
|---|---|---|
| Codex 常驻入口行数 | 711 行 | 56 行（-92.1%） |
| Codex 常驻入口体积 | 53,531 字节 | 4,439 字节（-91.7%） |
| 迁移覆盖 | 621 个原文件先做快照，逐一登记承接位置 | — |
| 还原演练 | 在隔离沙箱里还原 823 项文件和目录，全部校验通过 | — |

迁移用的快照与还原脚本是一次性工具，没有收进本仓库；本仓库只包含日常使用的引擎。

## 设计全景

![agent-wiki-engine：一份规则，四端同步](docs/overview.png)

**整体**：规则只在一个 git 仓库里维护一份，`wiki.py` 负责校验、渲染和原位更新，四个客户端的常驻入口都由它自动生成。

![一次「记住这条」是怎么走完的](docs/write-and-render.png)

**展开**：一条新规则按锚点写进源正文，提交前跑 `check`，不通过就拒绝提交；提交后渲染四端入口，任一入口超出上限或指纹对不上，整次放弃并保留现场，全部通过才原子写入。客户端平时只读常驻入口，命中路由表时再去读对应的专题页。

![四条保证，换来更薄的常驻入口](docs/guarantees.png)

**收束**：这四条保证让常驻入口可以放心地只留核心规则和路由表，专题细则按需读取。

<details>
<summary>文字版流程图（Mermaid）</summary>

```mermaid
flowchart TB
    subgraph S["单一源正文（git 仓库）"]
        B["CORE.md 常驻规则 + INDEX.md 路由表"]
        T["topics/ 与 projects/ 按需读取的专题页"]
    end
    A["你或 Agent：记住这条"] -->|"wiki.py upsert 按锚点原位更新"| B
    R["meta/retired.json 退役登记"] -.->|"退役锚点拒绝写入"| B
    P["meta/policy.json 容量上限与渲染目标"] -.-> B
    B -->|"git commit"| H1{{"pre-commit：check --staged"}}
    H1 -.->|"不通过"| X["拒绝提交"]
    H1 -->|"通过"| H2{{"post-commit：render --all"}}
    H2 --> M["adapters/*.tmpl 填入 CORE、INDEX、提交号"]
    M --> L{"入口上限：全局值，或 render.clients 按客户端单独设"}
    L -.->|"任一入口超限"| K
    L -->|"全部在上限内"| F{"指纹比对 .local/render-state.json"}
    F -.->|"入口被外部改过"| K["整体放弃，保留现场"]
    F -->|"指纹一致或首次写入"| W["原子写入四端入口"]
    W --> C1["~/.codex/AGENTS.md"]
    W --> C2["~/.claude/CLAUDE.md"]
    W --> C3["~/.gemini/config/rules/agent-wiki-core.md"]
    W --> C4["~/.dsh/AGENTS.md（多一段 DSH 工具提示）"]
    C1 -.->|"命中路由时读取"| T
    C2 -.-> T
    C3 -.-> T
    C4 -.-> T
```

</details>

## 三条命令跑通演示

先克隆仓库并进入目录（需要 Python 3.8+ 和 git）：

```bash
git clone https://github.com/davidLi17/agent-wiki-engine.git && cd agent-wiki-engine
```

然后依次运行：

```bash
# 1. 校验示例正文：容量、凭证、锚点、路由全部检查一遍
python3 scripts/wiki.py check

# 2. 渲染四端入口到临时目录，你的真实家目录不受影响
export DEMO="$(mktemp -d)" && python3 scripts/wiki.py --target-root "$DEMO" render --all

# 3. 模拟有人手改了入口，再渲染一次：工具拒绝覆盖，四个入口都保持原样
echo "- 手工追加的一行" >> "$DEMO/.claude/CLAUDE.md" && python3 scripts/wiki.py --target-root "$DEMO" render --all
```

预期输出：

```text
check ok
rendered codex -> $DEMO/.codex/AGENTS.md
rendered claude -> $DEMO/.claude/CLAUDE.md
rendered agy -> $DEMO/.gemini/config/rules/agent-wiki-core.md
rendered dsh -> $DEMO/.dsh/AGENTS.md
客户端入口被其他进程修改，请先核对：$DEMO/.claude/CLAUDE.md
```

想继续体验，可以试试这两条：

```bash
# 退役规则防回流：frontend.redux-default 已登记退役，upsert 会拒绝并提示替代条目
python3 scripts/wiki.py upsert --file topics/web-frontend.md --anchor frontend.redux-default \
  --title "全局状态默认用 Redux" --body "- 新项目默认接入 Redux Toolkit。"

# 只读体检：各文件容量占用率、哪些条目超过复核周期
python3 scripts/wiki.py --target-root "$DEMO" dream-preview
```

渲染记录写在仓库内的 `.local/render-state.json`，该目录已被 `.gitignore` 忽略。

## 设计说明

### 1. 单一源正文，常驻入口只放核心和路由

| 文件 | 作用 | 是否进入常驻入口 |
|---|---|---|
| `CORE.md` | 每轮对话都要遵守的核心规则 | 是 |
| `INDEX.md` | 路由表：什么场景读哪一页 | 是 |
| `topics/*.md` | 通用专题，例如前端、发布、写作 | 否，命中路由时读取 |
| `projects/**/*.md` | 某个项目专属的规则 | 否，命中路由时读取 |

常驻入口由 CORE、INDEX 和模板里的少量固定文字组成，专题细则留在原文件里，Agent 按路由表一次跳转去读。入口能从几百行降到几十行，靠的就是这一点。

### 2. 按锚点 upsert，同一主题永远只有一份

每条规则是一个以 `### <锚点> · <标题>` 开头的段落，例如 `### ops.deploy · 部署`。

```bash
python3 scripts/wiki.py upsert --file topics/ship-and-ops.md --anchor ops.deploy \
  --title "部署" --body-file /tmp/new-deploy-rule.md --commit "remember(ops): 更新部署规则"
```

- 找到同名锚点就原位替换这一段，标题行也换成本次的 `--title`；找不到才追加到文件末尾，所以同一主题不会出现两条。只改标题、正文不变，也算一次更新。
- 写入前先在内存里拿「改后的全库」跑一遍 check，任何一项不通过就拒绝写入，磁盘文件保持原样。
- 加 `--commit` 时要求工作区干净，写入后只提交这一个文件，提交会触发 hook 自动渲染。
- 锚点只允许字母、数字、点、下划线和短横线，并且全库唯一。

### 3. 模板渲染，目标路径可配置

`adapters/<客户端名>.tmpl` 是各端入口的模板，可用的占位符：

| 占位符 | 替换为 |
|---|---|
| `{{CORE}}` / `{{INDEX}}` | 两个文件的正文 |
| `{{SHA}}` | 源仓库当前提交的短哈希，写在入口第一行，方便核对入口来自哪个版本 |
| `{{WIKI_ROOT}}` | 规则库的绝对路径，Agent 据此找到专题页 |
| `{{CORE_LINES}}` / `{{INDEX_LINES}}` | 两个文件的行数 |

每个入口写到哪里，由 `meta/policy.json` 的 `render.targets` 决定，路径相对于渲染根目录：

```json
"render": {
  "entry_max_lines": 65,
  "entry_max_bytes": 3072,
  "targets": {
    "codex": ".codex/AGENTS.md",
    "claude": ".claude/CLAUDE.md",
    "agy": ".gemini/config/rules/agent-wiki-core.md",
    "dsh": ".dsh/AGENTS.md"
  },
  "clients": {
    "dsh": { "entry_max_lines": 70, "entry_max_bytes": 4096 }
  }
}
```

- 渲染根目录用 `--target-root`（别名 `--home`）或环境变量 `AGENT_WIKI_HOME` 指定，默认是用户家目录。测试和演示一律指向临时目录。
- `targets` 里只能写相对路径；绝对路径、`~` 开头或含 `..` 的路径会被拒绝，保证所有输出都落在渲染根目录下。
- 配置了 `targets` 就以它为准：只写两个客户端，就只渲染两个。新增客户端时加一个模板和一行路径即可。
- 每个入口有行数和字节上限（`entry_max_lines`、`entry_max_bytes`），任何一个超限，整次渲染失败，所有入口都不写。
- 某个客户端的入口需要更大或更小的上限时，在 `render.clients.<客户端名>` 里单独设，没设的项沿用全局值。示例正文渲染出的 Codex、Claude、Antigravity 入口约 47~51 行、2.3~2.4 KB，DSH 入口多一段工具提示，约 52 行、3.0 KB，超过全局的 3072 字节，所以单独放宽到 4096 字节。
- 某个客户端需要暂停自动渲染时，把它的名字写进 `.local/disabled-clients.json`（例如 `["codex"]`）。

**DSH 入口的固定段落**。四个模板都由「生成标记 + 标题 + CORE + 路由表 + 写入规则」组成，Antigravity 模板另有一段 `trigger: always_on` 头信息。DSH 模板在 CORE 和路由表之间多一段「DSH 工具使用提示」：这段是写死在 `adapters/dsh.tmpl` 里的固定文字，不来自源正文，也只出现在 DSH 入口。DSH 每轮对话都会带上这个入口，适合放每个 DSH 会话都要用、其他客户端用不上的工具提示，例如工具名以当前会话为准、参数报错按提示补齐、长命令放后台。示例里写的是通用提示，换成你自己在 DSH 里遇到的问题即可；改这段时直接改模板，提交后 hook 会重新渲染。

### 4. 原子写加指纹校验，防止覆盖别人改过的文件

- **原子写**：先写同目录临时文件并 `fsync`，再用 `os.replace` 一次换上，进程中途被杀也不会留下半截入口。
- **指纹记录**：每次渲染后，把每个目标文件的 sha256 按路径记到 `.local/render-state.json`。
- **先核对、后写入**：下次渲染前逐个比对指纹，只要有一个入口被手工或其他工具改过，就整体放弃，所有入口一个都不写，等你核对后把手改内容挪回源正文。
- **首次接管**：目标文件已存在、却没有本工具的渲染记录（比如你原来手写的 `CLAUDE.md`），默认拒绝覆盖；备份后加 `--adopt-existing` 接管。
- **串行执行**：upsert 和 render 都持有 `.local/lock/wiki.lock` 的排他锁，多个 Agent 同时写入也会依次执行。

### 5. 退役规则，防止旧规则回流

新规则顶替旧规则时，把旧条目登记到 `meta/retired.json`：

```json
{
  "anchor": "ops.ftp-deploy",
  "source": "topics/ship-and-ops.md",
  "sha256": "被退役原文的 sha256 指纹",
  "replacement": "ops.deploy",
  "reason": "部署改为容器镜像加托管平台，手动上传已停用",
  "decided_at": "2026-11-03"
}
```

- `upsert` 遇到已退役的锚点直接拒绝，并提示替代条目；确需恢复时加 `--force-revive`。
- `sha256` 记录被退役原文的指纹，日后整理旧记忆时，可以据此核对某段旧文本是否已经处理过。
- `dream-preview` 会检查各客户端的旧私有记忆目录（例如 `~/.codex/memories`、`~/.claude/projects/*/memory`）在上次提交之后有没有新写入，及早发现规则绕过本仓库写回客户端。

### 6. check 的检查项

| 检查项 | 规则 |
|---|---|
| 容量 | 按文件类型（core、index、topic、project）分别限制行数和字节，另有全库总量上限，数值都在 `policy.json` |
| 凭证 | `sk-` 长串、Bearer Token、`ANTHROPIC_API_KEY` 明文、`x-api-key`、Cookie、JWT、私钥头、个人邮箱、`api_key`/`token`/`password` 赋值 |
| 表达 | 作者个人的中文写作习惯：一组禁用词（`wiki.py` 的 `FOUR_TERMS`）、一个禁用字和「先否定再转折」句式；确需出现时在该行末尾加 `<!-- allow-four-terms -->` |
| 锚点 | 全库锚点不能重复 |
| 路由 | `INDEX.md` 引用的 `topics/`、`projects/` 文件必须存在 |
| 软链 | 活动正文不能是软链 |
| 入口上限（render 时检查） | 渲染出的每个入口按 `render.entry_max_lines`、`render.entry_max_bytes` 检查，`render.clients.<客户端名>` 可单独覆盖；任一入口超限，所有入口都不写 |
| 暂存区（`--staged`） | 拒绝 `.local/`、`*.bak`、`*.jsonl`、二进制、非 UTF-8、超大文件和软链；直接读取暂存的 blob 再扫一遍凭证，并按暂存区内容重跑上面全部检查，工作区已改干净、暂存区里还留着密钥的情况也能拦住 |

### 7. git hook：提交前校验，提交后渲染

```bash
git config core.hooksPath .githooks
```

- `pre-commit` 运行 `check --staged`，不通过就拒绝提交。
- `post-commit` 运行 `render --all --quiet`；渲染失败不阻塞提交，只写下 `.local/pending-render` 标记，等你处理。
- `git revert` 同样会产生新提交，所以回滚正文后，四端入口也跟着自动回滚。
- hook 默认渲染到家目录。只想试用时，先 `export AGENT_WIKI_HOME="$(mktemp -d)"` 再提交。

### 8. 其他命令

| 命令 | 作用 |
|---|---|
| `dream-preview [--output FILE]` | 只读体检：容量占用率、待复核条目是否超期、旧记忆目录有无新写入、[agent-sessions](https://github.com/davidLi17/agent-sessions) 各端状态 |
| `sync-bundle --out FILE` | 把已提交的正文导出成 git bundle，用于离线同步到另一台机器 |

## 目录结构

```text
.
├── CORE.md / INDEX.md        # 示例：常驻核心规则与路由表
├── topics/  projects/        # 示例：按需读取的专题页
├── adapters/*.tmpl           # 四端入口模板（codex、claude、agy、dsh）
├── meta/policy.json          # 容量上限、复核周期、渲染目标与按客户端的入口上限
├── meta/retired.json         # 示例：退役登记
├── .githooks/                # pre-commit 校验、post-commit 渲染
├── scripts/wiki.py           # 引擎：check / render / upsert / dream-preview / sync-bundle
├── scripts/scan_sensitive.py # 公开前的脱敏扫描
└── tests/                    # 单元测试与端到端测试
```

## 接入自己的客户端

1. 把仓库克隆到固定位置，例如 `~/.agent-wiki`。
2. 把 `CORE.md`、`INDEX.md`、`topics/`、`projects/` 换成你的规则，重写或清空 `meta/retired.json` 和 `policy.json` 里的复核条目，跑 `check` 直到通过。
3. 在 `policy.json` 的 `render.targets` 里只保留你在用的客户端，例如没装 DSH 就删掉 `dsh` 这一行；如果用 DSH，把 `adapters/dsh.tmpl` 里的工具提示换成你自己的。
4. 先渲染到临时目录，确认每个入口的内容和长度符合预期；超过上限时精简 CORE，或在 `render.clients` 里调整对应客户端的上限。
5. 备份现有的 `~/.codex/AGENTS.md`、`~/.claude/CLAUDE.md`、`~/.dsh/AGENTS.md` 等文件，然后运行 `python3 scripts/wiki.py render --all --adopt-existing` 完成首次接管。
6. 运行 `git config core.hooksPath .githooks`，之后每次提交都会自动校验和渲染。

环境变量：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `AGENT_WIKI_REPO` | 规则库根目录 | `wiki.py` 所在的仓库 |
| `AGENT_WIKI_HOME` | 渲染根目录 | 用户家目录 |

## 测试

```bash
python3 -m unittest discover -s tests -v
```

共 38 个用例：

- `tests/test_wiki.py`（25 个）：四端渲染、check 各检查项、upsert 新增与更新（含刷新标题）、提交与 revert 联动、dream-preview、sync-bundle、停用客户端、暂存区凭证拦截、入口被改后保留现场。
- `tests/test_e2e.py`（9 个）：用仓库自带的示例正文渲染到临时目录，核对四端产物和 DSH 专属段落、二次渲染结果逐字节一致、入口被外部改过后拒绝覆盖、首次接管、按客户端设的上限超出时拒绝渲染、按客户端上限覆盖全局上限、自定义目标路径、拒绝越出渲染根目录的路径。
- `tests/test_scan.py`（4 个）：脱敏扫描覆盖工作区、已删除的历史内容和提交身份。

所有测试都在临时目录里运行，子进程的 `HOME` 也指向临时目录，不会写到真实的家目录。

## 公开前的脱敏扫描

```bash
python3 scripts/scan_sensitive.py --keywords ~/.config/agent-wiki/scan-keywords.txt
```

- 扫描工作区（已跟踪和未忽略的新文件）以及 git 历史中所有可达的提交、标签、文件路径和每个历史版本的文件内容。
- 凭证正则直接复用 `wiki.py` 的检查规则，另外检查个人家目录的绝对路径。
- 关键词表每行一个词，不区分大小写。真实关键词表放在仓库外，格式见 `scripts/scan-keywords.example.txt`。
- 零命中时退出码为 0。提交作者身份按你的决定保留时，可加 `--skip-commit-identity` 跳过作者和提交者信息。

## 已知限制

- 文件锁依赖 `fcntl`，支持 macOS 和 Linux，暂未适配 Windows。
- 退役锚点只在 `upsert` 时拦截；手工把退役段落粘回正文，`check` 目前不会报错。
- 表达检查按作者的中文写作习惯编写，用于其他语言或风格时需要修改 `check_terms`。
- `dream-preview` 检查的旧记忆目录清单写在代码里，对应作者本机用过的三个客户端。

## License

[MIT](LICENSE)
