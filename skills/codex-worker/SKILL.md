---
name: codex-worker
description: >-
  Orchestrate local OpenAI Codex CLI (`codex exec`) as a sandboxed coding worker while you act as Architect and Code Reviewer.
  Activate this skill whenever the user asks to design a plan/spec and delegate coding, refactoring, bug fixing, or secondary codebase research to Codex CLI / GPT CLI (e.g., "让 Codex 写代码", "设计方案派发给 Codex/GPT", "用架构师+Codex 模式", "delegate implementation to Codex").
---

# Codex Worker Orchestration & Review Skill

When this skill is active, operate strictly in an **Architect + Worker + Reviewer** split:

- **Your Role (Antigravity — Gemini / Opus)**: Chief Architect, Spec Writer, and Strict Quality Gatekeeper.
- **Codex CLI's Role (`codex exec`)**: Sandboxed Implementation / Research Worker executing inside the workspace.
- **Hard Boundary**: Do **NOT** directly modify project business source files with `edit_file` or `write_file`. You only author task specification files inside `<workspace>/.codex-tasks/` (and initialize Git if the user asks). All production/test code changes must be performed by Codex CLI and verified by you.

---

## Pre-Flight Check: Git Repository Baseline

`codex exec` requires a Git repository by default, and `git diff` is essential for your review gate. Before dispatching a task in a workspace:

1. Run `git rev-parse --is-inside-work-tree` (sandboxed) in the workspace.
2. **If already a Git repo**:
   - Check `git status --short` so you know if there are pre-existing uncommitted changes before Codex starts.
   - Note: `run-codex.ps1` / `run-codex.sh` automatically adds `.codex-tasks/` to `.git/info/exclude` so task files never pollute `git status` or the project's committed `.gitignore`.
   - Special edge case: if the Git repo was just `git init`-ed with **zero commits** (`git rev-parse --verify HEAD` fails), ask or create an initial baseline commit first so `git diff` works cleanly.
3. **If NOT a Git repo**:
   - Ask the user whether to initialize local Git first (`git init -b main`, `git add .`, `git commit -m "chore: initial baseline"` — **recommended**), or pass `-SkipGitCheck` / `--skip-git-check` if they explicitly prefer running without Git.

---

## 5-Stage Delegation Lifecycle

### Stage 1: DEFINE (Research & Architecture)
1. Inspect the relevant files, types, interfaces, tests, and build scripts yourself — prefer **targeted line ranges / symbol lookups** over dumping whole unrelated files into your own context.
2. Make all architectural and design decisions upfront (data structures, function signatures, file layout, edge cases). Do not leave architectural ambiguity for Codex to guess.
3. **Cohesive Wave Granularity (Cache-First)**: Batch tightly coupled changes into a cohesive Wave / feature block rather than dispatching tiny micro-tasks (splitting 2-line edits or closely linked steps into separate fresh processes pays repeated cold-start repo exploration taxes).
4. If user requirements are ambiguous, clarify with the user **before** writing the spec.

### Stage 2: COMPOSE (Write Task Specification)
1. Pick the matching template from `./resources/`:
   - Feature / refactoring: [implementation-task.md](./resources/implementation-task.md)
   - Bug investigation & fix: [bugfix-task.md](./resources/bugfix-task.md)
   - Read-only exploration / second opinion: [research-task.md](./resources/research-task.md)
   - Incremental continuation / rework (`--resume` / `--resume-last`): [followup-task.md](./resources/followup-task.md)
2. Write the filled specification to `<workspace>/.codex-tasks/<task-id>-spec.md` (e.g., `.codex-tasks/001-auth-middleware-spec.md`).
3. **Anti-Duplicate-Prefill Hygiene**: Cite exact **relative file paths, symbol names, line ranges, and interface contracts** — do **NOT** paste large blocks of existing source code into the spec (avoids bloating Architect context and double-caching the same code in both models). On resumed runs, write **delta-only** instructions via `followup-task.md` without repeating prior background or file lists.
4. Always keep the rule in the spec forbidding Codex from running `git commit`, `git push`, `git reset --hard`, or `git checkout --` so every modification remains visible in the working tree for your inspection.
5. Match the user's conversation language in specs, progress milestones, and final summaries (keeping code identifiers, file paths, and command outputs verbatim).

### Stage 3: SPAWN (Dispatch to Local Codex CLI)
Resolve `<skill-dir>` as the directory containing this `SKILL.md` file, then invoke the launcher matching the host OS:
- **Windows (`pwsh`)**: [run-codex.ps1](./scripts/run-codex.ps1)
- **macOS / Linux (`bash`)**: [run-codex.sh](./scripts/run-codex.sh)

- **Thread Reuse Decision Matrix (Prompt Cache Continuity)**:
  - **Prefer reusing an existing Codex thread** via `--resume <thread-id>` / `-ResumeSession <thread-id>` (copy the exact `Thread : <uuid>` printed at the end of the previous run; fall back to `--resume-last` only when running sequentially in a single-task workspace):
    1. **Stage 5 rework** / fixing review findings on the just-finished task;
    2. **Tightly coupled follow-up Wave** within ~10–15 minutes touching the **same module/files**, as long as the previous thread stayed clean and reasonably sized;
    3. **Research-to-Implementation handoff** right after a `read-only` audit on the same files (`codex exec --sandbox workspace-write resume <thread-id>` upgrades sandbox permissions while preserving the cached prompt prefix).
  - **Start a fresh thread** (no `--resume`) when switching to an unrelated subsystem, when the prior thread accumulated noisy dead-ends/failures or very large context, or after a long idle gap.
- **Execution Rule**: Because `codex` reads authentication from `~/.codex` and connects to the OpenAI API over the network, set `WaitMsBeforeAsync: 10000` when calling `run_command` (and if your `run_command` tool schema exposes a `BypassSandbox` parameter, set `BypassSandbox: true` ONLY on this dispatch command while keeping your own inspection/review commands sandboxed).
- **Async Handling**: Coding tasks often take 30–180 seconds. If the command moves to background after 10 seconds, **stop calling tools and wait** — the system automatically wakes you when the background task finishes. Never poll in a loop.
- **Native Live Monitor Panel**: Local runs dispatched via `run-codex.sh` / `run-codex.ps1` are registered automatically and tracked per-conversation by the bundled **Codex Monitor** Sidecar (`+` → `Codex Monitor`, auto-bound to `window.sidecar.conversationId`). Only call the `open_codex_monitor` MCP tool explicitly if you launch an ad-hoc/remote SSH `codex exec --json` stream that bypasses `run-codex.sh` (passing `events_file`, `task_name`, `work_dir`, and `conversation_id`).
- **Command Shape** (resolve `<skill-dir>` and `<workspace-abs-path>` to concrete literal paths — avoid `$(...)` or shell variables so user approval prefix-matches cleanly):

```powershell
# Windows (PowerShell) — Implementation or Bugfix:
pwsh -NoProfile -ExecutionPolicy Bypass -File "<skill-dir>/scripts/run-codex.ps1" -WorkDir "<workspace-abs-path>" -SpecFile "<workspace-abs-path>/.codex-tasks/<task-id>-spec.md" -SummaryFile "<workspace-abs-path>/.codex-tasks/<task-id>-summary.md" -Sandbox workspace-write

# Windows (PowerShell) — Read-only Research / Audit:
pwsh -NoProfile -ExecutionPolicy Bypass -File "<skill-dir>/scripts/run-codex.ps1" -WorkDir "<workspace-abs-path>" -SpecFile "<workspace-abs-path>/.codex-tasks/<task-id>-spec.md" -SummaryFile "<workspace-abs-path>/.codex-tasks/<task-id>-summary.md" -Sandbox read-only
```

```bash
# macOS / Linux (Bash):
bash "<skill-dir>/scripts/run-codex.sh" --work-dir "<workspace-abs-path>" --spec-file "<workspace-abs-path>/.codex-tasks/<task-id>-spec.md" --summary-file "<workspace-abs-path>/.codex-tasks/<task-id>-summary.md" --sandbox workspace-write
```

Optional flags supported by `run-codex.ps1` (and `--kebab-case` equivalents in `run-codex.sh`):
- `-Model "<model-slug>"` (`--model`): Overrides the model for this run (defaults to `CODEX_WORKER_MODEL` env var or `~/.codex/config.toml` when omitted).
- `-ReasoningEffort "<level>"` (`--reasoning-effort`): Overrides Codex's thinking effort (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`) via `-c model_reasoning_effort=...` (defaults to `CODEX_WORKER_EFFORT` or `~/.codex/config.toml`).
- `-ReasoningSummary "<mode>"` (`--reasoning-summary`): Controls streamed reasoning summaries (`concise`, `auto`, `detailed`, `none`) via `-c model_reasoning_summary=...`. Defaults to `concise`.
- `-ServiceTier "<tier>"` (`--service-tier` / `--speed`): Overrides Codex's speed / service tier (`default`, `fast`, `priority`, `ultrafast`, `flex`) via `-c service_tier=...` (defaults to `CODEX_WORKER_TIER` or `~/.codex/config.toml`).
- `-Lang "<lang>"` (`--lang`): Forces Codex's output language for progress updates and summaries (e.g., `zh-CN`, `en`, `none`). Defaults to `CODEX_WORKER_LANG` (empty = follow the spec's language).
- `-EventsFile "<file-path>"` / `-RawOutput` (`--events-file` / `--raw-output`): By default both launchers run `codex exec --json` piped through `scripts/format-codex-stream.py` to render a concise live timeline in the background task panel while saving the full raw JSONL stream to `<task-id>-events.jsonl` for the **Codex Monitor** panel. Pass `--raw-output` only if raw plain-text Codex stdout is explicitly needed.
- `-ResumeSession "<thread-id>"` (`--resume "<thread-id>"`): Resumes an exact Codex thread by UUID (printed as `Thread : <uuid>` in the previous run's footer and stored in `runs.json`). Preferred over `--resume-last` whenever resuming for rework, research-to-implementation handoff, or same-module follow-up waves so parallel runs never collide.
- `-ResumeLast` (`--resume-last`): Resumes the most recent Codex session in `-WorkDir` (convenient fallback when only one task runs sequentially in the repo).
- `-SkipGitCheck` (`--skip-git-check`): Allows execution outside a Git repository when explicitly requested.
- `-Image "<file-path>"` (`--image`): Attaches reference screenshot/mockup file(s) to the prompt.

### Stage 4: REVIEW (Strict Independent Acceptance)
**Never trust Codex's summary at face value.** Perform all three checks yourself (in Standard Sandbox Mode), keeping Architect context lean:

1. **Read Worker Summary**: Read `<workspace>/.codex-tasks/<task-id>-summary.md` to understand Codex's claimed changes, test runs, and caveats.
2. **Inspect Actual Diffs**:
   - Run `git status --short` and `git diff --stat` first, then inspect targeted file diffs with `git diff -- <path>` (and read new untracked files with `read_file`) to review every changed line against your Stage 2 spec:
     - Did Codex follow the exact architecture and interfaces?
     - Did it touch any forbidden files?
     - Are error handling, types, security, and edge cases properly handled?
3. **Run Independent Verification**: Run the project's test suite, typechecker, or linter yourself with concise output flags (e.g., `pytest -q`, `--no-header`) so redundant log lines don't bloat Architect context.

### Stage 5: VERDICT (Approve or Rework)
- **If Review Fails**:
  1. Write concise, **delta-only** actionable feedback (exact file paths, line numbers, design deviations, or failing test excerpt) using [followup-task.md](./resources/followup-task.md) to `<workspace>/.codex-tasks/<task-id>-rework-1.md`.
  2. Dispatch rework by re-running the launcher with `--resume "<thread-id>"` / `-ResumeSession "<thread-id>"` (or `--resume-last` if unavailable), pointing `-SpecFile` to the rework file and `-SummaryFile` to `<task-id>-rework-1-summary.md`.
  3. Repeat Stage 4 review. Limit automatic rework to **at most 2 rounds**; if Codex still fails after 2 rounds, halt and report the exact blocker to the user.
- **If Review Passes**:
  Report concisely to the user:
  1. Architectural design summary;
  2. Files created/modified by Codex;
  3. Your independent review & test verification results;
  4. Remind the user that changes are ready in the working tree for their final look or `git commit`.
