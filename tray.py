#!/usr/bin/env python3
"""Tray helper: Gtk3 + AppIndicator3 talks to the GTK4 app over D-Bus."""

import json

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AppIndicator3", "0.1")

from gi.repository import AppIndicator3, Gio, GLib, Gtk  # noqa: E402

DBUS_NAME = "com.example.Soundpad"
DBUS_PATH = "/com/example/Soundpad"
DBUS_IFACE = "com.example.Soundpad"

MAX_TRAY_SOUNDS = 20


class Tray:
    def __init__(self):
        self.proxy = None
        self.connect_dbus()

        self.indicator = AppIndicator3.Indicator.new(
            "soundpad",
            "audio-volume-high",
            AppIndicator3.IndicatorCategory.APPLICATION_STATUS,
        )
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self.indicator.set_title("Soundpad")
        self.rebuild_menu()
        GLib.timeout_add_seconds(3, self.rebuild_menu)

    def connect_dbus(self):
        try:
            self.proxy = Gio.DBusProxy.new_sync(
                Gio.bus_get_sync(Gio.BusType.SESSION, None),
                Gio.DBusProxyFlags.NONE,
                None,
                DBUS_NAME,
                DBUS_PATH,
                DBUS_IFACE,
                None,
            )
        except GLib.Error:
            self.proxy = None

    def call(self, method, params=None):
        if self.proxy is None:
            self.connect_dbus()
        if self.proxy is None:
            return None
        try:
            return self.proxy.call_sync(
                method, params, Gio.DBusCallFlags.NONE, 2000, None
            )
        except GLib.Error:
            return None

    def sounds(self):
        result = self.call("ListSounds")
        if result is None:
            return []
        try:
            return json.loads(result.unpack()[0])
        except (ValueError, IndexError):
            return []

    def rebuild_menu(self):
        menu = Gtk.Menu()
        sounds = self.sounds()

        for sound in sounds[:MAX_TRAY_SOUNDS]:
            item = Gtk.MenuItem(label=sound["name"])
            sid = sound["id"]
            item.connect(
                "activate",
                lambda *_: self.call("Play", GLib.Variant("(s)", (sid,))),
            )
            menu.append(item)

        if len(sounds) > MAX_TRAY_SOUNDS:
            hint = Gtk.MenuItem(label="…and more in the window")
            hint.set_sensitive(False)
            menu.append(hint)

        menu.append(Gtk.SeparatorMenuItem())

        stop = Gtk.MenuItem(label="Stop all sounds")
        stop.connect("activate", lambda *_: self.call("StopAll"))
        menu.append(stop)

        show = Gtk.MenuItem(label="Show / hide window")
        show.connect("activate", lambda *_: self.call("ToggleWindow"))
        menu.append(show)

        add = Gtk.MenuItem(label="Add sounds…")
        add.connect("activate", lambda *_: self.choose_files())
        menu.append(add)

        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda *_: self.call("Quit"))
        menu.append(quit_item)

        menu.show_all()
        self.indicator.set_menu(menu)
        return True  # keep timeout alive

    def choose_files(self):
        dialog = Gtk.FileChooserDialog(
            title="Add sounds",
            action=Gtk.FileChooserAction.OPEN,
            buttons=(
                Gtk.STOCK_CANCEL,
                Gtk.ResponseType.CANCEL,
                Gtk.STOCK_OPEN,
                Gtk.ResponseType.OK,
            ),
        )
        dialog.set_select_multiple(True)
        filt = Gtk.FileFilter()
        filt.set_name("Audio files")
        for pattern in (
            "*.mp3", "*.wav", "*.ogg", "*.flac", "*.opus", "*.m4a", "*.aac"
        ):
            filt.add_pattern(pattern)
        dialog.add_filter(filt)

        if dialog.run() == Gtk.ResponseType.OK:
            for path in dialog.get_filenames():
                self.call("AddSound", GLib.Variant("(s)", (path,)))
        dialog.destroy()


if __name__ == "__main__":
    Tray()
    Gtk.main()
