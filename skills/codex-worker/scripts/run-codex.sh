#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FORMATTER="$SCRIPT_DIR/format-codex-stream.py"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
REGISTRY_HELPER="$PLUGIN_ROOT/bin/run-registry.py"
REGISTRY_PATH="${CODEX_WORKER_REGISTRY:-$HOME/.gemini/antigravity/plugin_data/codex-worker/runs.json}"

SPEC_FILE=""
SUMMARY_FILE=""
EVENTS_FILE=""
WORK_DIR="$(pwd)"
SANDBOX="workspace-write"
MODEL="${CODEX_WORKER_MODEL:-}"
REASONING_EFFORT="${CODEX_WORKER_EFFORT:-}"
REASONING_SUMMARY="${CODEX_WORKER_SUMMARY:-concise}"
SERVICE_TIER="${CODEX_WORKER_TIER:-}"
RESPONSE_LANG="${CODEX_WORKER_LANG:-}"
RESUME_LAST=0
RESUME_SESSION=""
SKIP_GIT_CHECK=0
RAW_OUTPUT=0
IMAGES=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --spec-file)            SPEC_FILE="$2"; shift 2 ;;
    --summary-file)         SUMMARY_FILE="$2"; shift 2 ;;
    --events-file)          EVENTS_FILE="$2"; shift 2 ;;
    --work-dir)             WORK_DIR="$2"; shift 2 ;;
    --sandbox)              SANDBOX="$2"; shift 2 ;;
    --model)                MODEL="$2"; shift 2 ;;
    --reasoning-effort)     REASONING_EFFORT="$2"; shift 2 ;;
    --reasoning-summary)    REASONING_SUMMARY="$2"; shift 2 ;;
    --service-tier|--speed) SERVICE_TIER="$2"; shift 2 ;;
    --lang)                 RESPONSE_LANG="$2"; shift 2 ;;
    --resume-last)          RESUME_LAST=1; shift ;;
    --resume|--resume-session) RESUME_SESSION="$2"; shift 2 ;;
    --skip-git-check)       SKIP_GIT_CHECK=1; shift ;;
    --raw-output)           RAW_OUTPUT=1; shift ;;
    --image)                IMAGES+=("$2"); shift 2 ;;
    *)
      echo "[CODEX-WORKER] Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$RESUME_LAST" -eq 1 && -n "$RESUME_SESSION" ]]; then
  echo "[CODEX-WORKER] Cannot combine --resume-last and --resume <thread-id>." >&2
  exit 2
fi

if [[ -z "$SPEC_FILE" || -z "$SUMMARY_FILE" ]]; then
  echo "[CODEX-WORKER] --spec-file and --summary-file are required." >&2
  exit 2
fi

if command -v codex >/dev/null 2>&1; then
  CODEX_BIN="$(command -v codex)"
elif [[ -x "/opt/homebrew/bin/codex" ]]; then
  CODEX_BIN="/opt/homebrew/bin/codex"
elif [[ -x "/usr/local/bin/codex" ]]; then
  CODEX_BIN="/usr/local/bin/codex"
elif [[ -x "$HOME/.codex/packages/standalone/current/bin/codex" ]]; then
  CODEX_BIN="$HOME/.codex/packages/standalone/current/bin/codex"
else
  echo "[CODEX-WORKER] Could not locate codex executable in PATH." >&2
  exit 127
fi

if [[ ! -d "$WORK_DIR" ]]; then
  echo "[CODEX-WORKER] Work directory does not exist: $WORK_DIR" >&2
  exit 2
fi
if [[ ! -s "$SPEC_FILE" ]]; then
  echo "[CODEX-WORKER] Spec file missing or empty: $SPEC_FILE" >&2
  exit 2
fi

# Resolve paths to absolute so changing into WORK_DIR never breaks relative args
CALLER_PWD="$(pwd)"
[[ "$WORK_DIR" == /* ]] || WORK_DIR="$(cd "$WORK_DIR" && pwd)"
[[ "$SPEC_FILE" == /* ]] || SPEC_FILE="$CALLER_PWD/$SPEC_FILE"
[[ "$SUMMARY_FILE" == /* ]] || SUMMARY_FILE="$CALLER_PWD/$SUMMARY_FILE"
if [[ -z "$EVENTS_FILE" ]]; then
  if [[ "$SUMMARY_FILE" == *-summary.md ]]; then
    EVENTS_FILE="${SUMMARY_FILE%-summary.md}-events.jsonl"
  else
    EVENTS_FILE="${SUMMARY_FILE%.md}-events.jsonl"
  fi
else
  [[ "$EVENTS_FILE" == /* ]] || EVENTS_FILE="$CALLER_PWD/$EVENTS_FILE"
fi

mkdir -p "$(dirname "$SUMMARY_FILE")"
rm -f "$SUMMARY_FILE"

if [[ -d "$WORK_DIR/.git" && -f "$WORK_DIR/.git/info/exclude" ]]; then
  if ! grep -qxF ".codex-tasks/" "$WORK_DIR/.git/info/exclude"; then
    printf "\n# Antigravity codex-worker task artifacts\n.codex-tasks/\n" >> "$WORK_DIR/.git/info/exclude"
  fi
fi

USE_FORMATTER=0
if [[ "$RAW_OUTPUT" -eq 0 && -f "$FORMATTER" ]] && command -v python3 >/dev/null 2>&1; then
  USE_FORMATTER=1
fi

# Derive clean task name and register live run for Codex Monitor plugin
SPEC_BASE="$(basename "$SPEC_FILE")"
TASK_NAME="${SPEC_BASE%-spec.md}"
TASK_NAME="${TASK_NAME%.md}"
RUN_ID="$(date +%Y%m%d-%H%M%S)-$$"
REGISTERED=0

finish_run() {
  local rc=$?
  if [[ "$REGISTERED" -eq 1 && -f "$REGISTRY_HELPER" ]] && command -v python3 >/dev/null 2>&1; then
    python3 "$REGISTRY_HELPER" finish \
      --registry "$REGISTRY_PATH" \
      --run-id "$RUN_ID" \
      --events-file "$EVENTS_FILE" \
      --exit-code "$rc" >/dev/null 2>&1 || true
  fi
}
trap finish_run EXIT

if [[ -f "$REGISTRY_HELPER" ]] && command -v python3 >/dev/null 2>&1; then
  REG_ARGS=(
    "start"
    "--registry" "$REGISTRY_PATH"
    "--run-id" "$RUN_ID"
    "--task-name" "$TASK_NAME"
    "--work-dir" "$WORK_DIR"
    "--spec-file" "$SPEC_FILE"
    "--summary-file" "$SUMMARY_FILE"
    "--events-file" "$EVENTS_FILE"
    "--model" "${MODEL:-(default)}"
    "--effort" "${REASONING_EFFORT:-(default)}"
    "--tier" "${SERVICE_TIER:-(default)}"
    "--sandbox" "$SANDBOX"
    "--conversation-id" "${ANTIGRAVITY_CONVERSATION_ID:-}"
    "--pid" "$$"
  )
  if [[ "$RESUME_LAST" -eq 1 ]]; then
    REG_ARGS+=("--resume-last")
  elif [[ -n "$RESUME_SESSION" ]]; then
    REG_ARGS+=("--resumed-from" "$RESUME_SESSION")
  fi
  if python3 "$REGISTRY_HELPER" "${REG_ARGS[@]}" >/dev/null 2>&1; then
    REGISTERED=1
  fi
fi

ARGS=("exec" "--cd" "$WORK_DIR" "--sandbox" "$SANDBOX" "--color" "never")
if [[ "$RESUME_LAST" -eq 1 ]]; then
  ARGS+=("resume" "--last")
elif [[ -n "$RESUME_SESSION" ]]; then
  ARGS+=("resume")
fi
if [[ "$USE_FORMATTER" -eq 1 ]]; then
  ARGS+=("--json")
fi
if [[ "$SKIP_GIT_CHECK" -eq 1 ]]; then
  ARGS+=("--skip-git-repo-check")
fi
if [[ -n "$MODEL" ]]; then
  ARGS+=("--model" "$MODEL")
fi
if [[ -n "$REASONING_EFFORT" ]]; then
  ARGS+=("-c" "model_reasoning_effort=\"$REASONING_EFFORT\"")
fi
if [[ -n "$REASONING_SUMMARY" ]]; then
  ARGS+=("-c" "model_reasoning_summary=\"$REASONING_SUMMARY\"")
fi
if [[ -n "$SERVICE_TIER" ]]; then
  ARGS+=("-c" "service_tier=\"$SERVICE_TIER\"")
fi
if [[ ${#IMAGES[@]} -gt 0 ]]; then
  for img in "${IMAGES[@]}"; do
    ARGS+=("--image" "$img")
  done
fi
ARGS+=("--output-last-message" "$SUMMARY_FILE")
if [[ -n "$RESUME_SESSION" ]]; then
  ARGS+=("$RESUME_SESSION")
fi
ARGS+=("-")

RESUME_LABEL="fresh"
if [[ "$RESUME_LAST" -eq 1 ]]; then
  RESUME_LABEL="last"
elif [[ -n "$RESUME_SESSION" ]]; then
  RESUME_LABEL="$RESUME_SESSION"
fi

echo "[CODEX-WORKER] Binary  : $CODEX_BIN"
echo "[CODEX-WORKER] WorkDir : $WORK_DIR"
echo "[CODEX-WORKER] Config  : sandbox=$SANDBOX | resume=$RESUME_LABEL | model=${MODEL:-(default)} | effort=${REASONING_EFFORT:-(default)} | tier=${SERVICE_TIER:-(default)} | summary=${REASONING_SUMMARY:-(default)} | lang=${RESPONSE_LANG:-none}"
echo "[CODEX-WORKER] Spec    : $SPEC_FILE"
echo "[CODEX-WORKER] Summary : $SUMMARY_FILE"
if [[ "$USE_FORMATTER" -eq 1 ]]; then
  echo "[CODEX-WORKER] RawLog  : $EVENTS_FILE"
fi
echo "------------------------------------------------------------"

emit_prompt_stream() {
  case "$RESPONSE_LANG" in
    ""|none|off)
      cat "$SPEC_FILE"
      ;;
    zh|zh-CN|zh-cn|chinese)
      printf '%s\n\n' "[语言要求] 请全程使用简体中文输出所有阶段播报、进度说明与最终总结（保留代码标识符、文件路径、符号名与命令/报错原文）。"
      cat "$SPEC_FILE"
      ;;
    *)
      printf '[Language Requirement] Respond in %s for all progress updates and final summary (keep code identifiers, file paths, and command outputs verbatim).\n\n' "$RESPONSE_LANG"
      cat "$SPEC_FILE"
      ;;
  esac
}

if [[ "$USE_FORMATTER" -eq 1 ]]; then
  FMT_ARGS=(
    "--work-dir" "$WORK_DIR"
    "--events-file" "$EVENTS_FILE"
    "--summary-file" "$SUMMARY_FILE"
    "--model" "${MODEL:-(default)}"
    "--effort" "${REASONING_EFFORT:-(default)}"
    "--tier" "${SERVICE_TIER:-(default)}"
    "--sandbox" "$SANDBOX"
  )
  if [[ "$RESUME_LAST" -eq 1 ]]; then
    FMT_ARGS+=("--resume-last")
  elif [[ -n "$RESUME_SESSION" ]]; then
    FMT_ARGS+=("--resume-session" "$RESUME_SESSION")
  fi
  (
    cd "$WORK_DIR"
    emit_prompt_stream | "$CODEX_BIN" "${ARGS[@]}" 2>&1 | python3 -u "$FORMATTER" "${FMT_ARGS[@]}"
  )
else
  (
    cd "$WORK_DIR"
    emit_prompt_stream | "$CODEX_BIN" "${ARGS[@]}"
  )
  echo "------------------------------------------------------------"
fi

if [[ ! -f "$SUMMARY_FILE" ]]; then
  echo "[CODEX-WORKER] Warning: Codex exited 0, but summary file was not created at: $SUMMARY_FILE" >&2
else
  echo "[CODEX-WORKER] Completed successfully. Final summary saved to: $SUMMARY_FILE"
fi
