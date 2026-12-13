#!/bin/bash
# Turns on PipeWire's echo cancelling between Beepo's speaker and mic, so Beepo can listen while it talks
# without hearing itself. Makes two new sound devices: beepo_speaker and beepo_mic. Safe to run again.
# To undo:  rm ~/.config/pipewire/pipewire.conf.d/60-beepo-echo-cancel.conf && systemctl --user restart pipewire wireplumber
set -e
SPEAKER_MATCH="${SPEAKER_MATCH:-UACDemo}"   # part of the speaker's name
MIC_MATCH="${MIC_MATCH:-USB PnP}"            # part of the mic's name

ok()  { printf '  ok  %s\n' "$*"; }
die() { printf '  x   %s\n' "$*" >&2; exit 1; }

command -v pw-dump >/dev/null || die "PipeWire isn't installed. This needs Raspberry Pi OS with desktop."
systemctl --user is-active -q pipewire || die "PipeWire isn't running for your user. Log in to the desktop once, or run: systemctl --user start pipewire wireplumber"
ls /usr/lib/*/spa-0.2/aec/libspa-aec-webrtc.so >/dev/null 2>&1 || {
  echo "  Installing PipeWire's echo canceller..."
  sudo apt-get install -y -qq libspa-0.2-modules >/dev/null
  ls /usr/lib/*/spa-0.2/aec/libspa-aec-webrtc.so >/dev/null 2>&1 || die "No WebRTC echo canceller in this PipeWire build."
}
ok "echo canceller available"

read -r SPK MIC < <(pw-dump | python3 -c '
import json, sys
spk = mic = ""
for o in json.load(sys.stdin):
    p = o.get("info", {}).get("props", {}) if o.get("type") == "PipeWire:Interface:Node" else {}
    text = json.dumps(p)
    if p.get("media.class") == "Audio/Sink" and sys.argv[1] in text and not spk:
        spk = p["node.name"]
    if p.get("media.class") == "Audio/Source" and sys.argv[2] in text and not mic:
        mic = p["node.name"]
print(spk or "-", mic or "-")' "$SPEAKER_MATCH" "$MIC_MATCH")
[ "$SPK" != "-" ] || die "Couldn't find the speaker ('$SPEAKER_MATCH'). Is it plugged in? See: wpctl status"
[ "$MIC" != "-" ] || die "Couldn't find the mic ('$MIC_MATCH'). Is it plugged in? See: wpctl status"
ok "speaker: $SPK"
ok "mic:     $MIC"

mkdir -p ~/.config/pipewire/pipewire.conf.d
cat > ~/.config/pipewire/pipewire.conf.d/60-beepo-echo-cancel.conf <<CONF
# Made by beepo/echo-cancel-setup.sh. Echo cancelling between Beepo's speaker and mic.
context.modules = [
  { name = libpipewire-module-echo-cancel
    args = {
      library.name = aec/libspa-aec-webrtc
      capture.props  = { node.name = "beepo_capture"   target.object = "$MIC"  node.passive = true }
      source.props   = { node.name = "beepo_mic"       node.description = "Beepo mic (echo cancelled)" }
      sink.props     = { node.name = "beepo_speaker"   node.description = "Beepo speaker (echo cancelled)" }
      playback.props = { node.name = "beepo_playback"  target.object = "$SPK"  node.passive = true }
    }
  }
]
CONF
ok "wrote ~/.config/pipewire/pipewire.conf.d/60-beepo-echo-cancel.conf"

systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || systemctl --user restart pipewire wireplumber
sleep 3
pw-dump | grep -q '"beepo_speaker"' && pw-dump | grep -q '"beepo_mic"' ||
  die "The echo-cancelled devices didn't appear. Send a screenshot of: journalctl --user -u pipewire -n 30"
ok "beepo_speaker and beepo_mic are ready"
echo
echo "  Now run:  ~/beepo talkover"
