# Codex Worker — Antigravity Plugin + Native Live Monitor

**Use Google Antigravity as your Chief Architect & Code Reviewer, delegate sandboxed implementation to your local OpenAI Codex CLI (`codex exec`), and watch progress live inside Antigravity's native UI — zero `npm install`, zero `pip install`, zero external servers.**

**将 Google Antigravity 与本地 OpenAI Codex CLI 结合为「架构师 + 沙盒施工员 + 验收门禁」工作流，并内置与 Antigravity 原生界面融为一体的 **Codex Monitor** 监控面板（侧边栏 / 全屏页双入口），零第三方依赖，安装即用。**

---

## Highlights / 核心特性

- **Native Antigravity Sidecar + MCP App (`Codex Monitor`)**：
  - **Swarm-grade Per-Conversation Sidecar UI（原生 Sidecar 侧边栏，同 Swarm 体验）**：Starts automatically with the plugin and receives `window.sidecar.conversationId` natively — opening **`+` → Codex Monitor** in any conversation automatically scopes strictly to that conversation's Codex runs (local or remote SSH) and switches live as you move between conversations.
  - **Global Left Sidebar + Tool Fallback (`MCP App`)**：Browse all historical runs across conversations from the **Left Sidebar**, or click any active conversation directly when launched without context.
  - Automatically syncs with Antigravity's native **Light / Dark theme** and CSS design tokens.
  - **Conversation-style Timeline（原生对话流）**：Groups dozens of noisy shell commands, reasoning summaries, and file edits between messages into clean collapsible disclosure rows with a live running spinner and deduplicated workspace file chips (click any file chip to open it natively in Antigravity's FileView).
  - **Live Changes & Unified Diff（实时变更与彩色 Diff）**：Inspect `git status`, `+N / -M` line stats, and syntax-colored unified diffs per file or across the workspace.
  - **Rendered GFM Markdown Specs & Summaries（任务单排版渲染）**：Clean GitHub-Flavored Markdown rendering (headings, tables, fenced code blocks with Copy button, callouts) with a one-click Rendered / Raw toggle.
- **Concise Background Task Stream（精简后台日志流）**：
  - Runs `codex exec --json` piped through a zero-dependency Python formatter that collapses huge multi-line inline scripts into 1-line summaries while archiving the full raw JSONL stream to `.codex-tasks/<task-id>-events.jsonl`.
- **Flexible Per-Task & Env Overrides（灵活的模型、思考强度、速度与语言控制）**：
  - Respects your `~/.codex/config.toml` by default, with per-run flags or environment variables for model, reasoning effort, speed tier (`fast` / `priority` / `ultrafast` / `default`), reasoning summary, and response language.
- **Prompt Cache & Thread Continuity（缓存优先与精确续写）**：
  - Automatically records each run's Codex `thread_id` in `runs.json` and surfaces a 1-click copyable `thread` pill + cache hit breakdown (`% cached, X new`) in Codex Monitor and terminal summaries.
  - Supports exact session continuation via `--resume <thread-id>` (`-ResumeSession` on Windows) paired with a delta-only `followup-task.md` template — safe across parallel tasks and even upgrades `read-only` research threads directly to `workspace-write` implementation without re-reading the codebase.
- **Clean Git Hygiene**：Automatically adds `.codex-tasks/` to local `.git/info/exclude` without touching your tracked `.gitignore`.

---

## Prerequisites / 前置要求

- [Google Antigravity](https://antigravity.google/) (App, CLI, or IDE)
- [OpenAI Codex CLI](https://github.com/openai/codex) installed and signed in (`codex login`)
- `python3` (built-in on macOS/Linux; Python 3.9+ on Windows) and `git`

---

## Installation / 安装方式

### Option 1: One-Command Install via Antigravity CLI (Recommended)

```bash
agy plugin install https://github.com/Hzzzy31/antigravity-codex-worker-plugin
```

### Option 2: Direct Git Clone (No CLI Required)

```bash
# macOS / Linux
git clone https://github.com/Hzzzy31/antigravity-codex-worker-plugin.git ~/.gemini/config/plugins/codex-worker
chmod +x ~/.gemini/config/plugins/codex-worker/bin/*.py \
         ~/.gemini/config/plugins/codex-worker/skills/codex-worker/scripts/run-codex.sh \
         ~/.gemini/config/plugins/codex-worker/skills/codex-worker/scripts/format-codex-stream.py
```

```powershell
# Windows (PowerShell)
git clone https://github.com/Hzzzy31/antigravity-codex-worker-plugin.git "$HOME\.gemini\config\plugins\codex-worker"
```

Antigravity automatically discovers and loads the plugin without a restart.

---

## Usage / 使用方式

1. **Delegate coding tasks in any conversation**：
   - *"Use `/codex-worker` to design the pagination refactor for `src/api/users.ts`, confirm the plan with me, delegate coding to Codex, and review the diff + unit tests."*
   - *"用 `/codex-worker` 排查并修复这个 bug，指定 `fast` 速度、思考强度 `xhigh`，改完帮我验收 diff 和单测。"*
2. **Watch live progress in Codex Monitor**：
   - **Per-conversation Side Pane (Swarm-identical)**: Open **`+` → Codex Monitor** in any conversation — it starts automatically with the plugin and tracks only that conversation's Codex tasks.
   - **Global overview**: Open **Left Sidebar → Codex Monitor** anytime to browse runs across all conversations.

---

## Optional Default Overrides / 可选默认配置

By default, `codex-worker` inherits your `~/.codex/config.toml` settings. You can optionally set environment variables in your shell profile (`~/.zshrc`, `~/.bashrc`, or PowerShell profile) to override defaults for `codex-worker` without changing your global Codex config:

```bash
export CODEX_WORKER_MODEL="gpt-6.2-astra"   # Override model
export CODEX_WORKER_EFFORT="xhigh"          # minimal | low | medium | high | xhigh | max | ultra
export CODEX_WORKER_TIER="fast"             # default | fast | priority | ultrafast | flex
export CODEX_WORKER_SUMMARY="concise"       # auto | concise | detailed | none
export CODEX_WORKER_LANG="zh-CN"            # Optional: force output language (e.g. zh-CN, en)
```

---

## Repository Structure / 目录结构

```text
codex-worker/
├── plugin.json                         # Antigravity plugin manifest
├── mcp_config.json                     # Registers `codex-monitor` MCP App server
├── assets/logo.svg                     # Square light/dark-compatible plugin icon
├── bin/
│   ├── codex-monitor-mcp.py            # Zero-dependency Python 3 MCP stdio server
│   ├── run-registry.py                 # Concurrency-safe live & historical run index
│   └── build-app-html.py               # Builds both ui/app.html and ui/app-sidecar.html
├── sidecars/codex_monitor/
│   ├── sidecar.json                    # Native Antigravity AUX_PANE Sidecar manifest
│   └── main.mjs                        # Zero-dependency Node Sidecar backend (auto conversationId)
├── ui/
│   ├── app-template.html               # Unified Antigravity-themed UI source (Sidecar + MCP)
│   ├── ext-apps-with-deps.js           # Vendored @modelcontextprotocol/ext-apps SDK
│   ├── app.html                        # Built single-file MCP App served at ui://
│   └── app-sidecar.html                # Built Sidecar Web UI loading /preload.js
└── skills/codex-worker/
    ├── SKILL.md                        # 5-stage Architect + Worker + Reviewer protocol
    ├── scripts/
    │   ├── run-codex.sh                # macOS / Linux headless launcher
    │   ├── run-codex.ps1               # Windows PowerShell headless launcher
    │   └── format-codex-stream.py      # Concise streaming terminal progress formatter
    └── resources/
        ├── implementation-task.md
        ├── bugfix-task.md
        ├── research-task.md
        └── followup-task.md            # Delta-only continuation / rework template for --resume
```

---

## Credits / 致谢

- Based on [lbc9168/antigravity-codex-worker](https://github.com/lbc9168/antigravity-codex-worker) (MIT License)
- Uses the official [MCP Apps SDK (`@modelcontextprotocol/ext-apps`)](https://github.com/modelcontextprotocol/ext-apps)
