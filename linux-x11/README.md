# TmuxManager (Linux X11 + WezTerm)

A floating X11 bar that keeps a list of `host : tmux session` entries and opens each one in its own WezTerm window, locally or over `ssh`.

Requirements: Ubuntu 22.04 (or similar Linux X11 desktop), `wezterm`, `ssh` for remote entries, `tmux` on each session host, Python 3 with GTK 3 + libwnck3 (`python3-gi`, `gir1.2-gtk-3.0`, `gir1.2-wnck-3.0` — installed by default on Ubuntu desktop).

## Install and run

```sh
make test      # unit and wrapper tests
make install   # install to ~/.local/bin/tmux-manager + desktop launcher
make run       # run directly from this directory
```

Launching `tmux-manager` while already running raises the existing bar.

## Use

- `+` (or `Ctrl+N`) adds an entry (`Name`, `Host`, `tmux session`, optional `tmux path` / `Extra ssh options` / `-D`).
- Use `localhost` (case-insensitive) or a `127.a.b.c` IPv4 address for local tmux. The session runs as the current user on the machine running the bar, even over X11 forwarding. Any `user@` prefix and SSH options are ignored. SSH aliases still use SSH.
- `Test` checks `tmux -V` locally for local entries. Set `tmux path` if tmux isn't on your login shell's PATH.
- Click a gray pill to open a WezTerm console, or a green pill to raise/unminimize the existing window (switching workspace if needed). Spinner = opening or reconnecting.
- Managed console window captions use the entry's `Name` (e.g. `bd678`), falling back to `host:session` (without the SSH username). After renaming an open entry, reconnect or reopen its console to refresh the caption.
- On a green pill, the reconnect icon spins once on hover. Click it to restart the tmux client or SSH connection in the same window.
- Right-click → `Plain Shell` opens a local login shell. For remote entries, `Plain SSH` opens an SSH connection with the entry's `ssh_options`. Both open a new unmanaged window.
- `Close` saves the window's X11 geometry and closes it without ending the tmux session.
- `Remove…` asks whether to also kill the tmux session (checked by default).
- Pills follow the `entries` array in `config.json` from left to right. New entries go last. Renaming an entry keeps its position.
- Right-click a pill → **Reorder**. Drag pills along the blue-outlined bar. Hold near an edge to scroll. Click `✓` to save or press `Esc` to discard. Quitting also discards unsaved moves.
- Drag the handle on the right or the bar background to move the bar. The handle stays visible when you scroll, and the right edge stays pinned as entries are added or toggled.
- `Ctrl+Q` quits cleanly and saves open window frames.

## How it works

```
tmux-manager (GTK 3 + Wnck) ──spawn──► wezterm start --always-new-process -- attach.sh <uuid>
      │                                                   │
      │                                             attach.sh <uuid>
      │                                                   │
      └── reads state files, sends signals,               ├── ssh -t host 'tmux new-session -A [-D] -s SESSION'
          raises/captures/closes via X11 EWMH             └── local: tmux new-session -A [-D] -s SESSION
```

- Each entry launches with `--always-new-process` using WezTerm's default `org.wezfurlong.wezterm` window class (so managed consoles group under the existing WezTerm dock icon), inheriting `~/.wezterm.lua` while overriding `exit_behavior="Close"`, `window_close_confirmation="NeverPrompt"`, and registering a `format-window-title` handler that reads the entry name from a WezTerm user variable.
- Liveness is file-based: an entry is open when `state/<uuid>.json` exists and `/proc/<pid>/cmdline` still matches `attach.sh <uuid>`. The `ssh_pid` field tracks SSH or the local tmux client. Managed X11 windows are matched to entries via `_NET_WM_PID` and `/proc/<pid>/cmdline`.
- Window frames are captured via `libwnck` on a timer (default 30 s) and on activate/reconnect/close/quit, and restored via `--position` plus EWMH geometry clamped to visible X11 monitor workareas.

## Files

Support directory: `${TMUX_MANAGER_DIR:-~/.local/share/tmux-manager}`

| Path | Purpose |
| --- | --- |
| `config.json` | entries, saved frames, bar origin (schema-compatible with macOS) |
| `env/<uuid>.sh` | generated per-entry shell variables sourced by `attach.sh` |
| `state/<uuid>.json` | written by `attach.sh` while a console is open |
| `attach.sh` | console wrapper installed/updated on launch |
| `log.txt` | app + wrapper log, rotated at 1 MB |
| `control.sock` | single-instance IPC socket (and `--debug` test channel) |

Hand edits to `config.json` are picked up within 1 second.

## Source map

| Path | Responsibility |
| --- | --- |
| `tmux_manager/config.py` | config/entry schema, validation, quoting, window class naming |
| `tmux_manager/config_store.py` | atomic `config.json` load/save, env file generation, stat polling |
| `tmux_manager/state_store.py` | wrapper state files and `/proc/<pid>/cmdline` liveness verification |
| `tmux_manager/frame_clamp.py` | X11 screen clamping and right-edge bar placement |
| `tmux_manager/shell.py` | subprocess runner, login shell, local and remote probes |
| `tmux_manager/x11_windows.py` | `Wnck`/`Gdk` X11 window lookup, raise, geometry get/set, close |
| `tmux_manager/terminal_controller.py` | WezTerm command builder, clean-env spawn, frame restore |
| `tmux_manager/app_model.py` | entry orchestration, timers, frame capture, hot reload |
| `tmux_manager/bar_ui.py` | GTK 3 floating bar, pills, context menu, drag and pinning |
| `tmux_manager/entry_order.py` | drag thresholds and draft order across live edits |
| `tmux_manager/entry_editor.py` | floating add/edit dialog |
| `tmux_manager/ipc.py` | Unix socket single-instance and debug server |
| `resources/attach.sh` | console wrapper |
| `resources/tmux-manager.svg` | app icon, matching the macOS design in `../tools/MakeIcon.swift` |

## Gotchas

- X11-only: raising existing windows, bar positioning, and frame capture/restore require X11 EWMH and do not work under Wayland.
- A custom `format-window-title` handler in `~/.wezterm.lua` takes precedence over entry captions; plain SSH windows keep their normal titles.
- Frame restore is best-effort: some window managers (and remote XQuartz) may adjust or clamp requested window positions/sizes.
- Spawning WezTerm strips `WEZTERM_UNIX_SOCKET`, `WEZTERM_PANE`, `TMUX`, and `TMUX_PANE` from the child environment so managed windows never attach to a parent terminal session.
- `--debug` (or creating an empty `debug` file in the support dir) enables scripted control via `./tmux-manager --send '{"action":"status"}'`.
