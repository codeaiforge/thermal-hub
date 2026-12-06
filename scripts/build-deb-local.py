#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a .deb from packaging/nfpm.yaml with plain dpkg-deb — for local testing without nfpm.

Release packages are built by nfpm in CI (.github/workflows/release.yml); this script reads the
same nfpm.yaml so the file layout and maintainer scripts can be checked on any Debian system.

Usage: VERSION=0.1.0 scripts/build-deb-local.py [outdir]
"""

import os
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    version = os.environ.get("VERSION", "0.0.0-dev")
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist"))
    with open(os.path.join(ROOT, "packaging", "nfpm.yaml")) as f:
        cfg = yaml.safe_load(f)
    deb = cfg.get("overrides", {}).get("deb", {})
    stage = tempfile.mkdtemp(prefix="thermalhub-deb-")
    os.chmod(stage, 0o755)
    try:
        for item in cfg["contents"]:
            src, dst, kind = item["src"], item["dst"].rstrip("/"), item.get("type")
            target = os.path.join(stage, dst.lstrip("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if kind == "symlink":
                os.symlink(src, target)
                continue
            path = os.path.join(ROOT, src)
            if kind == "tree":
                shutil.copytree(path, target, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(path, target)
                mode = item.get("file_info", {}).get("mode")
                os.chmod(target, mode if isinstance(mode, int) else int(str(mode), 8) if mode else 0o644)
        debian = os.path.join(stage, "DEBIAN")
        os.makedirs(debian)
        for nf, deb_name in (("postinstall", "postinst"), ("preremove", "prerm"), ("postremove", "postrm")):
            shutil.copy2(os.path.join(ROOT, cfg["scripts"][nf]), os.path.join(debian, deb_name))
            os.chmod(os.path.join(debian, deb_name), 0o755)
        desc = cfg["description"].strip().splitlines()
        control = [
            f"Package: {cfg['name']}",
            f"Version: {version}-{cfg.get('release', 1)}",
            f"Architecture: {cfg['arch']}",
            f"Maintainer: {cfg['maintainer']}",
            f"Section: {cfg.get('section', 'utils')}",
            f"Priority: {cfg.get('priority', 'optional')}",
            f"Homepage: {cfg['homepage']}",
            "Depends: " + ", ".join(deb.get("depends", cfg.get("depends", []))),
        ]
        if deb.get("recommends"):
            control.append("Recommends: " + ", ".join(deb["recommends"]))
        control.append("Description: " + desc[0])
        control += [" " + (line if line.strip() else ".") for line in desc[1:]]
        with open(os.path.join(debian, "control"), "w") as f:
            f.write("\n".join(control) + "\n")
        os.makedirs(out, exist_ok=True)
        name = f"{cfg['name']}_{version}-{cfg.get('release', 1)}_{cfg['arch']}.deb"
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "-Zxz", "--build", stage, os.path.join(out, name)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        print(os.path.join(out, name))
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    main()
