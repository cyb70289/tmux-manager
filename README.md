# TmuxManager

A small macOS bar that keeps a list of `host : tmux session` entries and opens each one in its own iTerm2 window over `ssh` — or directly as a local tmux session when the host is `localhost` or `127.*.*.*`. Click a button to open or raise the console, `⟳` to reconnect without losing the window, right-click to close, edit or remove, or to get a plain ssh window without tmux.

Typical use: long-lived tmux sessions on a few remote hosts (and optionally this Mac), each one click away. The bar remembers each window's on-screen position/size and reattaches exactly there. It only drives your existing iTerm2 — no new console app, nothing else to keep running.

Requirements: macOS 13+, iTerm2, system `ssh`, `tmux` on the remote host (or on this Mac for local entries). No other dependencies — the app shells out to `ssh` and drives iTerm2 with AppleScript.

For Linux X11 + WezTerm (Ubuntu 22.04), see [`linux-x11/README.md`](linux-x11/README.md).

## Build and run

```sh
make test      # unit tests
make install   # build, ad-hoc sign, copy to /Applications
make run       # install + launch
```

The first AppleScript call triggers macOS Automation permission for iTerm2. Ad-hoc signing means a rebuilt app looks like a new program, so expect that prompt again after each rebuild.

## Use

- `+` adds an entry (name, ssh host, tmux session, optional tmux path / extra ssh options / `-D`).
- Hosts `localhost` or a `127.a.b.c` literal (case-insensitive, any `user@` prefix ignored) are local: no ssh, the console runs local tmux under the current macOS user instead. `~/.ssh/config` aliases that resolve to loopback are not detected.
- Click a button: opens a console, or raises the existing window (de-miniaturizes and switches Space as needed).
- Gray = no console. Green = console window open. Spinner = opening.
- Green button shows `⟳`: restarts ssh in the same window. Right-click → close / plain ssh / edit / remove; opening and reconnecting are on the button itself.
- `Plain SSH` (right-click) opens a plain `ssh` window to the entry's host. It honors the entry's ssh options and always opens a new window.
- `Close` (right-click, only while the console is open) reads the window's current position/size, saves it immediately, then closes the window. The tmux session survives. This is the frame-accurate way to close: unlike the traffic-light `×`, nothing is lost even if the window was moved/resized seconds ago.
- Removing asks whether to also kill the tmux session (checked by default)
- Choose **TmuxManager → Vertical Bar** to switch between a row (default) and a column. The setting is saved as `ui.bar_layout` (`"row"` or `"column"`). In a column, the drag handle and `+` sit above equal-width session buttons.
- Both layouts follow the `entries` array in `config.json`, left to right or top to bottom. New entries go last. Renaming an entry keeps its position.
- Right-click any session → **Reorder**. Drag buttons along the blue-outlined bar. Hold near an edge to scroll. Click `✓` to save or press `Esc` to discard. Quitting also discards unsaved moves.
- Drag the handle to move the bar. Both layouts share a top-right anchor: rows grow left, columns grow down, and the bar shifts only as needed to fit the screen. Scroll to reach extra sessions.
- Each console's position and size are saved while open and restored on the next open, clamped to the visible screens.

## How it works

```
TmuxManager.app ──AppleScript/osascript──► iTerm2 window
      │                                        │
      │                                  attach.sh <entry-uuid>
      │                                        │
      └── reads state files, sends signals     └── ssh -t host 'tmux new-session -A -s SESSION'                                          |
                                               └── local: tmux new-session -A -s SESSION
```

The app never runs ssh for a console: it hands each window to `attach.sh`, which owns the connection and records itself on disk.

### Wrapper contract (`Resources/attach.sh`, installed to the support dir)

- Started by iTerm2 as `<support>/attach.sh <entry-uuid>`; takes no other arguments.
- Sources `<support>/env/<uuid>.sh` (generated from config) on every connect, so config edits apply on the next reconnect.
- Writes `<support>/state/<uuid>.json` (`wrapper_pid`, `ssh_pid`, `iterm_session_id`, `tty`). `ssh_pid` is the ssh process or, for local entries, the local tmux client pid.
- `SIGUSR1` → kill the connection process, restart it in place. That is what `⟳` does. Exit-137 fallback for a manually killed process.
- Connection exit 0 → detach/end → window closes. Other statuses → message + `[Enter] retry` prompt.
- `SIGHUP`/`SIGTERM` (window closed) → kill the connection, remove state file. iTerm2 sends SIGHUP roughly 5 s after a window closes.
- Local entries (`IS_LOCAL=1` in the env file) skip ssh and run `<tmux_path> new-session -A [-D] -s SESSION` through the login shell so the tmux client gets the normal PATH; `TMUX` is cleared and `ssh_options` are ignored. If tmux is missing, the window shows a retry prompt. The editor's `Test` button checks local `tmux -V` instead of ssh.

Liveness is therefore file-based: the app treats an entry as open when its state file exists *and* the pid still runs `attach.sh <uuid>` (verified through `KERN_PROCARGS2`, so pid reuse cannot fool it). No liveness probing of the host is done; nothing reconnects on its own.

### Frames

While any console is open, the app polls iTerm2 for window bounds in-process (`NSAppleScript`, `frame_capture_interval_seconds`, default 30 s) and persists changed frames to config (debounced, plus on activate/reconnect/quit). `Close` captures and saves the frame at the instant of closing, so it does not depend on the poll. Restore clamps frames to `NSScreen.visibleFrame` — a frame that is less than 25 % visible is moved onto the nearest screen.

### iTerm2 profile

`~/Library/Application Support/iTerm2/DynamicProfiles/TmuxManager.json` is written at launch: a partial profile inheriting your **current default iTerm2 profile**, regardless of its name, including fonts, colors, encoding and locale settings. Only "Close Sessions On End" and the close prompt are overridden. No explicit parent is set: a profile named `Default` need not exist. Do not rename the generated profile; `TerminalController` recreates it if iTerm2 forgets it. Close and reopen existing consoles to apply profile changes; reconnect only restarts ssh.

## Files

Support directory: `~/Library/Application Support/TmuxManager/`

| Path | Purpose |
| --- | --- |
| `config.json` | entries, last frames, bar layout and position |
| `env/<uuid>.sh` | generated per-entry shell variables (do not edit) |
| `state/<uuid>.json` | written by the wrapper while a console is open |
| `attach.sh` | the wrapper (reinstalled from the bundle at launch) |
| `log.txt` | app + wrapper log, rotated at 1 MB |

```json
{ "version": 1,
  "ui": { "bar_layout": "row", "bar_anchor": {"right": 1512, "top": 949}, "frame_capture_interval_seconds": 30 },
  "entries": [
    { "id": "…", "name": "build box", "host": "cyb@devbox", "session": "main",
      "tmux_path": null, "ssh_options": [], "detach_other_clients": false,
      "frame": {"x": 400, "y": 300, "w": 800, "h": 600} } ] }
```

`bar_anchor` uses macOS screen coordinates (y grows upward). Older `bar_origin` positions are read until you move the bar or switch layouts.

Console frames use AppleScript `bounds` space: top-left origin, y growing downward from the primary display. Hand edits to `config.json` are picked up within a second.

## Source map

| Path | Responsibility |
| --- | --- |
| `Sources/TmuxManagerCore/Config.swift` | entry/config model, defaults, validation |
| `Sources/TmuxManagerCore/ConfigStore.swift` | atomic load/save, env-file generation, file watcher |
| `Sources/TmuxManagerCore/StateStore.swift` | wrapper state files, pid→argv validation |
| `Sources/TmuxManagerCore/AppleScripts.swift` | AppleScript builders + frame-line parser |
| `Sources/TmuxManagerCore/ProfileInstaller.swift` | dynamic profile inheriting iTerm2's default settings |
| `Sources/TmuxManagerCore/FrameClamp.swift` | on-screen clamping and coordinate conversion |
| `Sources/TmuxManagerCore/Shell.swift` | subprocess helper, `osascript`, ssh probe |
| `Sources/TmuxManagerCore/LocalTmux.swift` | local tmux lookup via login shell, local probe |
| `Sources/TmuxManager/AppModel.swift` | orchestration: open/activate/reconnect/add/edit/remove, timers |
| `Sources/TmuxManager/TerminalController.swift` | osascript calls to iTerm2, launch and profile recovery |
| `Sources/TmuxManager/BarUI.swift` | bar window/view, entry capsule, context menu |
| `Sources/TmuxManager/EntryEditor.swift` | add/edit window (not a sheet: a sheet would push the bar off its pin) |
| `Resources/attach.sh` | the wrapper |

## Gotchas

- AppleScript needs the Automation grant; if iTerm2 is not running the app starts it first, writing iTerm2's `quiet` marker (`~/Library/Application Support/iTerm2/quiet`) so the launch produces only the console window — no extra untitled iTerm2 window.
- `attach.sh` validates session names (`[A-Za-z0-9_.-]`) because the name travels through a remote shell.
- `-D` (detach other clients) is on by default: it silently kicks clients attached from other machines, which also fixes window-size shrinking caused by stale clients.
- Clicking a gray button opens a *new* window; a console closed seconds ago may still have a live wrapper (iTerm2's SIGHUP delay), so the new window replaces the state file and the old wrapper leaves it alone.
- `--debug` (or an empty `debug` file in the support directory) enables a distributed-notification hook for scripted testing:
  `osascript -l JavaScript tools/post-debug.js open <uuid>` (see `tools/post-debug.js`).
