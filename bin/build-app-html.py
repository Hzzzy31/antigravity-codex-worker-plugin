#!/usr/bin/env python3
"""
Build both UI bundles from the single source template `ui/app-template.html`:
1. `ui/app.html` — self-contained MCP App HTML with vendored
   `@modelcontextprotocol/ext-apps` inlined (strict `default-src 'none'` CSP).
2. `ui/app-sidecar.html` — native Antigravity Sidecar Web UI loading
   `/preload.js` for automatic `window.sidecar.conversationId` & live theme sync.
"""

from __future__ import annotations

import os
import re

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui")
SDK_PATH = os.path.join(UI_DIR, "ext-apps-with-deps.js")
TPL_PATH = os.path.join(UI_DIR, "app-template.html")
MCP_OUT_PATH = os.path.join(UI_DIR, "app.html")
SIDECAR_OUT_PATH = os.path.join(UI_DIR, "app-sidecar.html")

HEAD_PLACEHOLDER = "<!-- __HEAD_RUNTIME__ -->"
SDK_PLACEHOLDER = "/* __INLINE_EXT_APPS_SDK__ */"


def transform_sdk(sdk_js: str) -> str:
    """Convert trailing ES `export{a as b,...};` into a local const object."""
    idx = sdk_js.rfind("export{")
    if idx == -1:
        raise RuntimeError("Could not find trailing export{...} in ext-apps-with-deps.js")

    body = sdk_js[:idx]
    export_clause = sdk_js[idx:].strip()
    m = re.match(r"^export\{(.+)\};?$", export_clause, re.DOTALL)
    if not m:
        raise RuntimeError("Unexpected export clause format in ext-apps-with-deps.js")

    mappings = []
    for part in m.group(1).split(","):
        part = part.strip()
        if not part:
            continue
        if " as " in part:
            local_name, exported_name = [p.strip() for p in part.split(" as ", 1)]
            mappings.append(f"{exported_name}: {local_name}")
        else:
            mappings.append(f"{part}: {part}")

    wrapped = (
        "const __MCP_EXT_APPS__ = (() => {\n"
        + body
        + "\nreturn {"
        + ", ".join(mappings)
        + "};\n})();\n"
    )
    if "</script" in wrapped.lower():
        raise RuntimeError("SDK bundle unexpectedly contains </script tag")
    return wrapped


def main() -> int:
    with open(SDK_PATH, "r", encoding="utf-8") as f:
        sdk_raw = f.read()
    with open(TPL_PATH, "r", encoding="utf-8") as f:
        tpl = f.read()

    if HEAD_PLACEHOLDER not in tpl:
        raise RuntimeError(f"Placeholder {HEAD_PLACEHOLDER} not found in {TPL_PATH}")
    if SDK_PLACEHOLDER not in tpl:
        raise RuntimeError(f"Placeholder {SDK_PLACEHOLDER} not found in {TPL_PATH}")

    bundled_sdk = transform_sdk(sdk_raw)
    mcp_html = (
        tpl.replace(HEAD_PLACEHOLDER, "", 1)
        .replace(SDK_PLACEHOLDER, 'const __CODEX_MONITOR_MODE__ = "mcp";\n' + bundled_sdk, 1)
    )
    with open(MCP_OUT_PATH, "w", encoding="utf-8") as f:
        f.write(mcp_html)

    sidecar_html = (
        tpl.replace(HEAD_PLACEHOLDER, '  <script src="/preload.js"></script>', 1)
        .replace(SDK_PLACEHOLDER, 'const __CODEX_MONITOR_MODE__ = "sidecar";\nconst __MCP_EXT_APPS__ = null;\n', 1)
    )
    with open(SIDECAR_OUT_PATH, "w", encoding="utf-8") as f:
        f.write(sidecar_html)

    mcp_kb = os.path.getsize(MCP_OUT_PATH) / 1024.0
    sc_kb = os.path.getsize(SIDECAR_OUT_PATH) / 1024.0
    print(f"Built {MCP_OUT_PATH} ({mcp_kb:.1f} KiB) and {SIDECAR_OUT_PATH} ({sc_kb:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
