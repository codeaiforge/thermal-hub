#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Switch off OpenRGB detectors whose name contains a word (default: NZXT).

OpenRGB keeps {"Detectors": {"detectors": {"<name>": true|false}}} in OpenRGB.json and fills the
list on its first start. Exit 0 when the list was found (and updated), 1 otherwise.
Usage: openrgb-detectors.py <OpenRGB.json> [WORD ...]
"""

import json
import os
import sys


def main():
    path, words = sys.argv[1], [w.lower() for w in (sys.argv[2:] or ["NZXT"])]
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print(f"cannot read {path}: {e}", file=sys.stderr)
        return 1
    det = data.get("Detectors", {}).get("detectors")
    if not isinstance(det, dict) or not det:
        print("no detector list in OpenRGB.json yet", file=sys.stderr)
        return 1
    changed = [k for k in det if any(w in k.lower() for w in words) and det[k] is not False]
    for k in changed:
        det[k] = False
    if changed:
        tmp = path + ".thermalhub.tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=4)
        os.replace(tmp, path)
    print(f"disabled {len(changed)} detector(s): {', '.join(changed) or 'none needed'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
