"""Beepo's AI HAT+ 2 server: Qwen3 (brain) and Whisper (ears) on the Hailo-10H, in their own process.

    ~/beepo hat-test     load both on the HAT and ask one question (stop Beepo first)
    ~/beepo hat-on       run this server in the background at boot, and point Beepo at it
    ~/beepo hat-off      back to the CPU brain and Moonshine ears

It speaks the same /api/chat as Ollama (streamed, one JSON line per piece), so Beepo's brain code doesn't
change: LLM_URL=http://localhost:8000. It also has POST /api/transcribe: 16 kHz float32 audio in,
{"text": ...} out.

Why a separate process: HailoRT holds Python's GIL while it waits for each token, which starves the voice
and the mic if they share a process (found in jansky/hat.py).

The HAT keeps the conversation in its own memory. While the personality (system prompt) stays the same,
only the newest message is sent to it, so answers start quickly. It starts over when the personality
changes or the memory gets near full.
"""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os

MODELS = Path(os.environ.get("MODELS", Path.home() / "jansky-v2" / "models"))
HAT_BRAINS = {"qwen3": "Qwen3-1.7B-Instruct", "llama": "Llama3.2-1B-Instruct", "qwen2.5": "Qwen2.5-1.5B-Instruct",
              "gemma": "Gemma4-E2B-Instruct"}
HAT_BRAIN = os.environ.get("HAT_BRAIN", "qwen3")    # pick with:  ~/beepo brain llama | qwen3 | qwen2.5
LLM_NAME = HAT_BRAINS.get(HAT_BRAIN, HAT_BRAIN)
HEF_DIR = Path(os.environ.get("HEF_DIR") or MODELS)  # models built for the installed HailoRT (set by hat-upgrade)
LLM_HEF = HEF_DIR / f"{LLM_NAME}.hef"
WHISPER_HEF = HEF_DIR / "Whisper-Small.hef"
if not LLM_HEF.exists():  # the chosen brain wasn't downloaded for this HailoRT: use one that was
    for _name in ("Qwen3-1.7B-Instruct", "Gemma4-E2B-Instruct", "Llama3.2-1B-Instruct", "Qwen2.5-1.5B-Instruct"):
        if (HEF_DIR / f"{_name}.hef").exists():
            print(f"({LLM_NAME} isn't downloaded for this HailoRT; using {_name}. Pick another: ~/beepo brain ...)",
                  flush=True)
            LLM_NAME, LLM_HEF = _name, HEF_DIR / f"{_name}.hef"
            break
PORT = int(os.environ.get("HAT_PORT", "8000"))
CONTEXT_RESET_TOKENS = 1000  # Qwen3 on the HAT holds 2048; a small model gets muddled well before that
# Qwen's non-thinking sampling plus a strong frequency penalty: without it the 4-bit model loops (from jansky).
SAMPLING = dict(temperature=0.7, top_p=0.8, top_k=20, frequency_penalty=1.0)
STOP_TOKENS = ("<|im_end|>", "<|endoftext|>", "<|eot_id|>", "<|end_of_text|>", "<|eom_id|>", "<end_of_turn>", "<eos>")
# Words a 10-year-old asks Beepo about, to steer Whisper away from look-alikes ("cheater" for cheetah).
WHISPER_PROMPT = os.environ.get("WHISPER_PROMPT", "Hey Beepo. A kid asks a robot questions about animals like "
                                "cheetahs, sharks, dinosaurs and dragons, space and planets, the Bible, Jesus, "
                                "Minecraft, Lego, robots, science and maths.")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Hat:
    def __init__(self, whisper=True):
        from hailo_platform import VDevice
        from hailo_platform.genai import LLM, Speech2Text
        t0 = time.time()
        self.vdevice = VDevice()
        self.llm = LLM(self.vdevice, str(LLM_HEF))
        self.stt = Speech2Text(self.vdevice, str(WHISPER_HEF)) if whisper and WHISPER_HEF.exists() else None
        self.lock = threading.Lock()
        self.system = None
        self.turns = []  # the questions the HAT's memory holds right now
        self.prompt_kw = self._find_prompt_option() if self.stt else None
        log(f"HAT ready in {time.time() - t0:.0f} s (brain {LLM_NAME}, ears {'Whisper Small' if self.stt else 'none'})")

    def chat(self, messages, max_tokens, cancelled):
        """Yields reply text. messages: Ollama-style list, with the system prompt first."""
        system = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
        rest = messages[1:] if system else messages
        last_user = max((i for i, m in enumerate(rest) if m["role"] == "user"), default=None)
        if last_user is None:
            return
        history = [m for m in rest[:last_user] if m["role"] in ("user", "assistant")]
        asked = [m["content"].split("\n(")[0] for m in history if m["role"] == "user"]
        with self.lock:
            # Only send the new question if the HAT already holds exactly this conversation. Otherwise start
            # over with the last two exchanges, so old turns (or the warm-up "Hi!") can't leak into answers.
            same_talk = asked[len(asked) - len(self.turns):] == self.turns if self.turns else not asked
            fresh = (system != self.system or not same_talk
                     or self.llm.get_context_usage_size() > CONTEXT_RESET_TOKENS)
            if fresh:
                self.llm.clear_context()
                self.system = system
                history = history[-4:]
                self.turns = [m["content"].split("\n(")[0] for m in history if m["role"] == "user"]
                prompt = ([{"role": "system", "content": system}] if system else []) + history + [rest[last_user]]
            else:
                prompt = [rest[last_user]]
            self.turns.append(rest[last_user]["content"].split("\n(")[0])
            extra = [m["content"] for m in rest[last_user + 1:] + rest[:last_user] if m["role"] == "system"]
            if extra:  # e.g. Bible verses for this question: put them with the question
                prompt[-1] = {"role": "user", "content": "\n\n".join(extra) + "\n\n" + prompt[-1]["content"]}
            in_think = False
            with self.llm.generate(prompt=prompt, max_generated_tokens=max_tokens, **SAMPLING) as gen:
                for token in gen:
                    if cancelled():
                        gen.release()
                        return
                    if "<think>" in token:
                        in_think = True
                    if in_think:
                        in_think = "</think>" not in token
                        continue
                    for stop in STOP_TOKENS:
                        token = token.replace(stop, "")
                    if token:
                        yield token

    def _find_prompt_option(self):
        """Whisper can be nudged toward likely words with a starting prompt, if this HailoRT version allows it.
        Find out which keyword (if any) it takes, and log what generate_all_text accepts."""
        import inspect
        import numpy as np
        from hailo_platform.genai import Speech2TextTask
        try:
            log("Whisper options:", inspect.signature(self.stt.generate_all_text))
        except (TypeError, ValueError):
            pass
        quiet = np.zeros(8000, dtype=np.float32)
        for kw in ("initial_prompt", "prompt", "prefix", "context"):
            try:
                self.stt.generate_all_text(quiet, task=Speech2TextTask.TRANSCRIBE, language="en",
                                           repetition_penalty=1.2, **{kw: WHISPER_PROMPT})
                log(f"Whisper takes a word-hint prompt ({kw}=...)")
                return kw
            except TypeError:
                continue
            except Exception as e:
                log(f"(Whisper {kw}: {e})")
        log("(this Whisper doesn't take a word-hint prompt)")
        return None

    def transcribe(self, audio16k):
        from hailo_platform.genai import Speech2TextTask
        if not self.stt:
            return ""
        extra = {self.prompt_kw: WHISPER_PROMPT} if self.prompt_kw else {}
        with self.lock:
            text = self.stt.generate_all_text(audio16k, task=Speech2TextTask.TRANSCRIBE, language="en",
                                              repetition_penalty=1.2, **extra)
        return text.strip()


HAT = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json(200, {"status": "Beepo HAT server", "whisper": bool(HAT.stt)})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(n)
        if self.path == "/api/transcribe":
            import numpy as np
            audio = np.frombuffer(data, dtype=np.float32).copy()  # HailoRT needs a writeable array
            t0 = time.time()
            text = HAT.transcribe(audio)
            log(f"heard ({time.time() - t0:.1f} s): {text!r}")
            return self._json(200, {"text": text})
        if self.path != "/api/chat":
            return self._json(404, {"error": "not found"})
        req = json.loads(data)
        max_tokens = int(req.get("options", {}).get("num_predict", 160))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        gone = [False]
        t0, first = time.time(), None
        try:
            for piece in HAT.chat(req.get("messages", []), max_tokens, lambda: gone[0]):
                if first is None:
                    first = time.time() - t0
                try:
                    self.wfile.write((json.dumps({"message": {"role": "assistant", "content": piece}}) + "\n").encode())
                    self.wfile.flush()
                except OSError:  # Beepo stopped listening (enough sentences, or interrupted)
                    gone[0] = True
            if not gone[0]:
                self.wfile.write((json.dumps({"done": True}) + "\n").encode())
        except Exception as e:
            log("chat error:", e)
        log(f"answered (first words {first or 0:.1f} s, total {time.time() - t0:.1f} s,"
            f" memory {HAT.llm.get_context_usage_size()} tokens)")
        self.close_connection = True


def test():
    hat = Hat()
    print("\nAsking: Why is the sky blue?")
    t0 = time.time()
    msgs = [{"role": "system", "content": "You are Beepo, a friendly robot. Answer in one or two short sentences."},
            {"role": "user", "content": "Why is the sky blue?"}]
    out, first = "", None
    for piece in hat.chat(msgs, 120, lambda: False):
        first = first or time.time() - t0
        out += piece
        print(piece, end="", flush=True)
    total = time.time() - t0
    print(f"\n(first words after {first or 0:.1f} s, whole answer {total:.1f} s. Beepo starts talking as soon as"
          " the first sentence is done, and only says up to 3 sentences.)")
    if hat.stt:
        import numpy as np
        print("Whisper loaded. (It gets a real test when you talk to Beepo.)")
        hat.transcribe(np.zeros(16000, dtype=np.float32))
    print("\nThe HAT works. Turn it on for Beepo with:  ~/beepo hat-on")


def main():
    global HAT
    for f in (LLM_HEF, WHISPER_HEF):
        if not f.exists():
            log(f"missing {f}. Run: ~/beepo hat-setup")
    if "--test" in sys.argv:
        return test()
    for attempt in range(15):  # after a restart the old server can hold the HAT for a few seconds
        try:
            HAT = Hat(whisper=os.environ.get("HAT_WHISPER", "1") == "1")
            break
        except Exception as e:
            if attempt == 14:
                raise
            log(f"(HAT busy, trying again: {e})")
            time.sleep(2)
    log(f"listening on http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
