#!/bin/sh
# Virtual microphone for PipeWire: Audio/Sink + Audio/Source/Virtual.
# Discord / OBS / games see one input called "Soundpad Mic".
#
#   ./pipewire-mic.sh           # create if missing
#   ./pipewire-mic.sh --reset   # unload old soundpad modules first
#
# --reset unloads *all* module-loopback/remap-source/null-sink of the session.
set -u

if [ "${1:-}" = "--reset" ]; then
  # Unload only Soundpad modules, never other apps' loopbacks/sinks.
  pactl list short modules 2>/dev/null |
    awk -F '\t' '
      ($2 ~ /^module-loopback$/ && $3 ~ /soundpad_mix/) ||
      ($2 ~ /^module-remap-source$/ && $3 ~ /soundpad_mic/) ||
      ($2 ~ /^module-null-sink$/ && $3 ~ /soundpad_mix/)
      { print $1 }
    ' |
    while read -r id; do
      [ -n "$id" ] && pactl unload-module "$id" 2>/dev/null || true
    done
  sleep 1
fi

have() {
  pactl list short "$1" 2>/dev/null | cut -f2 | grep -qx "$2"
}

prev_default="$(pactl get-default-sink 2>/dev/null || true)"

# 48 kHz stereo, monitor volume independent of the sink, never suspends
# (suspending is what makes Discord click and crackle at the first sound).
have sinks soundpad_mix || pactl load-module module-null-sink \
  sink_name=soundpad_mix rate=48000 channels=2 \
  channel_map=front-left,front-right \
  'sink_properties=device.description=Soundpad\ Sink,node.virtual=true,priority.session=0,monitor.channel-volumes=false,node.pause-on-idle=false' >/dev/null

have sources soundpad_mic || pactl load-module module-remap-source \
  master=soundpad_mix.monitor source_name=soundpad_mic \
  'source_properties=device.description=Soundpad\ Mic,priority.session=0' >/dev/null

# The virtual sink must never be the default output, otherwise Discord plays
# other people into the mic and you get a feedback squeal.
if [ "$(pactl get-default-sink 2>/dev/null)" = "soundpad_mix" ] && [ -n "$prev_default" ]; then
  pactl set-default-sink "$prev_default"
fi

pactl set-source-mute soundpad_mic 0 2>/dev/null || true

pactl list short sources | grep -q soundpad_mic && echo "Soundpad Mic ready"
