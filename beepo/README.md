# Beepo

Parker's robot. Talks, listens and answers on a Raspberry Pi 5, all on the Pi's own processor for now
(the AI HAT+ 2 can take over the brain later). Built on Jansky, the rest of this repo.

## One-time setup on the Pi

```bash
cd ~/jansky-v2/app && git fetch origin beepo && git checkout beepo
ln -sf ~/jansky-v2/app/beepo/beepo.sh ~/beepo
```

Needs Ollama (`curl -fsSL https://ollama.com/install.sh | sh` then `ollama pull gemma3:1b`) and the
speech-to-text models in `~/jansky-v2/models/beepo` (see `beepo-chat-setup.md` in the project files).

## Every day

| Command | What it does |
|---|---|
| `~/beepo` | Talk to Beepo. Say "Hey Beepo". |
| `~/beepo talkover` | Same, but you can talk over Beepo to interrupt it. Run `~/beepo echo-setup` once first. |
| `~/beepo type` | Type to Beepo instead of talking. |
| `~/beepo update` | Get the newest Beepo. |
| `~/beepo wake-train` | Record Parker saying "Hey Beepo" 6 times, so Beepo recognises how he says it. |
| `~/beepo wake-tune` | Shows the mic level and what Beepo hears, live, to tune "Hey Beepo". |
| `~/beepo voices` | Hear every voice. |
| `~/beepo voice-speed` | Times how fast each voice engine talks on this Pi, and plays a sample. |
| `~/beepo drive-setup` | Wheels-up test of the treads: finds which motor is which and which way is forward. Do this first. |
| `~/beepo drive` | Drive with the keyboard (w a s d, space stops, q quits). |
| `~/beepo stop-motors` | Stop the treads right now. |
| `~/beepo face-setup` | Test the 2.0" screen and turn on Beepo's face. `~/beepo face-off` turns it off. |
| `~/beepo face-demo` | Watch every expression on the screen. |
| `~/beepo hat-setup` | Install the AI HAT+ 2 software and models (once; about 3.3 GB). |
| `~/beepo hat-test` | Check the HAT works by asking it one question. |
| `~/beepo hat-on` | Use the HAT for the brain (Qwen3) and ears (Whisper). `~/beepo hat-off` goes back to the CPU. |
| `~/beepo hat-upgrade` | Move the HAT to HailoRT 5.5 (or 5.4) so it can run Gemma 4 E2B; tests Qwen3 + Whisper first. `~/beepo hat-upgrade back` undoes it. |
| `~/beepo brain llama` | Pick the HAT brain: `llama` (Llama 3.2 1B, fastest), `qwen3` (Qwen3 1.7B), `qwen2.5`. |
| `~/beepo memory` | What Beepo remembers (facts about Parker, and past talks). `~/beepo memory forget <word>`, `~/beepo memory clear`. |
| `~/beepo online` | Use Claude online as the brain (billed to your Claude API account; off by default). `~/beepo online off` goes back to the free local brain. |
| `~/beepo piper-voices` | Hear 10 Piper voices and pick one (`~/beepo piper-voices 3` picks number 3 straight away). |
| `~/beepo piper` | Switch to the faster Piper voice (`~/beepo piper off` goes back to Kokoro). |
| `~/beepo bible` | Build the King James Bible database. |
| `~/beepo autostart` | Start Beepo every time the Pi turns on (`~/beepo autostart off` to undo). |
| `~/beepo start` / `stop` / `log` | Control and watch the background Beepo. |
| `~/beepo check` | Check the setup. |
| `~/beepo volumes` | Show every volume level. |

Settings go in front, e.g. `PAUSE=1.8 ~/beepo`. See the top of `beepo_chat.py` for the list.
Personality: write your own in `~/beepo_persona.txt` ({child} and {age} get filled in).

## Files

- `beepo_chat.py`: wake word, listening, the brain (Ollama), the voice (Kokoro), talk-over
- `beepo_face.py`: the animated face and the screen driver (wiring is at the top of the file)
- `beepo_voicematch.py`: recognises "Hey Beepo" by its sound, from recorded examples
- `beepo_bible.py`: the King James Bible on the Pi, quoted word for word
- `beepo_test.py`: quick voice and wake word tests
- `echo-cancel-setup.sh`: PipeWire echo cancelling for talk-over
- `beepo.sh`: the `~/beepo` command
