echo "== Beepo setup check =="; J=~/jansky-v2; P=$J/venv/bin/python; B=$J/app/beepo
ok(){ printf '  OK       %s\n' "$1"; }; no(){ printf '  MISSING  %s\n' "$1"; }
[ -d $J/app/.git ] && ok "1. code: $(git -C $J/app remote get-url origin)" || no "1. code not cloned"
[ -x $P ] && ok "2. python venv" || no "2. python venv (installer not finished)"
for m in kokoro_onnx sherpa_onnx sounddevice hailo_platform; do $P -c "import $m" 2>/dev/null && ok "   package $m" || no "   package $m"; done
for f in Qwen3-1.7B-Instruct.hef Whisper-Small.hef kokoro-v1.0.int8.onnx voices-v1.0.bin silero_vad.onnx; do [ -f $J/models/$f ] && ok "3. model $f ($(du -h $J/models/$f | cut -f1))" || no "3. model $f"; done
[ -d $J/models/kws/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01 ] && ok "3. wake word model" || no "3. wake word model"
ls $J/dl/*.part 2>/dev/null && no "3. a download was cut off (re-run the installer to resume)"
v=$(amixer -c UACDemoV10 sget PCM 2>/dev/null | grep -o '\[[0-9]*%\]' | head -1); [ "$v" = "[90%]" ] && ok "4. volume $v" || no "4. volume ${v:-speaker not found}"
[ -f $B/beepo_chat.py ] && ok "5. Beepo code: $(git -C $J/app log -1 --format='%h %s' 2>/dev/null)" || no "5. Beepo code (run the one-time setup)"
command -v ollama >/dev/null && ok "   ollama $(ollama --version 2>/dev/null | grep -o '[0-9.]*' | head -1)" || no "   ollama"
[ -d $J/models/beepo/sherpa-onnx-moonshine-base-en-int8 ] && ok "   speech-to-text model" || no "   speech-to-text model"
[ -f $J/models/beepo/kjv.db ] && ok "   Bible database" || no "   Bible database (~/beepo bible)"
[ -f ~/.config/pipewire/pipewire.conf.d/60-beepo-echo-cancel.conf ] && ok "   echo cancelling (talk-over)" || no "   echo cancelling (talk-over: ~/beepo echo-setup)"
[ -e /dev/spidev0.0 ] && ok "   SPI port for the screen" || no "   SPI port for the screen (sudo raspi-config nonint do_spi 0, then reboot)"
[ -f $B/beepo_test.py ] && [ -x $P ] && echo "  6. selftest: $(VOICE=am_adam $P $B/beepo_test.py selftest 2>&1 | tail -1)"
echo "== sound cards =="; aplay -l 2>/dev/null | grep ^card; arecord -l 2>/dev/null | grep ^card
