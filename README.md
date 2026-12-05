# SP-MCP v2 — Minimal Whole-Machine & Whole-Screen Distraction Blocker

All task, project, tag, board, and habit management has migrated to `arbor-ops`.
`SP-MCP` now exists for **one purpose**: blocking distractions cleanly on KDE Plasma Wayland.

## Exposed MCP Tools (9 total)

### Core Distraction Blocker (6)
- `block_start` — starts a focus block via `sp-block` (KDE DND + kills/suppresses ZapZap & Signal + focus ledger + optional BT audio / GCal / T3 sidebar focus mode).
- `block_stop` — closes the active block, releases DND, relaunches ZapZap & Signal in tray, cancels audio auto-off timers, writes receipt.
- `block_status` — returns active focus block, `focus-quiet` state, `sp-screen-lock` state, and `focus_audio` state.
- `screen_lock` — on-demand multi-monitor opaque fullscreen hard lock (`sp_screen_lock.py` + KWin 6 `SP-FOCUS-LOCK` `disableglobalshortcuts=true` & all-desktops rule + systemd watchdog).
- `screen_unlock` — releases active hard screen lock immediately.
- `focus_audio` — unified `mpv` IPC controller on `/var/tmp/mpv-focus-socket-$USER` with mandatory Baseus Bluetooth headphone guard (`A4:40:3D:FB:84:DD`).

### Stage 1A Temporary Export Tools (3 — slated for Stage 1B removal)
- `get_tasks` — read-only active Super Productivity tasks for one-time `arbor-ops` migration.
- `get_archived_tasks` — read-only archived Super Productivity tasks for one-time `arbor-ops` migration.
- `get_projects` — read-only Super Productivity projects for export mapping and `tax-sp-status`.

## Running & Testing

```bash
uv run python -m unittest discover -s tests -p "test_*.py" -v
node tests/run_tests.js
```
