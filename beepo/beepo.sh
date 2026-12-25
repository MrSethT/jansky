#!/bin/bash
# Beepo's one command. Set up once with:  ln -sf ~/jansky-v2/app/beepo/beepo.sh ~/beepo
#
#   ~/beepo                 talk to Beepo (say "Hey Beepo")
#   ~/beepo talkover        talk to Beepo with talk-over (run ~/beepo echo-setup once first)
#   ~/beepo type            type to Beepo instead of talking
#   ~/beepo update          get the newest Beepo from GitHub
#   ~/beepo echo-setup      turn on echo cancelling, needed for talk-over
#   ~/beepo wake-train      record Parker saying "Hey Beepo" 6 times, so Beepo knows his voice
#   ~/beepo wake-tune       see live what Beepo hears, to tune "Hey Beepo" (nothing is spoken)
#   ~/beepo voices          hear all the voices
#   ~/beepo voice-speed     time how fast each voice engine talks on this Pi
#   ~/beepo drive-setup     wheels-up test of the treads (do this first, tracks off the table!)
#   ~/beepo drive           drive with the keyboard: w a s d, space stops, q quits
#   ~/beepo stop-motors     stop the treads right now
#   ~/beepo face-setup      test the screen and turn on Beepo's face (~/beepo face-off to turn it off)
#   ~/beepo face-demo       watch every expression on the screen
#   ~/beepo hat-setup       install the AI HAT+ 2 software and models (once)
#   ~/beepo hat-test        check the HAT works (asks it one question)
#   ~/beepo hat-upgrade     newer HailoRT so the HAT can run Gemma 4 E2B   (~/beepo hat-upgrade back to undo)
#   ~/beepo hat-on          use the HAT for Beepo's brain and ears   (~/beepo hat-off goes back to the CPU)
#   ~/beepo brain llama     pick the HAT's brain: llama (Llama 3.2 1B, fastest), qwen3 (Qwen3 1.7B), qwen2.5
#   ~/beepo memory          what Beepo remembers   (~/beepo memory forget <word>, ~/beepo memory clear)
#   ~/beepo online          use Claude online as the brain (costs money; ~/beepo online off goes back to local)
#   ~/beepo piper-voices    hear the Piper voices and pick one
#   ~/beepo piper           switch to the faster Piper voice (~/beepo piper off to go back to Kokoro)
#   ~/beepo bible           (re)build the King James Bible database
#   ~/beepo check           check the setup
#   ~/beepo volumes         show every volume level
#   ~/beepo autostart       start Beepo every time the Pi turns on   (~/beepo autostart off to stop that)
#   ~/beepo start | stop    start or stop the background Beepo now
#   ~/beepo log             watch what the background Beepo hears and says (Ctrl+C to stop watching)
# Autostart uses talk-over if ~/.beepo.env has BEEPO_MODE=talkover.
# Settings go in front, e.g.  PAUSE=1.8 ~/beepo   or, to keep them, in ~/.beepo.env (one per line, like LLM_MODEL=qwen3:1.7b)
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PY=~/jansky-v2/venv/bin/python
if [ -f ~/.beepo.env ]; then set -a; . ~/.beepo.env; set +a; fi
CMD="${1:-${BEEPO_MODE:-chat}}"
LOG=~/.beepo.log

# The background Beepo also writes everything to ~/.beepo.log, so "~/beepo log" works even where the
# Pi's system log doesn't keep per-user logs.
if [ -n "$INVOCATION_ID" ] && [ -z "$BEEPO_LOGGING" ]; then
  export BEEPO_LOGGING=1 PYTHONUNBUFFERED=1
  [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.old"
  echo "===== Beepo started $(date) =====" >> "$LOG"
  exec > >(tee -a "$LOG") 2>&1
fi

# Only one Beepo can use the mic. If the background one is running, say so instead of failing oddly.
case "$CMD" in chat|talkover|type|wake-train|wake-tune)
  state=$(systemctl --user show -p ActiveState --value beepo 2>/dev/null)
  if [ -z "$INVOCATION_ID" ] && { [ "$state" = active ] || [ "$state" = activating ]; }; then
    echo "Beepo is already running in the background (it starts by itself now), so just say \"Hey Beepo\"."
    echo "Watch it:  ~/beepo log      To run it here instead:  ~/beepo stop   then   ~/beepo"
    exit 1
  fi ;;
esac

# Commands that play sound need the speaker, so the background Beepo steps aside and comes back after.
PAUSED=0
pause_beepo() {
  if [ -z "$INVOCATION_ID" ] && systemctl --user is-active -q beepo 2>/dev/null; then
    systemctl --user stop beepo && PAUSED=1 && echo "(paused the background Beepo so this can use the speaker)"
  fi
}
resume_beepo() { [ "$PAUSED" = 1 ] && systemctl --user start beepo && echo "(background Beepo started again)"; }

case "$CMD" in
  chat)       exec "$PY" "$DIR/beepo_chat.py" ;;
  talkover)   BARGE_IN=1 exec "$PY" "$DIR/beepo_chat.py" ;;
  type)       exec "$PY" "$DIR/beepo_chat.py" --type ;;
  wake-train) exec "$PY" "$DIR/beepo_chat.py" --wake-train "${@:2}" ;;
  wake-tune)  exec "$PY" "$DIR/beepo_chat.py" --wake-tune ;;
  update)     git -C "$DIR/.." pull --ff-only && echo "Beepo is up to date: $(git -C "$DIR/.." log -1 --format='%h %s')" ;;
  echo-setup) exec bash "$DIR/echo-cancel-setup.sh" ;;
  voices)     pause_beepo; trap resume_beepo EXIT; bash "$DIR/voices.sh" ;;
  bible)      exec "$PY" "$DIR/beepo_bible.py" build ;;
  voice-speed) pause_beepo; trap resume_beepo EXIT; "$PY" "$DIR/voice_speed.py" ;;
  drive-setup) "$PY" -c "import smbus2" 2>/dev/null || "$PY" -m pip install -q smbus2 || exit 1
              "$PY" "$DIR/beepo_drive.py" setup
              systemctl --user is-active -q beepo 2>/dev/null && systemctl --user restart beepo && echo "(restarted the background Beepo)" ;;
  drive)      exec "$PY" "$DIR/beepo_drive.py" keyboard ;;
  stop-motors) exec "$PY" "$DIR/beepo_drive.py" stop ;;
  face-setup|face-demo)
    for m in lgpio spidev PIL; do
      "$PY" -c "import $m" 2>/dev/null && continue
      [ $m = PIL ] && pkg=pil || pkg=$m
      echo "Installing $m..."; sudo apt-get install -y -q "python3-$pkg" >/dev/null
      "$PY" -c "import $m" || { echo "Couldn't install $m."; exit 1; }
    done
    pause_beepo; trap resume_beepo EXIT
    "$PY" "$DIR/beepo_face.py" "${CMD#face-}" ;;
  face-off)
    touch ~/.beepo.env; sed -i '/^FACE=/d' ~/.beepo.env
    echo "Beepo's face is off. Turn it back on with:  ~/beepo face-setup"
    systemctl --user is-active -q beepo 2>/dev/null && systemctl --user restart beepo && echo "(restarted the background Beepo)" ;;
  hat-setup)  exec bash "$DIR/hat-setup.sh" ;;
  hat-upgrade) exec bash "$DIR/hat-upgrade.sh" "${@:2}" ;;
  hat-test)
    for s in beepo beepo-hat; do systemctl --user is-active -q $s 2>/dev/null && systemctl --user stop $s && echo "(stopped $s for the test; ~/beepo start brings it back)"; done
    exec "$PY" "$DIR/beepo_hat.py" --test ;;
  hat-server) exec "$PY" "$DIR/beepo_hat.py" ;;
  hat-on)
    mkdir -p ~/.config/systemd/user
    cat > ~/.config/systemd/user/beepo-hat.service <<UNIT
[Unit]
Description=Beepo's AI HAT+ 2 brain and ears
Before=beepo.service

[Service]
ExecStart=$DIR/beepo.sh hat-server
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
UNIT
    touch ~/.beepo.env; sed -i '/^LLM_URL=/d; /^EARS=/d' ~/.beepo.env
    printf 'LLM_URL=http://localhost:8000\nEARS=hat\n' >> ~/.beepo.env
    systemctl --user daemon-reload
    systemctl --user enable --now beepo-hat
    echo "The HAT server is starting (loading the models takes about a minute)."
    echo "Beepo now thinks with Qwen3 and listens with Whisper on the HAT. Back to the CPU:  ~/beepo hat-off"
    if systemctl --user is-enabled -q beepo 2>/dev/null; then
      "$0" autostart >/dev/null; systemctl --user restart beepo; echo "(restarted the background Beepo; it waits for the HAT)"
    fi ;;
  hat-off)
    systemctl --user disable --now beepo-hat 2>/dev/null
    sed -i '/^LLM_URL=/d; /^EARS=/d' ~/.beepo.env
    echo "Beepo uses the CPU brain (${LLM_MODEL:-gemma3:1b} on Ollama) and Moonshine ears again."
    systemctl --user is-active -q beepo 2>/dev/null && systemctl --user restart beepo && echo "(restarted the background Beepo)" ;;
  brain)
    case "$2" in
      llama)   NAME=Llama3.2-1B-Instruct ;;
      qwen3)   NAME=Qwen3-1.7B-Instruct ;;
      qwen2.5) NAME=Qwen2.5-1.5B-Instruct ;;
      gemma)   NAME=Gemma4-E2B-Instruct
               have=$(dpkg-query -W -f='${Version}' hailort 2>/dev/null)
               if dpkg --compare-versions "${have:-0}" lt 5.4.0; then
                 echo "Gemma 4 E2B needs HailoRT 5.4 or newer on the HAT; this Pi has ${have:-none}. Nothing changed."
                 echo "Upgrade with:  ~/beepo hat-upgrade   (undo: ~/beepo hat-upgrade back)"
                 exit 1
               fi ;;
      *) echo "Now: ${HAT_BRAIN:-qwen3}.  Pick one:  ~/beepo brain llama   (Llama 3.2 1B, about twice as fast)"
         echo "                        ~/beepo brain qwen3   (Qwen3 1.7B, the first one)"
         echo "                        ~/beepo brain qwen2.5 (Qwen2.5 1.5B)"
         echo "                        ~/beepo brain gemma   (Gemma 4 E2B, needs HailoRT 5.4+)"; exit ;;
    esac
    HEFD="${HEF_DIR:-$HOME/jansky-v2/models}"
    HEF="$HEFD/$NAME.hef"
    RT=$(dpkg-query -W -f='${Version}' hailort 2>/dev/null)
    if [ ! -s "$HEF" ]; then
      echo "Downloading $NAME for the HAT (1-3 GB)..."
      ok=0
      for v in ${RT:-5.3.0} 5.5.0; do
        curl -fL --retry 3 -C - -o "$HEF.part" "https://dev-public.hailo.ai/v$v/blob/$NAME.hef" && { mv "$HEF.part" "$HEF"; ok=1; break; }
        rm -f "$HEF.part"
      done
      [ "$ok" = 1 ] || { echo "Couldn't download $NAME. Nothing changed."; exit 1; }
    fi
    touch ~/.beepo.env; sed -i '/^HAT_BRAIN=/d' ~/.beepo.env; echo "HAT_BRAIN=$2" >> ~/.beepo.env
    echo "Beepo's HAT brain is now $NAME. Back to the first one:  ~/beepo brain qwen3"
    if systemctl --user is-enabled -q beepo-hat 2>/dev/null; then
      systemctl --user restart beepo-hat; systemctl --user is-active -q beepo && systemctl --user restart beepo
      echo "(restarted; the HAT takes about half a minute to load it. Watch: ~/beepo log)"
    else
      echo "Turn the HAT on for Beepo with:  ~/beepo hat-on"
    fi ;;
  wait-brain)  # used at boot: wait (up to 3 minutes) for the brain to answer
    for i in $(seq 180); do curl -fs "${LLM_URL:-http://localhost:11434}/" >/dev/null && exit 0; sleep 1; done; exit 0 ;;
  memory)     exec "$PY" "$DIR/beepo_memory.py" "${@:2}" ;;
  online)
    touch ~/.beepo.env; chmod 600 ~/.beepo.env
    sed -i '/^BRAIN=/d' ~/.beepo.env
    if [ "$2" = off ]; then
      echo "BRAIN=local" >> ~/.beepo.env
      echo "Beepo uses the local brain again (free, works offline)."
    else
      "$PY" -m pip install -q anthropic || exit 1
      if ! grep -q '^ANTHROPIC_API_KEY=' ~/.beepo.env; then
        echo "Paste your Claude API key (from platform.claude.com, starts with sk-ant-). It stays only on this Pi."
        read -rs KEY; echo
        [ -n "$KEY" ] || { echo "No key, nothing changed."; exit 1; }
        echo "ANTHROPIC_API_KEY=$KEY" >> ~/.beepo.env
      fi
      echo "BRAIN=claude" >> ~/.beepo.env
      echo "Beepo now asks Claude online (the local brain answers if the internet or key fails)."
      echo "This is billed to your Claude API account. Turn it off with:  ~/beepo online off"
    fi
    systemctl --user is-active -q beepo 2>/dev/null && systemctl --user restart beepo && echo "(restarted the background Beepo)" ;;
  piper-voices)
    "$PY" -c "import piper" 2>/dev/null || "$PY" -m pip install -q "piper-tts>=1.3" || exit 1
    pause_beepo; trap resume_beepo EXIT
    "$PY" "$DIR/piper_voices.py" "${@:2}" ;;
  piper)
    touch ~/.beepo.env
    sed -i '/^TTS=/d' ~/.beepo.env
    if [ "$2" = off ]; then
      echo "Back to the Kokoro voice ($(grep -s '^VOICE=' ~/.beepo.env || echo bm_fable))."
    else
      PV="${PIPER_VOICE:-en_GB-alan-medium}"
      mkdir -p ~/jansky-v2/models/beepo/piper
      "$PY" -m pip install -q "piper-tts>=1.3" || exit 1
      if [ ! -f ~/jansky-v2/models/beepo/piper/"$PV".onnx ]; then
        (cd ~/jansky-v2/models/beepo/piper && "$PY" -m piper.download_voices "$PV") || exit 1
      fi
      echo "TTS=piper" >> ~/.beepo.env
      echo "Beepo now uses the faster Piper voice $PV. Go back with:  ~/beepo piper off"
    fi
    systemctl --user is-active -q beepo 2>/dev/null && systemctl --user restart beepo && echo "(restarted the background Beepo)" ;;
  check)      exec bash "$DIR/check.sh" ;;
  volumes)    exec bash "$DIR/volumes.sh" ;;
  autostart)
    if [ "$2" = off ]; then
      systemctl --user disable --now beepo && echo "Beepo won't start by itself any more."
      exit
    fi
    mkdir -p ~/.config/systemd/user
    cat > ~/.config/systemd/user/beepo.service <<UNIT
[Unit]
Description=Beepo the robot
After=pipewire.service wireplumber.service sound.target

[Service]
# Wait (up to 3 minutes) for the brain (Ollama or the HAT) to be ready after boot.
ExecStartPre=$DIR/beepo.sh wait-brain
ExecStart=$DIR/beepo.sh
# If Beepo stops or crashes, make sure the treads stop too.
ExecStopPost=-$DIR/beepo.sh stop-motors
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable --now beepo
    # Start at boot even before anyone logs in.
    loginctl show-user "${USER:-$(id -un)}" -p Linger 2>/dev/null | grep -q yes || sudo loginctl enable-linger "${USER:-$(id -un)}"
    echo "Beepo will now start every time the Pi turns on, and it's running now."
    echo "Watch it:  ~/beepo log     Stop it:  ~/beepo stop     Turn off autostart:  ~/beepo autostart off" ;;
  start)      systemctl --user start beepo && echo "Beepo started in the background. Watch it with: ~/beepo log" ;;
  stop)       systemctl --user stop beepo && echo "Background Beepo stopped." ;;
  log)
    if [ -f "$LOG" ]; then
      echo "(showing $LOG, Ctrl+C to stop watching)"
      exec tail -n 30 -F "$LOG"
    fi
    echo "No Beepo log yet. Restart the background Beepo so it starts one:  ~/beepo stop; ~/beepo start"
    echo "Its status right now:"
    systemctl --user --no-pager status beepo 2>&1 | head -15 ;;
  *)          sed -n '2,37p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
