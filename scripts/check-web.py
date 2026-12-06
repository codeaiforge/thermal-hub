#!/usr/bin/env python3
"""Syntax-check the dashboard's inline JavaScript with `node --check` (used in CI)."""

import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
html = open(os.path.join(ROOT, "src", "thermalhub", "web", "index.html"), encoding="utf-8").read()
scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
if not scripts:
    sys.exit("no inline <script> found")
for i, js in enumerate(scripts + [open(os.path.join(ROOT, "src", "thermalhub", "web", "sw.js")).read()]):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(js)
    r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
    os.unlink(f.name)
    if r.returncode:
        sys.exit(f"script {i}: {r.stderr}")
print(f"ok: {len(scripts)} inline script(s) + sw.js")
