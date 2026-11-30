from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .config import Frame, window_class_for_entry
from .frame_clamp import ScreenRect
from .log import LOG
from .state_store import process_cmdline


def entry_id_from_cmdline(
    argv: Sequence[str],
    attach_scripts: Sequence[str] = (),
) -> Optional[str]:
    """Extract the managed entry id from a wezterm-gui process cmdline."""
    for idx, arg in enumerate(argv[:-1]):
        if attach_scripts:
            matched = arg in attach_scripts
        else:
            matched = os.path.basename(arg) == "attach.sh"
        if matched and argv[idx + 1]:
            return argv[idx + 1]
    return None


@dataclass(frozen=True)
class WindowFrame:
    entry_id: str
    frame: Frame
    minimized: bool


class X11WindowManager:
    """EWMH/X11 window inspection and control via libwnck3 + Gdk (lazy-loaded)."""

    def __init__(self, attach_script: Optional[Path] = None) -> None:
        self._initialized = False
        self._wnck = None
        self._gdk = None
        self._gtk = None
        self._wnck_screen = None
        self._attach_scripts: Tuple[str, ...] = self._script_candidates(attach_script)

    @staticmethod
    def _script_candidates(attach_script: Optional[Path]) -> Tuple[str, ...]:
        if attach_script is None:
            return ()
        raw = str(attach_script)
        try:
            resolved = str(attach_script.resolve())
        except OSError:
            resolved = raw
        return (raw,) if resolved == raw else (raw, resolved)

    def _ensure_loaded(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk, Gtk

            self._gdk = Gdk
            self._gtk = Gtk
            try:
                gi.require_version("Wnck", "3.0")
                from gi.repository import Wnck

                self._wnck = Wnck
                screen = Wnck.Screen.get_default()
                if screen is not None:
                    screen.force_update()
                    self._wnck_screen = screen
            except Exception as exc:
                LOG.write(f"wnck unavailable: {exc}")
        except Exception as exc:
            LOG.write(f"gtk/gdk unavailable: {exc}")

    @property
    def available(self) -> bool:
        self._ensure_loaded()
        return self._wnck_screen is not None

    def _timestamp(self) -> int:
        if self._gtk is not None:
            ts = int(self._gtk.get_current_event_time())
            if ts > 0:
                return ts
        return int(time.monotonic() * 1000) & 0xFFFFFFFF

    def _refresh(self):
        self._ensure_loaded()
        if self._wnck_screen is None:
            return None
        try:
            self._wnck_screen.force_update()
        except Exception:
            pass
        return self._wnck_screen

    def _cmdline_entry_id(
        self, pid: int, cache: Dict[int, Optional[str]]
    ) -> Optional[str]:
        if pid <= 0:
            return None
        if pid not in cache:
            argv = process_cmdline(pid)
            cache[pid] = (
                entry_id_from_cmdline(argv, self._attach_scripts) if argv else None
            )
        return cache[pid]

    def _ordered_windows(self, screen) -> List:
        windows = list(screen.get_windows())
        if self._wnck is None:
            return windows
        normal_type = self._wnck.WindowType.NORMAL
        return sorted(windows, key=lambda w: 0 if w.get_window_type() == normal_type else 1)

    def _find_window(self, entry_id: str, window_pid: Optional[int] = None):
        screen = self._refresh()
        if screen is None or not entry_id:
            return None
        legacy_class = window_class_for_entry(entry_id).casefold()
        cmdline_cache: Dict[int, Optional[str]] = {}
        for win in self._ordered_windows(screen):
            pid = int(win.get_pid() or 0)
            if window_pid is not None and window_pid > 0 and pid == window_pid:
                return win
            if self._cmdline_entry_id(pid, cmdline_cache) == entry_id:
                return win
            inst = (win.get_class_instance_name() or "").casefold()
            grp = (win.get_class_group_name() or "").casefold()
            if inst == legacy_class or grp == legacy_class:
                return win
        return None

    def has_window(self, entry_id: str, window_pid: Optional[int] = None) -> bool:
        return self._find_window(entry_id, window_pid=window_pid) is not None

    def activate(self, entry_id: str, window_pid: Optional[int] = None) -> bool:
        win = self._find_window(entry_id, window_pid=window_pid)
        if win is None:
            return False
        ts = self._timestamp()
        try:
            workspace = win.get_workspace()
            screen = self._wnck_screen
            if workspace is not None and screen is not None:
                active_ws = screen.get_active_workspace()
                if active_ws is None or active_ws != workspace:
                    workspace.activate(ts)
            if win.is_minimized():
                win.unminimize(ts)
            win.activate(ts)
            return True
        except Exception as exc:
            LOG.write(f"x11 activate failed for {entry_id}: {exc}")
            return False

    def close(self, entry_id: str, window_pid: Optional[int] = None) -> bool:
        win = self._find_window(entry_id, window_pid=window_pid)
        if win is None:
            return False
        try:
            win.close(self._timestamp())
            return True
        except Exception as exc:
            LOG.write(f"x11 close failed for {entry_id}: {exc}")
            return False

    def apply_geometry(
        self, entry_id: str, frame: Frame, window_pid: Optional[int] = None
    ) -> bool:
        win = self._find_window(entry_id, window_pid=window_pid)
        if win is None or not frame.is_usable or self._wnck is None:
            return False
        try:
            if win.is_maximized():
                win.unmaximize()
            mask = (
                self._wnck.WindowMoveResizeMask.X
                | self._wnck.WindowMoveResizeMask.Y
                | self._wnck.WindowMoveResizeMask.WIDTH
                | self._wnck.WindowMoveResizeMask.HEIGHT
            )
            win.set_geometry(
                self._wnck.WindowGravity.STATIC,
                mask,
                int(round(frame.x)),
                int(round(frame.y)),
                int(round(frame.w)),
                int(round(frame.h)),
            )
            return True
        except Exception as exc:
            LOG.write(f"x11 set_geometry failed for {entry_id}: {exc}")
            return False

    def frames(
        self,
        wanted_entries: Iterable[str],
        entry_pids: Optional[Dict[str, int]] = None,
    ) -> Dict[str, WindowFrame]:
        screen = self._refresh()
        if screen is None:
            return {}
        wanted = {eid for eid in wanted_entries if eid}
        if not wanted:
            return {}
        pid_to_entry = {
            int(pid): eid
            for eid, pid in (entry_pids or {}).items()
            if eid in wanted and pid and int(pid) > 0
        }
        legacy_to_entry = {
            window_class_for_entry(eid).casefold(): eid for eid in wanted
        }
        cmdline_cache: Dict[int, Optional[str]] = {}
        out: Dict[str, WindowFrame] = {}
        for win in self._ordered_windows(screen):
            pid = int(win.get_pid() or 0)
            entry_id = pid_to_entry.get(pid)
            if entry_id is None:
                cand = self._cmdline_entry_id(pid, cmdline_cache)
                if cand in wanted:
                    entry_id = cand
            if entry_id is None:
                inst = (win.get_class_instance_name() or "").casefold()
                grp = (win.get_class_group_name() or "").casefold()
                entry_id = legacy_to_entry.get(inst) or legacy_to_entry.get(grp)
            if not entry_id or entry_id in out:
                continue
            try:
                x, y, w, h = win.get_geometry()
                out[entry_id] = WindowFrame(
                    entry_id=entry_id,
                    frame=Frame(x=float(x), y=float(y), w=float(w), h=float(h)),
                    minimized=bool(win.is_minimized()),
                )
            except Exception:
                continue
        return out

    def monitor_workareas(self) -> List[ScreenRect]:
        try:
            import gi

            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk
        except Exception:
            return []
        display = Gdk.Display.get_default()
        if display is None:
            return []
        rects: List[ScreenRect] = []
        for idx in range(display.get_n_monitors()):
            mon = display.get_monitor(idx)
            if mon is None:
                continue
            wa = mon.get_workarea()
            if wa.width > 0 and wa.height > 0:
                rects.append(
                    ScreenRect(
                        x=float(wa.x),
                        y=float(wa.y),
                        w=float(wa.width),
                        h=float(wa.height),
                    )
                )
        return rects
