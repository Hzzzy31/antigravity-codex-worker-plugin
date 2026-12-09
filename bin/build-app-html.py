#!/usr/bin/env python3
"""
Bundle vendored `@modelcontextprotocol/ext-apps` (`app-with-deps.js`) and
`ui/app-template.html` into a self-contained single-file HTML document
(`ui/app.html`) compliant with Antigravity's strict `default-src 'none'` CSP.
"""

from __future__ import annotations

import os
import re
import sys

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui")
SDK_PATH = os.path.join(UI_DIR, "ext-apps-with-deps.js")
TPL_PATH = os.path.join(UI_DIR, "app-template.html")
OUT_PATH = os.path.join(UI_DIR, "app.html")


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

    # Wrap in an IIFE so minified variable names inside the SDK never clash with app code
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

    placeholder = "/* __INLINE_EXT_APPS_SDK__ */"
    if placeholder not in tpl:
        raise RuntimeError(f"Placeholder {placeholder} not found in {TPL_PATH}")

    bundled_sdk = transform_sdk(sdk_raw)
    final_html = tpl.replace(placeholder, bundled_sdk, 1)

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(final_html)

    size_kb = os.path.getsize(OUT_PATH) / 1024.0
    print(f"Built {OUT_PATH} ({size_kb:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
