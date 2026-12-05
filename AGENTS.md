# Agent Guide — SP-MCP (v2 Distraction Blocker)

- **Scope:** Whole-machine & whole-screen distraction blocking (`mcp_server.py`, `focus_audio.py`, `sp_screen_lock.py`, minimal read-only `plugin.js`).
- **Task ownership:** All tasks, subtasks, habits, and worklogs belong to `arbor-ops`. Do **not** re-add task/project/tag/board/habit CRUD tools here.
- **Stage 1A / 1B:** `get_tasks` and `get_archived_tasks` stay read-only until `arbor-ops` confirms the one-time SP → `arbor-ops` task export counts match, then remove them and disable `plugin.js`.
- **Security invariant:** Always keep `path.basename(...)` sanitization on `commandId` in `plugin.js` (`tests/run_tests.js` enforces it).
- **Storage invariant:** All runtime sockets and lock state files live in `/var/tmp/` (never `/tmp/`).
- **Audio invariant:** `focus_audio.py` enforces the Baseus Bluetooth headphone guard (`A4:40:3D:FB:84:DD`) by default so remote runs never play on local speakers.
- **Checks:** Run both `uv run python -m unittest discover -s tests -p "test_*.py" -v` and `node tests/run_tests.js`.
