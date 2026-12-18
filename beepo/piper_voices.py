"""Hear Piper voices and pick one for Beepo.

    ~/beepo piper-voices          download (first time only) and play each voice, then pick one
    ~/beepo piper-voices 3        switch straight to voice 3 from the list

Each voice is a 60-120 MB download, kept in ~/jansky-v2/models/beepo/piper.
"""
import subprocess
import sys

import beepo_chat as bc
import beepo_drive  # for set_env

VOICES = [  # (name, what it sounds like)
    ("en_GB-alan-medium", "British man (the one you have now)"),
    ("en_GB-northern_english_male-medium", "Northern English man"),
    ("en_GB-cori-high", "British woman, clear"),
    ("en_GB-jenny_dioco-medium", "British woman, warm"),
    ("en_GB-alba-medium", "Scottish woman"),
    ("en_US-ryan-high", "American man, clear"),
    ("en_US-joe-medium", "American man, friendly"),
    ("en_US-lessac-high", "American woman, clear"),
    ("en_US-amy-medium", "American woman"),
    ("en_US-kusal-medium", "American man, light"),
]
LINE = "Hi {child}! I'm Beepo. Do you want to hear a fun fact? A cheetah can run seventy miles per hour."


def have(name):
    return (bc.BEEPO / "piper" / f"{name}.onnx").exists()


def download(name):
    if have(name):
        return True
    print(f"   downloading {name}...")
    (bc.BEEPO / "piper").mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, "-m", "piper.download_voices", name], cwd=bc.BEEPO / "piper",
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0 and have(name)


def play(name):
    bc.TTS, bc.PIPER_VOICE, bc.FILLER = "piper", name, False
    v = bc.Voice()
    if v.engine != "piper":
        print("   (couldn't load it)")
        return
    v.say(LINE.format(child=bc.CHILD))
    v.wait()


def pick(n):
    name = VOICES[n - 1][0]
    if not download(name):
        print(f"Couldn't download {name}. Check the internet and try again.")
        return
    beepo_drive.set_env({"TTS": "piper", "PIPER_VOICE": name})
    print(f"\nBeepo's voice is now {name} ({VOICES[n - 1][1]}). Beepo uses it next time it starts (the background Beepo restarts by itself after this).")


def main():
    if len(sys.argv) > 1 and sys.argv[1].isdigit() and 1 <= int(sys.argv[1]) <= len(VOICES):
        return pick(int(sys.argv[1]))
    bc.max_volume()
    for i, (name, what) in enumerate(VOICES, 1):
        print(f"{i:2}. {what:38} {name}")
        if download(name):
            play(name)
        else:
            print("   (couldn't download this one, skipping)")
    while True:
        a = input(f"\nWhich number do you want (1-{len(VOICES)}), r to hear one again, or Enter to keep the current one? ").strip().lower()
        if not a:
            print("No change.")
            return
        if a.startswith("r"):
            n = input("   Hear which number? ").strip()
            if n.isdigit() and 1 <= int(n) <= len(VOICES):
                play(VOICES[int(n) - 1][0])
            continue
        if a.isdigit() and 1 <= int(a) <= len(VOICES):
            return pick(int(a))


if __name__ == "__main__":
    main()
