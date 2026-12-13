"""Time how fast each voice engine makes speech on this Pi, and play a sample of each.

    ~/beepo voice-speed

"0.3x" means 1 second of speech takes 0.3 seconds to make. Lower is faster.
"""
import os
import subprocess
import tempfile
import time

import numpy as np
import soundfile as sf

import beepo_chat as bc

LINES = ["Ooh, good question!",
         "The square root of forty nine is seven, because seven times seven is forty nine.",
         "Volcanoes erupt when hot melted rock, called magma, pushes up through cracks in the ground."]


def play(audio, rate):
    pad = np.zeros(int(0.25 * rate), dtype=np.float32)
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        sf.write(f.name, np.concatenate([pad, audio, pad]), rate, subtype="PCM_16")
        subprocess.run(["aplay", "-q", "-D", bc.SPEAKER, f.name])


def test(engine):
    bc.TTS, bc.FILLER = engine, False
    v = bc.Voice()
    if v.engine != engine:
        print(f"{engine}: not installed (run ~/beepo piper to add it)\n")
        return
    name = bc.PIPER_VOICE if engine == "piper" else bc.VOICE
    v.synth("Warm up.")
    print(f"{engine} ({name}):")
    for line in LINES:
        t0 = time.time()
        audio, rate = v.synth(line + " ")  # the space stops the cache from cheating
        took, length = time.time() - t0, len(audio) / rate
        print(f"  {took:4.2f} s to make {length:4.1f} s of speech ({took / length:.2f}x)  {line[:45]}")
    play(*v.synth(f"This is how I sound with {engine}. " + LINES[1]))
    print()


if __name__ == "__main__":
    bc.max_volume()
    for engine in ("kokoro", "piper"):
        test(engine)
    print("Pick Piper with:  ~/beepo piper      Back to Kokoro:  ~/beepo piper off")
