import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Mock MCP modules before import if running outside uv venv
if "mcp" not in sys.modules:
    try:
        import mcp  # noqa: F401
    except ImportError:
        sys.modules["mcp"] = MagicMock()
        sys.modules["mcp.server"] = MagicMock()
        sys.modules["mcp.server.stdio"] = MagicMock()
        sys.modules["mcp.types"] = MagicMock()
        sys.modules["mcp.server.models"] = MagicMock()

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import focus_audio
import mcp_server
import sp_screen_lock


class TestFocusAudio(unittest.TestCase):
    def test_socket_path_uses_var_tmp(self):
        with patch.dict(os.environ, {"USER": "tester"}, clear=False):
            os.environ.pop("SP_MPV_SOCKET", None)
            sock = focus_audio.get_socket_path()
        self.assertTrue(sock.startswith("/var/tmp/mpv-focus-socket-"))
        self.assertNotIn("/tmp/", sock.replace("/var/tmp/", ""))

    def test_remote_speaker_guard_blocks_when_bt_disconnected(self):
        with patch.object(focus_audio, "headphones_connected", return_value=False):
            res = focus_audio.play_track("justin-sung-focus-1", require_headphones=True)
        self.assertFalse(res["success"])
        self.assertTrue(res.get("skipped"))
        self.assertIn("Remote speaker guard", res["error"])

    def test_discouraged_track_blocked_by_default(self):
        with patch.object(focus_audio, "headphones_connected", return_value=True):
            res = focus_audio.play_track("justin-sung-3hour", require_headphones=True)
        self.assertFalse(res["success"])
        self.assertIn("discouraged", res["error"])

    def test_resolve_track_confines_to_audio_base_dir(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            audio_dir = Path(td) / "audio"
            focus_dir = audio_dir / "focus"
            focus_dir.mkdir(parents=True)
            mp3 = focus_dir / "justin-sung-focus-1.mp3"
            mp3.write_bytes(b"fake-mp3")

            outside = Path(td) / "outside.mp3"
            outside.write_bytes(b"secret")

            tracks = focus_audio.list_tracks(base_dir=audio_dir)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(
                focus_audio.resolve_track("justin-sung-focus-1", base_dir=audio_dir),
                str(mp3),
            )
            self.assertEqual(
                focus_audio.resolve_track("focus/justin-sung-focus-1.mp3", base_dir=audio_dir),
                str(mp3),
            )
            self.assertIsNone(
                focus_audio.resolve_track("../outside.mp3", base_dir=audio_dir)
            )
            self.assertIsNone(
                focus_audio.resolve_track(str(outside), base_dir=audio_dir)
            )

    def test_play_queue_replaces_first_and_appends_rest(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            audio_dir = Path(td)
            (audio_dir / "get-psyched").mkdir()
            (audio_dir / "focus").mkdir()
            t1 = audio_dir / "get-psyched" / "ilya-gadaev-prosti.mp3"
            t2 = audio_dir / "focus" / "justin-sung-focus-1.mp3"
            t1.write_bytes(b"1")
            t2.write_bytes(b"2")

            sent = []

            def fake_send(cmd, _sock=None):
                sent.append(cmd)
                return {"success": True, "result": {"error": "success"}}

            with (
                patch.object(focus_audio, "headphones_connected", return_value=True),
                patch.object(focus_audio, "start_mpv", return_value=True),
                patch.object(focus_audio, "send_command", side_effect=fake_send),
            ):
                res = focus_audio.play_queue(
                    ["ilya-gadaev-prosti", "justin-sung-focus-1"],
                    volume=80,
                    base_dir=audio_dir,
                )

            self.assertTrue(res["success"])
            self.assertEqual(
                sent,
                [
                    ["set_property", "volume", 80],
                    ["loadfile", str(t1), "replace"],
                    ["loadfile", str(t2), "append"],
                    ["set_property", "pause", False],
                ],
            )

    def test_start_mpv_probes_idle_active_not_idle(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            sock = Path(td) / "mpv.sock"
            sock.write_text("", encoding="utf-8")
            with patch.object(
                focus_audio,
                "send_command",
                return_value={"success": True, "result": {"data": False, "error": "success"}},
            ) as mock_send:
                ok = focus_audio.start_mpv(str(sock))
            self.assertTrue(ok)
            mock_send.assert_called_once_with(["get_property", "idle-active"], str(sock))


class TestScreenLockGeometry(unittest.TestCase):
    def test_parse_kscreen_outputs_fractional_scaling_and_rotation(self):
        sample = {
            "outputs": [
                {
                    "name": "HDMI-A-1",
                    "enabled": True,
                    "pos": {"x": 0, "y": 0},
                    "size": {"width": 1920, "height": 1080},
                    "scale": 0.75,
                    "rotation": 1,
                },
                {
                    "name": "eDP-1",
                    "enabled": True,
                    "pos": {"x": 2560, "y": 0},
                    "size": {"width": 2560, "height": 1440},
                    "scale": 1.25,
                    "rotation": 2,
                },
                {
                    "name": "DP-1",
                    "enabled": False,
                    "pos": {"x": 0, "y": 0},
                    "size": {"width": 1920, "height": 1080},
                    "scale": 1.0,
                },
            ]
        }
        mons = sp_screen_lock.parse_kscreen_outputs(sample)
        self.assertEqual(len(mons), 2)
        self.assertEqual(
            mons[0],
            {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 2560, "height": 1440},
        )
        # Rotation 2 swaps 2560x1440 -> 1440x2560 before dividing by 1.25 -> 1152x2048
        self.assertEqual(
            mons[1],
            {"name": "eDP-1", "x": 2560, "y": 0, "width": 1152, "height": 2048},
        )

    def test_recover_gui_env_picks_up_xauthority_from_systemd(self):
        fake_proc = MagicMock(
            returncode=0,
            stdout="DISPLAY=:0\nXAUTHORITY=/run/user/1000/xauth_test\n",
        )
        with patch("sp_screen_lock.subprocess.run", return_value=fake_proc):
            env = sp_screen_lock.recover_gui_env({})
        self.assertEqual(env["DISPLAY"], ":0")
        self.assertEqual(env["XAUTHORITY"], "/run/user/1000/xauth_test")

    def test_lock_rejects_invalid_duration(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            with patch.dict(
                os.environ, {"SP_SCREEN_LOCK_STATE": str(Path(td) / "state.json")}
            ):
                ns = argparse.Namespace(
                    minutes=0,
                    seconds=0,
                    message="test",
                    no_escape_hatch=False,
                    foreground=False,
                )
                res = sp_screen_lock.cmd_lock(ns)
        self.assertFalse(res["success"])
        self.assertIn("Duration", res["error"])

    def test_is_lock_process_alive_rejects_unrelated_pid(self):
        # Current unittest runner PID is alive, but its cmdline is not sp_screen_lock.py
        self.assertTrue(sp_screen_lock.is_pid_alive(os.getpid()))
        self.assertFalse(sp_screen_lock.is_lock_process_alive(os.getpid()))

    def test_install_kwin_rule_uses_kwin_6_8_keys(self):
        written = {}

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "kreadconfig6":
                return MagicMock(returncode=0, stdout="")
            if cmd[0] == "kwriteconfig6" and "--delete" not in cmd:
                group = cmd[cmd.index("--group") + 1]
                key = cmd[cmd.index("--key") + 1]
                val = cmd[-1]
                written[(group, key)] = val
            return MagicMock(returncode=0, stdout="")

        with patch("sp_screen_lock.subprocess.run", side_effect=fake_run):
            res = sp_screen_lock.install_kwin_rule()

        self.assertTrue(res["success"])
        self.assertEqual(written[("General", "Order")], "sp-focus-lock-rule")
        self.assertEqual(written[("sp-focus-lock-rule", "disableglobalshortcuts")], "true")
        self.assertEqual(written[("sp-focus-lock-rule", "disableglobalshortcutsrule")], "2")
        self.assertEqual(written[("sp-focus-lock-rule", "desktops")], "")
        self.assertEqual(written[("sp-focus-lock-rule", "desktopsrule")], "2")
        self.assertEqual(written[("sp-focus-lock-rule", "decorationpolicy")], "none")
        self.assertNotIn(("sp-focus-lock-rule", "alldesktops"), written)
        self.assertNotIn(("sp-focus-lock-rule", "blockshortcuts"), written)


class TestDistractionBlockerMCP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.base_env = patch.dict(
            os.environ,
            {
                "XDG_DATA_HOME": self.td.name,
                "SP_ACTIVE_BLOCK_PATH": str(Path(self.td.name) / "active-block.json"),
                "SP_SCREEN_LOCK_STATE": str(Path(self.td.name) / "lock.json"),
            },
        )
        self.base_env.start()
        self.server_patcher = patch("mcp_server.Server")
        self.mock_server_cls = self.server_patcher.start()

        self.registered = {}

        def capture(key):
            def decorator_factory():
                def decorator(fn):
                    self.registered[key] = fn
                    return fn

                return decorator

            return decorator_factory

        mock_srv = self.mock_server_cls.return_value
        mock_srv.list_tools = capture("list_tools")
        mock_srv.call_tool = capture("call_tool")

        self.mcp = mcp_server.DistractionBlockerMCPServer()

    def tearDown(self):
        self.server_patcher.stop()
        self.base_env.stop()
        self.td.cleanup()

    async def test_exposed_tools_are_minimal_9(self):
        tools = await self.registered["list_tools"]()
        names = [t.name for t in tools]
        self.assertEqual(
            names,
            [
                "block_start",
                "block_stop",
                "block_status",
                "screen_lock",
                "screen_unlock",
                "focus_audio",
                "get_tasks",
                "get_archived_tasks",
                "get_projects",
            ],
        )

    async def test_retired_task_write_tool_returns_error(self):
        res = await self.registered["call_tool"]("create_task", {"title": "old"})
        payload = json.loads(res[0].text)
        self.assertFalse(payload["success"])
        self.assertIn("retired", payload["error"])

    async def test_block_start_handles_leading_dash_commitment(self):
        with patch.object(
            self.mcp,
            "_run_subprocess",
            return_value={"success": True, "returncode": 0, "stdout": "ARMED", "stderr": ""},
        ) as mock_run:
            out = await self.mcp.block_start(
                {
                    "commitment": "-15m reset PR 73",
                    "minutes": 30,
                    "quadrant": "Boring",
                    "track": "justin-sung-focus-1",
                    "t3_mode": "tech",
                    "no_gcal": True,
                }
            )
        self.assertTrue(out["success"])
        cmd = mock_run.call_args[0][0]
        self.assertIn("--commitment=-15m reset PR 73", cmd)
        self.assertIn("--minutes=30", cmd)
        self.assertIn("--quadrant=Boring", cmd)
        self.assertIn("--t3-mode=tech", cmd)
        self.assertIn("--no-gcal", cmd)

    async def test_block_stop_handles_leading_dash_outcome(self):
        with patch.object(
            self.mcp,
            "_run_subprocess",
            return_value={"success": True, "returncode": 0, "stdout": "CLOSED", "stderr": ""},
        ) as mock_run:
            out = await self.mcp.block_stop({"outcome": "-2 tabs closed", "status": "closed"})
        self.assertTrue(out["success"])
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[1:], ["close", "--outcome=-2 tabs closed", "--status=closed"])

    async def test_focus_audio_queue_aliases_ilya_and_justin(self):
        with patch.object(
            focus_audio,
            "play_queue",
            return_value={"success": True, "tracks": ["ilya-gadaev-prosti", "justin-sung-focus-1"]},
        ) as mock_queue:
            await self.mcp.focus_audio(
                {"action": "queue", "tracks": ["the ilya", "justin"]}
            )
        self.assertEqual(
            mock_queue.call_args[0][0],
            ["ilya-gadaev-prosti", "justin-sung-focus-1"],
        )
        self.assertTrue(mock_queue.call_args[1]["require_headphones"])

    async def test_get_tasks_and_get_projects(self):
        sample_tasks = [
            {"id": "1", "projectId": "p1", "isDone": False},
            {"id": "2", "projectId": "p1", "isDone": True},
            {"id": "3", "projectId": "p2", "isDone": False},
        ]
        with patch.object(
            self.mcp, "send_command", return_value={"success": True, "result": sample_tasks}
        ):
            res = await self.mcp.get_tasks({"include_done": False, "project_id": "p1"})
        self.assertTrue(res["success"])
        self.assertEqual([t["id"] for t in res["result"]], ["1"])

        with patch.object(
            self.mcp, "send_command", return_value={"success": True, "result": [{"id": "p1"}]}
        ) as mock_send:
            p_res = await self.mcp.get_projects({})
        self.assertTrue(p_res["success"])
        mock_send.assert_called_once_with("getAllProjects")


if __name__ == "__main__":
    unittest.main()
