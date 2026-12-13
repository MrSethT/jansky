amixer -q -c UACDemoV10 sset PCM 90% unmute; ~/jansky-v2/venv/bin/python - <<'PYEOF'
import subprocess, tempfile, time
from pathlib import Path
import numpy as np, soundfile as sf
from kokoro_onnx import Kokoro
m = Path.home() / "jansky-v2" / "models"
k = Kokoro(str(m / "kokoro-v1.0.int8.onnx"), str(m / "voices-v1.0.bin"))
voices = ["am_adam", "am_michael", "am_eric", "am_liam", "am_onyx", "am_echo", "am_fenrir", "am_santa",
          "af_heart", "af_bella", "af_nova", "af_sarah", "af_sky", "af_jessica", "af_river",
          "bm_george", "bm_fable", "bm_lewis", "bm_daniel", "bf_emma", "bf_isabella"]
for i, v in enumerate(voices, 1):
    if v not in k.get_voices():
        continue
    print(f"{i:2}. {v}", flush=True)
    lang = "en-gb" if v.startswith("b") else "en-us"
    a, r = k.create(f"Number {i}. Hi Parker, I'm Beepo! Want to hear something cool? An octopus has three hearts.", voice=v, lang=lang)
    pad = np.zeros(int(0.25 * r), dtype=np.float32)
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        sf.write(f.name, np.concatenate([pad, a, pad]), r, subtype="PCM_16")
        subprocess.run(["aplay", "-q", "-D", "plughw:CARD=UACDemoV10,DEV=0", f.name])
    time.sleep(0.5)
PYEOF
