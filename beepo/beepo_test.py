"""Beepo CPU test: Beepo's voice and the "Hey Beepo" wake word, no AI HAT needed.

    python beepo_test.py voices         list the voices
    python beepo_test.py say [voice]    Beepo says hello (default voice am_puck)
    python beepo_test.py selftest       Beepo says "Hey Beepo" into the wake word detector (no mic)
    python beepo_test.py listen         say "Hey Beepo" into the mic; Beepo answers

Pick devices with SPEAKER=... and MIC=... (ALSA names, e.g. plughw:CARD=UACDemoV10,DEV=0). Default: the speaker and mic by card name.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import sentencepiece as spm
import sherpa_onnx
import soundfile as sf
from kokoro_onnx import Kokoro
from scipy.signal import resample_poly

MODELS = Path(os.environ.get("MODELS", Path.home() / "jansky-v2" / "models"))
KWS_DIR = MODELS / "kws" / "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
VOICE = os.environ.get("VOICE", "bm_fable")
# Sound goes through aplay/arecord, straight to the speaker and mic by card name.
SPEAKER = os.environ.get("SPEAKER", "plughw:CARD=UACDemoV10,DEV=0")
MIC = os.environ.get("MIC", "plughw:CARD=Device,DEV=0")
# Spellings of "Hey Beepo" the detector listens for. Not the bare name: "beepo" is too common a word.
PHRASES = ["HEY BEEPO", "HI BEEPO", "HEY BEEP O", "HEY BEPO", "HEY BIPO", "HEY BEEPOH", "HEY BEE PO", "HEY BEEP POE", "HEY BEEPOE", "HAY BEEPO"]
BOOST, THRESHOLD = 2.0, 0.1
NAMES = ["BEEPO", "BEEP O", "BEE PO", "BEEPOE"]  # the bare name: stricter, so it wakes less by accident
NAME_BOOST, NAME_THRESHOLD = 1.5, 0.25


def tts():
    return Kokoro(str(MODELS / "kokoro-v1.0.int8.onnx"), str(MODELS / "voices-v1.0.bin"))


def say(k, text, voice=VOICE):
    audio, rate = k.create(text, voice=voice, speed=1.0, lang="en-gb" if voice.startswith("b") else "en-us")
    # Quiet padding: small USB speakers clip the first and last moments of a sound.
    pad = np.zeros(int(0.3 * rate), dtype=np.float32)
    audio = np.concatenate([pad, audio, pad])
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        sf.write(f.name, audio, rate, subtype="PCM_16")
        subprocess.run(["aplay", "-q", "-D", SPEAKER, f.name], check=True, timeout=60)


def spotter():
    sp = spm.SentencePieceProcessor(model_file=str(KWS_DIR / "bpe.model"))
    lines = [" ".join(sp.encode(p, out_type=str)) + f" :{b} #{t} @{p.replace(' ', '_')}"
             for group, b, t in ((PHRASES, BOOST, THRESHOLD), (NAMES, NAME_BOOST, NAME_THRESHOLD)) for p in group]
    kw = Path("/tmp/beepo_keywords.txt")
    kw.write_text("\n".join(lines) + "\n")
    m = "epoch-12-avg-2-chunk-16-left-64.int8.onnx"
    return sherpa_onnx.KeywordSpotter(
        tokens=str(KWS_DIR / "tokens.txt"), encoder=str(KWS_DIR / f"encoder-{m}"),
        decoder=str(KWS_DIR / f"decoder-{m}"), joiner=str(KWS_DIR / f"joiner-{m}"),
        num_threads=1, keywords_file=str(kw), provider="cpu")


def detect(kws, stream, frame16k):
    stream.accept_waveform(16000, frame16k)
    while kws.is_ready(stream):
        kws.decode_stream(stream)
        hit = kws.get_result(stream)
        if hit:
            kws.reset_stream(stream)
            return hit
    return None


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "say"
    if cmd == "voices":
        print(" ".join(sorted(tts().get_voices())))
    elif cmd == "say":
        voice = sys.argv[2] if len(sys.argv) > 2 else VOICE
        say(tts(), "Hi Parker! I'm Beepo. Say hey Beepo and I'll answer.", voice)
    elif cmd == "selftest":
        text = sys.argv[2] if len(sys.argv) > 2 else "Hey Beepo, what's up?"
        audio, rate = tts().create(text, voice=os.environ.get("VOICE", "am_adam"), lang="en-us")
        a16 = resample_poly(audio, 16000, rate).astype(np.float32)
        a16 = np.concatenate([np.zeros(8000, np.float32), a16, np.zeros(16000, np.float32)])
        kws = spotter(); st = kws.create_stream()
        hits = [h for i in range(0, len(a16), 1280) if (h := detect(kws, st, a16[i:i + 1280]))]
        print("wake word heard:", hits or "nothing")
    elif cmd == "listen":
        k, kws = tts(), spotter()
        st = kws.create_stream()
        print(f"Listening on '{MIC}'. Say 'Hey Beepo' (Ctrl+C to stop).")
        rec = ["arecord", "-q", "-D", MIC, "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"]
        while True:
            p = subprocess.Popen(rec, stdout=subprocess.PIPE)
            heard = False
            while not heard:
                raw = p.stdout.read(3200)  # 0.1 s
                if not raw:
                    raise SystemExit(f"The mic stopped. Check it with: arecord -D {MIC} -d 3 /tmp/t.wav")
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                heard = detect(kws, st, pcm)
            p.terminate(); p.wait()
            print("Heard 'Hey Beepo'!")
            say(k, "Yes? I'm listening!")
            kws.reset_stream(st)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
