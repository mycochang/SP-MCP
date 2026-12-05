#!/usr/bin/env python3
"""Minimal Distraction-Blocker MCP Server (SP-MCP v2).

Core responsibility: whole-machine & whole-screen distraction blocking
(`sp-block`, `focus-quiet`, `sp_screen_lock`, `focus_audio`).

Stage 1A migration contract with `arbor-ops`:
- All task/project/tag/board/habit write/CRUD tools are removed.
- `get_tasks`, `get_archived_tasks`, and `get_projects` remain read-only until
  the one-time Super Productivity -> arbor-ops export is verified (and
  `tax-sp-status` on iota-io is cut over), then removed in Stage 1B.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import mcp.server.stdio
import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions

import focus_audio
import sp_screen_lock

SP_BLOCK_BIN = os.environ.get(
    "SP_BLOCK_BIN", os.path.expanduser("~/.local/bin/sp-block")
)
FOCUS_QUIET_BIN = os.environ.get(
    "FOCUS_QUIET_BIN", os.path.expanduser("~/.local/bin/focus-quiet")
)
ACTIVE_BLOCK_PATH = Path(
    os.environ.get(
        "SP_ACTIVE_BLOCK_PATH",
        os.path.expanduser("~/.local/state/sp-mcp/active-block.json"),
    )
)


class DistractionBlockerMCPServer:
    def __init__(self) -> None:
        self.server = Server("super-productivity")
        self.audio_state = {"focus_index": 1}
        self.setup_directories()
        self.setup_logging()
        self.setup_tools()

    def setup_directories(self) -> None:
        if os.name == "nt":
            data_dir = os.environ.get(
                "APPDATA", os.path.expanduser("~/AppData/Roaming")
            )
        else:
            data_dir = os.environ.get(
                "XDG_DATA_HOME", os.path.expanduser("~/.local/share")
            )

        self.base_dir = Path(data_dir) / "super-productivity-mcp"
        self.command_dir = self.base_dir / "plugin_commands"
        self.response_dir = self.base_dir / "plugin_responses"

        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.command_dir.mkdir(parents=True, exist_ok=True)
        self.response_dir.mkdir(parents=True, exist_ok=True)

    def setup_logging(self) -> None:
        if logging.getLogger().handlers:
            return
        log_file = self.base_dir / "mcp_server.log"
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s - %(levelname)s - %(message)s",
            handlers=[logging.FileHandler(log_file), logging.StreamHandler(sys.stderr)],
        )

    def _normalize_track_alias(self, raw_name: str) -> str:
        track_name = raw_name.strip().lower()
        if track_name in ("ilya", "the ilya", "prosti", "ilya prosti"):
            return "ilya-gadaev-prosti"
        if "justin" in track_name or "sung" in track_name:
            if "3hour" in track_name:
                return track_name
            if "1" in track_name:
                return "justin-sung-focus-1"
            if "2" in track_name:
                return "justin-sung-focus-2"
            if "3" in track_name:
                return "justin-sung-focus-3"
            chosen = f"justin-sung-focus-{self.audio_state['focus_index']}"
            self.audio_state["focus_index"] = (self.audio_state["focus_index"] % 3) + 1
            return chosen
        return track_name

    def setup_tools(self) -> None:
        @self.server.list_tools()
        async def handle_list_tools() -> list[types.Tool]:
            return [
                types.Tool(
                    name="block_start",
                    description=(
                        "Start a distraction-blocked focus block via sp-block: "
                        "arms KDE Do Not Disturb, kills/suppresses ZapZap & Signal, "
                        "logs the commitment, optionally starts Bluetooth focus audio "
                        "and Google Calendar blocking."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "commitment": {
                                "type": "string",
                                "description": "Single concrete commitment for this focus block",
                            },
                            "minutes": {
                                "type": "integer",
                                "description": "Planned duration in minutes (default: 25)",
                                "default": 25,
                                "minimum": 1,
                                "maximum": 240,
                            },
                            "quadrant": {
                                "type": "string",
                                "enum": ["Fire", "Boring", "Fun", "Chill", "Reset"],
                                "default": "Fun",
                            },
                            "track": {
                                "type": "string",
                                "description": "Optional focus audio track name (plays only if BT headphones connected)",
                            },
                            "t3_mode": {
                                "type": "string",
                                "enum": ["ceo", "econ", "tech", "trees", "break"],
                                "description": "Optional T3 sidebar focus mode to activate",
                            },
                            "no_audio": {"type": "boolean", "default": False},
                            "no_gcal": {"type": "boolean", "default": False},
                        },
                        "required": ["commitment"],
                    },
                ),
                types.Tool(
                    name="block_stop",
                    description=(
                        "Close the active focus block, release KDE DND, relaunch "
                        "ZapZap & Signal in tray, cancel audio auto-off timers, and "
                        "record the receipt to focus-blocks.jsonl."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "outcome": {
                                "type": "string",
                                "description": "Short concrete outcome summary",
                            },
                            "status": {
                                "type": "string",
                                "enum": ["closed", "partial", "pivoted", "reset"],
                                "description": "Block completion status",
                            },
                        },
                    },
                ),
                types.Tool(
                    name="block_status",
                    description=(
                        "Return live status of the active focus block, KDE DND / "
                        "ZapZap / Signal quiet state, hard screen lock, and focus audio."
                    ),
                    inputSchema={"type": "object", "properties": {}},
                ),
                types.Tool(
                    name="screen_lock",
                    description=(
                        "Trigger an on-demand multi-monitor hard screen lock across all "
                        "displays (opaque fullscreen countdown + KWin 6 disableglobalshortcuts "
                        "& all-desktops rule + fail-safe systemd watchdog timer)."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "message": {
                                "type": "string",
                                "description": "Message shown on the lock screen (e.g., Wim Hof reset / bedtime stop)",
                                "default": "Step away, breathe, and reset.",
                            },
                            "minutes": {
                                "type": "number",
                                "description": "Lock duration in minutes (default: 10)",
                                "default": 10,
                                "minimum": 0.1,
                                "maximum": 240,
                            },
                            "seconds": {
                                "type": "integer",
                                "description": "Optional exact duration in seconds (overrides minutes; useful for quick tests)",
                                "minimum": 1,
                                "maximum": 14400,
                            },
                            "allow_escape_hatch": {
                                "type": "boolean",
                                "description": "Allow Ctrl+Alt+Shift+U local emergency unlock (default: true)",
                                "default": True,
                            },
                        },
                    },
                ),
                types.Tool(
                    name="screen_unlock",
                    description="Immediately release an active hard screen lock and clear its watchdog timer.",
                    inputSchema={"type": "object", "properties": {}},
                ),
                types.Tool(
                    name="focus_audio",
                    description=(
                        "Control focus audio via unified /var/tmp/mpv-focus-socket-$USER "
                        "with mandatory Baseus Bluetooth headphone guard. Supports "
                        "action='queue' for zero-drop psych-up -> focus transitions "
                        "(e.g. ['ilya-gadaev-prosti', 'justin-sung-focus-1'])."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "enum": ["list", "play", "queue", "pause", "resume", "stop", "status"],
                                "description": "Audio action to perform",
                            },
                            "track_name": {
                                "type": "string",
                                "description": "Track name for action='play' (supports 'justin' auto-cycle and 'ilya' alias)",
                            },
                            "tracks": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Ordered track list for action='queue' (first replaces, rest append with zero drop)",
                            },
                            "volume": {
                                "type": "integer",
                                "description": "Volume 0-100 for action='play' or 'queue'",
                                "minimum": 0,
                                "maximum": 100,
                            },
                        },
                        "required": ["action"],
                    },
                ),
                types.Tool(
                    name="get_tasks",
                    description=(
                        "[Stage 1A read-only export] Read active tasks from Super Productivity "
                        "for the one-time migration to arbor-ops. Slated for removal in Stage 1B."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "include_done": {"type": "boolean", "default": True},
                            "project_id": {"type": "string"},
                        },
                    },
                ),
                types.Tool(
                    name="get_archived_tasks",
                    description=(
                        "[Stage 1A read-only export] Read archived tasks from Super Productivity "
                        "for the one-time migration to arbor-ops. Slated for removal in Stage 1B."
                    ),
                    inputSchema={"type": "object", "properties": {}},
                ),
                types.Tool(
                    name="get_projects",
                    description=(
                        "[Stage 1A read-only export] Read projects from Super Productivity "
                        "for export mapping and tax-sp-status checks. Slated for removal in Stage 1B."
                    ),
                    inputSchema={"type": "object", "properties": {}},
                ),
            ]

        @self.server.call_tool()
        async def handle_call_tool(
            name: str, arguments: dict[str, Any]
        ) -> list[types.TextContent]:
            args = arguments or {}
            try:
                handlers = {
                    "block_start": self.block_start,
                    "block_stop": self.block_stop,
                    "block_status": self.block_status,
                    "screen_lock": self.screen_lock,
                    "screen_unlock": self.screen_unlock,
                    "focus_audio": self.focus_audio,
                    "get_tasks": self.get_tasks,
                    "get_archived_tasks": self.get_archived_tasks,
                    "get_projects": self.get_projects,
                }
                handler = handlers.get(name)
                if handler is None:
                    raise ValueError(
                        f"Unknown or retired tool: {name} "
                        "(task/project/tag/board/habit CRUD moved to arbor-ops)"
                    )
                result = await handler(args)
                return [
                    types.TextContent(
                        type="text", text=json.dumps(result, ensure_ascii=False)
                    )
                ]
            except Exception as exc:
                logging.error("Error in tool %s: %s", name, exc)
                return [
                    types.TextContent(
                        type="text",
                        text=json.dumps({"success": False, "error": str(exc)}),
                    )
                ]

    async def send_command(
        self, action: str, timeout_seconds: int = 30, **kwargs: Any
    ) -> dict[str, Any]:
        """Send a read-only command to the minimal Super Productivity export bridge."""
        cmd_id = f"{action}_{int(time.time() * 1000)}_{os.getpid()}"
        command = {
            "action": action,
            "id": cmd_id,
            "timestamp": time.time(),
            **kwargs,
        }

        command_file = self.command_dir / f"{cmd_id}.json"
        command_file.write_text(json.dumps(command, indent=2), encoding="utf-8")

        response_file = self.response_dir / f"{cmd_id}_response.json"
        for _ in range(timeout_seconds * 4):
            if response_file.exists():
                try:
                    response = json.loads(response_file.read_text(encoding="utf-8"))
                    response_file.unlink(missing_ok=True)
                    return response
                except Exception as exc:
                    logging.error("Error reading response file %s: %s", response_file, exc)
                    return {"success": False, "error": str(exc)}
            await asyncio.sleep(0.25)

        return {"success": False, "error": f"Timeout waiting for SP plugin response to {action}"}

    async def _run_subprocess(
        self, cmd: list[str], timeout: int = 20
    ) -> dict[str, Any]:
        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }

    async def block_start(self, args: dict[str, Any]) -> dict[str, Any]:
        commitment = str(args.get("commitment") or "").strip()
        if not commitment:
            return {"success": False, "error": "commitment is required"}

        cmd = [
            SP_BLOCK_BIN,
            "start",
            f"--commitment={commitment}",
            f"--minutes={int(args.get('minutes', 25))}",
            f"--quadrant={str(args.get('quadrant', 'Fun'))}",
        ]
        if args.get("track"):
            cmd.append(f"--track={str(args['track'])}")
        if args.get("t3_mode"):
            cmd.append(f"--t3-mode={str(args['t3_mode'])}")
        if args.get("no_audio"):
            cmd.append("--no-audio")
        if args.get("no_gcal"):
            cmd.append("--no-gcal")

        return await self._run_subprocess(cmd, timeout=25)

    async def block_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        cmd = [SP_BLOCK_BIN, "close"]
        if args.get("outcome"):
            cmd.append(f"--outcome={str(args['outcome'])}")
        if args.get("status"):
            cmd.append(f"--status={str(args['status'])}")
        return await self._run_subprocess(cmd, timeout=25)

    async def block_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        active_block = None
        if ACTIVE_BLOCK_PATH.exists():
            try:
                active_block = json.loads(ACTIVE_BLOCK_PATH.read_text(encoding="utf-8"))
                active_block["elapsed_minutes"] = round(
                    (time.time() - float(active_block.get("epoch_start", time.time())))
                    / 60.0,
                    1,
                )
            except Exception as exc:
                active_block = {"error": str(exc)}

        quiet = await self._run_subprocess([FOCUS_QUIET_BIN, "status"], timeout=5)
        lock = await asyncio.to_thread(sp_screen_lock.cmd_status)
        audio = await asyncio.to_thread(focus_audio.status)

        return {
            "success": True,
            "active_block": active_block,
            "focus_quiet": quiet.get("stdout") or quiet.get("stderr"),
            "screen_lock": lock,
            "focus_audio": audio,
        }

    async def screen_lock(self, args: dict[str, Any]) -> dict[str, Any]:
        ns = argparse.Namespace(
            minutes=float(args.get("minutes", 10.0)),
            seconds=int(args["seconds"]) if args.get("seconds") is not None else None,
            message=str(args.get("message") or "Step away, breathe, and reset."),
            no_escape_hatch=not bool(args.get("allow_escape_hatch", True)),
            foreground=False,
        )
        return await asyncio.to_thread(sp_screen_lock.cmd_lock, ns)

    async def screen_unlock(self, _args: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(sp_screen_lock.cmd_unlock)

    async def focus_audio(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "").lower()
        if action == "list":
            tracks = await asyncio.to_thread(focus_audio.list_tracks)
            return {"success": True, "tracks": tracks}
        if action == "play":
            raw_name = str(args.get("track_name") or "").strip()
            if not raw_name:
                return {"success": False, "error": "track_name is required for play"}
            track_name = self._normalize_track_alias(raw_name)
            volume = args.get("volume")
            return await asyncio.to_thread(
                focus_audio.play_track,
                track_name,
                volume=int(volume) if volume is not None else None,
                require_headphones=True,
            )
        if action == "queue":
            raw_tracks = args.get("tracks") or []
            if not isinstance(raw_tracks, list) or not raw_tracks:
                return {"success": False, "error": "tracks (non-empty list) is required for queue"}
            normalized = [self._normalize_track_alias(str(t)) for t in raw_tracks if str(t).strip()]
            volume = args.get("volume")
            return await asyncio.to_thread(
                focus_audio.play_queue,
                normalized,
                volume=int(volume) if volume is not None else None,
                require_headphones=True,
            )
        if action == "pause":
            return await asyncio.to_thread(focus_audio.pause)
        if action == "resume":
            return await asyncio.to_thread(focus_audio.resume)
        if action == "stop":
            return await asyncio.to_thread(focus_audio.stop)
        if action == "status":
            return await asyncio.to_thread(focus_audio.status)
        return {"success": False, "error": f"Unknown audio action: {action}"}

    async def get_tasks(self, args: dict[str, Any]) -> dict[str, Any]:
        res = await self.send_command("getTasks")
        if not res.get("success"):
            return res
        tasks = res.get("result", [])
        if isinstance(tasks, list):
            include_done = args.get("include_done", True)
            if not include_done:
                tasks = [t for t in tasks if isinstance(t, dict) and not t.get("isDone")]
            project_id = args.get("project_id") or args.get("projectId")
            if project_id:
                tasks = [
                    t
                    for t in tasks
                    if isinstance(t, dict) and t.get("projectId") == project_id
                ]
            res["result"] = tasks
        return res

    async def get_archived_tasks(self, _args: dict[str, Any]) -> dict[str, Any]:
        return await self.send_command("getArchivedTasks")

    async def get_projects(self, _args: dict[str, Any]) -> dict[str, Any]:
        return await self.send_command("getAllProjects")

    async def run(self) -> None:
        logging.info("Starting minimal SP Distraction-Blocker MCP Server (v2.0.0)...")
        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await self.server.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name="super-productivity",
                    server_version="2.0.0",
                    capabilities=self.server.get_capabilities(
                        notification_options=NotificationOptions(),
                        experimental_capabilities={},
                    ),
                ),
            )


# Backwards-compatible alias for existing imports
SuperProductivityMCPServer = DistractionBlockerMCPServer


async def main() -> None:
    server = DistractionBlockerMCPServer()
    await server.run()


if __name__ == "__main__":
    asyncio.run(main())
