#!/usr/bin/env python3
"""On-demand multi-monitor hard screen lock for KDE Plasma Wayland.

Spawns one opaque borderless fullscreen tkinter window per enabled display
discovered via `kscreen-doctor -j` (converting physical pixels to logical KWin
coordinates via `round(size / scale)`, respecting 90/270-degree rotation),
sets window title `SP-FOCUS-LOCK` so the KWin 6.8 window rule forces always-on-top
+ all-desktops (`desktops=` + `desktopsrule=2`) + `decorationpolicy=none` +
`disableglobalshortcuts=true`, and arms a backup `systemd-run --user` auto-kill
watchdog after Tk initializes.

Usage:
  sp-screen-lock lock --minutes 10 --message="Wim Hof reset" [--no-escape-hatch]
  sp-screen-lock unlock
  sp-screen-lock status
  sp-screen-lock install-kwin-rule
"""

from __future__ import annotations

import argparse
import getpass
import glob
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WINDOW_TITLE = "SP-FOCUS-LOCK"
WATCHDOG_UNIT = "sp-screen-lock-watchdog"
KWIN_RULE_DESC = "SP-FOCUS-LOCK Hard Screen Blocker"
KWIN_RULE_GROUP = "sp-focus-lock-rule"


def get_state_path() -> Path:
    override = os.environ.get("SP_SCREEN_LOCK_STATE")
    if override:
        return Path(override)
    user = os.environ.get("USER") or getpass.getuser() or "default"
    return Path(f"/var/tmp/sp-screen-lock-{user}.json")


def recover_gui_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Recover DISPLAY and XAUTHORITY for sanitized MCP stdio environments."""
    env = dict(os.environ if base_env is None else base_env)
    if not env.get("DISPLAY") or not env.get("XAUTHORITY"):
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "show-environment"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR") and v:
                        env.setdefault(k, v)
        except Exception:
            pass

    env.setdefault("DISPLAY", ":0")
    if not env.get("XAUTHORITY"):
        runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        candidates = sorted(glob.glob(os.path.join(runtime_dir, "xauth_*")))
        if candidates:
            env["XAUTHORITY"] = candidates[-1]
    return env


def parse_kscreen_outputs(payload: dict[str, Any]) -> list[dict[str, int | str]]:
    """Extract logical monitor geometries from `kscreen-doctor -j` JSON."""
    monitors: list[dict[str, int | str]] = []
    for out in payload.get("outputs", []):
        if not out.get("enabled"):
            continue
        pos = out.get("pos") or {}
        size = out.get("size") or {}
        scale = float(out.get("scale") or 1.0)
        if scale <= 0:
            scale = 1.0
        raw_w = int(size.get("width") or 0)
        raw_h = int(size.get("height") or 0)
        if raw_w <= 0 or raw_h <= 0:
            continue
        rotation = int(out.get("rotation") or 1)
        if rotation in (2, 8):
            raw_w, raw_h = raw_h, raw_w
        logical_w = max(1, round(raw_w / scale))
        logical_h = max(1, round(raw_h / scale))
        monitors.append(
            {
                "name": str(out.get("name") or "display"),
                "x": int(pos.get("x") or 0),
                "y": int(pos.get("y") or 0),
                "width": logical_w,
                "height": logical_h,
            }
        )
    return monitors


def detect_monitors() -> list[dict[str, int | str]]:
    """Query KDE KScreen for all enabled displays in logical coordinates."""
    try:
        proc = subprocess.run(
            ["kscreen-doctor", "-j"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout
            start = raw.find("{")
            if start != -1:
                parsed = parse_kscreen_outputs(json.loads(raw[start:]))
                if parsed:
                    return parsed
    except Exception:
        pass
    return []


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def is_lock_process_alive(pid: int) -> bool:
    """Return True iff pid is alive AND actually belongs to sp_screen_lock.py."""
    if not is_pid_alive(pid):
        return False
    cmdline_path = Path(f"/proc/{pid}/cmdline")
    if cmdline_path.exists():
        try:
            raw = cmdline_path.read_bytes().decode("utf-8", errors="ignore")
            return "sp_screen_lock.py" in raw or "sp-screen-lock" in raw
        except OSError:
            return False
    return True


def read_lock_state() -> dict[str, Any] | None:
    state_path = get_state_path()
    if not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        if is_lock_process_alive(pid):
            return data
        state_path.unlink(missing_ok=True)
    except Exception:
        pass
    return None


def clear_lock_state(expected_pid: int | None = None) -> None:
    state_path = get_state_path()
    if not state_path.exists():
        return
    if expected_pid is not None:
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if int(data.get("pid") or 0) != expected_pid:
                return
        except Exception:
            pass
    state_path.unlink(missing_ok=True)


def stop_watchdog() -> None:
    try:
        subprocess.run(
            ["systemctl", "--user", "stop", f"{WATCHDOG_UNIT}.timer"],
            capture_output=True,
            timeout=4,
            check=False,
        )
    except Exception:
        pass


def arm_watchdog(seconds: int, pid: int) -> None:
    """Arm a systemd user timer to force-terminate the lock if it ever hangs."""
    stop_watchdog()
    grace_sec = max(5, int(seconds) + 10)
    try:
        subprocess.run(
            [
                "systemd-run",
                "--user",
                "--quiet",
                "--collect",
                f"--unit={WATCHDOG_UNIT}",
                f"--on-active={grace_sec}s",
                "/usr/bin/kill",
                "-TERM",
                str(pid),
            ],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def install_kwin_rule() -> dict[str, Any]:
    """Install/update a KWin 6 window rule for SP-FOCUS-LOCK (zero sudo)."""
    config_file = Path.home() / ".config" / "kwinrulesrc"

    def kread(group: str, key: str) -> str:
        proc = subprocess.run(
            [
                "kreadconfig6",
                "--file",
                str(config_file),
                "--group",
                group,
                "--key",
                key,
                "--default",
                "",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return (proc.stdout or "").strip()

    def kw(group: str, key: str, value: str) -> None:
        subprocess.run(
            [
                "kwriteconfig6",
                "--file",
                str(config_file),
                "--group",
                group,
                "--key",
                key,
                value,
            ],
            check=True,
            timeout=5,
        )

    def kdel(group: str, key: str) -> None:
        subprocess.run(
            [
                "kwriteconfig6",
                "--file",
                str(config_file),
                "--group",
                group,
                "--key",
                key,
                "--delete",
            ],
            check=False,
            timeout=5,
        )

    # KWin 6 uses General.Order; fall back to legacy General.rules if unmigrated.
    raw_order = kread("General", "Order") or kread("General", "rules")
    order_list = [r.strip() for r in raw_order.split(",") if r.strip()]
    if KWIN_RULE_GROUP not in order_list:
        order_list.append(KWIN_RULE_GROUP)

    kw("General", "Order", ",".join(order_list))
    kdel("General", "count")
    kdel("General", "rules")

    # KWin 6.8 rule values: 2 = Force; titlematch=2 = Substring Match.
    # Empty desktops StringList with desktopsrule=2 clears virtual desktop list -> All Desktops.
    rule_settings = {
        "Description": KWIN_RULE_DESC,
        "title": WINDOW_TITLE,
        "titlematch": "2",
        "above": "true",
        "aboverule": "2",
        "desktops": "",
        "desktopsrule": "2",
        "disableglobalshortcuts": "true",
        "disableglobalshortcutsrule": "2",
        "decorationpolicy": "none",
        "decorationpolicyrule": "2",
        "skiptaskbar": "true",
        "skiptaskbarrule": "2",
        "skippager": "true",
        "skippagerrule": "2",
        "skipswitcher": "true",
        "skipswitcherrule": "2",
        "fsplevel": "0",
        "fsplevelrule": "2",
        "acceptfocus": "true",
        "acceptfocusrule": "2",
    }
    for obsolete_key in (
        "noborder",
        "noborderrule",
        "alldesktops",
        "alldesktopsrule",
        "blockshortcuts",
        "blockshortcutsrule",
    ):
        kdel(KWIN_RULE_GROUP, obsolete_key)
    for key, value in rule_settings.items():
        kw(KWIN_RULE_GROUP, key, value)

    reconf = subprocess.run(
        ["qdbus6", "org.kde.KWin", "/KWin", "reconfigure"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return {
        "success": True,
        "config_file": str(config_file),
        "rule_group": KWIN_RULE_GROUP,
        "order": order_list,
        "kwin_reconfigured": reconf.returncode == 0,
    }


def _run_overlay(
    seconds: int, message: str, allow_escape_hatch: bool
) -> int:
    import tkinter as tk

    monitors = detect_monitors()
    pid = os.getpid()

    # Initialize Tk BEFORE persisting state or arming the systemd watchdog so
    # an early DISPLAY/XAUTHORITY TclError never leaks a state file or timer.
    root = tk.Tk(className="sp-screen-lock")
    root.withdraw()

    if not monitors:
        monitors = [
            {
                "name": "primary",
                "x": 0,
                "y": 0,
                "width": root.winfo_screenwidth(),
                "height": root.winfo_screenheight(),
            }
        ]

    started_at = time.time()
    ends_at = started_at + seconds
    closed = {"done": False}

    def shutdown(*_args: Any) -> None:
        if closed["done"]:
            return
        closed["done"] = True
        stop_watchdog()
        clear_lock_state(expected_pid=pid)
        try:
            root.quit()
            root.destroy()
        except Exception:
            pass

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGUSR1, shutdown)

    try:
        state_path = get_state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps(
                {
                    "pid": pid,
                    "message": message,
                    "seconds": seconds,
                    "started_at": started_at,
                    "ends_at": ends_at,
                    "monitors": monitors,
                    "allow_escape_hatch": allow_escape_hatch,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        arm_watchdog(seconds, pid)

        windows: list[tk.Toplevel] = []
        timer_labels: list[tk.Label] = []

        bg_color = "#0d1117"
        fg_color = "#f0f6fc"
        accent_color = "#58a6ff"
        muted_color = "#8b949e"

        for mon in monitors:
            win = tk.Toplevel(root)
            win.title(f"{WINDOW_TITLE} ({mon['name']})")
            win.configure(bg=bg_color)
            win.geometry(f"{mon['width']}x{mon['height']}+{mon['x']}+{mon['y']}")
            win.attributes("-topmost", True)
            win.protocol("WM_DELETE_WINDOW", lambda: None)

            frame = tk.Frame(win, bg=bg_color)
            frame.place(relx=0.5, rely=0.5, anchor="center")

            tk.Label(
                frame,
                text="FOCUS LOCK ACTIVE",
                font=("DejaVu Sans", 16, "bold"),
                fg=accent_color,
                bg=bg_color,
            ).pack(pady=(0, 18))

            t_lbl = tk.Label(
                frame,
                text="00:00",
                font=("DejaVu Sans Mono", 88, "bold"),
                fg=fg_color,
                bg=bg_color,
            )
            t_lbl.pack(pady=(0, 20))
            timer_labels.append(t_lbl)

            tk.Label(
                frame,
                text=message,
                font=("DejaVu Sans", 24),
                fg=fg_color,
                bg=bg_color,
                wraplength=max(600, int(mon["width"]) - 200),
                justify="center",
            ).pack(pady=(0, 32))

            hint = (
                "Emergency unlock: Ctrl+Alt+Shift+U or `sp-screen-lock unlock`"
                if allow_escape_hatch
                else "Unlock via `sp-screen-lock unlock` or wait for timer"
            )
            tk.Label(
                frame,
                text=hint,
                font=("DejaVu Sans", 12),
                fg=muted_color,
                bg=bg_color,
            ).pack()

            if allow_escape_hatch:
                win.bind("<Control-Alt-Shift-KeyPress-U>", shutdown)
                win.bind("<Control-Alt-Shift-KeyPress-u>", shutdown)

            # Map each window at its exact monitor +x+y BEFORE requesting fullscreen
            # so XWayland + KWin keep each window anchored on its target monitor.
            win.update_idletasks()
            win.update()
            win.geometry(f"{mon['width']}x{mon['height']}+{mon['x']}+{mon['y']}")
            try:
                win.attributes("-fullscreen", True)
            except Exception:
                pass
            win.lift()
            windows.append(win)

        if windows:
            windows[0].focus_force()

        def tick() -> None:
            if closed["done"]:
                return
            remaining = int(round(ends_at - time.time()))
            if remaining <= 0:
                shutdown()
                return
            mins, secs = divmod(remaining, 60)
            formatted = f"{mins:02d}:{secs:02d}"
            for lbl in timer_labels:
                lbl.config(text=formatted)
            root.after(250, tick)

        tick()
        root.mainloop()
    finally:
        shutdown()
    return 0


def cmd_lock(args: argparse.Namespace) -> dict[str, Any]:
    existing = read_lock_state()
    if existing:
        return {
            "success": False,
            "error": "Screen lock is already active",
            "active": existing,
        }

    total_seconds = (
        int(args.seconds)
        if args.seconds is not None
        else max(1, int(round(float(args.minutes) * 60)))
    )
    if total_seconds < 1 or total_seconds > 4 * 3600:
        return {
            "success": False,
            "error": "Duration must be between 1 second and 4 hours",
        }

    if args.foreground:
        _run_overlay(total_seconds, args.message, not args.no_escape_hatch)
        return {"success": True, "completed": True}

    env = recover_gui_env()
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "lock",
        f"--seconds={total_seconds}",
        f"--message={args.message}",
        "--foreground",
    ]
    if args.no_escape_hatch:
        cmd.append("--no-escape-hatch")

    proc = subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    for _ in range(25):
        state = read_lock_state()
        if state and int(state.get("pid") or 0) == proc.pid:
            return {"success": True, "locked": True, "state": state}
        if proc.poll() is not None:
            return {
                "success": False,
                "error": f"Screen lock process exited early (code {proc.returncode})",
            }
        time.sleep(0.1)

    return {
        "success": True,
        "locked": True,
        "pid": proc.pid,
        "seconds": total_seconds,
        "message": args.message,
    }


def cmd_unlock() -> dict[str, Any]:
    state = read_lock_state()
    stop_watchdog()
    if not state:
        return {"success": True, "was_locked": False}
    pid = int(state.get("pid") or 0)
    if not is_lock_process_alive(pid):
        clear_lock_state()
        return {"success": True, "was_locked": False}
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(15):
        if not is_lock_process_alive(pid):
            break
        time.sleep(0.1)
    if is_lock_process_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    clear_lock_state()
    return {"success": True, "was_locked": True, "unlocked_pid": pid}


def cmd_status() -> dict[str, Any]:
    state = read_lock_state()
    if not state:
        return {"success": True, "locked": False}
    remaining = max(0, int(round(float(state.get("ends_at", 0)) - time.time())))
    return {
        "success": True,
        "locked": True,
        "remaining_seconds": remaining,
        "state": state,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Multi-monitor KDE Plasma hard screen lock"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_lock = sub.add_parser("lock")
    p_lock.add_argument("--minutes", "-m", type=float, default=10.0)
    p_lock.add_argument("--seconds", "-s", type=int, default=None)
    p_lock.add_argument(
        "--message",
        default="Step away, breathe, and reset.",
    )
    p_lock.add_argument("--no-escape-hatch", action="store_true")
    p_lock.add_argument("--foreground", action="store_true")

    sub.add_parser("unlock")
    sub.add_parser("status")
    sub.add_parser("install-kwin-rule")

    args = parser.parse_args(argv)
    if args.cmd == "lock":
        out = cmd_lock(args)
    elif args.cmd == "unlock":
        out = cmd_unlock()
    elif args.cmd == "status":
        out = cmd_status()
    else:
        out = install_kwin_rule()

    print(json.dumps(out))
    return 0 if out.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
