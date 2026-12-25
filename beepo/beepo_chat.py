"""Beepo: talk with Beepo, everything on the Pi's CPU (no AI HAT needed).

    python beepo_chat.py            say "Hey Beepo", then talk. Ctrl+C to stop.
    python beepo_chat.py --type     type to Beepo instead of talking (tests the brain and voice only)

Ears:  "Hey Beepo" wake word (sherpa-onnx) -> Silero VAD -> Moonshine speech-to-text (sherpa-onnx)
Brain: any Ollama-style chat server. Today: Ollama on the CPU. With the AI HAT+ 2 later: point
       LLM_URL at hailo-ollama (same API, port 8000) and nothing else changes.
Voice: Kokoro on the CPU (or Piper, faster: TTS=piper), played with aplay. Sentences are made while
       the last one plays; a long first sentence is split at a comma; "Hmm." covers the thinking time.

Online brain: BRAIN=claude uses Claude (ANTHROPIC_API_KEY, ONLINE_MODEL, ONLINE_EFFORT); falls back to local.
Talk-over: BARGE_IN=1 (needs the echo-cancel setup), BARGE_S, BARGE_VAD.
Face: FACE=1 shows it on the 2.0" screen (beepo_face.py; set up with ~/beepo face-setup).
Wake word: WAKE_BOOST, WAKE_THRESHOLD, WAKE_STT (1 = speech-to-text backup on). Tune live with --wake-tune.
Voice speed: TTS (kokoro or piper), PIPER_VOICE, TTS_SPEED, FILLER (0 = no "Hmm."), DEBUG_TTS=1 shows timings.
Settings (environment variables): LLM_URL, LLM_MODEL, VOICE, SPEAKER, SPEAKER_CARD, VOLUME, MIC, PAUSE, VAD, STT (base or tiny), CHILD, BIRTHDAY (YYYY-MM-DD; age is worked out from it), AGE.
Personality: edit ~/beepo_persona.txt (if it exists, it replaces the built-in one).
"""
import collections
import datetime
import difflib
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import sentencepiece as spm
import sherpa_onnx
import soundfile as sf
from kokoro_onnx import Kokoro

import beepo_drive
import beepo_face
import beepo_memory
import beepo_voicematch

try:  # the King James Bible on the Pi (beepo_bible.py), if it's set up
    import beepo_bible
    BIBLE = beepo_bible.Bible() if beepo_bible.DB.exists() else None
except ImportError:
    BIBLE = None

MODELS = Path(os.environ.get("MODELS", Path.home() / "jansky-v2" / "models"))
BEEPO = MODELS / "beepo"
KWS_DIR = MODELS / "kws" / "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
STT_DIR = BEEPO / f"sherpa-onnx-moonshine-{os.environ.get('STT', 'base')}-en-int8"

LLM_URL = os.environ.get("LLM_URL", "http://localhost:11434")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemma3:1b")
EARS = os.environ.get("EARS", "moonshine")                  # moonshine (CPU) or hat (Whisper on the AI HAT+ 2)
HAT_URL = os.environ.get("HAT_URL", "http://localhost:8000")
BRAIN = os.environ.get("BRAIN", "local")                    # local (Ollama) or claude (online; needs ANTHROPIC_API_KEY)
ONLINE_MODEL = os.environ.get("ONLINE_MODEL", "claude-opus-5-5")
ONLINE_EFFORT = os.environ.get("ONLINE_EFFORT", "low")      # low = quickest answers
ONLINE_TIMEOUT = float(os.environ.get("ONLINE_TIMEOUT", "20"))
VOICE = os.environ.get("VOICE", "bm_fable")
TTS = os.environ.get("TTS", "kokoro")                       # kokoro (nicest) or piper (much faster; run ~/beepo piper once)
PIPER_VOICE = os.environ.get("PIPER_VOICE", "en_GB-alan-medium")
SPEECH_LEVEL = float(os.environ.get("SPEECH_LEVEL", "0.08"))  # loudness cap (RMS); Kokoro is ~0.075. Louder resets the speaker
TTS_SPEED = float(os.environ.get("TTS_SPEED", "1.0"))       # 1.1 = talks a bit faster, and is made a bit faster
FILLER = os.environ.get("FILLER", "1") == "1"               # say "Hmm." straight away while the brain thinks
FILLERS = ["Hmm.", "Let me think.", "Okay."]
DEBUG_TTS = os.environ.get("DEBUG_TTS", "0") == "1"
# Talk-over: Beepo keeps listening while it talks, and stops when you talk. Needs the echo-cancelled
# speaker and mic from PipeWire (see the setup file), so Beepo doesn't hear itself.
BARGE_IN = os.environ.get("BARGE_IN", "0") == "1"
BARGE_S = float(os.environ.get("BARGE_S", "0.5"))          # this much of your speech stops Beepo
BARGE_VAD = float(os.environ.get("BARGE_VAD", "0.7"))      # stricter than normal listening, to ignore echo
# Devices by card name (not number, not "default"), so nothing else on the Pi can redirect them.
SPEAKER_CARD = os.environ.get("SPEAKER_CARD", "UACDemoV10")
MIC_CARD = os.environ.get("MIC_CARD", "Device")
SPEAKER = os.environ.get("SPEAKER", "beepo_speaker" if BARGE_IN else f"plughw:CARD={SPEAKER_CARD},DEV=0")
MIC = os.environ.get("MIC", "beepo_mic" if BARGE_IN else f"plughw:CARD={MIC_CARD},DEV=0")
CHILD = os.environ.get("CHILD", "Parker")
VOLUME = int(os.environ.get("VOLUME", "90"))  # percent; some USB speakers reset themselves when set too loud

# Wake word, two ways. 1) A keyword spotter listening for these spellings. 2) A backup for voices it misses
# (kids' voices especially): any short bit of speech is turned into text and checked for "Beepo".
PHRASES = ["HEY BEEPO", "HI BEEPO", "HEY BEEP O", "HEY BEPO", "HEY BIPO", "HEY BEEPOH", "HEY BEE PO",
           "HEY BEEP POE", "HEY BEEPOE", "HAY BEEPO", "HEY BEEP OH", "HEY BEE POH", "HEY BIPPO", "HEY BEPPO",
           "HEY BEAPO", "HEY BEEBO", "HEY BEPOE", "OK BEEPO", "HELLO BEEPO"]
NAMES = ["BEEPO", "BEEPOE", "BIPPO", "BEPPO", "BEAPO"]  # no split spellings: "be polite" would wake it
WAKE_BOOST = float(os.environ.get("WAKE_BOOST", "3.0"))   # higher = easier to wake
WAKE_THRESHOLD = float(os.environ.get("WAKE_THRESHOLD", "0.05"))  # lower = easier to wake
WAKE = ((PHRASES, WAKE_BOOST, WAKE_THRESHOLD), (NAMES, WAKE_BOOST - 0.5, WAKE_THRESHOLD * 2))
WAKE_STT = os.environ.get("WAKE_STT", "1") == "1"  # the speech-to-text backup
WAKE_TEXT = re.compile(r"^\W*(?:(?:hey|hi|hay|hello|ok|okay|a|and|eh)\W+)?"
                       r"(b|p)(ee|e|i|ea|ie|y)\W?(p|b)+\W?(o|oh|oe|ow|a|er|ah)\b\W*", re.I)

# Listening. Kids pause mid-sentence, so Beepo waits this long in silence before deciding you've finished.
PAUSE_S = float(os.environ.get("PAUSE", "1.4"))
VAD_THRESHOLD = float(os.environ.get("VAD", "0.4"))  # lower hears quieter speech; higher ignores more noise
MIN_SPEECH_S = 0.3      # shorter sounds (a cough, a click) are ignored
PREROLL_S = 0.4         # audio kept from just before speech was detected, so the first word isn't clipped

RATE = 16000
FRAME = 512             # 32 ms, the VAD's window
WAIT_FOR_SPEECH_S = 6   # after "Hey Beepo", give up if nobody talks
FOLLOW_UP_S = 6         # after Beepo answers, keep listening this long without the wake word
MAX_SENTENCES = int(os.environ.get("MAX_SENTENCES", "3"))  # Beepo stops talking after this many
MAX_TURNS = 6           # remembered back-and-forths (small models get confused by long chats)

BIRTHDAY = os.environ.get("BIRTHDAY", "")  # YYYY-MM-DD in ~/.beepo.env; Beepo works out the age from it, so it grows
AGE = os.environ.get("AGE", "10")         # only used if there's no BIRTHDAY
PERSONA_FILE = Path.home() / "beepo_persona.txt"  # optional: write your own; {child}, {age}, {birthday} get filled in
PERSONA = """You are Beepo, a small robot built by {child}. {child} was born on {birthday}, so is {age} now.
You speak out loud. You hear through speech-to-text, which sometimes gets a word wrong: answer what the
question most likely meant. Answer exactly what you were asked, in the first sentence, plainly and correctly (for maths, say
the number). Add one short sentence only if it helps explain. No extra chatter, jokes, questions back, lists, emoji,
markdown or maths symbols: say "times", not a symbol. Use real facts and proper words; explain hard words briefly.
Keep it right for a {age}-year-old; for anything dangerous or upsetting, suggest a grown-up. If unsure, say so.
You can talk and listen but can't move or see yet. Quote Bible verses you are given exactly."""
if PERSONA_FILE.exists():
    PERSONA = PERSONA_FILE.read_text()


def child_age(today=None):
    today = today or datetime.date.today()
    try:
        born = datetime.date.fromisoformat(BIRTHDAY.strip())
    except ValueError:
        return AGE
    return str(today.year - born.year - ((today.month, today.day) < (born.month, born.day)))


def system_prompt():
    """The personality, with today's age. Only changes on a birthday, so Ollama's speed-up cache still works."""
    try:
        born = datetime.date.fromisoformat(BIRTHDAY.strip())
        birthday = f"{born:%B} {born.day}, {born.year}"
    except ValueError:
        birthday = "a day only grown-ups know"
    text = PERSONA.replace("{child}", CHILD).replace("{age}", child_age()).replace("{birthday}", birthday)
    if DRIVER:  # moving is done by code when asked ("go forward", "go exploring"), not by the AI
        text = text.replace("can't move or see yet", "can drive when asked, but can't see yet")
    if not BIRTHDAY:  # no birthday set: drop that part rather than say something odd
        text = text.replace(f" {CHILD} was born on {birthday}, so is {child_age()} now.", f" {CHILD} is {AGE}.")
    return text


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def cpu_temp():
    try:
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except OSError:
        return 0.0


def max_volume():
    """Speaker to VOLUME percent, every time, because something keeps turning it down."""
    def run(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    controls = re.findall(r"Simple mixer control '([^']+)'", run("amixer", "-c", SPEAKER_CARD, "scontrols"))
    for c in controls or ["PCM"]:
        run("amixer", "-q", "-c", SPEAKER_CARD, "sset", c, f"{VOLUME}%", "unmute")
    run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")


# ---------- ears ----------

class Mic:
    """16 kHz mono from arecord. Stopped while Beepo talks, so Beepo doesn't hear itself."""

    def __init__(self):
        self.p = None

    def start(self):
        if not self.p:
            self.p = subprocess.Popen(["arecord", "-q", "-D", MIC, "-f", "S16_LE", "-r", str(RATE), "-c", "1",
                                       "-t", "raw"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def stop(self):
        if self.p:
            self.p.terminate()
            self.p.wait()
            self.p = None

    def frame(self):
        raw = self.p.stdout.read(FRAME * 2)
        if len(raw) < FRAME * 2:
            raise SystemExit(f"The mic stopped. Test it with: arecord -D {MIC} -d 3 /tmp/t.wav")
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


class OpenMic:
    """Talk-over mode: the echo-cancelled mic from PipeWire, always on, read by a background thread."""

    def __init__(self):
        self.q = queue.Queue()
        self.p = subprocess.Popen(["pw-record", "--target", MIC, "--raw", "--format", "s16", "--rate", str(RATE),
                                   "--channels", "1", "-"], stdout=subprocess.PIPE)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            raw = self.p.stdout.read(FRAME * 2)
            if len(raw) < FRAME * 2:
                self.q.put(None)
                return
            self.q.put(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0)

    def frame(self, timeout=None):
        try:
            f = self.q.get(timeout=timeout)
        except queue.Empty:
            return None
        if f is None:
            raise SystemExit(f"The echo-cancelled mic '{MIC}' stopped. Check it with: wpctl status")
        return f

    def drain(self):
        while not self.q.empty():
            self.q.get_nowait()


class Ears:
    def __init__(self):
        sp = spm.SentencePieceProcessor(model_file=str(KWS_DIR / "bpe.model"))
        lines = [" ".join(sp.encode(p, out_type=str)) + f" :{b} #{t} @{p.replace(' ', '_')}"
                 for group, b, t in WAKE for p in group]
        kw = Path(tempfile.gettempdir()) / "beepo_keywords.txt"
        kw.write_text("\n".join(lines) + "\n")
        m = "epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        self.kws = sherpa_onnx.KeywordSpotter(
            tokens=str(KWS_DIR / "tokens.txt"), encoder=str(KWS_DIR / f"encoder-{m}"),
            decoder=str(KWS_DIR / f"decoder-{m}"), joiner=str(KWS_DIR / f"joiner-{m}"),
            num_threads=1, keywords_file=str(kw), provider="cpu")
        self.kws_stream = self.kws.create_stream()

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(BEEPO / "silero_vad.onnx")
        cfg.silero_vad.threshold = VAD_THRESHOLD
        cfg.silero_vad.min_silence_duration = PAUSE_S  # this much quiet ends what you're saying
        cfg.silero_vad.min_speech_duration = MIN_SPEECH_S
        cfg.silero_vad.max_speech_duration = 20
        cfg.sample_rate = RATE
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)

        bcfg = sherpa_onnx.VadModelConfig()  # a stricter detector for talk-over, so echo leftovers don't count
        bcfg.silero_vad.model = str(BEEPO / "silero_vad.onnx")
        bcfg.silero_vad.threshold = BARGE_VAD
        bcfg.silero_vad.min_silence_duration = 0.3
        bcfg.silero_vad.min_speech_duration = BARGE_S
        bcfg.sample_rate = RATE
        self.barge_vad = sherpa_onnx.VoiceActivityDetector(bcfg, buffer_size_in_seconds=30)

        icfg = sherpa_onnx.VadModelConfig()  # finds short phrases while waiting, for the wake word backup
        icfg.silero_vad.model = str(BEEPO / "silero_vad.onnx")
        icfg.silero_vad.threshold = max(VAD_THRESHOLD, 0.5)  # a bit stricter, so room noise doesn't keep it "talking"
        icfg.silero_vad.min_silence_duration = 0.4
        icfg.silero_vad.min_speech_duration = 0.25
        icfg.silero_vad.max_speech_duration = 4  # never wait longer than this before checking for the name
        icfg.sample_rate = RATE
        self.idle_vad = sherpa_onnx.VoiceActivityDetector(icfg, buffer_size_in_seconds=30)
        self.last_heard = ""
        self.voice = beepo_voicematch.VoiceMatch()  # Parker's own "Hey Beepo" examples (~/beepo wake-train)

        self.stt = sherpa_onnx.OfflineRecognizer.from_moonshine(
            preprocessor=str(STT_DIR / "preprocess.onnx"), encoder=str(STT_DIR / "encode.int8.onnx"),
            uncached_decoder=str(STT_DIR / "uncached_decode.int8.onnx"),
            cached_decoder=str(STT_DIR / "cached_decode.int8.onnx"),
            tokens=str(STT_DIR / "tokens.txt"), num_threads=2)

    def woke(self, frame, backup=WAKE_STT):
        """None if not woken. Otherwise whatever was said after "Beepo" in the same breath ("" if nothing),
        so "Beepo, what's a comet?" is answered straight away."""
        self.kws_stream.accept_waveform(RATE, frame)
        while self.kws.is_ready(self.kws_stream):
            self.kws.decode_stream(self.kws_stream)
            hit = self.kws.get_result(self.kws_stream)
            if hit:
                self.reset_wake()
                self.last_heard = f"(keyword {hit})"
                return ""
        if not backup:
            return None
        self.idle_vad.accept_waveform(frame)
        while not self.idle_vad.empty():
            audio = np.array(self.idle_vad.front.samples, dtype=np.float32)
            self.idle_vad.pop()
            text = self.transcribe(audio)
            self.last_heard = text
            if self.voice.ready:  # sounds like one of the recorded "Hey Beepo"s?
                score = self.voice.score(audio)
                self.last_heard += f"   [sounds like the recordings: {score:.2f}, wakes at {self.voice.threshold:.2f} or less]"
                if score <= self.voice.threshold:
                    self.reset_wake()
                    words = text.split()
                    return " ".join(words[2:]) if len(words) >= 5 else ""
            rest = wake_text(text, strict=self.voice.ready)
            if rest is not None:
                self.reset_wake()
                return rest
        return None

    def reset_wake(self):
        self.kws.reset_stream(self.kws_stream)
        self.idle_vad.reset()

    def barged(self, frame):
        """True once someone has talked over Beepo for BARGE_S seconds."""
        self.barge_vad.accept_waveform(frame)
        return self.barge_vad.is_speech_detected()

    def reset_barge(self):
        self.barge_vad.reset()

    def utterance(self, frames, wait_s):
        """Next thing said, as audio, or None if nobody talks within wait_s."""
        self.vad.reset()
        FACE.state("listen")
        start, talking, heard = time.time(), False, []
        for frame in frames:
            FACE.level(frame)
            heard.append(frame)
            self.vad.accept_waveform(frame)
            talking = talking or self.vad.is_speech_detected()
            if not self.vad.empty():
                seg = self.vad.front
                self.vad.pop()
                if len(seg.samples) < MIN_SPEECH_S * RATE:
                    continue
                FACE.state("think")
                allaudio = np.concatenate(heard)
                begin = max(0, seg.start - int(PREROLL_S * RATE))
                return allaudio[begin:seg.start + len(seg.samples) + int(0.2 * RATE)]
            if not talking and time.time() - start > wait_s:
                return None
        return None

    # Look-alike words speech-to-text picks for things kids ask about. Each is only fixed when the rest of the
    # question fits, so "is he a cheater?" stays as it is.
    MISHEARD = [(r"\bcheaters?\b", "cheetah", r"fast|run|speed|animal|spot|africa|cat|hunt"),
                (r"\bguitar\b", "cheetah", r"fast|run|animal|spot|hunt"),
                (r"\bdie (a )?sore\w*", "dinosaur", r""),
                (r"\bminecrafts?\b", "Minecraft", r""),
                (r"\blegos\b", "Lego", r"")]

    def fix(self, text):
        for wrong, right, context in self.MISHEARD:
            if re.search(wrong, text, re.I) and (not context or re.search(context, text, re.I)):
                text = re.sub(wrong, right, text, flags=re.I)
        return text

    def hear(self, audio):
        return self.fix(self._hear(audio))

    def _hear(self, audio):
        """Speech to text for what Parker says to Beepo: Whisper on the AI HAT if EARS=hat, else Moonshine."""
        if EARS == "hat":
            try:
                req = urllib.request.Request(HAT_URL + "/api/transcribe", np.asarray(audio, np.float32).tobytes(),
                                             {"Content-Type": "application/octet-stream"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read())["text"].strip()
            except OSError as e:
                log(f"(HAT ears didn't answer: {e}. Using Moonshine.)")
        return self.transcribe(audio)

    def transcribe(self, audio):
        s = self.stt.create_stream()
        s.accept_waveform(RATE, audio)
        self.stt.decode_stream(s)
        return s.result.text.strip()


# How speech-to-text tends to spell "Beepo", especially in a kid's voice.
SOUNDS_LIKE = {"beepo", "bipo", "bepo", "beppo", "bippo", "bebo", "beebo", "peepo", "pepo", "depot", "beep",
               "beeper", "bebop", "bee", "b", "people", "beeple", "bpo", "vipo", "deepo", "teepo",
               "bb", "beebee", "bebe", "bibi", "beeby", "bp", "pb"}


GREETINGS = ("hey", "hi", "hay", "hello", "ok", "okay", "a", "eh", "yo")
COMMON = ("people", "bee", "b", "bb", "beep", "depot", "bebop", "beeper", "baby", "bebe", "bibi")


def wake_text(text, strict=False):
    """None if this isn't someone calling Beepo. Otherwise what they said after the name ("" if nothing)."""
    words = []
    for w in re.findall(r"[a-z']+", text.lower()):
        if len(w) == 1 and words and re.fullmatch(r"[bp]+", words[-1]) and w in "bp":
            words[-1] += w  # "b b" -> "bb"
        else:
            words.append(w)
    # "Hey Beepo" can come after a word or two ("um, hey Beepo", "okay so hey Beepo")
    for i in range(min(3, len(words))):
        if words[i] in GREETINGS and i + 1 < len(words) and (i == 0 or words[i] != "a"):
            rest = _named(words[i + 1], words[i + 2:], greet=True, strict=strict)
            if rest is not None:
                return rest
    return _named(words[0], words[1:], greet=False, strict=strict) if words else None


def _named(first, after, greet, strict=False):
    if strict and first in COMMON:  # recordings of Parker exist: let them judge the sound-alikes
        return None
    named = (WAKE_TEXT.match(first) is not None or first in SOUNDS_LIKE
             or difflib.SequenceMatcher(None, first, "beepo").ratio() >= (0.6 if greet else 0.8))
    # Common words only count as the name right after "hey", or said on their own.
    if first in COMMON and not (greet or not after):
        named = False
    if not named:
        return None
    return " ".join(after) if len(after) >= 3 else ""  # a short tail is probably cut off: just listen instead


# ---------- brain ----------

class Brain:
    def __init__(self):
        self.history = []
        self.claude = None
        self.num_predict = 110

    def warm_up(self):
        """Load the model and read the system prompt now, in the background, so the first answer is quick."""
        def go():
            try:
                for _ in self.think("Hi!", remember=False, local=True):  # (the local brain is the backup)
                    pass
            except OSError as e:
                log("brain warm-up failed:", e)
        threading.Thread(target=go, daemon=True).start()

    def think(self, text, verses=None, cancel=None, remember=True, local=False):
        """Streams the reply, one sentence at a time. verses: real Bible text to answer from."""
        now = datetime.datetime.now()
        # The system prompt never changes, so Ollama can reuse its work on it (much faster). The time goes last.
        msgs = [{"role": "system", "content": system_prompt()}]
        msgs += self.history
        seen = {m["content"] for m in self.history if m["role"] == "user"}
        memories = MEMORY.recall(text, seen) if (MEMORY and remember) else ""
        if memories:
            log("(remembering:", memories.replace("\n", " | ")[:200], ")")
            msgs.append({"role": "system", "content": "Things you remember from earlier chats with " + CHILD +
                         ". Use them only if they help with this question; never list them:\n" + memories})
        if verses:
            msgs.append({"role": "system", "content":
                         "Bible verses from the King James Version, looked up just now:\n" + verses + "\n"
                         "If the question is about the Bible, answer from these verses. When you quote, quote the "
                         "words exactly and say where they're from, like John chapter 3 verse 16. Explain old "
                         "words simply. Never make up a verse. If these verses don't fit the question, ignore them."})
        note = []
        if WHEN_WORDS.search(text):  # only when it matters: small models parrot the time into every answer
            note.append(f"It is {spoken_time(now)}, {spoken_date(now)}.")
        long = bool(LONG_WORDS.search(text))
        if long:
            note.append("A longer answer is wanted this time: up to about eight sentences.")
        msgs.append({"role": "user", "content": text + (f"\n({' '.join(note)})" if note else "")})
        self.num_predict = 450 if long else 110
        max_sentences = 9 if long else MAX_SENTENCES
        if BRAIN == "claude" and not local:
            pieces = self._claude(msgs)
        else:
            pieces = self._ollama(msgs)
        spoken, buf, done, sentences = [], "", False, 0
        for piece in pieces:
            if done or (cancel is not None and cancel.is_set()):
                break
            buf += piece
            if not spoken:  # start talking at the first comma or dash, not the end of a long first sentence
                m = re.search(r"[,;:\u2014\u2013](\s|(?=\w))", buf)
                if m and len(buf[:m.start()].split()) >= 4 and not re.search(r"[.!?](\s|$)", buf[:m.start()]):
                    chunk, buf = clean(buf[:m.end()]), buf[m.end():]
                    if chunk:
                        spoken.append(chunk)
                        yield chunk
            while (m := re.search(r"[.!?](\s|$)", buf)) and len(buf[:m.end()].strip()) > 1:
                sentence, buf = clean(buf[:m.end()]), buf[m.end():]
                if sentence:
                    spoken.append(sentence)
                    yield sentence
                sentences += 1
                if sentences >= max_sentences:  # small models ramble: stop after a few sentences
                    done = True
                    break
        if not done and clean(buf):
            spoken.append(clean(buf))
            yield clean(buf)
        reply = " ".join(spoken)
        if remember and MEMORY:
            try:
                MEMORY.save_talk(text, reply.strip())
            except Exception as e:
                log("(memory save failed:", e, ")")
        if remember:
            self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply.strip()}]
        self.history = self.history[-2 * MAX_TURNS:]

    def _ollama(self, msgs):
        """The local brain: Ollama on the Pi (or the AI HAT later). Yields bits of text as they come."""
        body = {"model": LLM_MODEL, "messages": msgs, "stream": True, "keep_alive": "24h",
                "options": {"temperature": 0.7, "num_predict": self.num_predict, "num_ctx": 2048}}
        if "qwen3" in LLM_MODEL:
            body["think"] = False
        req = urllib.request.Request(LLM_URL + "/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            for line in r:
                if line.strip():
                    yield json.loads(line).get("message", {}).get("content", "")

    def _claude(self, msgs):
        """The online brain: Claude, over the internet. If it can't be reached, the local brain answers instead."""
        system = "\n\n".join(m["content"] for m in msgs if m["role"] == "system")
        chat = [m for m in msgs if m["role"] != "system"]
        got_any = False
        try:
            import anthropic
            if self.claude is None:
                self.claude = anthropic.Anthropic(timeout=ONLINE_TIMEOUT, max_retries=1)
            with self.claude.beta.messages.stream(
                    model=ONLINE_MODEL, max_tokens=2000, system=system, messages=chat,
                    output_config={"effort": ONLINE_EFFORT},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default") as stream:
                for text in stream.text_stream:
                    got_any = True
                    yield text
                if stream.get_final_message().stop_reason == "refusal" and not got_any:
                    yield "I can't help with that one. Maybe ask a grown-up."
                    got_any = True
            return
        except Exception as e:  # no internet, no key, out of credit...: never leave Parker without an answer
            if got_any:
                log("(Claude stopped part way:", e, ")")
                return
            log(f"(Claude didn't answer: {e}. Using the local brain {LLM_MODEL}.)")
        yield from self._ollama(msgs)


LATEX = {r"\times": " times ", r"\cdot": " times ", r"\div": " divided by ", r"\pm": " plus or minus ",
         r"\sqrt": " the square root of ", r"\approx": " about ", r"\neq": " is not ", r"\leq": " is at most ",
         r"\geq": " is at least ", r"\pi": " pi ", r"^2": " squared", r"^3": " cubed", "=": " equals ",
         "×": " times ", "÷": " divided by ", "√": " the square root of ", "²": " squared", "³": " cubed"}


def clean(s):
    # Drop markdown symbols but keep the words: "*two*" must stay "two" (it used to vanish).
    s = re.sub(r"<think>.*?</think>|[*#_`~]", "", s, flags=re.S)
    # Maths written for a screen ("$7 \times 7 = 49$") turned into words for speaking.
    if re.search(r"[$\\×÷√²³=]", s):
        for k, v in LATEX.items():
            s = s.replace(k, v)
        s = re.sub(r"\\[a-zA-Z]+|[${}\\]", " ", s)
    s = re.sub("[\U0001F000-\U0001FAFF☀-➿️‍]", "", s)
    return " ".join(s.split())


# ---------- quick answers from the Pi itself (no AI needed) ----------

def spoken_time(now):
    hour = now.hour % 12 or 12
    ampm = "at night" if now.hour < 5 else "in the morning" if now.hour < 12 else "in the afternoon" if now.hour < 17 else "in the evening" if now.hour < 21 else "at night"
    if now.minute == 0:
        return f"{hour} o'clock {ampm}"
    return f"{hour}:{now.minute:02d} {ampm}"


def spoken_date(now):
    day = now.day
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{now:%A}, {now:%B} {day}{suffix}, {now.year}"


OPS = {"plus": "+", "add": "+", "and": "+", "+": "+", "minus": "-", "take away": "-", "subtract": "-", "-": "-",
       "times": "*", "multiplied by": "*", "x": "*", "*": "*", "divided by": "/", "over": "/", "/": "/"}


def maths(text):
    """'what's one plus one' -> '1 plus 1 is 2.' Sums are worked out here, never guessed by the AI."""
    try:
        from beepo_bible import words_to_digits
        w = words_to_digits(text.lower())
    except ImportError:
        w = text.lower()
    if m := re.search(r"square root of (\d+(?:\.\d+)?)", w):
        n = float(m[1])
        return f"The square root of {fmt(n)} is {fmt(round(n ** 0.5, 2))}."
    if m := re.search(r"(\d+(?:\.\d+)?) (squared|cubed)", w):
        n, p = float(m[1]), 2 if m[2] == "squared" else 3
        return f"{fmt(n)} {m[2]} is {fmt(n ** p)}."
    t = text.lower().replace("+", " plus ").replace("*", " times ").replace("/", " divided by ")
    t = re.sub(r"(\d)\s*x\s*(\d)", r"\1 times \2", t)
    t = re.sub(r"(\d),(\d{3})", r"\1\2", t)
    try:
        from beepo_bible import words_to_digits
        t = words_to_digits(t)
    except ImportError:
        pass
    num = r"(\d+(?:\.\d+)?)"
    op = r"\s+(plus|minus|times|multiplied by|divided by|over|take away|-)\s+"
    m = re.search(num + f"(?:{op}{num})+", t)
    if not m or not re.search(r"\b(what|how much|whats|what's|is|equals?|calculate|tell me)\b|^\W*\d", t):
        return None
    parts = re.split(op, m[0])
    words = {"+": "plus", "-": "minus", "*": "times", "/": "divided by"}
    result, spoken = float(parts[0]), [parts[0]]
    for o, n in zip(parts[1::2], parts[2::2]):
        o, n = OPS[o], float(n)
        if o == "/" and n == 0:
            return "Dividing by zero doesn't work. You can't split something into zero groups!"
        result = {"+": result + n, "-": result - n, "*": result * n, "/": result / (n or 1)}[o]
        spoken += [words[o], fmt(n)]
    return f"{' '.join(spoken)} is {fmt(result)}."


def fmt(x):
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}".rstrip("0").rstrip(".")


WHEN_WORDS = re.compile(r"\b(time|today|tonight|tomorrow|yesterday|date|day|days|week|weekend|month|year|"
                        r"morning|afternoon|evening|night|christmas|birthday|holiday|season|old|age)\b", re.I)
LONG_WORDS = re.compile(r"\b(story|stories|longer|long one|more detail|tell me more|explain more|poem|song|"
                        r"in detail|keep going|go on)\b", re.I)


def easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l) // 433
    month = (h + l - 7 * m + 90) // 25
    return datetime.date(year, month, (h + l - 7 * m + 33 * month + 19) % 32)


def special_day(name, year):
    if name == "christmas":
        return datetime.date(year, 12, 25)
    if name in ("new year", "new years", "new year's"):
        return datetime.date(year, 1, 1)
    if name == "halloween":
        return datetime.date(year, 10, 31)
    if name in ("valentine's", "valentines", "valentine's day", "valentines day"):
        return datetime.date(year, 2, 14)
    if name == "easter":
        return easter(year)
    if name == "thanksgiving":  # fourth Thursday in November (US)
        first = datetime.date(year, 11, 1)
        return first + datetime.timedelta(days=(3 - first.weekday()) % 7 + 21)
    if name in ("my birthday", "birthday", "parker's birthday"):
        try:
            born = datetime.date.fromisoformat(BIRTHDAY.strip())
            return datetime.date(year, born.month, born.day)
        except ValueError:
            return None
    return None


def days_until(t):
    m = re.search(r"\b(?:how (?:many|long)(?: days| sleeps| weeks)?|when) (?:is it |are there |till |until |to |is )?"
                  r"(?:until |till |to |before )?(christmas|new years?|new year's|halloween|valentine'?s(?: day)?|"
                  r"easter|thanksgiving|my birthday|parker's birthday|birthday)", t)
    if not m:
        return None
    today = datetime.date.today()
    day = special_day(m.group(1), today.year)
    if day is None:
        return None
    if day < today:
        day = special_day(m.group(1), today.year + 1)
    n = (day - today).days
    name = m.group(1).replace("my birthday", "your birthday").replace("parker's birthday", f"{CHILD}'s birthday")
    name = name[0].upper() + name[1:] if not name.startswith("your") else name
    if n == 0:
        return f"It's {name} today!"
    if n == 1:
        return f"{name} is tomorrow! Just one more sleep."
    return f"{n} days until {name}! That's {n} more sleeps."


def quick_answer(text):
    t = text.lower()
    sums = maths(text)
    if sums:
        return sums
    now = datetime.datetime.now()
    until = days_until(t)
    if until:
        return until
    if re.search(r"\bwhat('?s| is) the time\b|\bwhat time\b|\btime is it\b", t):
        return f"It's {spoken_time(now)}."
    if re.search(r"\bwhat('?s| is) (the |today'?s )?date\b|\bwhat day\b|\bwhich day\b|\bday is (it|today)\b", t):
        return f"Today is {spoken_date(now)}."
    if re.search(r"\bwhat (month|year)\b", t):
        return f"It's {now:%B} {now.year}."
    return None


# ---------- voice ----------

def first_bit(text):
    """Split a long first sentence at a comma, so Beepo can start talking sooner."""
    if len(text) < 60:
        return [text]
    m = re.search(r"[,;:]\s", text[15:55])
    if not m:
        return [text]
    cut = 15 + m.end()
    return [text[:cut].strip(), text[cut:].strip()]


class Voice:
    """Three jobs run at once: the brain writes sentences, this turns them into sound, and a player plays them.
    So the next sentence is being made while the last one is still playing."""

    def __init__(self):
        self.engine = TTS
        if TTS == "piper":
            self._load_piper()
        if self.engine == "kokoro":
            self.k = Kokoro(str(MODELS / "kokoro-v1.0.int8.onnx"), str(MODELS / "voices-v1.0.bin"))
        self.texts = queue.Queue()  # sentences waiting to be turned into sound
        self.q = queue.Queue()      # sound waiting to be played
        self.gen, self.proc = 0, None  # gen goes up on stop(), so queued sentences are dropped
        self.cache = {}
        self.starts = collections.deque(maxlen=50)  # when each bit of speech began playing
        self.rate = 24000
        self.fillers = [self.synth(f) for f in FILLERS] if FILLER else []
        threading.Thread(target=self._synth_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    def _load_piper(self):
        try:
            try:
                from piper_tts import PiperVoice, SynthesisConfig
            except ImportError:
                from piper import PiperVoice, SynthesisConfig
            path = BEEPO / "piper" / f"{PIPER_VOICE}.onnx"
            self.piper = PiperVoice.load(str(path))
            self.piper_cfg = SynthesisConfig(length_scale=1.0 / TTS_SPEED)
        except Exception as e:  # missing package or voice: fall back to Kokoro, never go silent
            log(f"(Piper voice not ready: {e}. Using Kokoro. Run: ~/beepo piper)")
            self.engine = "kokoro"

    def synth(self, text):
        if text in self.cache:
            return self.cache[text]
        if self.engine == "piper":
            chunks = list(self.piper.synthesize(text, syn_config=self.piper_cfg))
            if not chunks:
                return np.zeros(1, dtype=np.float32), 22050
            a, r = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32), chunks[0].sample_rate
            if r != 24000:  # same rate as Kokoro, so the speaker sees one format
                a = np.interp(np.arange(int(len(a) * 24000 / r)) * r / 24000, np.arange(len(a)), a).astype(np.float32)
            out = a, 24000
        else:
            out = self.k.create(text, voice=VOICE, speed=TTS_SPEED, lang="en-gb" if VOICE.startswith("b") else "en-us")
        if len(text) <= 80:  # short things Beepo says again and again
            if len(self.cache) > 300:
                self.cache.clear()
            self.cache[text] = out
        return out

    def say(self, text, quick_start=False):
        """Queue a sentence. It's turned into sound and played in the background."""
        if text:
            for part in (first_bit(text) if quick_start else [text]):
                self.texts.put((self.gen, part))

    def filler(self):
        """A quick "Hmm." while the brain thinks, so there's no silent wait."""
        if self.fillers and not self.busy():
            self.q.put(self.fillers[int(time.time() * 1000) % len(self.fillers)])

    def tone(self, rising=True):
        rate = self.rate
        t = np.arange(int(0.08 * rate)) / rate
        notes = (660, 990) if rising else (660, 440)
        self.q.put((np.concatenate([0.3 * np.sin(2 * np.pi * f * t) * np.hanning(len(t)) for f in notes]), rate))

    def wait(self):
        self.texts.join()
        self.q.join()

    def busy(self):
        return self.texts.unfinished_tasks > 0 or self.q.unfinished_tasks > 0

    def stop(self):
        """Stop talking now: drop what's queued and cut the sentence that's playing."""
        self.gen += 1
        for q in (self.texts, self.q):
            while True:
                try:
                    q.get_nowait()
                    q.task_done()
                except queue.Empty:
                    break
        p = self.proc
        if p and p.poll() is None:
            p.terminate()

    def _synth_loop(self):
        while True:
            gen, text = self.texts.get()
            try:
                if gen == self.gen:
                    t0 = time.time()
                    audio, rate = self.synth(text)
                    if DEBUG_TTS:
                        log(f"  (voice: {time.time() - t0:.2f} s to make {len(audio) / rate:.1f} s of speech)")
                    if gen == self.gen:
                        self.q.put((audio, rate))  # before task_done, so busy() never blinks off between them
            except Exception as e:
                log("voice error:", e)
            self.texts.task_done()

    def _play_loop(self):
        while True:
            audio, rate = self.q.get()
            parts, n = [audio], 1
            while True:  # anything else already made? play it in the same go, without a gap
                try:
                    a2, r2 = self.q.get_nowait()
                except queue.Empty:
                    break
                n += 1
                if r2 != rate:
                    a2 = np.interp(np.arange(int(len(a2) * rate / r2)) * r2 / rate, np.arange(len(a2)), a2)
                parts += [np.zeros(int(0.12 * rate), dtype=np.float32), a2.astype(np.float32)]
            gen = self.gen
            speech = np.concatenate(parts)
            if len(speech):  # too loud makes the little USB speaker drop off USB ("No such device")
                peak = float(np.max(np.abs(speech))) or 1.0
                rms = float(np.sqrt(np.mean(speech ** 2))) or 1.0
                speech = speech * min(1.0, SPEECH_LEVEL / rms, 0.9 / peak)
            parts = [speech]
            pad_s = 0.25  # small USB speakers clip the edges
            pad = np.zeros(int(pad_s * rate), dtype=np.float32)
            with tempfile.NamedTemporaryFile(suffix=".wav") as f:
                sf.write(f.name, np.concatenate([pad, *parts, pad]), rate, subtype="PCM_16")
                cmd = (["pw-play", "--target", SPEAKER, f.name] if BARGE_IN
                       else ["aplay", "-q", "-D", SPEAKER, f.name])
                if gen == self.gen:
                    self.proc = subprocess.Popen(cmd)
                    self.starts.append(time.time())
                    FACE.talk(speech, rate, pad_s)
                    try:
                        self.proc.wait(timeout=120)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                    FACE.quiet()
            for _ in range(n):
                self.q.task_done()


# ---------- main ----------

MEMORY = None  # long-term memory (beepo_memory.Memory), unless MEMORY=0
FACE = beepo_face.NoFace()  # the screen (beepo_face.Face), if FACE=1
DRIVER = None  # the treads (beepo_drive.Driver), if DRIVE=1 and the motor board answers

def answer(brain, voice, text, cancel=None, wait=True):
    max_volume()
    t0, first = time.time(), None
    moved = DRIVER.command(text) if DRIVER else None
    if moved:  # "go forward", "turn left", "go exploring", "stop": done by code, straight away
        log("Beepo:", moved)
        voice.say(moved)
        if wait:
            voice.wait()
        return
    remembered = MEMORY.command(text) if MEMORY else None
    if remembered:  # "remember that...", "what do you remember about me?", "what did we talk about yesterday?"
        log("Beepo:", remembered)
        voice.say(remembered)
        if wait:
            voice.wait()
        return
    if MEMORY:
        fact, _ = MEMORY.notice(text)  # "my favourite animal is the cheetah": saved quietly, then answered as usual
        if fact:
            log("(remembered:", fact, ")")
    quick = quick_answer(text)
    if quick:  # time and date come from the Pi's clock, never from the AI's guess
        log("Beepo:", quick)
        voice.say(quick)
        if wait:
            voice.wait()
        return
    found = BIBLE.handle(text) if BIBLE else None
    if found and found[0] == "read":  # "read John 3:16": straight from the Bible, word for word
        for sentence in found[1]:
            if cancel is not None and cancel.is_set():
                return
            log("Beepo:", sentence)
            voice.say(sentence)
        if wait:
            voice.wait()
        return
    verses = found[1] if found else None
    if verses:
        log("(Bible:", verses.replace("\n", " | ")[:200], ")")
    voice.filler()
    try:
        for sentence in brain.think(text, verses, cancel):
            if cancel is not None and cancel.is_set():
                return
            log("Beepo:", sentence)
            voice.say(sentence, quick_start=first is None)
            if first is None:
                first = time.time() - t0
    except OSError as e:  # includes HTTP errors and timeouts
        detail = ""
        if hasattr(e, "read"):
            try:
                detail = e.read().decode(errors="replace")[:300]
            except OSError:
                pass
        log(f"brain error with {LLM_MODEL}:", e, detail)
        if "not found" in detail:
            log(f"  -> the model isn't downloaded. Run: ollama pull {LLM_MODEL}")
        elif "newer version" in detail or "412" in str(e):
            log("  -> Ollama is too old for this model. Run: curl -fsSL https://ollama.com/install.sh | sh")
        elif "timed out" in str(e):
            log("  -> the model is too slow on this Pi. Try a smaller one in ~/.beepo.env")
        FACE.state("oops")
        voice.say("Oops, my brain isn't working right now. Ask a grown-up to check on me.")
    if wait:
        voice.wait()
    spoke = next((t - t0 for t in voice.starts if t >= t0 + 0.05 and t - t0 >= (first or 0)), None)
    log(f"(brain's first sentence after {first or 0:.1f} s"
        + (f", Beepo started saying it after {spoke:.1f} s" if spoke and wait else "")
        + f", CPU {cpu_temp():.0f} C)")
    if cpu_temp() > 80:
        log("WARNING: the Pi is hot. It will slow down. An Active Cooler fixes this.")


def typed(brain, voice):
    while True:
        try:
            text = input("you> ").strip()
        except EOFError:
            return
        if text:
            FACE.state("think")
            answer(brain, voice, text)
            FACE.state("idle")


def talk_over(ears, brain, voice):
    """The conversation loop with talk-over: the mic never turns off, and talking over Beepo stops it."""
    mic = OpenMic()

    def frames(first=()):
        yield from first
        while True:
            yield mic.frame()

    FACE.state("happy")
    voice.say(f"Hi {CHILD}! I'm Beepo. Say hey Beepo to talk to me. You can talk over me any time.")
    voice.wait()
    mic.drain()
    FACE.state("idle")
    log('Ready (talk-over on). Say "Hey Beepo".')
    while True:
        said = ears.woke(mic.frame())
        if said is None:
            continue
        log("(woke up)", said)
        FACE.state("think" if said else "listen")
        if DRIVER and DRIVER.moving():  # "Hey Beepo" always stops the treads first
            DRIVER.stop()
            log("(stopped driving)")
        if not said:
            voice.tone(True)
            voice.wait()
            mic.drain()
        wait_s, lead_in = WAIT_FOR_SPEECH_S, []
        while True:
            if said:
                text, said = said, None
            else:
                audio = ears.utterance(frames(lead_in), wait_s)
                if audio is None:
                    voice.tone(False)
                    voice.wait()
                    break
                text = ears.hear(audio)
            log(f"{CHILD}:", text or "(couldn't make it out)")
            if re.search(r"\b(bye|goodbye|good night|that's all)\b", text or "", re.I):
                FACE.state("happy")
                voice.say(f"Okay! Bye {CHILD}!")
                voice.wait()
                break
            if re.fullmatch(r"\W*(okay |ok )?(stop|be quiet|quiet|shush|shh+|hush)\W*", text or "", re.I):
                if DRIVER:
                    DRIVER.stop()
                wait_s, lead_in = FOLLOW_UP_S, []  # "stop" just stops Beepo; it's not a question
                continue
            cancel = threading.Event()
            if text:
                worker = threading.Thread(target=answer, args=(brain, voice, text, cancel, False), daemon=True)
            else:
                worker = threading.Thread(target=voice.say, args=("Sorry, I didn't catch that. Say it again?",),
                                          daemon=True)
            worker.start()
            ears.reset_barge()
            ears.reset_wake()
            recent = collections.deque(maxlen=int(1.5 * RATE / FRAME))  # what was said as the talk-over began
            interrupted = False
            while worker.is_alive() or voice.busy():
                f = mic.frame(timeout=0.1)
                if f is None:
                    continue
                recent.append(f)
                if ears.barged(f) or ears.woke(f, backup=False) is not None:
                    cancel.set()
                    voice.stop()
                    interrupted = True
                    log("(interrupted)")
                    break
            if interrupted:
                worker.join(timeout=5)
                wait_s, lead_in = WAIT_FOR_SPEECH_S, list(recent)
            else:
                wait_s, lead_in = FOLLOW_UP_S, []
        ears.reset_wake()
        FACE.state("idle")
        log('Ready (talk-over on). Say "Hey Beepo".')


def wake_train(count=6):
    """Record someone saying "Hey Beepo" a few times, so Beepo knows how they say it."""
    ears, mic = Ears(), Mic()
    folder = beepo_voicematch.SAMPLES
    old = list(folder.glob("*.wav"))
    if old and "--add" not in sys.argv:
        for f in old:
            f.unlink()
        print(f"(cleared {len(old)} old recordings; use --add to keep them)")
    print(f'Recording {count} examples of "Hey Beepo". Say it the normal way, one at a time.')
    print("Sit where you usually talk to Beepo. Ctrl+C to stop.\n")
    mic.start()
    done = len(list(folder.glob("*.wav")))
    while done < count + (len(old) if "--add" in sys.argv else 0):
        print(f"  {done + 1}: say \"Hey Beepo\" now...", end=" ", flush=True)
        ears.reset_wake()
        while True:
            ears.idle_vad.accept_waveform(mic.frame())
            if not ears.idle_vad.empty():
                audio = np.array(ears.idle_vad.front.samples, dtype=np.float32)
                ears.idle_vad.pop()
                break
        secs = len(audio) / RATE
        if not 0.4 <= secs <= 3.0:
            print(f"that was {secs:.1f} s, which doesn't sound like \"Hey Beepo\". Again.")
            continue
        beepo_voicematch.write_wav(folder / f"sample_{int(time.time() * 1000)}.wav", audio)
        done += 1
        print(f"got it ({secs:.1f} s, heard as {ears.transcribe(audio)!r})")
        time.sleep(0.5)
    mic.stop()
    match = beepo_voicematch.VoiceMatch()
    nearest = match.calibrate()
    print(f"\nDone. The examples are {min(nearest):.2f} to {max(nearest):.2f} apart; Beepo wakes at "
          f"{match.threshold:.2f} or less.")
    print("Now try it:  ~/beepo wake-tune")


def wake_tune():
    """Live view for tuning the wake word: mic level, and what Beepo hears. Nothing is spoken."""
    ears, mic = Ears(), Mic()
    card = MIC_CARD
    out = subprocess.run(["amixer", "-c", card], capture_output=True, text=True).stdout
    levels = re.findall(r"Simple mixer control '([^']+)'.*?Capture.*?\[(\d+%)\]", out, re.S)
    print(f"Mic card '{card}' capture level: " + (", ".join(f"{c} {v}" for c, v in levels) or "unknown"))
    print(f"(change it with: amixer -c {card} sset Mic 80%)")
    print('Now call Beepo by name, then wait a second. Ctrl+C to stop.')
    print("The level line updates in place. 'SPEECH' shows while Beepo thinks someone is talking;")
    print("after you stop, it writes down what it heard.\n")
    mic.start()
    peak, n, talking, t0 = 0.0, 0, False, time.time()
    while True:
        f = mic.frame()
        peak, n = max(peak, float(np.abs(f).max())), n + 1
        said = ears.woke(f)
        now_talking = ears.idle_vad.is_speech_detected()
        if now_talking and not talking:
            t0 = time.time()
        talking = now_talking
        if n % 15 == 0:  # about twice a second
            db = 20 * np.log10(max(peak, 1e-5))
            bar = "#" * int(max(0, db + 60) / 2)
            state = f"SPEECH {time.time() - t0:3.0f}s" if talking else "quiet     "
            print(f"\r  level {db:6.1f} dB |{bar:<30}| {state}", end="", flush=True)
            peak = 0.0
        if ears.last_heard:
            woke = said is not None
            print(f"\n  heard: {ears.last_heard!r}  ->  {'WAKES BEEPO' if woke else 'no wake'}", flush=True)
            ears.last_heard = ""


def main():
    if "--wake-train" in sys.argv:
        return wake_train()
    if "--wake-tune" in sys.argv:
        return wake_tune()
    local = f"{os.environ.get('HAT_BRAIN', 'qwen3')} on the AI HAT" if LLM_URL.rstrip("/").endswith(":8000") else LLM_MODEL
    log(f"Loading (brain {ONLINE_MODEL + ' online, backup ' if BRAIN == 'claude' else ''}{local} at {LLM_URL}, ears {EARS}, voice {PIPER_VOICE if TTS == 'piper' else VOICE})...")
    max_volume()
    global DRIVER, MEMORY, FACE
    FACE = beepo_face.connect()  # asleep until Beepo has finished loading
    if os.environ.get("MEMORY", "1") == "1":
        try:
            MEMORY = beepo_memory.Memory()
        except Exception as e:
            log("(memory not available:", e, ")")
    DRIVER = beepo_drive.connect()
    if DRIVER:
        log("Treads ready.")
    voice, brain = Voice(), Brain()
    brain.warm_up()
    if "--type" in sys.argv:
        FACE.state("idle")
        return typed(brain, voice)
    ears = Ears()
    if BARGE_IN:
        return talk_over(ears, brain, voice)
    mic = Mic()

    def frames():
        while True:
            yield mic.frame()

    FACE.state("happy")
    voice.say(f"Hi {CHILD}! I'm Beepo. Say hey Beepo to talk to me.")
    voice.wait()
    mic.start()
    FACE.state("idle")
    log('Ready. Say "Hey Beepo".')
    while True:
        said = ears.woke(mic.frame())
        if said is None:
            continue
        log("(woke up)", said)
        FACE.state("think" if said else "listen")
        if DRIVER and DRIVER.moving():  # "Hey Beepo" always stops the treads first
            DRIVER.stop()
            log("(stopped driving)")
        mic.stop()
        if not said:
            voice.tone(True)
            voice.wait()
        wait_s = WAIT_FOR_SPEECH_S
        while True:  # a conversation: keep going until nobody talks for a while
            if said:
                text, said = said, None
            else:
                mic.start()
                audio = ears.utterance(frames(), wait_s)
                mic.stop()
                if audio is None:
                    voice.tone(False)
                    voice.wait()
                    break
                text = ears.hear(audio)
            log(f"{CHILD}:", text or "(couldn't make it out)")
            if not text:
                voice.say("Sorry, I didn't catch that. Can you say it again?")
                voice.wait()
            elif DRIVER and DRIVER.command(text) == "Stopped.":
                voice.say("Stopped.")
                voice.wait()
            elif re.search(r"\b(bye|goodbye|good night|that's all|stop)\b", text, re.I):
                FACE.state("happy")
                voice.say(f"Okay! Bye {CHILD}!")
                voice.wait()
                break
            else:
                answer(brain, voice, text)
            wait_s = FOLLOW_UP_S
        ears.reset_wake()
        mic.start()
        FACE.state("idle")
        log('Ready. Say "Hey Beepo".')


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
