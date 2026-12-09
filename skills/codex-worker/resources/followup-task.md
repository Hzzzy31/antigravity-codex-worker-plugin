# Incremental Follow-up / Rework Specification: {{TASK_ID}}

<!-- Use ONLY with `--resume <thread-id>` (or `--resume-last`). Keep this delta-only: do NOT repeat background context or files already loaded in the resumed thread. -->

## 1. Delta Goal / Review Findings
<!-- List ONLY the new requirements, review defects, or failing test excerpts to address in this continuation turn. -->
1. `path/to/file:L123` — ...
2. ...

## 2. Updated Scope & Constraints
- **Additional Files (if any)**:
  - `path/to/file` — ...
- **Constraints**:
  - Preserve previous work in this thread unless explicitly modified above.
  - Do NOT run `git commit`, `git push`, `git reset --hard`, or `git checkout --`. Leave edits unstaged for review.

## 3. Live Progress & Language
- Respond in the same language as this specification (keep code identifiers, file paths, and command outputs verbatim); send a brief 1-line progress update before editing and before verifying.

## 4. Verification
```text
{{VERIFY_COMMANDS}}
```

## 5. Concise Final Summary
1. **Delta Changes**: 1-line summary per file modified in this turn.
2. **Verification Output**: Exact command(s) run and pass/fail result.
3. **Remaining Risks**: Any caveats or open edge cases.
