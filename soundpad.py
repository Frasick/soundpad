#!/usr/bin/env python3
"""Soundpad — GTK4 soundboard with tray, overlay and D-Bus control."""

import json
import os
import subprocess
import sys
import uuid

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "com.example.SoundpadApp"
DBUS_NAME = "com.example.Soundpad"
DBUS_PATH = "/com/example/Soundpad"
DBUS_IFACE = "com.example.Soundpad"

DATA_DIR = os.path.join(GLib.get_user_data_dir(), "soundpad")
SOUNDS_DIR = os.path.join(DATA_DIR, "sounds")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
MIX_SINK = "soundpad_mix"

AUDIO_PATTERNS = [
    "*.mp3", "*.wav", "*.ogg", "*.oga", "*.flac", "*.opus",
    "*.m4a", "*.aac", "*.wma", "*.aiff", "*.aif", "*.mid", "*.midi",
]

INTROSPECTION = f"""
<node>
  <interface name="{DBUS_IFACE}">
    <method name="Play">
      <arg type="s" direction="in" name="id"/>
    </method>
    <method name="ListSounds">
      <arg type="s" direction="out" name="json"/>
    </method>
    <method name="ShowWindow"/>
    <method name="ToggleWindow"/>
    <method name="MicMode">
      <arg type="b" direction="in" name="enabled"/>
    </method>
    <method name="SetMode">
      <arg type="s" direction="in" name="mode"/>
    </method>
    <method name="PlayMode">
      <arg type="s" direction="in" name="id"/>
      <arg type="s" direction="in" name="mode"/>
    </method>
    <method name="AddSound">
      <arg type="s" direction="in" name="path"/>
    </method>
    <method name="Quit"/>
  </interface>
</node>
"""

CSS = """
.sound-tile {
    min-width: 130px;
    min-height: 76px;
    font-size: 15px;
    font-weight: 600;
}
.sound-tile:hover { background-color: rgba(120, 160, 255, 0.18); }
.sound-tile.playing {
    background-color: rgba(120, 160, 255, 0.32);
    color: #cfe0ff;
}
.mode-active {
    background-color: rgba(120, 160, 255, 0.35);
    font-weight: 700;
}
.sound-name { font-weight: 600; }
.sound-file { font-size: 11px; opacity: 0.55; }
.remove-btn {
    min-width: 22px;
    min-height: 22px;
    padding: 0;
    border-radius: 999px;
}
.empty-label { font-size: 16px; opacity: 0.6; }
.footer-label { font-size: 12px; opacity: 0.55; }
.banner-label { font-size: 22px; font-weight: 700; }
"""


def ensure_dirs():
    os.makedirs(SOUNDS_DIR, exist_ok=True)


def load_config():
    ensure_dirs()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        cfg = {}
    cfg.setdefault("volume", 80)
    cfg.setdefault("always_on_top", False)
    if "play_mode" not in cfg:
        # migrate from the old two-flag setup
        if cfg.get("mic_mode"):
            cfg["play_mode"] = "both" if cfg.get("mic_monitor_speakers") else "mic"
        else:
            cfg["play_mode"] = "speakers"
    cfg.setdefault("play_mode", "speakers")
    cfg.setdefault("voice_source", "@DEFAULT_SOURCE@")
    cfg.setdefault("sounds", [])
    save_config(cfg)
    return cfg


def save_config(cfg):
    ensure_dirs()
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


class SoundpadApp(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.cfg = load_config()
        self.playing = {}  # id -> dict with ffmpeg procs
        self.tiles = {}  # id -> (button, icon)
        self.window = None
        self.flowbox = None
        self.empty_label = None
        self.volume = float(self.cfg["volume"])
        self.bus_owner_id = None
        self.menu_btn = None
        self.mode_buttons = {}
        self.mix_module = None
        self.voice_loopback = None

        self.add_actions()

    # ------------------------------------------------------------------
    # Actions / menu
    # ------------------------------------------------------------------
    def add_actions(self):
        def simple(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            return action

        simple("add", lambda *_: self.open_file_dialog())
        simple("open-folder", lambda *_: self.open_sounds_folder())
        simple("show", lambda *_: self.show_window())
        simple("quit", lambda *_: self.quit())

        for name, key, handler in (
            ("always-on-top", "always_on_top", self.on_toggle_always_on_top),
        ):
            action = Gio.SimpleAction.new_stateful(
                name, None, GLib.Variant("b", bool(self.cfg[key]))
            )
            action.connect("activate", handler)
            self.add_action(action)

        for mode in ("speakers", "both", "mic"):
            simple(
                f"mode-{mode}",
                lambda *_, m=mode: self.set_mode(m),
            )

        voice = Gio.SimpleAction.new(
            "set-voice", GLib.VariantType.new("s")
        )
        voice.connect("activate", self.on_set_voice)
        self.add_action(voice)

    def list_sources(self):
        result = self.pactl("list", "short", "sources")
        if result is None:
            return []
        sources = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and not parts[1].endswith(".monitor"):
                sources.append(parts[1])
        return sources

    def on_set_voice(self, action, parameter):
        source = parameter.get_string()
        self.cfg["voice_source"] = source
        save_config(self.cfg)
        self.refresh_menu()
        self.start_voice_loopback()

    def refresh_menu(self):
        if self.menu_btn is not None:
            self.menu_btn.set_menu_model(self.build_menu())

    def build_menu(self):
        menu = Gio.Menu()
        menu.append("Add sounds…", "app.add")
        menu.append("Open sounds folder", "app.open-folder")
        menu.append("Show window", "app.show")
        mode_menu = Gio.Menu()
        marks = {"speakers": "🔊", "both": "🔊🎤", "mic": "🎤"}
        labels = {
            "speakers": "Only my speakers",
            "both": "Speakers + microphone",
            "mic": "Only microphone",
        }
        for mode in ("speakers", "both", "mic"):
            mark = "✓ " if self.cfg["play_mode"] == mode else "   "
            mode_menu.append(f"{mark}{labels[mode]}  {marks[mode]}", f"app.mode-{mode}")
        menu.append_submenu("Play to", mode_menu)

        voice_menu = Gio.Menu()
        current = self.cfg["voice_source"]
        choices = [("@DEFAULT_SOURCE@", "System default")]
        choices += [(s, s.replace("alsa_input.", "").replace("_source", "")) for s in self.list_sources()]
        for source, label in choices:
            item = Gio.MenuItem.new(
                f"{'✓ ' if source == current else '   '}{label}", None
            )
            item.set_action_and_target_value(
                "app.set-voice", GLib.Variant("s", source)
            )
            voice_menu.append_item(item)
        menu.append_submenu("Voice source (your mic)", voice_menu)
        menu.append(
            "Always on top" if not self.cfg["always_on_top"]
            else "Disable always on top",
            "app.always-on-top",
        )
        menu.append("Quit", "app.quit")
        return menu

    # ------------------------------------------------------------------
    # GTK lifecycle
    # ------------------------------------------------------------------
    def do_activate(self):
        if self.window is not None:
            self.show_window()
            return

        win = Gtk.ApplicationWindow(
            application=self,
            title="Soundpad",
            default_width=620,
            default_height=440,
        )
        self.window = win

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        header = Gtk.HeaderBar(show_title_buttons=True)
        win.set_titlebar(header)

        add_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add sounds")
        add_btn.connect("clicked", lambda *_: self.open_file_dialog())
        header.pack_start(add_btn)

        volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 300, 1)
        volume.set_value(self.volume)
        volume.set_size_request(120, -1)
        volume.set_tooltip_text("Volume (up to 300%)")
        volume.connect("value-changed", self.on_volume_changed)
        header.pack_start(volume)

        self.menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        self.menu_btn.set_menu_model(self.build_menu())
        header.pack_end(self.menu_btn)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        for mode, label, tip in (
            ("speakers", "🔊", "Only my speakers"),
            ("both", "🔊🎤", "Speakers + microphone"),
            ("mic", "🎤", "Only microphone"),
        ):
            btn = Gtk.Button(label=label, tooltip_text=tip)
            btn.connect("clicked", lambda *_, m=mode: self.set_mode(m))
            self.mode_buttons[mode] = btn
            mode_box.append(btn)
        header.pack_end(mode_box)
        self.update_mode_buttons()

        self.flowbox = Gtk.FlowBox(
            min_children_per_line=2,
            max_children_per_line=6,
            selection_mode=Gtk.SelectionMode.NONE,
            row_spacing=10,
            column_spacing=10,
            homogeneous=True,
            valign=Gtk.Align.START,
            halign=Gtk.Align.FILL,
            margin_top=14,
            margin_bottom=14,
            margin_start=14,
            margin_end=14,
        )
        self.empty_label = Gtk.Label(
            label="No sounds yet — press + or drop audio files here",
            css_classes=["empty-label"],
        )
        self.empty_label.set_visible(not self.cfg["sounds"])

        self.banner = Gtk.Label(
            label=f"🔊 {int(self.volume)}%",
            css_classes=["banner-label"],
        )

        overlay = Gtk.Overlay()
        overlay.set_child(self.flowbox)
        overlay.add_overlay(self.empty_label)
        scroll = Gtk.ScrolledWindow(child=overlay, propagate_natural_height=True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.append(self.banner)
        content.append(scroll)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        footer.append(Gtk.Label(label="Created by frasick", css_classes=["footer-label"]))
        content.append(footer)
        win.set_child(content)

        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.connect("drop", self.on_files_dropped)
        win.add_controller(target)

        self.rebuild_grid()
        win.present()
        if self.cfg["always_on_top"]:
            self.apply_overlay(True)
        self.apply_mode_routing()

        Gio.bus_own_name(
            Gio.BusType.SESSION,
            DBUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self.on_bus_acquired,
            None,
            self.on_bus_name_lost,
        )

    def on_bus_acquired(self, connection, name):
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION)
        try:
            connection.register_object(
                DBUS_PATH, node.interfaces[0], self.on_dbus_call, None, None
            )
        except Exception as exc:  # pragma: no cover
            print("D-Bus register failed:", exc, file=sys.stderr)

    def on_bus_name_lost(self, connection, name):
        # Another instance took the name — keep UI alive but refuse control.
        print("D-Bus name lost (another instance?)", file=sys.stderr)

    def on_dbus_call(self, conn, sender, path, iface, method, params, invocation):
        args = params.unpack() if params is not None else ()
        if method == "Play":
            GLib.idle_add(self.play_by_id, args[0])
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "ListSounds":
            items = [{"id": s["id"], "name": s["name"]} for s in self.cfg["sounds"]]
            invocation.return_value(GLib.Variant("(s)", (json.dumps(items),)))
        elif method == "ShowWindow":
            GLib.idle_add(self.show_window)
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "ToggleWindow":
            GLib.idle_add(self.toggle_window)
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "MicMode":
            GLib.idle_add(
                self.set_mode, "both" if bool(args[0]) else "speakers"
            )
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "SetMode":
            GLib.idle_add(self.set_mode, args[0])
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "PlayMode":
            GLib.idle_add(self.play_by_id, args[0], args[1])
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "AddSound":
            GLib.idle_add(self.add_sound_from_path, args[0])
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "Quit":
            GLib.idle_add(self.quit)
            invocation.return_value(GLib.Variant("()", ()))
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", "Unknown method"
            )

    # ------------------------------------------------------------------
    # UI helpers
    # ------------------------------------------------------------------
    def show_window(self):
        if self.window is not None:
            self.window.show()
            self.window.present()

    def toggle_window(self):
        if self.window is None:
            return
        if self.window.is_visible():
            self.window.hide()
        else:
            self.show_window()

    def on_toggle_always_on_top(self, action, value):
        state = not action.get_state().get_boolean()
        action.set_state(GLib.Variant("b", state))
        self.cfg["always_on_top"] = state
        save_config(self.cfg)
        self.refresh_menu()
        self.apply_overlay(state)

    # ------------------------------------------------------------------
    # Virtual microphone routing
    # ------------------------------------------------------------------
    def pactl(self, *args):
        try:
            return subprocess.run(
                ["pactl", *args], capture_output=True, text=True, timeout=5
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print("pactl failed:", exc, file=sys.stderr)
            return None

    def sink_exists(self, name):
        result = self.pactl("list", "short", "sinks")
        if result is None:
            return False
        return any(
            len(line.split("\t")) > 1 and line.split("\t")[1] == name
            for line in result.stdout.splitlines()
        )

    def ensure_mix_sink(self):
        if self.sink_exists(MIX_SINK):
            return True
        result = self.pactl(
            "load-module", "module-null-sink",
            f"sink_name={MIX_SINK}",
            "sink_properties=device.description=Soundpad Mic",
        )
        if result is None or result.returncode != 0:
            print("Could not create virtual sink:", file=sys.stderr)
            return False
        try:
            self.mix_module = int(result.stdout.strip())
        except ValueError:
            self.mix_module = None
        return True

    def stop_voice_loopback(self):
        if self.voice_loopback is not None:
            self.pactl("unload-module", str(self.voice_loopback))
            self.voice_loopback = None

    def start_voice_loopback(self):
        """Feed your real mic into the virtual 'Soundpad Mic' sink so that
        voice and soundboard sounds share one stream chosen once in apps."""
        if not self.ensure_mix_sink():
            return
        self.stop_voice_loopback()
        result = self.pactl(
            "load-module", "module-loopback",
            f"source={self.cfg['voice_source']}", f"sink={MIX_SINK}",
            "latency_msec=100", "channels=2",
        )
        if result is not None and result.returncode == 0:
            try:
                self.voice_loopback = int(result.stdout.strip())
            except ValueError:
                self.voice_loopback = None
        else:
            print("Could not route voice into Soundpad Mic", file=sys.stderr)

    def update_mode_buttons(self):
        for mode, btn in self.mode_buttons.items():
            if mode == self.cfg["play_mode"]:
                btn.add_css_class("mode-active")
            else:
                btn.remove_css_class("mode-active")

    def apply_mode_routing(self):
        if self.cfg["play_mode"] == "speakers":
            self.stop_voice_loopback()
            if self.mix_module is not None:
                self.pactl("unload-module", str(self.mix_module))
                self.mix_module = None
        else:
            self.ensure_mix_sink()
            self.start_voice_loopback()

    def set_mode(self, mode):
        if mode not in ("speakers", "both", "mic"):
            return
        self.cfg["play_mode"] = mode
        save_config(self.cfg)
        self.update_mode_buttons()
        self.refresh_menu()
        self.apply_mode_routing()

    def do_shutdown(self):
        for sid in list(self.playing):
            self.stop_play(sid)
        self.stop_voice_loopback()
        if self.mix_module is not None:
            self.pactl("unload-module", str(self.mix_module))
            self.mix_module = None
        Gtk.Application.do_shutdown(self)

    def apply_overlay(self, state):
        """Best-effort always-on-top under Hyprland.

        GTK4 has no set_keep_above(), so delegate to the compositor. Pinning
        only works for floating windows — add a windowrule for Soundpad (see
        README) to make this reliable.
        """
        if self.window is None or not state:
            return
        self.window.present()

        def dispatch():
            try:
                result = subprocess.run(
                    ["hyprctl", "dispatch", "hl.dsp.window.pin()"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if result.returncode != 0:
                    print("Pin failed:", result.stdout.strip(), file=sys.stderr)
            except (OSError, subprocess.SubprocessError) as exc:
                print("hyprctl unavailable:", exc, file=sys.stderr)
            return False

        GLib.timeout_add(300, dispatch)

    def on_volume_changed(self, scale):
        self.volume = scale.get_value()
        self.cfg["volume"] = self.volume
        save_config(self.cfg)
        self.banner.set_text(f"🔊 {int(self.volume)}%")
        # Restart playback so the new volume takes effect immediately.
        for sid in list(self.playing):
            mode = self.playing[sid].get("mode") or self.cfg["play_mode"]
            self.stop_play(sid)
            self.start_play(sid, mode)

    def open_sounds_folder(self):
        Gio.AppInfo.launch_default_for_uri(
            GLib.filename_to_uri(SOUNDS_DIR, None), None
        )

    def rebuild_grid(self):
        if self.flowbox is None:
            return
        while self.flowbox.get_first_child() is not None:
            self.flowbox.remove(self.flowbox.get_first_child())
        self.tiles.clear()

        for sound in self.cfg["sounds"]:
            self.flowbox.append(self.make_tile(sound))

        self.empty_label.set_visible(not self.cfg["sounds"])

    def make_tile(self, sound):
        path = os.path.join(SOUNDS_DIR, sound["file"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image(icon_name="media-playback-start-symbolic")
        icon.set_icon_size(Gtk.IconSize.LARGE)
        box.append(icon)
        box.append(Gtk.Label(label=sound["name"], css_classes=["sound-name"]))
        box.append(
            Gtk.Label(
                label=os.path.splitext(sound["file"])[0][:24],
                css_classes=["sound-file"],
            )
        )

        play_btn = Gtk.Button(child=box, css_classes=["sound-tile"])
        play_btn.set_tooltip_text(f"{sound['name']} — click to play/stop")
        play_btn.connect("clicked", lambda *_: self.toggle_play(sound["id"]))
        play_btn.connect("query-tooltip", lambda *_: True)
        self.tiles[sound["id"]] = (play_btn, icon)

        right_click = Gtk.GestureClick.new()
        right_click.set_button(3)
        right_click.connect("released", self.on_tile_right_click, sound)
        play_btn.add_controller(right_click)

        remove = Gtk.Button(
            icon_name="window-close-symbolic",
            css_classes=["remove-btn"],
            tooltip_text="Remove",
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
            margin_top=2,
            margin_end=2,
        )
        remove.connect("clicked", lambda *_: self.remove_sound(sound["id"]))

        overlay = Gtk.Overlay()
        overlay.set_child(play_btn)
        overlay.add_overlay(remove)
        return overlay

    def on_tile_right_click(self, gesture, n_press, x, y, sound):
        popover = Gtk.Popover()
        popover.set_parent(gesture.get_widget())
        pb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for label, mode in (
            ("🔊 Play: speakers only", "speakers"),
            ("🔊🎤 Play: both", "both"),
            ("🎤 Play: mic only", "mic"),
        ):
            btn = Gtk.Button(label=label)
            btn.connect(
                "clicked",
                lambda *_, m=mode: (
                    popover.popdown(),
                    self.start_play(sound["id"], m),
                ),
            )
            pb.append(btn)
        pb.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        rename = Gtk.Button(label="Rename…")
        rename.connect("clicked", lambda *_: self.rename_dialog(sound, popover))
        delete = Gtk.Button(label="Remove")
        delete.connect("clicked", lambda *_: (popover.popdown(), self.remove_sound(sound["id"])))
        pb.append(rename)
        pb.append(delete)
        popover.set_child(pb)
        popover.popup()

    def rename_dialog(self, sound, popover):
        popover.popdown()
        dialog = Gtk.Dialog(title="Rename sound", transient_for=self.window, modal=True)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Rename", Gtk.ResponseType.OK)
        entry = Gtk.Entry(text=sound["name"])
        entry.set_activates_default(True)
        dialog.get_content_area().append(entry)
        ok_button = dialog.get_widget_for_response(Gtk.ResponseType.OK)
        if ok_button is not None:
            dialog.set_default_widget(ok_button)

        def on_response(d, response):
            if response == Gtk.ResponseType.OK:
                text = entry.get_text().strip()
                if text:
                    sound["name"] = text
                    save_config(self.cfg)
                    self.rebuild_grid()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.show()

    # ------------------------------------------------------------------
    # Adding / removing sounds
    # ------------------------------------------------------------------
    def open_file_dialog(self):
        dialog = Gtk.FileDialog(title="Add sounds")
        dialog.set_modal(True)
        filt = Gtk.FileFilter(name="Audio files")
        for pattern in AUDIO_PATTERNS:
            filt.add_pattern(pattern)
        dialog.set_default_filter(filt)

        def on_result(d, result, *_):
            try:
                files = d.open_multiple_finish(result)
            except GLib.Error as exc:
                if exc.code != Gtk.DialogError.DISMISSED:
                    print("File dialog error:", exc, file=sys.stderr)
                return
            for i in range(files.get_n_items()):
                self.add_sound_from_path(files.get_item(i).get_path())

        dialog.open_multiple(self.window, None, on_result, None)

    def on_files_dropped(self, target, value, x, y):
        files = value.get_files()
        for f in files:
            path = f.get_path()
            if path:
                self.add_sound_from_path(path)
        return True

    def add_sound_from_path(self, path):
        if not path or not os.path.isfile(path):
            return
        ext = os.path.splitext(path)[1].lower()
        if ext and ext not in [p.replace("*", "") for p in AUDIO_PATTERNS]:
            return
        ensure_dirs()
        filename = f"{uuid.uuid4().hex[:8]}{ext}"
        dest = os.path.join(SOUNDS_DIR, filename)
        try:
            with open(path, "rb") as src, open(dest, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
        except OSError as exc:
            print("Copy failed:", exc, file=sys.stderr)
            return

        base = os.path.basename(path)
        name = os.path.splitext(base)[0]
        self.cfg["sounds"].append(
            {"id": uuid.uuid4().hex[:8], "name": name, "file": filename}
        )
        save_config(self.cfg)
        self.rebuild_grid()

    def remove_sound(self, sid):
        self.stop_play(sid)
        sound = next((s for s in self.cfg["sounds"] if s["id"] == sid), None)
        if sound is None:
            return
        path = os.path.join(SOUNDS_DIR, sound["file"])
        try:
            os.remove(path)
        except OSError:
            pass
        self.cfg["sounds"] = [s for s in self.cfg["sounds"] if s["id"] != sid]
        save_config(self.cfg)
        self.rebuild_grid()

    # ------------------------------------------------------------------
    # Playback (ffmpeg -> PulseAudio/PipeWire)
    # ------------------------------------------------------------------
    def play_by_id(self, sid, mode=None):
        sound = next((s for s in self.cfg["sounds"] if s["id"] == sid), None)
        if sound:
            # Toggle semantics: clicking the same sound again stops it.
            if sid in self.playing:
                self.stop_play(sid)
            else:
                self.start_play(sid, mode or self.cfg["play_mode"])

    def toggle_play(self, sid):
        if sid in self.playing:
            self.stop_play(sid)
            return
        self.start_play(sid, self.cfg["play_mode"])

    def update_tile_state(self, sid, playing):
        tile = self.tiles.get(sid)
        if tile is None:
            return
        button, icon = tile
        icon.set_property(
            "icon-name",
            "media-playback-stop-symbolic" if playing else "media-playback-start-symbolic",
        )
        name = next((s["name"] for s in self.cfg["sounds"] if s["id"] == sid), "sound")
        button.set_tooltip_text(f"{name} — {'click to stop' if playing else 'click to play'}")
        if playing:
            button.add_css_class("playing")
        else:
            button.remove_css_class("playing")

    def start_play(self, sid, mode):
        """Only one sound plays at a time. 'both' uses two output streams."""
        for other in list(self.playing):
            if other != sid:
                self.stop_play(other)
        if sid in self.playing:
            self.stop_play(sid)
        sound = next((s for s in self.cfg["sounds"] if s["id"] == sid), None)
        if sound is None:
            return
        path = os.path.join(SOUNDS_DIR, sound["file"])
        if not os.path.isfile(path):
            return

        if mode == "speakers":
            devices = ["@DEFAULT_SINK@"]
        elif mode in ("both", "mic"):
            if not self.ensure_mix_sink():
                return
            devices = (
                ["@DEFAULT_SINK@", MIX_SINK] if mode == "both" else [MIX_SINK]
            )
        else:
            return

        procs = []
        for device in devices:
            cmd = [
                "ffmpeg", "-nostdin", "-v", "error",
                "-i", path,
                "-filter:a", f"volume={self.volume / 100.0:.3f}",
                "-f", "pulse", "-device", device, "-",
            ]
            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
                )
            except OSError as exc:
                print("ffmpeg unavailable:", exc, file=sys.stderr)
                continue
            procs.append(proc)
        if not procs:
            return

        entry = {"procs": procs, "watches": [], "mode": mode}
        self.playing[sid] = entry
        self.update_tile_state(sid, True)
        for proc in procs:
            watch = GLib.child_watch_add(
                GLib.PRIORITY_DEFAULT, proc.pid, self.on_playback_finished, sid
            )
            entry["watches"].append(watch)

    def on_playback_finished(self, pid, status, sid):
        entry = self.playing.get(sid)
        if entry is None:
            return False
        entry["procs"] = [p for p in entry["procs"] if p.pid != pid]
        if not entry["procs"]:
            self.playing.pop(sid, None)
        return False

    def stop_play(self, sid):
        entry = self.playing.pop(sid, None)
        if entry is None:
            return
        for proc in entry["procs"]:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if proc.stderr is not None:
                proc.stderr.close()
        for watch in entry["watches"]:
            GLib.source_remove(watch)
        self.update_tile_state(sid, False)


def cli_main(argv):
    """Headless D-Bus control: soundpad.py play|list|show|toggle|add|quit [arg]"""
    if len(argv) < 2:
        print("Usage: soundpad.py [play <id> [mode]|list|show|toggle|mode <name>|mic on|off|add <path>|quit]")
        return 1
    command = argv[1]
    arg = argv[2] if len(argv) > 2 else ""
    play_mode = argv[3] if len(argv) > 3 else None
    valid_modes = ("speakers", "both", "mic")
    if command == "mic" and arg not in ("on", "off"):
        print("Usage: soundpad.py mic on|off")
        return 1
    if command == "mode" and arg not in valid_modes:
        print("Usage: soundpad.py mode speakers|both|mic")
        return 1
    if play_mode is not None and play_mode not in valid_modes:
        print("Mode must be speakers, both or mic")
        return 1
    proxy = Gio.DBusProxy.new_sync(
        Gio.bus_get_sync(Gio.BusType.SESSION, None),
        Gio.DBusProxyFlags.NONE,
        None,
        DBUS_NAME,
        DBUS_PATH,
        DBUS_IFACE,
        None,
    )
    methods = {
        "play": (
            ("PlayMode", GLib.Variant("(ss)", (arg, play_mode)))
            if play_mode else ("Play", GLib.Variant("(s)", (arg,)))
        ),
        "list": ("ListSounds", None),
        "show": ("ShowWindow", None),
        "toggle": ("ToggleWindow", None),
        "add": ("AddSound", GLib.Variant("(s)", (os.path.abspath(arg),))),
        "mic": ("MicMode", GLib.Variant("(b)", (arg == "on",))),
        "mode": ("SetMode", GLib.Variant("(s)", (arg,))),
        "quit": ("Quit", None),
    }
    if command not in methods:
        print("Unknown command:", command)
        return 1
    method, params = methods[command]
    try:
        result = proxy.call_sync(method, params, Gio.DBusCallFlags.NONE, 3000, None)
        if command == "list":
            for item in json.loads(result.unpack()[0]):
                print(f"{item['id']}\t{item['name']}")
    except GLib.Error as exc:
        print("Soundpad is not running?", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(cli_main(sys.argv))
    app = SoundpadApp()
    sys.exit(app.run(sys.argv))
