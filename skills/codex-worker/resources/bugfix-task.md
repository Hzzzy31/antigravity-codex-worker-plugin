# Bugfix Task Specification: {{TASK_ID}}

## 1. Symptom & Reproduction
- **Observed Bug**: <!-- Describe failing behavior, error message, or stack trace -->
- **Expected Behavior**: <!-- Describe exact expected behavior -->
- **Reproduction Command / Scenario**:
  ```text
  {{REPRO_COMMAND}}
  ```

## 2. Root-Cause Hypothesis & Scope
<!-- Cite exact relative paths, symbol names, and line ranges — do NOT paste large source files here. -->
- **Suspected Location(s)**:
  - `path/to/file` (around function/lines ...)
- **Strict Constraints**:
  - Keep the fix minimal, targeted, and surgical — do NOT bundle unrelated refactoring or formatting sweeps.
  - Add or update a regression test covering this exact bug.
  - Do NOT run `git commit`, `git push`, or destructive git commands. Leave changes in the working tree for review.

## 3. Fix Plan
1. Confirm the root cause in code (if the actual root cause differs from the hypothesis above, fix the real root cause and explain clearly in your summary).
2. Apply the minimal fix: ...
3. Add/update regression test in: ...

## 4. Live Progress Milestones & Language
- **Language**: Write all progress updates and the final summary in the same language as this specification (keep code identifiers, file paths, and command outputs verbatim).
- **Milestones**: Before starting each major phase, send a concise 1-line progress update (e.g., `[1/3 Reproduce] ...`, `[2/3 Fix & Test] ...`, `[3/3 Verify] ...`) so the Codex Monitor panel stays easy to follow.

## 5. Verification
Run and ensure all pass:
```text
{{VERIFY_COMMANDS}}
```

## 6. Required Final Summary Format
1. **Confirmed Root Cause**: File, line, and mechanism of the defect.
2. **Fix & Regression Test**: Summary of code changes and test added.
3. **Verification Results**: Output summary of test runs.
