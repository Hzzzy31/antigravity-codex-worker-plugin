/**
 * Native Antigravity Sidecar backend for Codex Monitor.
 *
 * Unlike an MCP App launched via "+" (which receives empty `{}` and has no
 * conversationId), an Antigravity Sidecar Web UI automatically receives the
 * active conversation's `window.sidecar.conversationId` and workspace URIs
 * (just like the built-in Swarm pane), giving exact per-conversation isolation.
 */
import { execFileSync } from 'node:child_process';
import {
  closeSync,
  existsSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  statSync,
} from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { SidecarApp, Response } from 'sidecar_sdk';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, '..', '..');
const SIDECAR_HTML_PATH = join(PLUGIN_ROOT, 'ui', 'app-sidecar.html');
const DEFAULT_REGISTRY = join(
  homedir(),
  '.gemini',
  'antigravity',
  'plugin_data',
  'codex-worker',
  'runs.json',
);
const BRAIN_DIR = join(homedir(), '.gemini', 'antigravity', 'brain');
const CODEX_CONFIG = join(homedir(), '.codex', 'config.toml');

const UUID_RE =
  /\/brain\/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\//;
const SHELL_WRAPPER_RE =
  /^(?:\/(?:usr\/)?bin\/(?:zsh|bash|sh)|zsh|bash|sh)\s+-[a-zA-Z]*c\s+([\s\S]*)$/;
const PROJECT_HEADER_RE = /^\[projects\."([^"]+)"\]\s*$/;

const parsedCache = new Map(); // eventsFile -> { key, parsed }
const MAX_PARSED_CACHE = 32;

function pidIsAlive(pid) {
  if (typeof pid !== 'number' || !Number.isInteger(pid) || pid <= 1) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err?.code === 'EPERM';
  }
}

function toFileUri(p) {
  if (!p) return '';
  try {
    return pathToFileURL(resolve(p)).href;
  } catch {
    return '';
  }
}

function uriToFsPath(uri) {
  if (!uri || typeof uri !== 'string') return '';
  if (uri.startsWith('file://')) {
    try {
      return fileURLToPath(uri);
    } catch {
      return '';
    }
  }
  return isAbsolute(uri) ? uri : '';
}

function relPath(p, workDir) {
  if (!p) return '';
  if (workDir) {
    try {
      const aw = resolve(workDir);
      const ap = resolve(p);
      if (ap === aw) return '.';
      if (ap.startsWith(aw + sep)) return relative(aw, ap);
    } catch {}
  }
  return p;
}

function unwrapShellCommand(cmd) {
  const s = String(cmd || '').trim();
  const m = SHELL_WRAPPER_RE.exec(s);
  if (!m) return s;
  const inner = m[1].trim();
  if (
    inner.length >= 2 &&
    ((inner[0] === "'" && inner[inner.length - 1] === "'") ||
      (inner[0] === '"' && inner[inner.length - 1] === '"'))
  ) {
    // Only strip outer matching quotes if they don't break mid-string on unescaped quote
    const q = inner[0];
    if (q === "'") {
      return inner.slice(1, -1).replace(/'\\''/g, "'");
    }
    return inner.slice(1, -1).replace(/\\(["\\$`])/g, '$1');
  }
  return inner;
}

function summarizeCommand(cmd, maxLen = 120) {
  const inner = unwrapShellCommand(cmd).trim();
  if (!inner) return { summary: '(empty command)', cmdLines: 0 };
  const lines = inner.split(/\r?\n/);
  const nonEmpty = lines.map((l) => l.trim()).filter(Boolean);
  let first = nonEmpty[0] || lines[0].trim();
  if (first.length > maxLen) first = first.slice(0, maxLen - 1) + '…';
  return { summary: first, cmdLines: lines.length };
}

function readTextCapped(p, maxBytes = 48_000) {
  if (!p) return { text: '', truncated: false };
  try {
    const st = statSync(p);
    if (!st.isFile()) return { text: '', truncated: false };
    const toRead = Math.min(st.size, maxBytes);
    const fd = openSync(p, 'r');
    try {
      const buf = Buffer.alloc(toRead);
      const bytesRead = readSync(fd, buf, 0, toRead, 0);
      return {
        text: buf.subarray(0, bytesRead).toString('utf8'),
        truncated: st.size > maxBytes,
      };
    } finally {
      closeSync(fd);
    }
  } catch {
    return { text: '', truncated: false };
  }
}

function inferConversationIdFromPath(p) {
  if (!p) return '';
  const m = UUID_RE.exec(String(p).replace(/\\/g, '/'));
  return m ? m[1] : '';
}

function inferJsonlStatus(eventsFile, mtimeSec) {
  if (!eventsFile) return 'running';
  try {
    const st = statSync(eventsFile);
    if (!st.isFile()) return 'running';
    const tailSize = Math.min(st.size, 4096);
    const fd = openSync(eventsFile, 'r');
    let tail = '';
    try {
      const buf = Buffer.alloc(tailSize);
      const bytesRead = readSync(fd, buf, 0, tailSize, Math.max(0, st.size - tailSize));
      tail = buf.subarray(0, bytesRead).toString('utf8');
    } finally {
      closeSync(fd);
    }
    if (tail.includes('"type":"turn.completed"') || tail.includes('"type": "turn.completed"')) {
      return 'completed';
    }
    if (tail.includes('"type":"turn.failed"') || tail.includes('"type": "turn.failed"')) {
      return 'failed';
    }
  } catch {}
  if (Date.now() / 1000 - mtimeSec < 180) return 'running';
  return 'stopped';
}

function scanBrainScratchTasks() {
  if (!existsSync(BRAIN_DIR)) return [];
  const out = [];
  let convEntries = [];
  try {
    convEntries = readdirSync(BRAIN_DIR, { withFileTypes: true });
  } catch {
    return [];
  }

  for (const convEnt of convEntries) {
    if (!convEnt.isDirectory()) continue;
    const scratchDir = join(BRAIN_DIR, convEnt.name, 'scratch');
    let files = [];
    try {
      files = readdirSync(scratchDir, { withFileTypes: true });
    } catch {
      continue;
    }

    const fileMap = new Map();
    for (const f of files) {
      if (f.isFile()) fileMap.set(f.name, join(scratchDir, f.name));
    }

    for (const f of files) {
      if (!f.isFile() || !f.name.endsWith('-events.jsonl')) continue;
      const stem = f.name.slice(0, -'-events.jsonl'.length);
      const evPath = join(scratchDir, f.name);
      let mtimeSec = Date.now() / 1000;
      let btimeSec = mtimeSec;
      try {
        const st = statSync(evPath);
        mtimeSec = st.mtimeMs / 1000;
        btimeSec = (st.birthtimeMs || st.ctimeMs || st.mtimeMs) / 1000;
      } catch {}

      let summaryPath = fileMap.get(`${stem}-summary.md`) || '';
      let taskName = stem;
      if (!summaryPath) {
        const prefix = `${stem}-`;
        for (const [fn, fp] of fileMap.entries()) {
          if (fn.startsWith(prefix) && fn.endsWith('-summary.md')) {
            summaryPath = fp;
            taskName = fn.slice(0, -'-summary.md'.length);
            break;
          }
        }
      }
      let specPath =
        fileMap.get(`${stem}-spec.md`) || fileMap.get(`${taskName}-spec.md`) || '';
      if (!specPath) {
        const prefix = `${stem}-`;
        for (const [fn, fp] of fileMap.entries()) {
          if (fn.startsWith(prefix) && fn.endsWith('-spec.md')) {
            specPath = fp;
            if (taskName === stem) taskName = fn.slice(0, -'-spec.md'.length);
            break;
          }
        }
      }

      const status = inferJsonlStatus(evPath, mtimeSec);
      out.push({
        run_id: `scratch:${convEnt.name}::${stem}`,
        task_name: taskName,
        work_dir: scratchDir,
        spec_file: specPath,
        summary_file: summaryPath,
        events_file: evPath,
        model: '',
        effort: '',
        tier: '',
        sandbox: 'remote',
        conversation_id: convEnt.name,
        resume_last: taskName.includes('-rework-'),
        pid: 0,
        status,
        started_at: btimeSec,
        ended_at: status === 'running' ? null : mtimeSec,
        exit_code: status === 'completed' ? 0 : status === 'failed' ? 1 : null,
        source: 'brain_scratch',
      });
    }
  }
  return out;
}

function discoverCodexProjectDirs() {
  const dirs = [];
  if (!existsSync(CODEX_CONFIG)) return dirs;
  try {
    const raw = readFileSync(CODEX_CONFIG, 'utf8');
    for (const line of raw.split(/\r?\n/)) {
      const m = PROJECT_HEADER_RE.exec(line.trim());
      if (m) {
        const p = m[1];
        if (existsSync(p) && !dirs.includes(p)) dirs.push(p);
      }
    }
  } catch {}
  return dirs;
}

function scanWorkspaceTasks(workDir) {
  const tasksDir = join(workDir, '.codex-tasks');
  let entries = [];
  try {
    entries = readdirSync(tasksDir, { withFileTypes: true });
  } catch {
    return [];
  }

  const grouped = new Map();
  const absWorkDir = resolve(workDir);
  for (const ent of entries) {
    if (!ent.isFile()) continue;
    const name = ent.name;
    let stem = '';
    let role = '';
    if (name.endsWith('-events.jsonl')) {
      stem = name.slice(0, -'-events.jsonl'.length);
      role = 'events_file';
    } else if (name.endsWith('-summary.md')) {
      stem = name.slice(0, -'-summary.md'.length);
      role = 'summary_file';
    } else if (name.endsWith('-spec.md')) {
      stem = name.slice(0, -'-spec.md'.length);
      role = 'spec_file';
    } else if (name.endsWith('.md') && name.includes('-rework-')) {
      stem = name.slice(0, -'.md'.length);
      role = 'spec_file';
    } else {
      continue;
    }

    const fullPath = join(tasksDir, name);
    let mtimeSec = 0;
    try {
      mtimeSec = statSync(fullPath).mtimeMs / 1000;
    } catch {}

    let rec = grouped.get(stem);
    if (!rec) {
      rec = {
        run_id: `fs:${absWorkDir}::${stem}`,
        task_name: stem,
        work_dir: absWorkDir,
        spec_file: '',
        summary_file: '',
        events_file: '',
        model: '',
        effort: '',
        tier: '',
        sandbox: '',
        conversation_id: '',
        resume_last: stem.includes('-rework-'),
        pid: 0,
        status: 'completed',
        started_at: mtimeSec,
        ended_at: mtimeSec,
        exit_code: 0,
        source: 'workspace',
      };
      grouped.set(stem, rec);
    }
    rec[role] = fullPath;
    if (mtimeSec > (rec.ended_at || 0)) rec.ended_at = mtimeSec;
    if (mtimeSec && (!rec.started_at || mtimeSec < rec.started_at)) rec.started_at = mtimeSec;
  }

  const out = [];
  for (const rec of grouped.values()) {
    if (rec.events_file || rec.summary_file || rec.spec_file) {
      if (!rec.summary_file && !rec.events_file) rec.status = 'spec_only';
      out.push(rec);
    }
  }
  return out;
}

function loadRuns(extraWorkDirs = []) {
  const runs = [];
  const seenKeys = new Set();
  const knownDirs = new Set();

  if (existsSync(DEFAULT_REGISTRY)) {
    try {
      const raw = JSON.parse(readFileSync(DEFAULT_REGISTRY, 'utf8'));
      if (Array.isArray(raw)) {
        for (const r of raw) {
          if (!r || typeof r !== 'object') continue;
          const item = { ...r };
          const wd = item.work_dir ? resolve(item.work_dir) : '';
          if (wd) {
            item.work_dir = wd;
            knownDirs.add(wd);
          }
          if (!item.conversation_id) {
            item.conversation_id =
              inferConversationIdFromPath(item.events_file) ||
              inferConversationIdFromPath(item.work_dir) ||
              '';
          }
          if (item.status === 'running') {
            const pidVal = item.pid;
            if (typeof pidVal === 'number' && pidVal > 1) {
              if (!pidIsAlive(pidVal)) {
                const summaryExists = Boolean(item.summary_file && existsSync(item.summary_file));
                item.status = summaryExists ? 'completed' : 'stopped';
                if (!item.ended_at) {
                  const ef = item.events_file || item.summary_file || '';
                  try {
                    item.ended_at = ef && existsSync(ef) ? statSync(ef).mtimeMs / 1000 : item.started_at;
                  } catch {
                    item.ended_at = item.started_at;
                  }
                }
              }
            } else {
              const ef = item.events_file || '';
              if (ef && existsSync(ef)) {
                try {
                  const mtimeSec = statSync(ef).mtimeMs / 1000;
                  item.status = inferJsonlStatus(ef, mtimeSec);
                  if (item.status !== 'running' && !item.ended_at) item.ended_at = mtimeSec;
                } catch {}
              }
            }
          }
          item.source = 'registry';
          runs.push(item);
          seenKeys.add(`${wd}|${item.events_file || ''}|${item.summary_file || ''}`);
        }
      }
    } catch {}
  }

  const scanDirs = [];
  const addScanDir = (d) => {
    if (!d) return;
    const abs = resolve(d);
    if (!scanDirs.includes(abs) && existsSync(abs)) scanDirs.push(abs);
  };
  for (const d of extraWorkDirs) addScanDir(d);
  for (const d of knownDirs) addScanDir(d);
  for (const d of discoverCodexProjectDirs()) addScanDir(d);

  for (const d of scanDirs) {
    for (const fsRun of scanWorkspaceTasks(d)) {
      const key = `${fsRun.work_dir}|${fsRun.events_file || ''}|${fsRun.summary_file || ''}`;
      const dup = runs.some(
        (r) =>
          r.work_dir === fsRun.work_dir &&
          ((fsRun.events_file && r.events_file === fsRun.events_file) ||
            (fsRun.summary_file && r.summary_file === fsRun.summary_file) ||
            (fsRun.spec_file && r.spec_file === fsRun.spec_file && !fsRun.events_file)),
      );
      if (dup || seenKeys.has(key)) continue;
      seenKeys.add(key);
      runs.push(fsRun);
    }
  }

  for (const scRun of scanBrainScratchTasks()) {
    const evAbs = resolve(scRun.events_file);
    const existing = runs.find((r) => r.events_file && resolve(r.events_file) === evAbs);
    if (existing) {
      if (existing.source === 'registry' && (!existing.pid || existing.pid <= 1)) {
        existing.status = scRun.status;
        if (scRun.ended_at) existing.ended_at = scRun.ended_at;
        if (!existing.summary_file && scRun.summary_file) existing.summary_file = scRun.summary_file;
        if (!existing.spec_file && scRun.spec_file) existing.spec_file = scRun.spec_file;
      }
      continue;
    }
    runs.push(scRun);
  }

  runs.sort((a, b) => {
    const ra = a.status === 'running' ? 1 : 0;
    const rb = b.status === 'running' ? 1 : 0;
    if (ra !== rb) return rb - ra;
    const ta = Number(a.started_at || a.ended_at || 0);
    const tb = Number(b.started_at || b.ended_at || 0);
    return tb - ta;
  });

  const now = Date.now() / 1000;
  return runs.slice(0, 80).map((r) => {
    const wd = r.work_dir || '';
    const evFile = r.events_file || '';
    let hasEvents = false;
    let evSize = 0;
    if (evFile) {
      try {
        const st = statSync(evFile);
        if (st.isFile()) {
          hasEvents = true;
          evSize = st.size;
        }
      } catch {}
    }
    const started = Number(r.started_at || 0);
    const ended = Number(r.ended_at || 0);
    const elapsed =
      r.status === 'running' && started
        ? Math.max(0, now - started)
        : started && ended >= started
          ? Math.max(0, ended - started)
          : 0;
    return {
      run_id: r.run_id || '',
      task_name: r.task_name || 'untitled',
      work_dir: wd,
      repo_name: wd ? basename(wd.replace(/\/+$/, '')) : '',
      status: r.status || 'unknown',
      model: r.model || '',
      effort: r.effort || '',
      tier: r.tier || '',
      sandbox: r.sandbox || '',
      conversation_id: r.conversation_id || '',
      resume_last: Boolean(r.resume_last),
      resumed_from: r.resumed_from || '',
      thread_id: r.thread_id || '',
      started_at: started,
      ended_at: ended,
      elapsed_sec: Math.round(elapsed * 10) / 10,
      exit_code: r.exit_code ?? null,
      has_events: hasEvents,
      events_bytes: evSize,
      events_file: evFile,
      spec_file: r.spec_file || '',
      summary_file: r.summary_file || '',
      source: r.source || 'registry',
    };
  });
}

function buildConversationSummaries(allRuns) {
  const byConv = new Map();
  for (const r of allRuns) {
    const cid = r.conversation_id || '';
    if (!cid) continue;
    let entry = byConv.get(cid);
    if (!entry) {
      entry = {
        conversation_id: cid,
        short_id: cid.slice(0, 8),
        latest_task_name: r.task_name,
        latest_status: r.status,
        repo_name: r.repo_name,
        running_count: 0,
        total_count: 0,
        latest_ts: Number(r.started_at || r.ended_at || 0),
      };
      byConv.set(cid, entry);
    }
    entry.total_count += 1;
    if (r.status === 'running') entry.running_count += 1;
  }
  return Array.from(byConv.values()).slice(0, 12);
}

function parseEvents(eventsFile, workDir) {
  const empty = {
    thread_id: '',
    timeline: [],
    touched_files: [],
    todo_items: [],
    usage: {
      input_tokens: 0,
      cached_input_tokens: 0,
      output_tokens: 0,
      reasoning_output_tokens: 0,
    },
    command_count: 0,
    command_failed: 0,
    turn_failed: null,
    raw_event_count: 0,
  };
  if (!eventsFile) return empty;
  let st;
  try {
    st = statSync(eventsFile);
    if (!st.isFile()) return empty;
  } catch {
    return empty;
  }

  const cacheKey = `${st.mtimeMs}:${st.size}:${workDir}`;
  const cached = parsedCache.get(eventsFile);
  if (cached && cached.key === cacheKey) return cached.parsed;

  let rawLines = [];
  try {
    rawLines = readFileSync(eventsFile, 'utf8').split(/\r?\n/);
  } catch {
    return empty;
  }

  const timeline = [];
  const byId = new Map();
  const touchedFiles = new Map();
  let todoItems = [];
  let threadId = '';
  const usage = {
    input_tokens: 0,
    cached_input_tokens: 0,
    output_tokens: 0,
    reasoning_output_tokens: 0,
  };
  let cmdSeq = 0;
  let cmdFailed = 0;
  let turnFailed = null;
  let rawEventCount = 0;

  const maxOutputChars = 16_000;
  const totalOutputBudget = 260_000;
  let usedOutputChars = 0;

  for (let idx = 0; idx < rawLines.length; idx++) {
    const s = rawLines[idx].trim();
    if (!s) continue;
    rawEventCount += 1;
    if (!s.startsWith('{')) {
      timeline.push({
        id: `warn_${idx}`,
        kind: 'warning',
        status: 'completed',
        text: s.slice(0, 800),
      });
      continue;
    }
    let ev;
    try {
      ev = JSON.parse(s);
    } catch {
      continue;
    }
    if (!ev || typeof ev !== 'object') continue;

    const evType = ev.type || '';
    if (evType === 'thread.started') {
      threadId = String(ev.thread_id || '');
      continue;
    }
    if (evType === 'turn.completed') {
      const u = ev.usage || {};
      for (const k of Object.keys(usage)) {
        if (typeof u[k] === 'number') usage[k] += u[k];
      }
      continue;
    }
    if (evType === 'turn.failed') {
      const err = ev.error;
      const msg = err && typeof err === 'object' ? String(err.message || JSON.stringify(err)) : String(err || '');
      turnFailed = msg;
      timeline.push({ id: `turn_failed_${idx}`, kind: 'error', status: 'failed', text: msg.slice(0, 1200) });
      continue;
    }
    if (evType === 'error') {
      const msg = String(ev.message || JSON.stringify(ev));
      timeline.push({ id: `err_${idx}`, kind: 'error', status: 'failed', text: msg.slice(0, 1200) });
      continue;
    }
    if (evType !== 'item.started' && evType !== 'item.updated' && evType !== 'item.completed') {
      continue;
    }

    const item = ev.item || {};
    const itype = item.type || '';
    const iid = String(item.id || `item_${idx}`);

    if (itype === 'agent_message') {
      if (evType === 'item.completed') {
        const text = String(item.text || '').trim();
        if (text) timeline.push({ id: iid, kind: 'message', status: 'completed', text: text.slice(0, 16_000) });
      }
      continue;
    }
    if (itype === 'reasoning') {
      if (evType === 'item.completed') {
        const text = String(item.text || '').trim();
        if (text) timeline.push({ id: iid, kind: 'reasoning', status: 'completed', text: text.slice(0, 8_000) });
      }
      continue;
    }
    if (itype === 'todo_list') {
      const items = Array.isArray(item.items) ? item.items : [];
      todoItems = items
        .filter((t) => t && typeof t === 'object')
        .map((t) => ({ text: String(t.text || ''), completed: Boolean(t.completed) }));
      continue;
    }
    if (itype === 'command_execution') {
      const rawCmd = String(item.command || '');
      const unwrapped = unwrapShellCommand(rawCmd);
      const { summary: shortCmd, cmdLines } = summarizeCommand(rawCmd);
      let entry = byId.get(iid);
      if (!entry) {
        cmdSeq += 1;
        entry = {
          id: iid,
          seq: cmdSeq,
          kind: 'command',
          status: 'running',
          summary: shortCmd,
          cmd_lines: cmdLines,
          full_command: unwrapped.slice(0, 16_000),
          output: '',
          output_lines: 0,
          output_truncated: false,
          exit_code: null,
        };
        byId.set(iid, entry);
        timeline.push(entry);
      }
      if (evType === 'item.completed') {
        const exitCode = item.exit_code ?? null;
        entry.exit_code = exitCode;
        if (exitCode === null || exitCode === 0) {
          entry.status = 'completed';
        } else {
          entry.status = 'failed';
          cmdFailed += 1;
        }
        const rawOut = String(item.aggregated_output || '');
        entry.output_lines = rawOut ? rawOut.split(/\r?\n/).length : 0;
        const allow = Math.min(maxOutputChars, Math.max(0, totalOutputBudget - usedOutputChars));
        if (rawOut.length > allow) {
          if (entry.status === 'failed' && allow > 200) {
            entry.output = '… (earlier output truncated)\n' + rawOut.slice(-(allow - 40));
          } else if (allow > 400) {
            const half = Math.floor(allow / 2) - 30;
            entry.output =
              rawOut.slice(0, half) +
              '\n… (middle output truncated; see full events.jsonl) …\n' +
              rawOut.slice(-half);
          } else {
            entry.output = rawOut.slice(0, allow);
          }
          entry.output_truncated = true;
        } else {
          entry.output = rawOut;
        }
        usedOutputChars += entry.output.length;
      }
      continue;
    }
    if (itype === 'file_change') {
      if (evType === 'item.completed') {
        const changes = Array.isArray(item.changes) ? item.changes : [];
        const statusStr = String(item.status || 'completed');
        const fileEntries = [];
        for (const ch of changes) {
          if (!ch || typeof ch !== 'object') continue;
          const absP = String(ch.path || '');
          const rp = relPath(absP, workDir);
          const kind = String(ch.kind || 'update').toLowerCase();
          const fe = { path: absP, rel_path: rp, uri: absP ? toFileUri(absP) : '', kind };
          fileEntries.push(fe);
          if (rp) touchedFiles.set(rp, fe);
        }
        timeline.push({
          id: iid,
          kind: 'file_change',
          status: statusStr === 'failed' ? 'failed' : 'completed',
          files: fileEntries,
        });
      }
      continue;
    }
    if (itype === 'mcp_tool_call') {
      const label = [item.server || '', item.tool || ''].filter(Boolean).join('.');
      let entry = byId.get(iid);
      if (!entry) {
        entry = { id: iid, kind: 'mcp', status: 'running', label, error: null };
        byId.set(iid, entry);
        timeline.push(entry);
      }
      if (evType === 'item.completed') {
        entry.status = item.error ? 'failed' : 'completed';
        entry.error = item.error ? String(item.error).slice(0, 600) : null;
      }
      continue;
    }
    if (itype === 'web_search') {
      let entry = byId.get(iid);
      if (!entry) {
        entry = {
          id: iid,
          kind: 'web_search',
          status: evType === 'item.completed' ? 'completed' : 'running',
          query: String(item.query || ''),
        };
        byId.set(iid, entry);
        timeline.push(entry);
      } else if (evType === 'item.completed') {
        entry.status = 'completed';
      }
      continue;
    }
    if (itype === 'error') {
      timeline.push({
        id: iid,
        kind: 'error',
        status: 'failed',
        text: String(item.message || JSON.stringify(item)).slice(0, 1200),
      });
    }
  }

  let finalTimeline = timeline;
  if (timeline.length > 250) {
    finalTimeline = [
      {
        id: 'truncated_head',
        kind: 'warning',
        status: 'completed',
        text: `Showing latest 250 of ${timeline.length} timeline items (full stream saved in events.jsonl).`,
      },
      ...timeline.slice(-250),
    ];
  }

  const parsed = {
    thread_id: threadId,
    timeline: finalTimeline,
    touched_files: Array.from(touchedFiles.values()),
    todo_items: todoItems,
    usage,
    command_count: cmdSeq,
    command_failed: cmdFailed,
    turn_failed: turnFailed,
    raw_event_count: rawEventCount,
  };

  if (parsedCache.size >= MAX_PARSED_CACHE) {
    const firstKey = parsedCache.keys().next().value;
    if (firstKey) parsedCache.delete(firstKey);
  }
  parsedCache.set(eventsFile, { key: cacheKey, parsed });
  return parsed;
}

function runGit(workDir, args, timeout = 4000) {
  try {
    return execFileSync('git', ['-C', workDir, ...args], {
      encoding: 'utf8',
      timeout,
      maxBuffer: 4 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
  } catch {
    return null;
  }
}

function getGitStatus(workDir) {
  if (!workDir || !existsSync(workDir)) return { is_git: false, branch: '', files: [] };
  const branchRaw = runGit(workDir, ['rev-parse', '--abbrev-ref', 'HEAD'], 3000);
  if (branchRaw === null) return { is_git: false, branch: '', files: [] };
  const branch = branchRaw.trim();
  const stRaw = runGit(workDir, ['status', '--porcelain'], 4000) || '';
  const numstatMap = new Map();

  const mergeNumstat = (out) => {
    if (!out) return;
    for (const ln of out.split(/\r?\n/)) {
      const parts = ln.split('\t');
      if (parts.length < 3) continue;
      const a = /^\d+$/.test(parts[0]) ? Number(parts[0]) : null;
      const d = /^\d+$/.test(parts[1]) ? Number(parts[1]) : null;
      const prev = numstatMap.get(parts[2]) || [0, 0];
      numstatMap.set(parts[2], [
        a !== null && prev[0] !== null ? prev[0] + a : a,
        d !== null && prev[1] !== null ? prev[1] + d : d,
      ]);
    }
  };
  mergeNumstat(runGit(workDir, ['diff', '--numstat'], 4000));
  mergeNumstat(runGit(workDir, ['diff', '--cached', '--numstat'], 4000));

  const files = [];
  for (const ln of stRaw.split(/\r?\n/)) {
    if (ln.length < 4) continue;
    const code = ln.slice(0, 2);
    let pathPart = ln.slice(3).trim();
    if (pathPart.includes(' -> ')) pathPart = pathPart.split(' -> ', 2)[1];
    if (pathPart.startsWith('"') && pathPart.endsWith('"')) pathPart = pathPart.slice(1, -1);
    const absP = join(workDir, pathPart);
    let [added, deleted] = numstatMap.get(pathPart) || [null, null];
    if (code === '??' && existsSync(absP)) {
      try {
        const { text } = readTextCapped(absP, 200_000);
        added = (text.match(/\n/g) || []).length;
        deleted = 0;
      } catch {}
    }
    files.push({
      code: code.trim() || 'M',
      rel_path: pathPart,
      abs_path: absP,
      uri: toFileUri(absP),
      added,
      deleted,
    });
    if (files.length >= 120) break;
  }
  return { is_git: true, branch, files };
}

function getDiff(workDir, targetRel = '') {
  if (!workDir || !existsSync(workDir)) return { diff: '', truncated: false, is_untracked: false };
  const maxChars = 180_000;
  if (targetRel) {
    const absP = resolve(workDir, targetRel);
    const absW = resolve(workDir);
    if (absP !== absW && !absP.startsWith(absW + sep)) {
      return { diff: 'Invalid path outside work_dir.', truncated: false, is_untracked: false };
    }
    let diffText = runGit(workDir, ['diff', 'HEAD', '--', targetRel], 5000) || '';
    if (!diffText) diffText = runGit(workDir, ['diff', '--', targetRel], 5000) || '';
    if (!diffText && existsSync(absP)) {
      const { text, truncated } = readTextCapped(absP, 120_000);
      const lines = text.split(/\r?\n/);
      const header = `--- /dev/null\n+++ b/${targetRel}\n@@ -0,0 +1,${lines.length} @@\n`;
      return {
        diff: header + lines.map((l) => '+' + l).join('\n'),
        truncated,
        is_untracked: true,
      };
    }
    return {
      diff: diffText.slice(0, maxChars),
      truncated: diffText.length > maxChars,
      is_untracked: false,
    };
  }
  let diffText = runGit(workDir, ['diff', 'HEAD'], 5000) || '';
  if (!diffText) diffText = runGit(workDir, ['diff'], 5000) || '';
  return {
    diff: diffText.slice(0, maxChars),
    truncated: diffText.length > maxChars,
    is_untracked: false,
  };
}

function matchRun(runs, { runId = '', eventsFile = '', taskName = '', workDir = '', conversationId = '' }) {
  if (runId && !runId.startsWith('pending:')) {
    const found = runs.find((r) => r.run_id === runId);
    if (found) return found;
  }
  if (eventsFile) {
    const absEv = resolve(eventsFile);
    const found = runs.find((r) => r.events_file && resolve(r.events_file) === absEv);
    if (found) return found;
  }
  const normWd = workDir ? resolve(workDir) : '';
  if (taskName) {
    if (normWd) {
      const found = runs.find((r) => r.task_name === taskName && r.work_dir === normWd);
      if (found) return found;
    }
    const found = runs.find((r) => r.task_name === taskName);
    if (found) return found;
  }
  if (conversationId) {
    const found = runs.find((r) => r.conversation_id === conversationId);
    if (found) return found;
  }
  return null;
}

function getRunDetail(query) {
  const runId = String(query.run_id || '');
  const workDir = String(query.work_dir || '');
  const eventsFile = String(query.events_file || '');
  const taskName = String(query.task_name || '');
  const conversationId = String(query.conversation_id || '');
  const strictBinding = query.strict_binding === '1' || query.strict_binding === true;
  const conversationOnly = query.conversation_only === '1' || query.conversation_only === true;
  const includeDocs = query.include_docs !== '0' && query.include_docs !== false;

  const extraDirs = [];
  if (workDir) extraDirs.push(workDir);
  if (query.workspace_uris) {
    for (const raw of String(query.workspace_uris).split(',')) {
      const fsPath = uriToFsPath(raw.trim());
      if (fsPath) extraDirs.push(fsPath);
    }
  }

  const allRuns = loadRuns(extraDirs);
  const allRunsCount = allRuns.length;
  const conversations = buildConversationSummaries(allRuns);

  let runs;
  if (conversationOnly) {
    if (conversationId) {
      runs = allRuns.filter((r) => r.conversation_id === conversationId);
    } else if (eventsFile || taskName || runId) {
      const matched = matchRun(allRuns, { runId, eventsFile, taskName, workDir });
      if (matched?.conversation_id) {
        runs = allRuns.filter((r) => r.conversation_id === matched.conversation_id);
      } else if (matched) {
        runs = [matched];
      } else {
        runs = [];
      }
    } else {
      runs = [];
    }
  } else {
    runs = allRuns;
  }

  let selected = matchRun(runs, { runId, eventsFile, taskName, workDir, conversationId });
  if (!selected && runId && !runId.startsWith('pending:') && !conversationOnly) {
    selected = matchRun(allRuns, { runId });
  }
  if (!selected && !strictBinding && runs.length > 0) {
    selected = runs[0];
  }
  if (selected && !runs.some((r) => r.run_id === selected.run_id)) {
    runs = [selected, ...runs];
  }

  if (!selected) {
    return {
      run: null,
      runs,
      all_runs_count: allRunsCount,
      conversations,
      parsed: null,
      git: { is_git: false, branch: '', files: [] },
      spec_text: '',
      summary_text: '',
      server_time: Date.now() / 1000,
    };
  }

  const parsed = parseEvents(selected.events_file || '', selected.work_dir || '');
  const git = getGitStatus(selected.work_dir || '');
  const spec = includeDocs ? readTextCapped(selected.spec_file || '', 48_000) : { text: '', truncated: false };
  const summary = includeDocs ? readTextCapped(selected.summary_file || '', 48_000) : { text: '', truncated: false };
  let summaryText = summary.text;
  if (includeDocs && !summaryText && parsed.timeline?.length) {
    for (let i = parsed.timeline.length - 1; i >= 0; i--) {
      if (parsed.timeline[i].kind === 'message' && parsed.timeline[i].text) {
        summaryText = String(parsed.timeline[i].text);
        break;
      }
    }
  }

  return {
    run: selected,
    runs,
    all_runs_count: allRunsCount,
    conversations,
    parsed,
    git,
    spec_text: spec.text,
    spec_truncated: spec.truncated,
    summary_text: summaryText,
    summary_truncated: summary.truncated,
    server_time: Date.now() / 1000,
  };
}

const app = new SidecarApp();

app.page('/', () => {
  const html = existsSync(SIDECAR_HTML_PATH)
    ? readFileSync(SIDECAR_HTML_PATH, 'utf8')
    : '<!doctype html><html><body>Codex Monitor UI missing (run bin/build-app-html.py)</body></html>';
  return new Response(html, { contentType: 'text/html; charset=utf-8' });
});

app.api('/api/run', (data) => getRunDetail(data || {}), 'GET');
app.api('/api/runs', (data) => ({ runs: loadRuns(data?.work_dir ? [data.work_dir] : []), server_time: Date.now() / 1000 }), 'GET');
app.api('/api/diff', (data) => getDiff(String(data?.work_dir || ''), String(data?.rel_path || '')), 'GET');

app.run();
