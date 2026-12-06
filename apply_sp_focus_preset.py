#!/usr/bin/env python3
"""Apply the Focus-Mode-only AppFeatures preset to a running Super Productivity
instance via the SP-MCP v2.0.0 bridge plugin (no manual toggle clicking).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    data_dir = Path(
        os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    )
    base = data_dir / "super-productivity-mcp"
    cmd_dir = base / "plugin_commands"
    resp_dir = base / "plugin_responses"
    cmd_dir.mkdir(parents=True, exist_ok=True)
    resp_dir.mkdir(parents=True, exist_ok=True)

    cmd_id = f"apply_focus_only_{int(time.time() * 1000)}_{os.getpid()}"
    cmd_file = cmd_dir / f"{cmd_id}.json"
    resp_file = resp_dir / f"{cmd_id}_response.json"
    cmd_file.write_text(
        json.dumps({"id": cmd_id, "action": "applyFocusOnlyConfig"}, indent=2),
        encoding="utf-8",
    )

    for _ in range(40):
        if resp_file.exists():
            data = json.loads(resp_file.read_text(encoding="utf-8"))
            resp_file.unlink(missing_ok=True)
            print(json.dumps(data, indent=2))
            return 0 if data.get("success") else 1
        time.sleep(0.25)

    print(
        json.dumps(
            {
                "success": False,
                "error": (
                    "Timed out waiting for SP-MCP v2.0.0 plugin. "
                    "Upload plugin.zip (v2.0.0) in Settings -> Plugins first."
                ),
            }
        ),
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
