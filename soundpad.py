#!/usr/bin/env python3
"""Soundpad — GTK4 soundboard with tray, overlay and D-Bus control."""

import json
import os
import subprocess
import sys
import time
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
MIC_SOURCE = "soundpad_mic"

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
    <method name="StopSound">
      <arg type="s" direction="in" name="id"/>
    </method>
    <method name="StartSound">
      <arg type="s" direction="in" name="id"/>
    </method>
    <method name="StopAll"/>
    <method name="Quit"/>
  </interface>
</node>
"""

CSS = """
.sound-tile {
    min-width: 120px;
    min-height: 84px;
    padding: 6px;
    border-radius: 12px;
    font-size: 14px;
    font-weight: 600;
}
.sound-tile:hover { background-color: rgba(128, 128, 128, 0.16); }
.sound-tile.playing {
    background-color: rgba(120, 160, 255, 0.38);
    color: #eaf1ff;
}
.sound-name { font-weight: 600; }
.sound-file { font-size: 10px; opacity: 0.5; }
.remove-btn {
    min-width: 20px;
    min-height: 20px;
    padding: 0;
    border-radius: 999px;
}
.mode-btn { padding: 2px 9px; border-radius: 0; }
.mode-btn.mode-active {
    background-color: rgba(120, 160, 255, 0.35);
    font-weight: 700;
}
.empty-label { font-size: 15px; opacity: 0.55; }
.status-label { font-size: 12px; opacity: 0.8; }
.author { font-size: 11px; opacity: 0.4; }
.section-title { font-weight: 700; font-size: 12px; opacity: 0.6; }
.bottom-bar { padding: 2px 12px 6px 12px; }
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
    cfg.setdefault("mute_mic_while_playing", True)
    cfg.setdefault("theme", "system")
    cfg.setdefault("sounds", [])
    cfg.setdefault("bind_stop_all", "")
    raw_binds = cfg.get("binds") or {}
    binds = {}
    for sid, value in raw_binds.items():
        if isinstance(value, str):
            play, stop, toggle = value, "", True
        elif isinstance(value, dict):
            play = value.get("play", "")
            stop = value.get("stop", "")
            toggle = bool(value.get("toggle", True))
        else:
            continue
        play = canonical_combo(play)
        stop = canonical_combo(stop)
        if play or stop:
            binds[sid] = {"play": play, "stop": stop, "toggle": toggle}
    cfg["binds"] = binds
    cfg["bind_stop_all"] = canonical_combo(cfg.get("bind_stop_all"))
    save_config(cfg)
    return cfg


def save_config(cfg):
    ensure_dirs()
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ----------------------------------------------------------------------
# Hyprland key combos
# ----------------------------------------------------------------------
BIND_MODS = (
    "SUPER", "CTRL", "ALT", "SHIFT", "CAPS",
    "MOD1", "MOD2", "MOD3", "MOD4", "MOD5",
)
BIND_MOD_ALIASES = {
    "WIN": "SUPER", "LOGO": "SUPER", "META": "SUPER",
    "CONTROL": "CTRL", "CTL": "CTRL",
}
BIND_PLACEHOLDERS = {"…", "...", "···"}


def parse_combo(combo):
    """Parse ``MODS, key`` (config) or ``MOD + key`` (Lua/UI) combos.

    Returns ``(mods, key)`` with normalized modifiers, or ``None`` when the
    text is empty or is not a usable Hyprland combination.  Old broken values
    such as ``SUPER, SHIFT, S`` and the ``…`` placeholder are rejected here,
    so they can never reach Hyprland again.
    """
    if not combo:
        return None
    text = str(combo).strip()
    if not text or any(mark in text for mark in BIND_PLACEHOLDERS):
        return None
    if "," in text:
        parts = [part.strip() for part in text.split(",")]
    elif "+" in text:
        parts = [part.strip() for part in text.split("+")]
    else:
        parts = text.split()
    parts = [part for part in parts if part]
    if not parts:
        return None

    key = parts[-1]
    if len(key) == 1:
        key = key.upper()
    if not key or key.upper() in BIND_MODS or key.upper() in BIND_MOD_ALIASES:
        return None
    if not all(ch.isalnum() or ch in "_:-." for ch in key):
        return None

    mods = []
    for part in parts[:-1]:
        for mod in part.split():
            name = BIND_MOD_ALIASES.get(mod.upper(), mod.upper())
            if name not in BIND_MODS:
                return None
            if name not in mods:
                mods.append(name)
    mods.sort(key=lambda name: BIND_MODS.index(name))
    # A bare printable key would hijack normal typing.  Only keys that cannot
    # be typed as text may be bound without a modifier.
    if not mods and not is_safe_bare_key(key):
        return None
    return mods, key


def is_safe_bare_key(key):
    """True for F1-F24, XF86*/mouse:*/code:* keys (no typing impact)."""
    upper = key.upper()
    if upper.startswith("F") and upper[1:].isdigit():
        return 1 <= int(upper[1:]) <= 24
    return (
        upper.startswith("XF86")
        or key.startswith("mouse:")
        or key.startswith("code:")
    )


def format_combo(mods, key):
    """Canonical display / Hyprland-Lua form: ``SUPER + SHIFT + S``."""
    return " + ".join([*mods, key])


def legacy_combo(mods, key):
    """Classic Hyprland .conf form: ``SUPER SHIFT, S``."""
    return f"{' '.join(mods)}, {key}" if mods else key


def canonical_combo(combo):
    parsed = parse_combo(combo)
    return format_combo(*parsed) if parsed else ""


def lua_string(value):
    """Quote a Python string as a Lua string literal."""
    escaped = (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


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
        self.mic_module = None
        self.voice_loopback = None
        self.mic_gated = False
        self.mic_was_muted = False
        self.tick_id = None
        self.progress = None
        self.status = None
        self.updating_progress = False
        self.seek_timer = None
        self.pending_seek = None
        self.prev_default_sink = None
        self.idle_text = "Готов"
        self.volume_scale = None
        self.binding_entry = None
        self.bind_prev = {}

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
        simple("stop-all", lambda *_: self.stop_all())
        simple("settings", lambda *_: self.open_settings())
        simple("binds", lambda *_: self.open_binds())
        simple("quit", lambda *_: self.quit())

        top = Gio.SimpleAction.new_stateful(
            "always-on-top", None, GLib.Variant("b", bool(self.cfg["always_on_top"]))
        )
        top.connect("change-state", self.on_toggle_always_on_top)
        self.add_action(top)

        mute = Gio.SimpleAction.new_stateful(
            "mute-mic", None,
            GLib.Variant("b", bool(self.cfg["mute_mic_while_playing"])),
        )
        mute.connect("change-state", self.on_toggle_mute_mic)
        self.add_action(mute)

        mode = Gio.SimpleAction.new_stateful(
            "play-mode", GLib.VariantType.new("s"),
            GLib.Variant("s", self.cfg["play_mode"]),
        )
        mode.connect("change-state", self.on_change_mode)
        self.add_action(mode)

        voice = Gio.SimpleAction.new_stateful(
            "voice", GLib.VariantType.new("s"),
            GLib.Variant("s", self.cfg["voice_source"]),
        )
        voice.connect("change-state", self.on_change_voice)
        self.add_action(voice)

    def on_change_mode(self, action, value):
        action.set_state(value)
        self.set_mode(value.get_string())

    def on_change_voice(self, action, value):
        action.set_state(value)
        self.on_set_voice(action, value)

    def on_toggle_mute_mic(self, action, value):
        action.set_state(value)
        self.cfg["mute_mic_while_playing"] = value.get_boolean()
        save_config(self.cfg)
        if not self.cfg["mute_mic_while_playing"]:
            self.gate_mic(False)

    def list_sources(self):
        result = self.pactl("list", "short", "sources")
        if result is None:
            return []
        sources = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or parts[1].endswith(".monitor"):
                continue
            if parts[1].startswith("soundpad_"):
                continue  # never loop our own mic back into itself
            sources.append(parts[1])
        return sources

    def on_set_voice(self, action, parameter):
        source = parameter.get_string()
        self.cfg["voice_source"] = source
        save_config(self.cfg)
        act = self.lookup_action("voice")
        if act is not None:
            act.set_state(GLib.Variant("s", source))
        self.start_voice_loopback()

    def refresh_menu(self):
        if self.menu_btn is not None:
            self.menu_btn.set_menu_model(self.build_menu())

    @staticmethod
    def menu_item(label, action, icon):
        item = Gio.MenuItem.new(label, action)
        item.set_icon(Gio.ThemedIcon.new(icon))
        return item

    def build_menu(self):
        menu = Gio.Menu()

        main = Gio.Menu()
        main.append_item(self.menu_item("Добавить звуки", "app.add", "list-add-symbolic"))
        main.append_item(
            self.menu_item("Папка со звуками", "app.open-folder", "folder-open-symbolic")
        )
        main.append_item(
            self.menu_item("Остановить всё", "app.stop-all", "media-playback-stop-symbolic")
        )
        menu.append_section(None, main)

        play = Gio.Menu()
        for mode, label in (
            ("speakers", "🔊  Только динамики"),
            ("both", "🔊🎤  Динамики + микрофон"),
            ("mic", "🎤  Только микрофон"),
        ):
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("app.play-mode", GLib.Variant("s", mode))
            play.append_item(item)
        menu.append_submenu("Куда играть", play)

        voice = Gio.Menu()
        choices = [("@DEFAULT_SOURCE@", "Системный по умолчанию")]
        choices += [
            (s, s.replace("alsa_input.", "").replace("_source", ""))
            for s in self.list_sources()
        ]
        for source, label in choices:
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("app.voice", GLib.Variant("s", source))
            voice.append_item(item)
        menu.append_submenu("Микрофон (твой голос)", voice)

        tools = Gio.Menu()
        tools.append_item(
            self.menu_item(
                "Бинды клавиш…", "app.binds",
                "preferences-desktop-keyboard-symbolic",
            )
        )
        tools.append_item(
            self.menu_item("Настройки…", "app.settings", "emblem-system-symbolic")
        )
        menu.append_section(None, tools)

        opts = Gio.Menu()
        opts.append("Глушить микрофон во время звука", "app.mute-mic")
        opts.append("Поверх всех окон", "app.always-on-top")
        menu.append_section(None, opts)

        tail = Gio.Menu()
        tail.append_item(self.menu_item("Показать окно", "app.show", "view-restore-symbolic"))
        tail.append_item(self.menu_item("Выход", "app.quit", "application-exit-symbolic"))
        menu.append_section(None, tail)
        return menu

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def apply_theme(self):
        settings = Gtk.Settings.get_default()
        if settings is None:
            return
        theme = self.cfg.get("theme", "system")
        if theme == "dark":
            settings.set_property("gtk-application-prefer-dark-theme", True)
        elif theme == "light":
            settings.set_property("gtk-application-prefer-dark-theme", False)

    def set_theme(self, theme):
        self.cfg["theme"] = theme
        save_config(self.cfg)
        self.apply_theme()

    def set_mute_mic(self, value):
        self.cfg["mute_mic_while_playing"] = bool(value)
        save_config(self.cfg)
        action = self.lookup_action("mute-mic")
        if action is not None:
            action.set_state(GLib.Variant("b", bool(value)))
        if not value:
            self.gate_mic(False)

    def set_always_on_top(self, value):
        self.cfg["always_on_top"] = bool(value)
        save_config(self.cfg)
        action = self.lookup_action("always-on-top")
        if action is not None:
            action.set_state(GLib.Variant("b", bool(value)))
        self.apply_overlay(bool(value))

    # ------------------------------------------------------------------
    # Settings dialog
    # ------------------------------------------------------------------
    def open_settings(self):
        dialog = Gtk.Dialog(
            title="Настройки", transient_for=self.window, modal=True
        )
        dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
        dialog.set_default_size(440, -1)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(16)
        box.set_margin_end(16)
        dialog.get_content_area().append(box)

        def title(text):
            label = Gtk.Label(label=text, xalign=0.0, css_classes=["section-title"])
            box.append(label)

        def switch(text, value, callback):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            label = Gtk.Label(label=text, xalign=0.0)
            label.set_hexpand(True)
            toggle = Gtk.Switch(active=bool(value), valign=Gtk.Align.CENTER)
            toggle.connect(
                "state-set", lambda w, state: (callback(state), False)[1]
            )
            row.append(label)
            row.append(toggle)
            box.append(row)

        title("Тема")
        theme_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        group = None
        for key, label in (
            ("system", "Системная"),
            ("light", "Светлая"),
            ("dark", "Тёмная"),
        ):
            btn = Gtk.ToggleButton(label=label)
            if group is None:
                group = btn
            else:
                btn.set_group(group)
            btn.set_active(self.cfg.get("theme", "system") == key)
            btn.connect("toggled", self.on_theme_toggled, key)
            theme_row.append(btn)
        box.append(theme_row)

        title("Куда играть звук")
        mode_group = None
        for mode, label in (
            ("speakers", "🔊  Только динамики"),
            ("both", "🔊🎤  Динамики + микрофон"),
            ("mic", "🎤  Только микрофон"),
        ):
            radio = Gtk.CheckButton(label=label)
            if mode_group is None:
                mode_group = radio
            else:
                radio.set_group(mode_group)
            radio.set_active(self.cfg["play_mode"] == mode)
            radio.connect("toggled", self.on_mode_toggled, mode)
            box.append(radio)

        title("Микрофон (твой голос)")
        sources = ["@DEFAULT_SOURCE@"] + self.list_sources()
        labels = ["Системный по умолчанию"] + [
            s.replace("alsa_input.", "").replace("_source", "") for s in sources[1:]
        ]
        dropdown = Gtk.DropDown.new_from_strings(labels)
        try:
            dropdown.set_selected(sources.index(self.cfg["voice_source"]))
        except ValueError:
            dropdown.set_selected(0)
        dropdown.connect("notify::selected", self.on_voice_selected, sources)
        box.append(dropdown)

        title("Поведение")
        switch(
            "Глушить мой микрофон во время звука",
            self.cfg["mute_mic_while_playing"],
            self.set_mute_mic,
        )
        switch("Поверх всех окон", self.cfg["always_on_top"], self.set_always_on_top)

        title("Hyprland")
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        write = Gtk.Button(label="Записать бинды в файл")
        write.connect("clicked", lambda *_: self.write_binds(notify=True))
        folder = Gtk.Button(label="Папка со звуками")
        folder.connect("clicked", lambda *_: self.open_sounds_folder())
        buttons.append(write)
        buttons.append(folder)
        box.append(buttons)

        dialog.connect("response", lambda d, r: d.destroy())
        dialog.show()

    def on_theme_toggled(self, button, theme):
        if button.get_active():
            self.set_theme(theme)

    def on_mode_toggled(self, button, mode):
        if button.get_active():
            self.set_mode(mode)

    def on_voice_selected(self, dropdown, _param, sources):
        index = dropdown.get_selected()
        if 0 <= index < len(sources):
            self.on_set_voice(None, GLib.Variant("s", sources[index]))

    # ------------------------------------------------------------------
    # Key binds (written straight into Hyprland config)
    # ------------------------------------------------------------------
    def open_binds(self):
        self.bind_prev = {}
        dialog = Gtk.Dialog(
            title="Бинды клавиш", transient_for=self.window, modal=True
        )
        dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
        dialog.add_button("Записать в Hyprland", Gtk.ResponseType.OK)
        dialog.set_default_size(560, 600)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        hint = Gtk.Label(
            label="⌨ — нажми и введи сочетание. ▶ старт, ⏹ стоп.\n"
            "Галочка ⏯: та же клавиша останавливает звук.\n"
            "Одинаковая клавиша в ▶ и ⏹ = вкл/выкл. Нужен модификатор\n"
            "(SUPER/CTRL/ALT/SHIFT), иначе клавиша перестанет печататься.",
            xalign=0.0,
            wrap=True,
            css_classes=["status-label"],
        )
        box.append(hint)

        all_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        all_name = Gtk.Label(label="⏹ Остановить всё", xalign=0.0)
        all_name.set_hexpand(True)
        all_entry = Gtk.Entry(text=self.cfg.get("bind_stop_all", ""))
        all_entry.set_width_chars(14)
        all_entry.set_placeholder_text("SUPER + ESCAPE")
        all_grab = Gtk.Button(label="⌨")
        all_grab.connect("clicked", self.start_bind_capture, all_entry)
        all_row.append(all_name)
        all_row.append(all_entry)
        all_row.append(all_grab)
        box.append(all_row)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        entries = {}
        for sound in self.cfg["sounds"]:
            saved = self.cfg["binds"].get(sound["id"], {})

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            name = Gtk.Label(label=sound["name"], xalign=0.0)
            name.set_hexpand(True)
            name.set_ellipsize(3)
            toggle = Gtk.CheckButton(label="⏯")
            toggle.set_active(bool(saved.get("toggle", True)))
            toggle.set_tooltip_text("Та же клавиша останавливает звук")
            top.append(name)
            top.append(toggle)

            bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            play_entry = Gtk.Entry(text=saved.get("play", ""))
            play_entry.set_width_chars(11)
            play_entry.set_placeholder_text("▶ вкл/выкл")
            play_grab = Gtk.Button(label="⌨")
            play_grab.connect("clicked", self.start_bind_capture, play_entry)
            stop_entry = Gtk.Entry(text=saved.get("stop", ""))
            stop_entry.set_width_chars(11)
            stop_entry.set_placeholder_text("⏹ стоп")
            stop_grab = Gtk.Button(label="⌨")
            stop_grab.connect("clicked", self.start_bind_capture, stop_entry)
            bottom.append(play_entry)
            bottom.append(play_grab)
            bottom.append(stop_entry)
            bottom.append(stop_grab)

            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            block.set_margin_bottom(6)
            block.append(top)
            block.append(bottom)
            rows.append(block)
            entries[sound["id"]] = (play_entry, stop_entry, toggle)

        if not self.cfg["sounds"]:
            rows.append(
                Gtk.Label(label="Сначала добавь звуки", css_classes=["status-label"])
            )

        scroll.set_child(rows)
        box.append(scroll)
        dialog.get_content_area().append(box)

        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self.on_bind_key)
        dialog.add_controller(controller)

        def on_response(d, response):
            if response == Gtk.ResponseType.OK:
                binds = {}
                combos = []
                invalid = []
                for sid, (play_e, stop_e, toggle) in entries.items():
                    raw_play = self.entry_combo(play_e)
                    raw_stop = self.entry_combo(stop_e)
                    play = canonical_combo(raw_play)
                    stop = canonical_combo(raw_stop)
                    if raw_play and not play:
                        invalid.append(raw_play)
                    if raw_stop and not stop:
                        invalid.append(raw_stop)
                    same = bool(play) and play == stop
                    if same:
                        # Same key in ▶ and ⏹ = one toggle bind.
                        stop = ""
                    if play or stop:
                        binds[sid] = {
                            "play": play,
                            "stop": stop,
                            "toggle": True if same else toggle.get_active(),
                        }
                    if same:
                        combos.append(play)
                    else:
                        combos += [c for c in (play, stop) if c]
                raw_all = self.entry_combo(all_entry)
                stop_all = canonical_combo(raw_all)
                if raw_all and not stop_all:
                    invalid.append(raw_all)
                if invalid:
                    self.idle_text = "✖ не понял сочетание: " + ", ".join(invalid)
                    self.set_status(self.idle_text)
                    return
                if stop_all:
                    combos.append(stop_all)
                duplicate = self.find_duplicate_combo(combos)
                if duplicate:
                    self.idle_text = f"✖ клавиша занята дважды: {duplicate}"
                    self.set_status(self.idle_text)
                    return
                self.cfg["binds"] = binds
                self.cfg["bind_stop_all"] = stop_all
                save_config(self.cfg)
                self.write_binds(notify=True)
                self.rebuild_grid()
            self.binding_entry = None
            self.bind_prev = {}
            d.destroy()

        dialog.connect("response", on_response)
        dialog.show()

    def entry_combo(self, entry):
        """Text from a bind entry, ignoring an unconfirmed ``…`` capture."""
        text = entry.get_text().strip()
        if text in BIND_PLACEHOLDERS:
            return self.bind_prev.get(entry, "").strip()
        return text

    def start_bind_capture(self, _button, entry):
        current = entry.get_text().strip()
        if current and current not in BIND_PLACEHOLDERS:
            self.bind_prev[entry] = current
        self.binding_entry = entry
        entry.set_text("…")

    def on_bind_key(self, _controller, keyval, _keycode, state):
        entry = self.binding_entry
        if entry is None:
            return False
        name = Gdk.keyval_name(keyval)
        if not name:
            return True
        if name.endswith("_L") or name.endswith("_R"):
            return True
        if name in (
            "Caps_Lock", "Num_Lock", "Scroll_Lock",
            "ISO_Level3_Shift", "ISO_Level5_Shift",
        ):
            return True
        mods = []
        if state & Gdk.ModifierType.SUPER_MASK:
            mods.append("SUPER")
        if state & Gdk.ModifierType.CONTROL_MASK:
            mods.append("CTRL")
        if state & Gdk.ModifierType.ALT_MASK:
            mods.append("ALT")
        if state & Gdk.ModifierType.SHIFT_MASK:
            mods.append("SHIFT")
        key = name.upper() if len(name) == 1 else name
        entry.set_text(format_combo(mods, key))
        self.binding_entry = None
        return True

    @staticmethod
    def normalize_combo(combo):
        parsed = parse_combo(combo)
        if not parsed:
            return (combo or "").strip().lower()
        mods, key = parsed
        return "|".join(mods) + "|" + key.lower()

    def find_duplicate_combo(self, combos):
        seen = set()
        for combo in combos:
            key = self.normalize_combo(combo)
            if key in seen:
                return combo
            seen.add(key)
        return None

    def bind_commands(self):
        """[(mods, key, shell command)] for every configured bind."""
        script = os.path.abspath(__file__)
        base = f'python3 "{script}"'
        items = []
        for sid, bind in self.cfg.get("binds", {}).items():
            parsed_play = parse_combo(bind.get("play") or "")
            parsed_stop = parse_combo(bind.get("stop") or "")
            same = bool(parsed_play) and parsed_play == parsed_stop
            if same:
                parsed_stop = None
            if parsed_play:
                action = "play" if (same or bind.get("toggle", True)) else "start"
                items.append((*parsed_play, f'{base} {action} "{sid}"'))
            if parsed_stop:
                items.append((*parsed_stop, f'{base} stop "{sid}"'))
        parsed = parse_combo(self.cfg.get("bind_stop_all") or "")
        if parsed:
            items.append((*parsed, f"{base} stop"))
        return items

    def hypr(self, *args):
        try:
            result = subprocess.run(
                ["hyprctl", *args], capture_output=True, text=True, timeout=3
            )
            return result.returncode == 0, result.stdout + result.stderr
        except (OSError, subprocess.SubprocessError):
            return False, ""

    def hypr_config_provider(self):
        """``lua`` for Hyprland 0.5x+ Lua configs, ``conf`` for the old style."""
        ok, output = self.hypr("status")
        if ok:
            return "lua" if "configprovider: lua" in output.lower() else "conf"
        lua_entry = os.path.expanduser("~/.config/hypr/hyprland.lua")
        return "lua" if os.path.exists(lua_entry) else "conf"

    @staticmethod
    def read_legacy_binds(path):
        """[(normalized, original combo, command)] from the old .conf file."""
        result = []
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line.startswith("bind = ") or ", exec," not in line:
                        continue
                    combo, command = line[len("bind = "):].split(", exec,", 1)
                    combo = combo.strip()
                    result.append(
                        (SoundpadApp.normalize_combo(combo), combo, command.strip())
                    )
        except OSError:
            pass
        return result

    @staticmethod
    def read_lua_binds(path):
        """Combos previously written to the generated Lua file."""
        combos = []
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    marker = 'hl.bind("'
                    if line.startswith(marker):
                        combo = line[len(marker):].split('"', 1)[0]
                        if combo:
                            combos.append(combo)
        except OSError:
            pass
        return combos

    def write_binds_file(self, path, text, notify):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, path)
        except OSError as exc:
            print("Cannot write binds:", exc, file=sys.stderr)
            if notify:
                self.idle_text = f"✖ бинды: {exc}"
                self.set_status(self.idle_text)
            return False
        return True

    @staticmethod
    def ensure_lua_include():
        """Hook the generated Lua file into hyprland.lua.

        Returns ``present`` if the hook already exists, ``added`` if it was
        appended now, and ``missing`` if there is no hyprland.lua to edit.
        """
        path = os.path.expanduser("~/.config/hypr/hyprland.lua")
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            return "missing"
        if "config/soundpad" in text or "soundpad.lua" in text:
            return "present"
        block = (
            "\n-- Soundpad: сгенерированные бинды\n"
            'pcall(dofile, (os.getenv("HOME") or "") .. '
            '"/.config/hypr/config/soundpad.lua")\n'
        )
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(block)
        except OSError:
            return "missing"
        return "added"

    @staticmethod
    def has_lua_include():
        path = os.path.expanduser("~/.config/hypr/hyprland.lua")
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            return False
        return "config/soundpad" in text or "soundpad.lua" in text

    def write_binds(self, notify=False):
        items = self.bind_commands()
        provider = self.hypr_config_provider()

        # The classic .conf file is always kept in sync: it is harmless under
        # Lua configs and still works if the user goes back to hyprland.conf.
        legacy_path = os.path.expanduser("~/.config/hypr/soundpad-binds.conf")
        old_legacy = self.read_legacy_binds(legacy_path)
        legacy_lines = [
            "# Сгенерировано Soundpad",
            "# в hyprland.conf: source = ~/.config/hypr/soundpad-binds.conf",
            "",
        ]
        for mods, key, command in items:
            legacy_lines.append(
                f"bind = {legacy_combo(mods, key)}, exec, {command}"
            )
        if not self.write_binds_file(
            legacy_path, "\n".join(legacy_lines) + "\n", notify
        ):
            return

        live = 0
        if provider == "lua":
            lua_path = os.path.expanduser("~/.config/hypr/config/soundpad.lua")
            if not items and not self.has_lua_include():
                # Nothing to bind and nothing hooked into hyprland.lua.
                try:
                    os.remove(lua_path)
                except OSError:
                    pass
                if notify:
                    self.idle_text = "✔ биндов: 0"
                    self.set_status(self.idle_text)
                return
            old_lua = self.read_lua_binds(lua_path)
            lua_lines = [
                "-- Сгенерировано Soundpad",
                "-- Подключается из hyprland.lua автоматически",
                "",
            ]
            for mods, key, command in items:
                lua_lines.append(
                    f"hl.bind({lua_string(format_combo(mods, key))}, "
                    f"hl.dsp.exec_cmd({lua_string(command)}))"
                )
            if not self.write_binds_file(
                lua_path, "\n".join(lua_lines) + "\n", notify
            ):
                return
            if items:
                include_state = self.ensure_lua_include()
            else:
                include_state = "present" if self.has_lua_include() else "missing"
            if include_state != "missing":
                # Reload re-reads hyprland.lua + our generated file, so the
                # binds are applied exactly once (no duplicates from eval).
                if notify or include_state == "added":
                    self.hypr("reload")
            elif notify and items:
                # No entry point to hook into: apply live via the Lua API.
                current = {format_combo(m, k) for m, k, _ in items}
                for combo in old_lua:
                    if combo not in current:
                        self.hypr("eval", f"hl.unbind({lua_string(combo)})")
                for mods, key, command in items:
                    self.hypr(
                        "eval",
                        f"hl.bind({lua_string(format_combo(mods, key))}, "
                        f"hl.dsp.exec_cmd({lua_string(command)}))",
                    )
                    live += 1
        else:
            if notify:
                self.hypr("reload")
            _ok, existing = self.hypr("binds")
            old_map = {norm: (combo, cmd) for norm, combo, cmd in old_legacy}
            new_norms = set()
            for mods, key, command in items:
                combo = legacy_combo(mods, key)
                norm = self.normalize_combo(combo)
                new_norms.add(norm)
                previous = old_map.get(norm)
                if previous and previous[1] != command:
                    self.hypr("keyword", "unbind", previous[0])
                if command not in existing:
                    self.hypr("keyword", "bind", f"{combo}, exec, {command}")
                    live += 1
            for norm, combo, _cmd in old_legacy:
                if norm not in new_norms:
                    self.hypr("keyword", "unbind", combo)

        if notify:
            if live:
                self.idle_text = f"✔ биндов: {len(items)}, применено живьём: {live}"
            else:
                self.idle_text = f"✔ биндов: {len(items)}"
            self.set_status(self.idle_text)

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
            default_width=780,
            default_height=580,
        )
        self.window = win
        self.apply_theme()

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        header = Gtk.HeaderBar(show_title_buttons=True)
        win.set_titlebar(header)

        add_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Добавить звуки")
        add_btn.connect("clicked", lambda *_: self.open_file_dialog())
        header.pack_start(add_btn)

        stop_btn = Gtk.Button(
            icon_name="media-playback-stop-symbolic",
            tooltip_text="Остановить всё",
        )
        stop_btn.connect("clicked", lambda *_: self.stop_all())
        header.pack_start(stop_btn)

        self.volume_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 300, 1
        )
        self.volume_scale.set_value(self.volume)
        self.volume_scale.set_size_request(150, -1)
        self.volume_scale.set_draw_value(True)
        self.volume_scale.set_tooltip_text(f"Громкость {int(self.volume)}%")
        self.volume_scale.connect("value-changed", self.on_volume_changed)
        header.pack_start(self.volume_scale)

        self.menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic", tooltip_text="Меню"
        )
        self.menu_btn.set_menu_model(self.build_menu())
        header.pack_end(self.menu_btn)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        for mode, label, tip in (
            ("speakers", "🔊", "Только динамики"),
            ("both", "🔊🎤", "Динамики + микрофон"),
            ("mic", "🎤", "Только микрофон"),
        ):
            btn = Gtk.Button(label=label, tooltip_text=tip, css_classes=["mode-btn"])
            btn.connect("clicked", lambda *_, m=mode: self.set_mode(m))
            self.mode_buttons[mode] = btn
            mode_box.append(btn)
        header.pack_end(mode_box)
        self.update_mode_buttons()

        self.flowbox = Gtk.FlowBox(
            min_children_per_line=2,
            max_children_per_line=8,
            selection_mode=Gtk.SelectionMode.NONE,
            row_spacing=8,
            column_spacing=8,
            homogeneous=True,
            valign=Gtk.Align.START,
            halign=Gtk.Align.FILL,
            margin_top=8,
            margin_bottom=8,
            margin_start=8,
            margin_end=8,
        )
        self.empty_label = Gtk.Label(
            label="Пусто — нажми + или перетащи аудиофайлы в окно",
            css_classes=["empty-label"],
        )
        self.empty_label.set_visible(not self.cfg["sounds"])

        overlay = Gtk.Overlay()
        overlay.set_child(self.flowbox)
        overlay.add_overlay(self.empty_label)
        scroll = Gtk.ScrolledWindow(child=overlay, propagate_natural_height=True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.append(scroll)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        bottom.add_css_class("bottom-bar")

        self.progress = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 1000, 1
        )
        self.progress.set_draw_value(False)
        self.progress.set_sensitive(False)
        self.progress.set_tooltip_text("Перетащи, чтобы перемотать звук")
        self.progress.connect("value-changed", self.on_seek_changed)
        bottom.append(self.progress)

        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status = Gtk.Label(
            label="Готов", css_classes=["status-label"], xalign=0.0
        )
        self.status.set_hexpand(True)
        line.append(self.status)
        credit = Gtk.Label(label="Created by frasick", css_classes=["author"], xalign=1.0)
        line.append(credit)
        bottom.append(line)
        content.append(bottom)
        win.set_child(content)

        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.connect("drop", self.on_files_dropped)
        win.add_controller(target)

        self.rebuild_grid()
        win.present()
        if self.cfg["always_on_top"]:
            self.apply_overlay(True)
        self.apply_mode_routing()
        self.write_binds()
        self.update_banner()
        if self.tick_id is None:
            self.tick_id = GLib.timeout_add(400, self.check_playback)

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
        elif method == "StopAll":
            GLib.idle_add(self.stop_all)
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "StopSound":
            GLib.idle_add(self.stop_sound_by_key, args[0])
            invocation.return_value(GLib.Variant("()", ()))
        elif method == "StartSound":
            GLib.idle_add(self.start_sound_by_key, args[0])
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
        state = value.get_boolean()
        action.set_state(value)
        self.cfg["always_on_top"] = state
        save_config(self.cfg)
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

    def get_default_sink(self):
        result = self.pactl("get-default-sink")
        if result is None or result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def source_exists(self, name):
        result = self.pactl("list", "short", "sources")
        if result is None:
            return False
        return any(
            len(line.split("\t")) > 1 and line.split("\t")[1] == name
            for line in result.stdout.splitlines()
        )

    def ensure_mix_sink(self):
        """Virtual sink for sounds plus a real input node for apps.

        A bare null-sink is only an output; Discord and games see nothing but
        its .monitor. module-remap-source turns that monitor into a normal
        Audio/Source/Virtual node named "Soundpad Mic".
        """
        if not self.sink_exists(MIX_SINK):
            self.prev_default_sink = self.get_default_sink()
            result = self.pactl(
                "load-module", "module-null-sink",
                f"sink_name={MIX_SINK}",
                "rate=48000", "channels=2",
                "channel_map=front-left,front-right",
                r"sink_properties=device.description=Soundpad\ Sink"
                r",node.virtual=true,priority.session=0"
                r",monitor.channel-volumes=false,node.pause-on-idle=false",
            )
            if result is None or result.returncode != 0:
                print("Could not create virtual sink:", file=sys.stderr)
                return False
            try:
                self.mix_module = int(result.stdout.strip())
            except ValueError:
                self.mix_module = None
            # The virtual sink must never become the default output, otherwise
            # Discord plays other people into the mic and you get a feedback
            # squeal.
            if self.get_default_sink() == MIX_SINK and self.prev_default_sink:
                self.pactl("set-default-sink", self.prev_default_sink)

        if not self.source_exists(MIC_SOURCE):
            result = self.pactl(
                "load-module", "module-remap-source",
                f"master={MIX_SINK}.monitor",
                f"source_name={MIC_SOURCE}",
                r"source_properties=device.description=Soundpad\ Mic",
            )
            if result is None or result.returncode != 0:
                print("Could not create virtual mic:", file=sys.stderr)
                return False
            try:
                self.mic_module = int(result.stdout.strip())
            except ValueError:
                self.mic_module = None
        return True

    def unload_soundpad_loopbacks(self):
        """Remove stale loopbacks left behind by a previous app instance."""
        result = self.pactl("list", "short", "modules")
        if result is None or result.returncode != 0:
            return
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) < 3:
                continue
            module_id, name, args = fields[0], fields[1], fields[2]
            if name == "module-loopback" and "soundpad_mix" in args:
                self.pactl("unload-module", module_id)

    def stop_voice_loopback(self):
        if self.voice_loopback is not None:
            self.pactl("unload-module", str(self.voice_loopback))
            self.voice_loopback = None
        self.unload_soundpad_loopbacks()

    def start_voice_loopback(self):
        """Feed your real mic into the virtual 'Soundpad Mic' sink so that
        voice and soundboard sounds share one stream chosen once in apps."""
        if not self.ensure_mix_sink():
            return
        source = self.cfg["voice_source"]
        if source == "@DEFAULT_SOURCE@":
            default = self.pactl("get-default-source")
            if default is not None and default.returncode == 0:
                source = default.stdout.strip() or source
        if source.startswith("soundpad_"):
            return  # guard against feeding the virtual mic into itself
        self.stop_voice_loopback()
        result = self.pactl(
            "load-module", "module-loopback",
            f"source={source}", f"sink={MIX_SINK}",
            "latency_msec=100", "channels=2",
            "source_dont_move=true", "sink_dont_move=true",
        )
        if result is not None and result.returncode == 0:
            try:
                self.voice_loopback = int(result.stdout.strip())
            except ValueError:
                self.voice_loopback = None
        else:
            print("Could not route voice into Soundpad Mic", file=sys.stderr)

    def resolve_source(self):
        source = self.cfg.get("voice_source", "@DEFAULT_SOURCE@")
        if source == "@DEFAULT_SOURCE@":
            result = self.pactl("get-default-source")
            if result is not None and result.returncode == 0:
                source = result.stdout.strip() or source
        return source

    def gate_mic(self, mute):
        """Silence the real microphone while a sound goes into the virtual one.

        The previous mute state is remembered and restored when the sound ends,
        so a mic that was muted by hand stays muted.
        """
        if not self.cfg.get("mute_mic_while_playing", True):
            return
        source = self.resolve_source()
        if not source or source.startswith("soundpad_"):
            return
        if mute:
            if self.mic_gated:
                return
            result = self.pactl("get-source-mute", source)
            self.mic_was_muted = bool(
                result is not None
                and result.returncode == 0
                and "yes" in result.stdout.lower()
            )
            self.pactl("set-source-mute", source, "1")
            self.mic_gated = True
        else:
            if not self.mic_gated:
                return
            self.mic_gated = False
            self.pactl(
                "set-source-mute", source, "1" if self.mic_was_muted else "0"
            )
        self.update_banner()

    def update_banner(self):
        if self.volume_scale is not None:
            self.volume_scale.set_tooltip_text(f"Громкость {int(self.volume)}%")
        if self.playing:
            return
        text = self.idle_text
        if self.mic_gated:
            text += "    🎤 выкл"
        self.set_status(text)

    def update_mode_buttons(self):
        for mode, btn in self.mode_buttons.items():
            if mode == self.cfg["play_mode"]:
                btn.add_css_class("mode-active")
            else:
                btn.remove_css_class("mode-active")

    def apply_mode_routing(self):
        # The sink and the mic stay up in every mode: if they disappear, apps
        # lose the selected device. The mode only decides where sounds play.
        if self.ensure_mix_sink():
            self.start_voice_loopback()

    def set_mode(self, mode):
        if mode not in ("speakers", "both", "mic"):
            return
        self.cfg["play_mode"] = mode
        save_config(self.cfg)
        act = self.lookup_action("play-mode")
        if act is not None:
            act.set_state(GLib.Variant("s", mode))
        self.update_mode_buttons()
        self.apply_mode_routing()

    def do_shutdown(self):
        self.stop_all()
        self.gate_mic(False)
        self.stop_voice_loopback()
        if self.tick_id is not None:
            GLib.source_remove(self.tick_id)
            self.tick_id = None
        # Sink and mic are intentionally left loaded so Discord/OBS keep the
        # device across restarts; pipewire-mic.sh recreates them at boot.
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
            # Hyprland 0.5x+ uses the hl.dsp API; older builds want plain "pin".
            for args in (
                ("hl.dsp.window.pin()",),
                ("pin",),
            ):
                try:
                    result = subprocess.run(
                        ["hyprctl", "dispatch", *args],
                        capture_output=True,
                        text=True,
                        timeout=3,
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    print("hyprctl unavailable:", exc, file=sys.stderr)
                    return False
                if result.returncode == 0 and "error" not in result.stdout.lower():
                    return False
                print("Pin failed:", result.stdout.strip(), file=sys.stderr)
            return False

        GLib.timeout_add(300, dispatch)

    def on_volume_changed(self, scale):
        self.volume = scale.get_value()
        self.cfg["volume"] = self.volume
        save_config(self.cfg)
        self.update_banner()
        # Restart playback at the same position so the new volume applies now.
        for sid in list(self.playing):
            entry = self.playing[sid]
            mode = entry.get("mode") or self.cfg["play_mode"]
            pos = entry.get("base", 0.0) + (
                time.monotonic() - entry.get("t0", 0.0)
            )
            duration = entry.get("duration") or 0.0
            if duration > 0:
                pos = min(pos, max(0.0, duration - 0.05))
            self.kill_entry(sid)
            self.start_play(sid, mode, pos)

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
                label=(self.cfg.get("binds", {}).get(sound["id"], {}).get("play") or "")
                or os.path.splitext(sound["file"])[0][:24],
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
        from_btn = Gtk.Button(label="▶︎ Play from…")
        from_btn.connect("clicked", lambda *_: self.play_from_dialog(sound, popover))
        pb.append(from_btn)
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

    def play_from_dialog(self, sound, popover):
        popover.popdown()
        path = os.path.join(SOUNDS_DIR, sound["file"])
        duration = self.probe_duration(path)
        dialog = Gtk.Dialog(
            title=f"Play from — {sound['name']}",
            transient_for=self.window,
            modal=True,
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Play", Gtk.ResponseType.OK)
        scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, max(1.0, duration), 0.1
        )
        scale.set_draw_value(True)
        scale.set_value(0)
        scale.set_size_request(320, -1)
        dialog.get_content_area().append(scale)

        def on_response(d, response):
            if response == Gtk.ResponseType.OK:
                self.start_play(
                    sound["id"], self.cfg["play_mode"], scale.get_value()
                )
            d.destroy()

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
    def find_sound(self, key):
        """Accept an id, a display name or a file stem (case-insensitive)."""
        for sound in self.cfg["sounds"]:
            if sound["id"] == key:
                return sound
        low = key.casefold()
        for sound in self.cfg["sounds"]:
            if sound["name"].casefold() == low:
                return sound
        for sound in self.cfg["sounds"]:
            if os.path.splitext(sound["file"])[0].casefold() == low:
                return sound
        return None

    def play_by_id(self, sid, mode=None):
        sound = self.find_sound(sid)
        if sound is None:
            return
        sid = sound["id"]
        # Toggle semantics: clicking the same sound again stops it.
        if sid in self.playing:
            self.stop_play(sid)
        else:
            self.start_play(sid, mode or self.cfg["play_mode"])

    def stop_sound_by_key(self, key):
        sound = self.find_sound(key)
        if sound is None:
            return
        self.stop_play(sound["id"])
        self.idle_text = f"■ {sound['name']}"
        self.set_status(self.idle_text)

    def start_sound_by_key(self, key):
        sound = self.find_sound(key)
        if sound is not None:
            self.start_play(sound["id"], self.cfg["play_mode"])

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

    def start_play(self, sid, mode, offset=0.0):
        """Only one sound plays at a time. 'both' uses two output streams."""
        for other in list(self.playing):
            if other != sid:
                self.stop_play(other)
        self.kill_entry(sid)
        sound = self.find_sound(sid)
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

        procs = self.spawn_players(path, devices, offset)
        if not procs:
            return

        self.playing[sid] = {
            "procs": procs,
            "mode": mode,
            "duration": self.probe_duration(path),
            "base": offset,
            "t0": time.monotonic(),
        }
        self.update_tile_state(sid, True)
        if mode in ("both", "mic"):
            self.gate_mic(True)
        self.update_banner()
        self.update_progress()

    def spawn_players(self, path, devices, offset):
        procs = []
        for device in devices:
            cmd = ["ffmpeg", "-nostdin", "-v", "error"]
            if offset > 0:
                cmd += ["-ss", f"{offset:.3f}"]
            cmd += [
                "-i", path,
                # fixed format keeps Discord from resampling badly
                "-ar", "48000", "-ac", "2",
                "-filter:a",
                f"volume={self.volume / 100.0:.3f},alimiter=limit=0.95:level=false",
                "-f", "pulse", "-device", device, "-",
            ]
            try:
                procs.append(
                    subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            except OSError as exc:
                print("ffmpeg unavailable:", exc, file=sys.stderr)
        return procs

    def probe_duration(self, path):
        try:
            out = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=nw=1:nk=1", path,
                ],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            return max(0.0, float(out))
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0.0

    def sound_name(self, sid):
        return next(
            (s["name"] for s in self.cfg["sounds"] if s["id"] == sid), "sound"
        )

    @staticmethod
    def fmt_time(seconds):
        seconds = max(0, int(seconds))
        return f"{seconds // 60}:{seconds % 60:02d}"

    def set_status(self, text):
        if self.status is not None:
            self.status.set_text(text)

    def update_progress(self):
        if self.progress is None:
            return
        if not self.playing:
            self.updating_progress = True
            self.progress.set_sensitive(False)
            self.progress.set_value(0)
            self.updating_progress = False
            return

        if self.pending_seek is not None:
            return  # user is dragging: don't fight the handle

        sid, entry = next(iter(self.playing.items()))
        duration = entry.get("duration") or 0.0
        pos = entry.get("base", 0.0) + (time.monotonic() - entry.get("t0", 0.0))
        if duration > 0:
            pos = min(pos, duration)

        self.updating_progress = True
        self.progress.set_sensitive(True)
        if duration > 0:
            self.progress.set_value(1000.0 * pos / duration)
        self.updating_progress = False

        total = self.fmt_time(duration) if duration > 0 else "--:--"
        self.set_status(
            f"▶ {self.sound_name(sid)}    {self.fmt_time(pos)} / {total}"
        )

    def on_seek_changed(self, scale):
        if self.updating_progress or not self.playing:
            return
        self.pending_seek = scale.get_value()
        if self.seek_timer is not None:
            GLib.source_remove(self.seek_timer)
        self.seek_timer = GLib.timeout_add(220, self.apply_seek)

    def apply_seek(self):
        self.seek_timer = None
        if self.pending_seek is None or not self.playing:
            return False
        sid, entry = next(iter(self.playing.items()))
        duration = entry.get("duration") or 0.0
        target = self.pending_seek
        self.pending_seek = None
        if duration <= 0:
            return False
        offset = max(0.0, min(duration - 0.05, duration * target / 1000.0))
        mode = entry.get("mode") or self.cfg["play_mode"]
        self.kill_entry(sid)
        self.start_play(sid, mode, offset)
        return False

    def check_playback(self):
        """Stop the tile the moment ffmpeg finishes — no stuck ■ buttons."""
        for sid, entry in list(self.playing.items()):
            entry["procs"] = [p for p in entry["procs"] if p.poll() is None]
            if not entry["procs"]:
                self.playing.pop(sid, None)
                self.update_tile_state(sid, False)
                self.idle_text = f"✔ {self.sound_name(sid)} — закончился"
                self.set_status(self.idle_text)
        if not self.playing:
            self.gate_mic(False)
        self.update_banner()
        self.update_progress()
        return True

    def kill_entry(self, sid):
        entry = self.playing.pop(sid, None)
        if entry is None:
            return
        for proc in entry["procs"]:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

    def stop_play(self, sid):
        self.kill_entry(sid)
        self.update_tile_state(sid, False)
        if not self.playing:
            self.gate_mic(False)
        self.update_banner()
        self.update_progress()

    def stop_all(self):
        for sid in list(self.playing):
            self.kill_entry(sid)
            self.update_tile_state(sid, False)
        self.gate_mic(False)
        self.update_banner()
        self.update_progress()
        self.idle_text = "■ остановлено"
        self.set_status(self.idle_text)


def cli_main(argv):
    """Headless D-Bus control: soundpad.py play|list|show|toggle|add|quit [arg]"""
    if len(argv) < 2:
        print("Usage: soundpad.py [play <id|name> [mode]|start <id|name>|stop [id|name]|list|show|toggle|mode <name>|mic on|off|add <path>|quit]")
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
        "stop": (
            ("StopSound", GLib.Variant("(s)", (arg,)))
            if arg
            else ("StopAll", None)
        ),
        "start": ("StartSound", GLib.Variant("(s)", (arg,))),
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
