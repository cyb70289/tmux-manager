from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from .app_model import AppModel
from .config import BarOrigin, Entry
from .entry_editor import EntryEditor
from .entry_order import EntryOrder
from .frame_clamp import BarAnchor, ScreenRect, place_bar
from .log import LOG

_LABEL_CHAR_LIMIT = 10
_BAR_HEIGHT = 36
_BAR_PAD_LEFT = 6
_BAR_PAD_RIGHT = 2
_BAR_PAD_Y = 4
_HANDLE_WIDTH = 12
_SPACING = 5
_FRAME_SETTLE_MS = 300
_FRAME_REPOSITION_SETTLE_MS = 150

_CSS = b"""
window.tm-bar-window {
    background-color: transparent;
}
.tm-bar-surface {
    background-color: rgba(32, 36, 44, 0.94);
    border-radius: 6px;
    border: 1px solid rgba(255, 255, 255, 0.14);
}
.tm-grip {
    min-width: 2px;
    min-height: 18px;
    border-radius: 2px;
    background-color: rgba(240, 244, 248, 0.6);
}
.tm-grip.hovered {
    min-width: 4px;
    min-height: 22px;
    background-color: #f0f4f8;
}
.tm-pill {
    border-radius: 5px;
    min-height: 26px;
    padding: 0 5px;
    border: 1px solid rgba(255, 255, 255, 0.22);
    background-color: rgba(255, 255, 255, 0.09);
    color: #f0f4f8;
}
.tm-pill:hover, .tm-pill.hovered {
    background-color: rgba(255, 255, 255, 0.18);
}
.tm-pill.active {
    background-color: rgba(52, 199, 89, 0.28);
    border-color: rgba(52, 199, 89, 0.85);
}
.tm-pill.active:hover, .tm-pill.active.hovered {
    background-color: rgba(39, 149, 67, 0.72);
}
.tm-pill-label {
    font-weight: 800;
    font-size: 15px;
    color: #f0f4f8;
}
/* The icon slots include the label's trailing padding. */
.tm-pill.with-icon {
    padding-right: 0;
}
.tm-pill spinner {
    min-width: 14px;
    min-height: 14px;
    color: #f0f4f8;
}
.tm-pill > spinner {
    margin: 0 5px 0 8px;
}
@keyframes tm-reconnect-spin {
    to { -gtk-icon-transform: rotate(1turn); }
}
button.tm-reconnect-btn.spinning image {
    animation: tm-reconnect-spin 550ms ease-in-out 1;
}
button.tm-reconnect-btn {
    padding: 0 0 0 3px;
    min-width: 24px;
    min-height: 26px;
    border: none;
    background: transparent;
    box-shadow: none;
    color: #f0f4f8;
}
button.tm-reconnect-btn:hover {
    background: transparent;
}
button.tm-plus-btn {
    padding: 0;
    min-width: 22px;
    min-height: 22px;
    border-radius: 4px;
    border: none;
    background: transparent;
    box-shadow: none;
    color: #e6edf3;
    font-size: 17px;
    font-weight: 700;
}
button.tm-plus-btn:hover {
    background-color: rgba(255, 255, 255, 0.14);
}
.tm-bar-surface.reordering, .reordering .tm-pill {
    border-color: #419cff;
}
.reordering .tm-pill.lifted {
    background-color: #1376d8;
}
.reordering button.tm-plus-btn {
    color: #419cff;
}
.tm-error-label {
    color: #ff6b6b;
    font-size: 12px;
    font-weight: 600;
    padding: 0 4px;
}
"""


def _tooltip_for(entry: Entry) -> str:
    if entry.display_name == entry.address:
        return entry.address
    return f"{entry.display_name} — {entry.address}"


def _shorten(message: str, limit: int = 58) -> str:
    if len(message) <= limit:
        return message
    return message[: limit - 1] + "…"


class EntryPill(Gtk.EventBox):
    """One session button: gray when closed, green when open."""

    def __init__(
        self,
        entry: Entry,
        on_open: Callable[[Entry], None],
        on_reconnect: Callable[[Entry], None],
        on_close: Callable[[Entry], None],
        on_plain_ssh: Callable[[Entry], None],
        on_edit: Callable[[Entry], None],
        on_remove: Callable[[Entry], None],
        on_reorder: Callable[[], None],
    ) -> None:
        super().__init__()
        self.entry = entry
        self.is_active = False
        self.is_busy = False
        self.is_reconnecting = False
        self._on_open = on_open
        self._on_reconnect = on_reconnect
        self._on_close = on_close
        self._on_plain_ssh = on_plain_ssh
        self._on_edit = on_edit
        self._on_remove = on_remove
        self._on_reorder = on_reorder
        self._reordering = False

        self.set_visible_window(False)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("button-press-event", self._on_button_press)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("realize", self._update_cursor)

        self._box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self._box.get_style_context().add_class("tm-pill")
        self._box.set_valign(Gtk.Align.CENTER)

        self._label = Gtk.Label(label="")
        self._label.get_style_context().add_class("tm-pill-label")
        self._label.set_valign(Gtk.Align.CENTER)
        self._box.pack_start(self._label, False, False, 0)

        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_no_show_all(True)
        self._box.pack_start(self._spinner, False, False, 0)

        # Keep the same hover target while the reconnect spinner replaces the icon.
        icon = Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU)
        icon.set_pixel_size(14)
        self._reconnect_spinner = Gtk.Spinner()
        self._reconnect_stack = Gtk.Stack()
        self._reconnect_stack.set_halign(Gtk.Align.CENTER)
        self._reconnect_stack.set_valign(Gtk.Align.CENTER)
        self._reconnect_stack.add_named(icon, "icon")
        self._reconnect_stack.add_named(self._reconnect_spinner, "spinner")
        self._reconnect_stack.show_all()

        self._reconnect_btn = Gtk.Button()
        self._reconnect_btn.add(self._reconnect_stack)
        self._reconnect_btn.get_accessible().set_name("Reconnect")
        self._reconnect_btn.set_relief(Gtk.ReliefStyle.NONE)
        self._reconnect_btn.set_can_focus(False)
        self._reconnect_btn.get_style_context().add_class("tm-reconnect-btn")
        self._reconnect_btn.set_tooltip_text(
            "Reconnect in the same window"
        )
        self._reconnect_btn.set_no_show_all(True)
        self._reconnect_btn.connect("enter-notify-event", self._on_reconnect_enter)
        self._reconnect_btn.connect("leave-notify-event", self._stop_hover_spin)
        self._reconnect_btn.connect("clicked", self._on_reconnect_clicked)
        self._reconnect_btn.connect("button-press-event", self._on_reconnect_press)
        self._box.pack_start(self._reconnect_btn, False, False, 0)

        self.add(self._box)
        self.update(entry, False, False, False)

    def _update_cursor(self, *_args) -> None:
        win = self.get_window()
        if win is not None:
            name = "grab" if self._reordering else "pointer"
            cursor = Gdk.Cursor.new_from_name(win.get_display(), name)
            if cursor is not None:
                win.set_cursor(cursor)

    def update(
        self,
        entry: Entry,
        is_active: bool,
        is_busy: bool,
        is_reconnecting: bool,
        reordering: bool = False,
    ) -> None:
        if self._reordering != reordering:
            self._reordering = reordering
            self._update_cursor()
        self.entry = entry
        self.is_active = is_active
        self.is_busy = is_busy
        self.is_reconnecting = is_reconnecting

        self._label.set_text(entry.display_name[:_LABEL_CHAR_LIMIT])
        self.set_tooltip_text(None if reordering else _tooltip_for(entry))

        ctx = self._box.get_style_context()
        if is_active:
            ctx.add_class("active")
        else:
            ctx.remove_class("active")

        show_reconnect = not reordering and (is_active or is_reconnecting)
        show_reconnect_spinner = show_reconnect and is_reconnecting
        self._reconnect_btn.set_visible(show_reconnect)
        self._reconnect_btn.set_sensitive(not is_busy)
        if is_busy or not show_reconnect:
            self._stop_hover_spin()
        if show_reconnect_spinner:
            self._reconnect_stack.set_visible_child_name("spinner")
            self._reconnect_spinner.start()
        else:
            self._reconnect_spinner.stop()
            self._reconnect_stack.set_visible_child_name("icon")

        if is_busy or show_reconnect:
            ctx.add_class("with-icon")
        else:
            ctx.remove_class("with-icon")

        if is_busy and not show_reconnect_spinner:
            self._spinner.show()
            self._spinner.start()
        else:
            self._spinner.stop()
            self._spinner.hide()

    def _on_enter(self, *_args) -> bool:
        self._box.get_style_context().add_class("hovered")
        return False

    def _on_leave(self, *_args) -> bool:
        self._box.get_style_context().remove_class("hovered")
        return False

    def _on_reconnect_enter(self, button, event) -> bool:
        # Re-enabling the button under a stationary pointer also emits an enter.
        if (
            event.mode == Gdk.CrossingMode.NORMAL
            and button.is_sensitive()
            and button.get_settings().props.gtk_enable_animations
        ):
            button.get_style_context().add_class("spinning")
        return False

    def _stop_hover_spin(self, *_args) -> bool:
        self._reconnect_btn.get_style_context().remove_class("spinning")
        return False

    def _on_reconnect_clicked(self, *_args) -> None:
        if not self.is_busy:
            self._stop_hover_spin()
            self._on_reconnect(self.entry)

    def _on_reconnect_press(self, _widget, event) -> bool:
        if event.button == 3:
            self._popup_menu(event)
            return True
        return False

    def _on_button_press(self, _widget, event) -> bool:
        if self._reordering:
            return True
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            if not self.is_busy:
                self._on_open(self.entry)
            return True
        if event.button == 3:
            self._popup_menu(event)
            return True
        return False

    def _popup_menu(self, event) -> None:
        menu = Gtk.Menu()

        close_item = Gtk.MenuItem.new_with_label("Close")
        close_item.set_sensitive(self.is_active and not self.is_busy)
        close_item.connect("activate", lambda *_: self._on_close(self.entry))
        menu.append(close_item)

        menu.append(Gtk.SeparatorMenuItem())

        plain_item = Gtk.MenuItem.new_with_label(
            "Plain Shell" if self.entry.is_local else "Plain SSH"
        )
        plain_item.connect("activate", lambda *_: self._on_plain_ssh(self.entry))
        menu.append(plain_item)

        menu.append(Gtk.SeparatorMenuItem())

        edit_item = Gtk.MenuItem.new_with_label("Edit…")
        edit_item.connect("activate", lambda *_: self._on_edit(self.entry))
        menu.append(edit_item)

        remove_item = Gtk.MenuItem.new_with_label("Remove…")
        remove_item.connect("activate", lambda *_: self._on_remove(self.entry))
        menu.append(remove_item)

        menu.append(Gtk.SeparatorMenuItem())
        reorder_item = Gtk.MenuItem.new_with_label("Reorder")
        reorder_item.connect("activate", lambda *_: self._on_reorder())
        menu.append(reorder_item)

        menu.show_all()
        menu.popup_at_pointer(event)


class BarWindow(Gtk.Window):
    """Floating, borderless, draggable, right-edge-pinned bar."""

    def __init__(self, model: AppModel, debug_enabled: bool = False) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.model = model
        self.debug_enabled = debug_enabled
        self._pills: Dict[str, EntryPill] = {}
        self._draft: Optional[EntryOrder] = None
        self._dragged: Optional[EntryPill] = None
        self._scroll_timer: Optional[int] = None
        self._anchor: Optional[BarAnchor] = None
        self._pending_frame: Optional[Tuple[int, int, int, int]] = None
        self._pending_repositioned = False
        self._frame_settle_timer: Optional[int] = None
        self._ready = False
        self._last_seen_origin: Optional[Tuple[int, int]] = None
        self._origin_timer: Optional[int] = None

        self._install_css()
        self._configure_window()
        self._build_layout()

        self.model.on_change = self._on_model_changed

    @staticmethod
    def _install_css() -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(_CSS)
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _configure_window(self) -> None:
        self.set_title("TmuxManager")
        self.set_wmclass("tmux-manager", "TmuxManager")
        icon_path = Path(__file__).resolve().parent.parent / "resources" / "tmux-manager.svg"
        Gtk.Window.set_default_icon_from_file(str(icon_path))
        self.set_icon_from_file(str(icon_path))
        self.set_role("tmux-manager-bar")
        self.get_style_context().add_class("tm-bar-window")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.stick()
        self.set_app_paintable(True)

        screen = self.get_screen()
        visual = screen.get_rgba_visual() if screen is not None else None
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        self.connect("configure-event", self._on_configure)
        self.connect("key-press-event", self._on_key_press)
        self.connect("delete-event", self._on_delete)

    def _build_layout(self) -> None:
        self._drag_box = Gtk.EventBox()
        self._drag_box.set_visible_window(True)
        self._drag_box.get_style_context().add_class("tm-bar-surface")
        self._drag_box.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self._drag_box.connect("button-press-event", self._on_bar_press)

        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self._scroll.set_propagate_natural_height(True)
        self._gesture = Gtk.GestureDrag.new(self._scroll)
        self._gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._gesture.connect("drag-begin", self._begin_drag)
        self._gesture.connect("drag-update", self._drag_update)
        self._gesture.connect("drag-end", self._drop)
        self._gesture.connect("cancel", self._end_drag)

        self._row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=_SPACING)
        self._row.set_halign(Gtk.Align.CENTER)
        self._row.set_valign(Gtk.Align.CENTER)

        self._error_box = Gtk.EventBox()
        self._error_box.set_visible_window(False)
        self._error_box.set_no_show_all(True)
        self._error_box.connect("button-press-event", self._on_error_click)
        self._error_label = Gtk.Label(label="")
        self._error_label.get_style_context().add_class("tm-error-label")
        self._error_box.add(self._error_label)

        self._plus_btn = Gtk.Button.new_with_label("+")
        self._plus_btn.set_relief(Gtk.ReliefStyle.NONE)
        self._plus_btn.set_can_focus(False)
        self._plus_btn.set_valign(Gtk.Align.CENTER)
        self._plus_btn.get_style_context().add_class("tm-plus-btn")
        self._plus_btn.set_tooltip_text("Add host:session")
        self._plus_btn.connect("clicked", lambda *_: self.add_entry())

        self._row.pack_start(self._error_box, False, False, 0)
        self._row.pack_end(self._plus_btn, False, False, 0)

        # Keep the original pill's slot in the row while its preview follows the pointer.
        self._preview = Gtk.Label()
        for style in ("tm-pill", "tm-pill-label", "lifted"):
            self._preview.get_style_context().add_class(style)
        self._preview.set_halign(Gtk.Align.START)
        self._preview.set_valign(Gtk.Align.CENTER)
        self._preview.set_no_show_all(True)
        overlay = Gtk.Overlay()
        overlay.add(self._row)
        overlay.add_overlay(self._preview)
        overlay.set_overlay_pass_through(self._preview, True)
        self._scroll.add(overlay)

        self._save_btn = Gtk.Button.new_with_label("✓")
        self._save_btn.set_tooltip_text("Save order (Esc to discard)")
        self._save_btn.get_style_context().add_class("tm-plus-btn")
        self._save_btn.set_no_show_all(True)
        self._save_btn.connect("clicked", self._save_order)
        self._save_btn.set_valign(Gtk.Align.CENTER)
        self._save_btn.set_margin_start(_SPACING)

        # Keep the entire handle outside the scrolling and reorder gesture area.
        self._handle = Gtk.EventBox()
        self._handle.set_size_request(_HANDLE_WIDTH, -1)
        self._handle.set_margin_start(_BAR_PAD_RIGHT)
        self._handle.set_tooltip_text("Drag to move the bar")
        self._handle.connect("realize", self._set_handle_cursor)
        grip = Gtk.Box()
        grip.set_halign(Gtk.Align.CENTER)
        grip.set_valign(Gtk.Align.CENTER)
        style = grip.get_style_context()
        style.add_class("tm-grip")
        self._handle.connect("enter-notify-event", lambda *_: style.add_class("hovered"))
        self._handle.connect("leave-notify-event", lambda *_: style.remove_class("hovered"))
        self._handle.add(grip)

        strip = Gtk.Box()
        strip.set_margin_start(_BAR_PAD_LEFT)
        self._scroll.set_valign(Gtk.Align.CENTER)
        strip.pack_start(self._scroll, True, True, 0)
        strip.pack_start(self._save_btn, False, False, 0)
        strip.pack_end(self._handle, False, False, 0)
        self._drag_box.add(strip)
        self.add(self._drag_box)

    @staticmethod
    def _set_handle_cursor(handle) -> None:
        cursor = Gdk.Cursor.new_from_name(handle.get_display(), "grab")
        handle.get_window().set_cursor(cursor)

    def start(self) -> None:
        self.model.start()
        self._drag_box.show_all()
        self._rebuild_row()
        self._refresh_geometry(initial=True)
        self.show()
        self._ready = True
        self._origin_timer = GLib.timeout_add_seconds(1, self._sample_origin)

    def shutdown(self) -> None:
        self._end_drag()
        self._cancel_frame_settle_timer()
        if self._origin_timer is not None:
            try:
                GLib.source_remove(self._origin_timer)
            except Exception:
                pass
            self._origin_timer = None
        EntryEditor.close_active()
        self.model.shutdown()

    def raise_bar(self) -> None:
        self.show()
        self.present()

    def add_entry(self) -> None:
        if self._draft is not None:
            return
        self.raise_bar()
        EntryEditor.present(entry=None, model=self.model, near=self)

    def _edit_entry(self, entry: Entry) -> None:
        EntryEditor.present(entry=entry, model=self.model, near=self)

    def _remove_entry(self, entry: Entry) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=None,
            flags=0,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Remove {entry.display_name}?",
        )
        dialog.set_keep_above(True)
        secondary = (
            "The console window for this entry will be closed. "
            "The tmux session itself is only killed if you tick the box below."
            if self.model.is_active(entry)
            else "This only removes the entry from the bar."
        )
        dialog.format_secondary_text(secondary)

        kill_check = Gtk.CheckButton.new_with_label(
            f"Also kill the {'local' if entry.is_local else 'remote'} tmux session ({entry.session})"
        )
        kill_check.set_active(True)
        area = dialog.get_message_area()
        area.pack_end(kill_check, False, False, 6)
        kill_check.show()

        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        remove_btn = dialog.add_button("Remove", Gtk.ResponseType.OK)
        remove_btn.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.OK)

        response = dialog.run()
        kill_remote = kill_check.get_active()
        dialog.destroy()
        if response == Gtk.ResponseType.OK:
            self.model.remove(entry, kill_remote_session=kill_remote)

    # MARK: - Row updates & geometry

    def _on_model_changed(self) -> None:
        if not self._ready:
            return
        self._rebuild_row()
        self._refresh_geometry(initial=False)

    def _rebuild_row(self) -> None:
        if self.model.error_message:
            self._error_label.set_text(_shorten(self.model.error_message))
            self._error_box.set_tooltip_text(
                f"{self.model.error_message} (click to dismiss)"
            )
            self._error_label.show()
            self._error_box.show()
        else:
            self._error_box.hide()

        entries = self.model.config.entries
        if self._draft is not None:
            self._draft = EntryOrder(self._draft.apply(entries))
        live_ids = set()
        for entry in entries:
            pill = self._pills.get(entry.id)
            if pill is None:
                pill = EntryPill(
                    entry=entry,
                    on_open=self.model.open,
                    on_reconnect=self.model.reconnect,
                    on_close=self.model.close_console,
                    on_plain_ssh=self.model.open_plain_ssh,
                    on_edit=self._edit_entry,
                    on_remove=self._remove_entry,
                    on_reorder=self._begin_reorder,
                )
                self._pills[entry.id] = pill
                self._row.pack_start(pill, False, False, 0)
                pill.show_all()
            pill.update(
                entry=entry,
                is_active=self.model.is_active(entry),
                is_busy=self.model.is_busy(entry),
                is_reconnecting=self.model.is_reconnecting(entry),
                reordering=self._draft is not None,
            )
            live_ids.add(entry.id)

        if self._dragged and self._dragged.entry.id not in live_ids:
            self._end_drag()
        for eid in self._pills.keys() - live_ids:
            self._row.remove(self._pills.pop(eid))
        ids = self._draft.ids if self._draft else [entry.id for entry in entries]
        for index, eid in enumerate(ids, start=1):
            self._row.reorder_child(self._pills[eid], index)

    # MARK: - Reordering

    def _begin_reorder(self) -> None:
        self._draft = EntryOrder(self.model.config.entries)
        self._drag_box.get_style_context().add_class("reordering")
        self._plus_btn.hide()
        self._save_btn.show()
        self._on_model_changed()
        self.raise_bar()

    def _finish_reorder(self) -> None:
        self._end_drag()
        self._draft = None
        self._drag_box.get_style_context().remove_class("reordering")
        self._save_btn.hide()
        self._plus_btn.show()
        self._on_model_changed()

    def _save_order(self, _button) -> None:
        if self._draft is None:
            return
        if self.model.save_order(self._draft):
            self._finish_reorder()
        else:
            self._scroll.get_hadjustment().set_value(0)  # Reveal the error.

    def _begin_drag(self, gesture, x, y) -> None:
        if self._draft is None:
            return
        for pill in self._pills.values():
            px, py = pill.translate_coordinates(self._scroll, 0, 0)
            if (
                px <= x < px + pill.get_allocated_width()
                and py <= y < py + pill.get_allocated_height()
            ):
                self._dragged = pill
                self._start_x = x
                self._grab_offset = x - px
                break

    def _drag_update(self, gesture, dx, dy) -> None:
        if self._dragged is None:
            return
        if self._scroll_timer is None:
            self._dragged.set_opacity(0)
            self._preview.show()
            self._scroll_timer = GLib.timeout_add(16, self._auto_scroll)
        self._pointer_x = self._start_x + dx
        self._position_drag()

    def _position_drag(self) -> None:
        pill = self._dragged
        if pill is None or self._draft is None:
            return
        # GTK allocates reordered children on the next frame. Compute the new
        # slot centers immediately, even for several motion events per frame.
        pills = [self._pills[eid] for eid in self._draft.ids]
        first = min(p.get_allocation().x for p in pills)
        x = first
        centers = []
        for item in pills:
            width = item.get_allocated_width()
            centers.append(x + width / 2)
            x += width + _SPACING

        width = pill.get_allocated_width()
        offset = self._scroll.get_hadjustment().get_value()
        left = self._pointer_x + offset - self._grab_offset
        left = max(first, min(left, x - _SPACING - width))
        self._preview.set_text(pill.entry.display_name[:_LABEL_CHAR_LIMIT])
        self._preview.set_size_request(width, -1)
        self._preview.set_margin_start(round(left))
        eid = pill.entry.id
        if self._draft.move(eid, left, left + width, centers):
            self._row.reorder_child(pill, 1 + self._draft.ids.index(eid))

    def _auto_scroll(self) -> bool:
        # Use the last motion event, not an X server round trip per tick.
        adj = self._scroll.get_hadjustment()
        width = adj.get_page_size()
        edge = min(24, width / 3)
        x = self._pointer_x
        distance = x - edge if x < edge else max(0, x - width + edge)
        old = adj.get_value()
        adj.set_value(old + max(-10, min(10, distance / 2)))
        if adj.get_value() != old:
            self._position_drag()
        return True

    def _drop(self, gesture, dx, dy) -> None:
        # A fast release can overtake the last compressed motion event on X11.
        if self._dragged is not None and (dx or self._scroll_timer is not None):
            self._pointer_x = self._start_x + dx
            self._position_drag()
        self._end_drag()

    def _end_drag(self, *_args) -> None:
        if self._scroll_timer is not None:
            GLib.source_remove(self._scroll_timer)
            self._scroll_timer = None
        if self._dragged is not None:
            self._dragged.set_opacity(1)
            self._dragged = None
            self._preview.hide()

    def _current_monitor_rect(
        self, hint_origin: Optional[BarOrigin] = None
    ) -> Tuple[ScreenRect, list[ScreenRect]]:
        all_rects = self.model.controller.monitor_workareas()
        display = Gdk.Display.get_default()
        visible: Optional[ScreenRect] = None
        if hint_origin is not None and all_rects:
            pt = (hint_origin.x, hint_origin.y)
            visible = next((r for r in all_rects if r.contains(pt)), None)
        if visible is None and display is not None and self.get_window() is not None:
            mon = display.get_monitor_at_window(self.get_window())
            if mon is not None:
                wa = mon.get_workarea()
                if wa.width > 0 and wa.height > 0:
                    visible = ScreenRect(
                        float(wa.x), float(wa.y), float(wa.width), float(wa.height)
                    )
        if visible is None:
            visible = all_rects[0] if all_rects else ScreenRect(0.0, 0.0, 1280.0, 800.0)
        if not all_rects:
            all_rects = [visible]
        return visible, all_rects

    def _refresh_geometry(self, initial: bool) -> None:
        hint_origin = self.model.bar_origin if initial else None
        visible, all_rects = self._current_monitor_rect(hint_origin=hint_origin)
        max_width = max(200.0, visible.w - 40.0)

        _, row_nat = self._row.get_preferred_size()
        pinned = _BAR_PAD_LEFT + _BAR_PAD_RIGHT + _HANDLE_WIDTH
        if self._draft:
            pinned += self._save_btn.get_preferred_width()[1]
        content_width = row_nat.width + pinned
        width = min(content_width, max_width)
        height = float(max(_BAR_HEIGHT, row_nat.height + _BAR_PAD_Y * 2))

        # Avoid the scrollbar's minimum width on short rows.
        self._scroll.set_policy(
            Gtk.PolicyType.AUTOMATIC if content_width > max_width else Gtk.PolicyType.EXTERNAL,
            Gtk.PolicyType.NEVER,
        )
        self._scroll.set_size_request(
            int(width - pinned),
            int(max(1, height - _BAR_PAD_Y * 2)),
        )

        if initial:
            origin = self.model.bar_origin
            if origin is not None:
                x, y = origin.x, origin.y
            else:
                x = visible.right - width - 20.0
                y = visible.y + 20.0
            x, y = self._clamp_origin(x, y, width, height, visible, all_rects)
            self._anchor = BarAnchor.from_rect(ScreenRect(x, y, width, height))

        if self._anchor is not None:
            placed = place_bar(width, height, self._anchor, visible)
            x, y = placed.x, placed.y
        else:
            cur_x, cur_y = self.get_position()
            x, y = float(cur_x), float(cur_y)

        x, y = self._clamp_origin(x, y, width, height, visible, all_rects)
        self._apply_frame(int(round(x)), int(round(y)), int(round(width)), int(round(height)))
        if self.debug_enabled:
            LOG.write(
                f"bar set=({x:.0f},{y:.0f},{width:.0f},{height:.0f}) "
                f"anchor={self._anchor}"
            )

    @staticmethod
    def _clamp_origin(
        x: float,
        y: float,
        w: float,
        h: float,
        visible: ScreenRect,
        all_rects: list[ScreenRect],
    ) -> Tuple[float, float]:
        bar = ScreenRect(x, y, w, h)
        reachable = any(r.intersection_area(bar) > 400.0 for r in all_rects)
        if not reachable:
            x = visible.right - w - 20.0
            y = visible.y + 20.0
        min_x = min(r.x for r in all_rects)
        max_x = max(r.right for r in all_rects)
        min_y = min(r.y for r in all_rects)
        max_y = max(r.bottom for r in all_rects)
        x = min(max(x, min_x), max(min_x, max_x - w))
        y = min(max(y, min_y), max(min_y, max_y - h))
        return x, y

    def _cancel_frame_settle_timer(self) -> None:
        if self._frame_settle_timer is not None:
            try:
                GLib.source_remove(self._frame_settle_timer)
            except Exception:
                pass
            self._frame_settle_timer = None

    def _finish_pending_frame(self) -> None:
        self._cancel_frame_settle_timer()
        self._pending_frame = None
        self._pending_repositioned = False
        self._last_seen_origin = tuple(self.get_position())

    def _on_frame_settle_timeout(self) -> bool:
        self._frame_settle_timer = None
        if self._pending_frame is not None and not self._pending_repositioned:
            tx, ty, _tw, _th = self._pending_frame
            if tuple(self.get_position()) != (tx, ty):
                self._pending_repositioned = True
                self.move(tx, ty)
                self._frame_settle_timer = GLib.timeout_add(
                    _FRAME_REPOSITION_SETTLE_MS, self._on_frame_settle_timeout
                )
                return False
        self._finish_pending_frame()
        return False

    def _apply_frame(self, x: int, y: int, w: int, h: int) -> None:
        target = (x, y, w, h)
        mapped = self.get_mapped()
        if mapped and self._pending_frame is None:
            cur_x, cur_y = self.get_position()
            cur_w, cur_h = self.get_size()
            if (cur_x, cur_y, cur_w, cur_h) == target:
                self._last_seen_origin = (x, y)
                return

        self._cancel_frame_settle_timer()
        self._pending_frame = target
        self._pending_repositioned = False
        cur_w, cur_h = self.get_size()
        shrinking = mapped and (w < cur_w or h < cur_h)

        self._drag_box.set_size_request(w, h)
        self.set_size_request(w, h)
        if mapped:
            self.resize(w, h)
            if not shrinking:
                self.move(x, y)
        else:
            self.set_default_size(w, h)
            self.move(x, y)

        self._last_seen_origin = (x, y)
        self._frame_settle_timer = GLib.timeout_add(
            _FRAME_SETTLE_MS, self._on_frame_settle_timeout
        )

    def apply_debug_frame(self, x: float, y: float, w: float, h: float) -> None:
        self._apply_frame(int(round(x)), int(round(y)), int(round(w)), int(round(h)))
        self._anchor = BarAnchor.from_rect(ScreenRect(x, y, w, h))

    # MARK: - Events

    def _on_bar_press(self, _widget, event) -> bool:
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            self._finish_pending_frame()
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        return False

    def _on_error_click(self, _widget, event) -> bool:
        if event.button == 1:
            self.model.dismiss_error()
            return True
        return False

    def _on_configure(self, _widget, event) -> bool:
        if self._pending_frame is not None:
            tx, ty, tw, th = self._pending_frame
            if event.width == tw and event.height == th:
                if (event.x, event.y) == (tx, ty):
                    self._finish_pending_frame()
                elif not self._pending_repositioned:
                    self._pending_repositioned = True
                    self.move(tx, ty)
            return False
        self._sample_origin()
        return False

    def _sample_origin(self) -> bool:
        if not self._ready or self._pending_frame is not None:
            return True
        origin = tuple(self.get_position())
        if origin == self._last_seen_origin:
            return True
        self._last_seen_origin = origin
        w, _ = self.get_size()
        self._anchor = BarAnchor(right=float(origin[0] + w), top=float(origin[1]))
        if self.debug_enabled:
            LOG.write(f"bar moved to {origin} anchor={self._anchor}")
        self.model.set_bar_origin(BarOrigin(x=float(origin[0]), y=float(origin[1])))
        return True

    def _on_key_press(self, _widget, event) -> bool:
        if event.keyval == Gdk.KEY_Escape and self._draft is not None:
            self._finish_reorder()
            return True
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and event.keyval in (Gdk.KEY_q, Gdk.KEY_Q):
            self.shutdown()
            Gtk.main_quit()
            return True
        if ctrl and event.keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self.add_entry()
            return True
        return False

    def _on_delete(self, *_args) -> bool:
        self.shutdown()
        Gtk.main_quit()
        return False
