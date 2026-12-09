# Implementation Task Specification: {{TASK_ID}}

## 1. Objective
<!-- State clearly in 1-3 sentences what feature or refactoring is being built and why. -->

## 2. Scope & File Boundaries
<!-- Cite exact relative paths, symbol names, and line ranges — do NOT paste large blocks of existing source code. -->
- **Files to Create / Modify**:
  - `path/to/target_file` (symbols/lines) — purpose of changes
- **Read-Only Reference Files** (inspect for types/conventions, do NOT modify):
  - `path/to/reference_file` (symbols/lines)
- **Strict Constraints (Forbidden Actions)**:
  - Do NOT modify files outside the allowed scope above unless strictly required for compilation (if so, document why in your summary).
  - Do NOT run `git commit`, `git push`, `git reset --hard`, or `git checkout --`. Leave all edits unstaged in the working tree for architectural review.
  - Do NOT touch `.codex-tasks/`.

## 3. Architectural Design & Implementation Plan
<!-- Provide concrete, unambiguous engineering instructions: data models, function/method signatures, algorithms, error handling, and edge cases. -->
1. **Step 1**: ...
2. **Step 2**: ...
3. **Edge Cases & Error Handling**: ...

## 4. Live Progress Milestones & Language
- **Language**: Write all progress updates and the final summary in the same language as this specification (keep code identifiers, file paths, and command outputs verbatim).
- **Milestones**: Before starting each major phase, send a concise 1-line progress update (e.g., `[1/3 Inspect] ...`, `[2/3 Implement] ...`, `[3/3 Verify] ...`) so the Codex Monitor panel stays easy to follow.

## 5. Self-Verification Requirements
Run the following command(s) inside the workspace before finishing and fix any errors introduced by your changes:
```text
{{VERIFY_COMMANDS}}
```

## 6. Required Final Summary Format
In your final response message, provide a structured report with:
1. **Changed Files**: List of every created/modified file and a 1-line summary of each change.
2. **Verification Output**: Exact command(s) run and pass/fail status.
3. **Deviations / Risks**: Any assumptions made or edge cases requiring the architect's attention.
