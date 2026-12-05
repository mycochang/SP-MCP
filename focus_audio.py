#!/usr/bin/env python3
"""Unified focus audio controller for SP-MCP & sp-block.

- Uses a single user-scoped mpv IPC socket in /var/tmp/ (never /tmp/).
- Queries `idle-active` (never `idle`) so an active mpv playback is never reset.
- Enforces the Baseus Bluetooth headphone guard before starting playback.
- Supports zero-drop track queueing (e.g. psych-up track -> 50m focus track).
- Confines track resolution strictly inside AUDIO_BASE_DIR.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

BT_HEADPHONE_MAC = os.environ.get("SP_BT_MAC", "A4:40:3D:FB:84:DD")
AUDIO_BASE_DIR = Path(
    os.environ.get(
        "SP_AUDIO_DIR", str(Path.home() / ".local" / "share" / "sp-mcp" / "audio")
    )
)
DISCOURAGED_TRACKS = {"justin-sung-3hour"}


def get_socket_path() -> str:
    override = os.environ.get("SP_MPV_SOCKET")
    if override:
        return override
    user = os.environ.get("USER") or getpass.getuser() or "default"
    return f"/var/tmp/mpv-focus-socket-{user}"


def headphones_connected(mac: str = BT_HEADPHONE_MAC) -> bool:
    """Return True iff the configured Bluetooth headphones are connected."""
    try:
        proc = subprocess.run(
            ["bluetoothctl", "info", mac],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        return "Connected: yes" in proc.stdout
    except Exception:
        return False


def send_command(
    command: list[Any], socket_path: str | None = None
) -> dict[str, Any]:
    """Send a JSON command to the mpv IPC socket."""
    sock_path = socket_path or get_socket_path()
    if not os.path.exists(sock_path):
        return {"success": False, "error": "mpv is not running"}

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3.0)
            client.connect(sock_path)
            client.sendall(json.dumps({"command": command}).encode("utf-8") + b"\n")
            raw = client.recv(4096).decode("utf-8", errors="replace")

        lines = [line for line in raw.splitlines() if line.strip()]
        for line in lines:
            try:
                data = json.loads(line)
                if "event" not in data:
                    return {"success": True, "result": data}
            except json.JSONDecodeError:
                continue

        if lines:
            try:
                return {"success": True, "result": json.loads(lines[0])}
            except json.JSONDecodeError:
                pass
        return {"success": True, "result": raw}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def start_mpv(socket_path: str | None = None) -> bool:
    """Start mpv in idle mode if not already responsive on socket_path.

    Queries `idle-active` (not deprecated `idle`) so a running playback is
    never interrupted or reset.
    """
    sock_path = socket_path or get_socket_path()
    if os.path.exists(sock_path):
        probe = send_command(["get_property", "idle-active"], sock_path)
        if probe.get("success") and (probe.get("result") or {}).get("error") == "success":
            return True
        try:
            os.remove(sock_path)
        except OSError:
            pass

    Path(sock_path).parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            "mpv",
            "--no-video",
            "--idle=yes",
            f"--input-ipc-server={sock_path}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    for _ in range(15):
        if os.path.exists(sock_path):
            return True
        time.sleep(0.1)
    return False


def list_tracks(base_dir: Path = AUDIO_BASE_DIR) -> list[dict[str, str]]:
    if not base_dir.exists():
        return []
    tracks = []
    for path in sorted(base_dir.rglob("*.mp3")):
        tracks.append(
            {
                "name": path.stem,
                "path": str(path),
                "profile": path.parent.name,
            }
        )
    return tracks


def resolve_track(
    name_or_path: str, base_dir: Path = AUDIO_BASE_DIR
) -> str | None:
    """Resolve a track strictly within base_dir (by stem name or relative/confined path)."""
    for track in list_tracks(base_dir):
        if track["name"] == name_or_path:
            return track["path"]

    try:
        resolved_base = base_dir.resolve()
        raw_path = Path(name_or_path)
        candidate = (
            raw_path.resolve()
            if raw_path.is_absolute()
            else (resolved_base / raw_path).resolve()
        )
        if candidate.is_file() and candidate.is_relative_to(resolved_base):
            return str(candidate)
    except OSError:
        return None
    return None


def play_track(
    name_or_path: str,
    volume: int | None = None,
    require_headphones: bool = True,
    socket_path: str | None = None,
    base_dir: Path = AUDIO_BASE_DIR,
    allow_discouraged: bool = False,
) -> dict[str, Any]:
    return play_queue(
        [name_or_path],
        volume=volume,
        require_headphones=require_headphones,
        socket_path=socket_path,
        base_dir=base_dir,
        allow_discouraged=allow_discouraged,
    )


def play_queue(
    tracks: list[str],
    volume: int | None = None,
    require_headphones: bool = True,
    socket_path: str | None = None,
    base_dir: Path = AUDIO_BASE_DIR,
    allow_discouraged: bool = False,
) -> dict[str, Any]:
    """Replace current playback with tracks[0] and append tracks[1:] with zero drop."""
    if not tracks:
        return {"success": False, "error": "At least one track is required"}

    if require_headphones and not headphones_connected():
        return {
            "success": False,
            "skipped": True,
            "error": (
                f"Remote speaker guard: Bluetooth headphones ({BT_HEADPHONE_MAC}) "
                "are not connected."
            ),
        }

    resolved_paths: list[str] = []
    for name in tracks:
        if not allow_discouraged and Path(name).stem in DISCOURAGED_TRACKS:
            return {
                "success": False,
                "error": (
                    f"Track '{name}' is discouraged (long talking intro). "
                    "Use justin-sung-focus-1/2/3 or two-bells-50min instead."
                ),
            }
        track_path = resolve_track(name, base_dir=base_dir)
        if not track_path:
            return {"success": False, "error": f"Track '{name}' not found in {base_dir}"}
        resolved_paths.append(track_path)

    sock_path = socket_path or get_socket_path()
    if not start_mpv(sock_path):
        return {"success": False, "error": "Failed to start mpv IPC server"}

    if volume is not None:
        clamped = max(0, min(100, int(volume)))
        send_command(["set_property", "volume", clamped], sock_path)

    first_res = send_command(["loadfile", resolved_paths[0], "replace"], sock_path)
    if not first_res.get("success"):
        return first_res

    for extra_path in resolved_paths[1:]:
        app_res = send_command(["loadfile", extra_path, "append"], sock_path)
        if not app_res.get("success"):
            return app_res

    res = send_command(["set_property", "pause", False], sock_path)
    res["track"] = tracks[0]
    res["tracks"] = tracks
    res["paths"] = resolved_paths
    return res


def pause(socket_path: str | None = None) -> dict[str, Any]:
    return send_command(["set_property", "pause", True], socket_path)


def resume(socket_path: str | None = None) -> dict[str, Any]:
    return send_command(["set_property", "pause", False], socket_path)


def stop(socket_path: str | None = None) -> dict[str, Any]:
    return send_command(["stop"], socket_path)


def set_volume(level: int, socket_path: str | None = None) -> dict[str, Any]:
    clamped = max(0, min(100, int(level)))
    return send_command(["set_property", "volume", clamped], socket_path)


def status(socket_path: str | None = None) -> dict[str, Any]:
    sock_path = socket_path or get_socket_path()
    bt = headphones_connected()
    if not os.path.exists(sock_path):
        return {
            "success": True,
            "running": False,
            "headphones_connected": bt,
            "socket_path": sock_path,
        }
    idle = send_command(["get_property", "idle-active"], sock_path)
    paused = send_command(["get_property", "pause"], sock_path)
    media = send_command(["get_property", "media-title"], sock_path)
    return {
        "success": True,
        "running": bool(idle.get("success")),
        "idle": (idle.get("result") or {}).get("data") if idle.get("success") else None,
        "paused": (paused.get("result") or {}).get("data") if paused.get("success") else None,
        "media_title": (media.get("result") or {}).get("data") if media.get("success") else None,
        "headphones_connected": bt,
        "socket_path": sock_path,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Focus audio mpv IPC controller")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")
    p_play = sub.add_parser("play")
    p_play.add_argument("track")
    p_play.add_argument("--volume", type=int, default=None)
    p_play.add_argument("--force-speakers", action="store_true")

    p_queue = sub.add_parser("queue")
    p_queue.add_argument("tracks", nargs="+")
    p_queue.add_argument("--volume", type=int, default=None)
    p_queue.add_argument("--force-speakers", action="store_true")

    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("stop")
    sub.add_parser("status")

    p_vol = sub.add_parser("volume")
    p_vol.add_argument("level", type=int)

    args = parser.parse_args(argv)
    if args.cmd == "list":
        print(json.dumps(list_tracks(), indent=2))
        return 0
    if args.cmd == "play":
        out = play_track(
            args.track,
            volume=args.volume,
            require_headphones=not args.force_speakers,
        )
    elif args.cmd == "queue":
        out = play_queue(
            args.tracks,
            volume=args.volume,
            require_headphones=not args.force_speakers,
        )
    elif args.cmd == "pause":
        out = pause()
    elif args.cmd == "resume":
        out = resume()
    elif args.cmd == "stop":
        out = stop()
    elif args.cmd == "volume":
        out = set_volume(args.level)
    else:
        out = status()

    print(json.dumps(out))
    return 0 if out.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
