from __future__ import annotations

import base64
import os
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tmux_manager.app_model import AppModel
from tmux_manager.config import BarOrigin, Config, Entry, Frame, UIConfig
from tmux_manager.config_store import ConfigStore
from tmux_manager.entry_order import EntryOrder
from tmux_manager.frame_clamp import BarAnchor, ScreenRect, clamp_frame, place_bar
from tmux_manager.log import install_wrapper
from tmux_manager.paths import Paths
from tmux_manager.shell import probe_ssh
from tmux_manager.state_store import StateStore, WrapperState
from tmux_manager.terminal_controller import build_plain_ssh_command, build_wezterm_command
from tmux_manager.x11_windows import WindowFrame, entry_id_from_cmdline


class _FakeScheduler:
    def call_later(self, delay_ms, fn):
        return 0

    def call_every(self, interval_ms, fn):
        return 0

    def cancel(self, handle):
        pass

    def call_main(self, fn):
        fn()


class _FakeController:
    def __init__(self) -> None:
        self.created = []
        self.activated = []
        self.closed = []
        self.window_frames = {}
        self.workareas = [ScreenRect(0, 0, 1920, 1080)]

    def create_window(self, entry, frame, on_done):
        self.created.append((entry.id, frame))
        on_done(None)

    def open_shell_window(self, entry, on_done):
        on_done(None)

    def activate(self, entry_id, on_done, window_pid=None):
        self.activated.append(entry_id)
        on_done(True)

    def close_window(self, entry_id, window_pid=None):
        self.closed.append(entry_id)

    def frames(self, entry_ids, entry_pids=None):
        return {
            eid: self.window_frames[eid]
            for eid in entry_ids
            if eid in self.window_frames
        }

    def monitor_workareas(self):
        return list(self.workareas)


class CoreTests(unittest.TestCase):
    def test_config_roundtrip_and_env_generation(self) -> None:
        cfg = Config.from_dict(
            {
                "version": 1,
                "ui": {"bar_origin": {"x": 1380, "y": 40}},
                "entries": [
                    {
                        "id": "e2",
                        "host": "cyb@devbox",
                        "session": "main",
                        "ssh_options": ["-p", "2222"],
                        "detach_other_clients": True,
                        "frame": {"x": 400, "y": 300, "w": 800, "h": 600},
                    },
                    {"id": "e1", "name": "Alpha", "host": "box1", "session": "work"},
                ],
            }
        )
        self.assertEqual([e.id for e in cfg.entries], ["e2", "e1"])

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Paths(Path(tmp)))
            store.save(cfg)
            self.assertEqual(store.load().config, cfg)
            env_text = (Path(tmp) / "env" / "e2.sh").read_text(encoding="utf-8")
            self.assertIn("HOST='cyb@devbox'", env_text)
            self.assertIn("DETACH_OTHER_CLIENTS=1", env_text)

    def test_reorder_stages_moves_until_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = AppModel(Paths(Path(tmp)), _FakeController(), scheduler=_FakeScheduler())
            z, a, b = [Entry(host=h, session="main") for h in ("z", "a", "b")]
            model.config.entries = [z, a, b]
            draft = EntryOrder(model.config.entries)
            self.assertFalse(draft.move(z.id, 10, 50, [20, 55, 83]))
            self.assertTrue(draft.move(z.id, 50, 90, [20, 55, 83]))
            self.assertTrue(draft.move(b.id, 0, 24, [12, 40, 75]))
            model.save()
            self.assertEqual(model.config_store.load().config.entries, [z, a, b])
            self.assertTrue(model.save_order(draft))
            self.assertEqual(model.config_store.load().config.entries, [b, a, z])

    def test_save_order_merges_unpolled_edits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = AppModel(Paths(Path(tmp)), _FakeController(), scheduler=_FakeScheduler())
            a, b, c, d = [Entry(host=h, session="main") for h in ("a", "b", "c", "d")]
            model.config.entries = [a, b, c]
            model.save()
            draft = EntryOrder([b, c, a])
            edited = model.config_store.load().config
            edited.entries[0].name = "renamed"
            edited.entries[0].frame = Frame(10, 20, 800, 600)
            edited.entries = [edited.entries[0], d, b]
            model.config_store.save(edited)
            self.assertTrue(model.save_order(draft))
            self.assertEqual(model.config_store.load().config.entries, [b, edited.entries[0], d])

    def test_loopback_entries_skip_ssh(self) -> None:
        for host in ("localhost", "user@LOCALHOST", "127.0.0.1", "user@127.5.6.7"):
            entry = Entry(host=host, session="main", ssh_options=["-p", "2222"])
            self.assertIn("IS_LOCAL=1", ConfigStore.env_contents(entry), host)
            argv = build_plain_ssh_command("wezterm", entry)
            self.assertEqual(argv[-1], "-l")
            self.assertNotIn("/usr/bin/ssh", argv)

        for host in ("localhost.example.com", "127.0.0.256", "127.1", "::1", "devbox"):
            entry = Entry(host=host, session="main", ssh_options=["-p", "2222"])
            self.assertIn("IS_LOCAL=0", ConfigStore.env_contents(entry), host)
            argv = build_plain_ssh_command("wezterm", entry)
            self.assertEqual(argv[-4:], ["/usr/bin/ssh", "-p", "2222", host])

    def test_local_probe_and_attach_use_configured_tmux(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            fake_tmux = Path(tmp) / "custom-tmux"
            fake_tmux.write_text(
                '#!/bin/bash\n'
                'if [[ -v TMUX || -v TMUX_PANE ]]; then exit 1; fi\n'
                'if [[ $1 == -V ]]; then echo "tmux test"; else echo "args: $*"; fi\n'
            )
            fake_tmux.chmod(0o700)
            entry = Entry(
                host="user@localhost",
                session="work",
                tmux_path=str(fake_tmux),
                ssh_options=["-p", "2222"],
                detach_other_clients=True,
            )
            ConfigStore(paths).save(Config(entries=[entry]))
            probe = probe_ssh(entry.host, entry.ssh_options, tmux_path=entry.effective_tmux_path)
            self.assertEqual(probe.summary, "Local tmux: tmux test")
            wrapper = Path(__file__).resolve().parent.parent / "resources" / "attach.sh"
            result = subprocess.run(
                ["bash", str(wrapper), entry.id],
                env=dict(
                    os.environ,
                    TMUX_MANAGER_DIR=tmp,
                    TMUX_MANAGER_SSH_BIN="/bin/true",
                    TMUX="outer",
                    TMUX_PANE="%1",
                ),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                check=True,
            )
            self.assertIn(b"args: new-session -A -D -s work\n", result.stdout)
            self.assertFalse(paths.state_path(entry.id).exists())

    def test_frame_clamp_and_bar_placement(self) -> None:
        screens = [ScreenRect(0, 0, 1920, 1080)]
        self.assertEqual(clamp_frame(Frame(100, 100, 800, 600), screens), Frame(100, 100, 800, 600))

        clamped = clamp_frame(Frame(5000, 2000, 800, 600), screens)
        self.assertLessEqual(clamped.x + clamped.w, 1920)
        self.assertLessEqual(clamped.y + clamped.h, 1080)

        placed = place_bar(400, 44, BarAnchor(right=1900, top=20), screens[0])
        self.assertEqual(placed, ScreenRect(1500, 20, 400, 44))
        self.assertEqual(place_bar(500, 44, BarAnchor(right=300, top=20), screens[0]).x, 0)

    def test_attach_wrapper_lifecycle_and_reconnect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.prepare_directories()
            install_wrapper(
                Path(__file__).resolve().parent.parent / "resources" / "attach.sh",
                paths,
            )

            entry = Entry(id="e-wrap", name="bd678", host="dummyhost", session="work", detach_other_clients=True)
            ConfigStore(paths).save(Config(entries=[entry]))

            fake_ssh = Path(tmp) / "fake_ssh.sh"
            fake_ssh.write_text("#!/bin/bash\nsleep 30\n", encoding="utf-8")
            os.chmod(fake_ssh, stat.S_IRWXU)

            console_output = Path(tmp) / "console.txt"
            output = console_output.open("wb")
            env = dict(
                os.environ,
                TMUX_MANAGER_DIR=str(paths.support_dir),
                TMUX_MANAGER_WINDOW_CLASS=entry.window_class,
                TMUX_MANAGER_SSH_BIN=str(fake_ssh),
            )
            proc = subprocess.Popen(
                [str(paths.attach_script_path), entry.id],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            try:
                store = StateStore(paths)
                first_ssh_pid = None
                for _ in range(40):
                    cur = store.live_states().get(entry.id)
                    if cur and cur.ssh_pid:
                        first_ssh_pid = cur.ssh_pid
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(first_ssh_pid)
                self.assertIn(
                    b'\x1b]1337;SetUserVar=tmux_manager_title='
                    + base64.b64encode(b'bd678') + b'\x07',
                    console_output.read_bytes(),
                )

                entry.name = "renamed"
                ConfigStore(paths).save(Config(entries=[entry]))
                os.kill(proc.pid, signal.SIGUSR1)
                new_ssh_pid = None
                for _ in range(40):
                    cur = store.live_states().get(entry.id)
                    if cur and cur.ssh_pid and cur.ssh_pid != first_ssh_pid:
                        new_ssh_pid = cur.ssh_pid
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(new_ssh_pid)
                self.assertIn(
                    b'\x1b]1337;SetUserVar=tmux_manager_title='
                    + base64.b64encode(b'renamed') + b'\x07',
                    console_output.read_bytes(),
                )
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                output.close()

            self.assertEqual(StateStore(paths).live_states(), {})

    def test_app_model_open_activate_close_and_frame_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            controller = _FakeController()
            model = AppModel(paths=paths, controller=controller, scheduler=_FakeScheduler())
            model.start()

            entry = Entry(id="e-open", host="host1", session="s1")
            self.assertTrue(model.add(entry))

            model.open(entry)
            self.assertEqual(len(controller.created), 1)
            model.busy.clear()

            model.states[entry.id] = WrapperState(
                entry_id=entry.id, wrapper_pid=999999
            )
            controller.window_frames[entry.id] = WindowFrame(
                entry_id=entry.id,
                frame=Frame(120, 80, 900, 650),
                minimized=False,
            )
            model.open(entry)
            self.assertEqual(controller.activated, [entry.id])

            model.close_console(entry)
            self.assertEqual(controller.closed, [entry.id])
            self.assertEqual(
                ConfigStore(paths).load().config.entry(entry.id).frame,
                Frame(120, 80, 900, 650),
            )

    def test_wezterm_uses_default_class_and_matches_by_cmdline(self) -> None:
        entry = Entry(id="e-dock", name="bd678", host="lnd-bd678", session="0")
        attach = "/home/user/.local/share/tmux-manager/attach.sh"
        argv = build_wezterm_command("/usr/bin/wezterm", attach, entry)
        self.assertNotIn("--class", argv)
        self.assertEqual(entry_id_from_cmdline(argv, (attach,)), entry.id)

        plain_argv = build_plain_ssh_command("/usr/bin/wezterm", entry)
        self.assertIsNone(entry_id_from_cmdline(plain_argv, (attach,)))
        self.assertIsNone(
            entry_id_from_cmdline(
                ["/usr/bin/wezterm-gui", "start", "--cwd", "/home/user", "--"],
                (attach,),
            )
        )

    @unittest.skipUnless(os.environ.get("DISPLAY"), "requires X11 display")
    def test_bar_keeps_right_edge_pinned_across_open_and_close(self) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gtk

        from tmux_manager.bar_ui import BarWindow

        def pump_until(predicate, timeout_s: float = 1.0) -> None:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                while Gtk.events_pending():
                    Gtk.main_iteration_do(False)
                if predicate():
                    return
                time.sleep(0.01)

        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.prepare_directories()
            entry = Entry(id="e-pin", name="bd678", host="lnd-bd678", session="0")
            model = AppModel(paths=paths)
            workareas = model.controller.monitor_workareas()
            self.assertTrue(workareas)
            wa = workareas[0]
            right_edge = int(round(wa.right))
            top_y = int(round(wa.y))

            cfg = Config(
                # Let the bar clamp to the screen edge regardless of label width.
                ui=UIConfig(bar_origin=BarOrigin(float(right_edge - 40), float(top_y))),
                entries=[entry],
            )
            ConfigStore(paths).save(cfg)

            model = AppModel(paths=paths)
            model.refresh_states = lambda: None
            bar = BarWindow(model=model)
            try:
                bar.start()
                pump_until(lambda: bar._pending_frame is None)
                start_pos = tuple(bar.get_position())
                start_sz = tuple(bar.get_size())
                self.assertEqual(start_pos[0] + start_sz[0], right_edge)

                self.assertLess(start_sz[0], 120)
                self.assertEqual(start_sz[1], 36)
                handle_x, _ = bar._handle.translate_coordinates(bar, 0, 0)
                plus_x, _ = bar._plus_btn.translate_coordinates(bar, 0, 0)
                self.assertLessEqual(plus_x + bar._plus_btn.get_allocated_width(), handle_x)
                self.assertEqual(handle_x + bar._handle.get_allocated_width(), start_sz[0])

                # Clicking entry enters busy state (spinner widens pill)
                model.busy.add(entry.id)
                model._notify()
                pump_until(lambda: bar._pending_frame is None)
                busy_pos = tuple(bar.get_position())
                busy_sz = tuple(bar.get_size())
                self.assertGreater(busy_sz[0], start_sz[0])
                self.assertEqual(busy_pos[0] + busy_sz[0], right_edge)

                # The reconnect button replaces the spinner without shifting the bar.
                model.states[entry.id] = WrapperState(
                    entry_id=entry.id,
                    wrapper_pid=os.getpid(),
                    window_class=entry.window_class,
                )
                model.busy.discard(entry.id)
                model._notify()
                pump_until(lambda: bar._pending_frame is None)
                open_pos = tuple(bar.get_position())
                open_sz = tuple(bar.get_size())
                self.assertEqual(open_sz, busy_sz)
                self.assertEqual(open_pos[0] + open_sz[0], right_edge)

                # Keep the hover target mapped while reconnecting under the pointer.
                button = bar._pills[entry.id]._reconnect_btn
                model.busy.add(entry.id)
                model.reconnecting.add(entry.id)
                model._notify()
                pump_until(lambda: bar._pending_frame is None)
                self.assertTrue(button.get_mapped())
                self.assertFalse(button.is_sensitive())
                self.assertEqual(tuple(bar.get_size()), open_sz)
                model.reconnecting.remove(entry.id)
                model.busy.remove(entry.id)
                model._notify()
                self.assertTrue(button.is_sensitive())

                # Closing console shrinks pill back while keeping right edge pinned
                model.states.pop(entry.id, None)
                model._notify()
                pump_until(lambda: bar._pending_frame is None)
                closed_pos = tuple(bar.get_position())
                closed_sz = tuple(bar.get_size())
                self.assertEqual(closed_sz[0], start_sz[0])
                self.assertEqual(closed_pos[0] + closed_sz[0], right_edge)
            finally:
                bar.shutdown()
                bar.destroy()
                while Gtk.events_pending():
                    Gtk.main_iteration_do(False)


if __name__ == "__main__":
    unittest.main()
