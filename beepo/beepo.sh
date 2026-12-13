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
#   ~/beepo bible           (re)build the King James Bible database
#   ~/beepo check           check the setup
#   ~/beepo volumes         show every volume level
# Settings go in front, e.g.  PAUSE=1.8 ~/beepo   or, to keep them, in ~/.beepo.env (one per line, like LLM_MODEL=qwen3:1.7b)
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PY=~/jansky-v2/venv/bin/python
if [ -f ~/.beepo.env ]; then set -a; . ~/.beepo.env; set +a; fi
case "${1:-chat}" in
  chat)       exec "$PY" "$DIR/beepo_chat.py" ;;
  talkover)   BARGE_IN=1 exec "$PY" "$DIR/beepo_chat.py" ;;
  type)       exec "$PY" "$DIR/beepo_chat.py" --type ;;
  wake-train) exec "$PY" "$DIR/beepo_chat.py" --wake-train "${@:2}" ;;
  wake-tune)  exec "$PY" "$DIR/beepo_chat.py" --wake-tune ;;
  update)     git -C "$DIR/.." pull --ff-only && echo "Beepo is up to date: $(git -C "$DIR/.." log -1 --format='%h %s')" ;;
  echo-setup) exec bash "$DIR/echo-cancel-setup.sh" ;;
  voices)     exec bash "$DIR/voices.sh" ;;
  bible)      exec "$PY" "$DIR/beepo_bible.py" build ;;
  check)      exec bash "$DIR/check.sh" ;;
  volumes)    exec bash "$DIR/volumes.sh" ;;
  *)          sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
