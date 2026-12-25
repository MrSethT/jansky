"""Beepo's face on the 2.0" 320x240 screen (Adafruit 4311, ST7789 chip, over SPI).

    ~/beepo face-setup    first time: test the screen, check it's the right way up, turn the face on
    ~/beepo face-demo     watch every expression
    ~/beepo face-off      go back to no face

The face runs as its own process, so drawing never holds up Beepo's voice. beepo_chat.py tells it what is
going on (listening, thinking, talking); if the screen fails, Beepo just carries on without a face.

Wiring (physical Pi pins): Vin 1, GND 20, CLK 23, MOSI 19, CS 24, D/C 22, and RST 18. With the EYESPI Pi Beret,
reset is on GPIO27 and the backlight on GPIO18 instead; both resets are pulsed, so either works with no settings.

Settings (~/.beepo.env, written by face-setup): FACE=1, FACE_ROTATE (0 or 180), FACE_BGR (1 if red and blue are
swapped), FACE_INVERT (0 if it looks like a photo negative), FACE_HZ (SPI speed; lower it if the picture is
speckled), FACE_SLEEP_MIN (nod off after this many quiet minutes, 0 = never), LIP_DELAY (seconds; raise it if the
mouth moves before the sound).
"""
import json
import math
import os
import queue
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

W, H = 320, 240
FPS = 25
LIP_FPS = 25

FACE = os.environ.get("FACE", "0") == "1"
FACE_HZ = int(os.environ.get("FACE_HZ", "24000000"))
FACE_SLEEP_MIN = float(os.environ.get("FACE_SLEEP_MIN", "10"))
LIP_DELAY = float(os.environ.get("LIP_DELAY", "0.1"))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------- what beepo_chat.py uses ----------

class NoFace:
    """Stands in when there's no screen, so the chat code never has to check."""

    def state(self, name):
        pass

    def level(self, frame):
        pass

    def talk(self, audio, rate, pad_s=0.0):
        pass

    def quiet(self):
        pass


class Face(NoFace):
    def __init__(self):
        self.q = queue.Queue(maxsize=50)
        self.p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve"], stdin=subprocess.PIPE)
        self.dead = False
        self.n = 0
        threading.Thread(target=self._send_loop, daemon=True).start()

    def _send(self, **msg):
        if self.dead:
            return
        try:
            self.q.put_nowait(msg)
        except queue.Full:  # the face is stuck; Beepo's voice matters more
            pass

    def _send_loop(self):
        while True:
            line = json.dumps(self.q.get()) + "\n"
            try:
                self.p.stdin.write(line.encode())
                self.p.stdin.flush()
            except OSError:
                self.dead = True
                log("(the face stopped; Beepo carries on without it. Check: ~/beepo face-setup)")
                return

    def state(self, name):
        """idle, listen, think, happy, oops or sleep."""
        self._send(state=name)

    def level(self, frame):
        """How loud the person talking is, from a bit of mic audio."""
        self.n += 1
        if self.n % 3 == 0:  # about 10 times a second is plenty
            rms = float(np.sqrt(np.mean(np.square(frame)))) if len(frame) else 0.0
            self._send(level=round(min(1.0, rms / 0.08), 2))

    def talk(self, audio, rate, pad_s=0.0):
        """Call as this audio starts playing. pad_s: silence played before it."""
        self._send(talk=lip_shapes(audio, rate), at=time.time() + pad_s + LIP_DELAY)

    def quiet(self):
        self._send(talk=None)


def connect():
    if not FACE:
        return NoFace()
    try:
        return Face()
    except OSError as e:
        log(f"(face not ready: {e})")
        return NoFace()


def lip_shapes(audio, rate):
    """Mouth shapes for some speech, LIP_FPS a second: [how open 0-9, how wide 0-9].
    Loud = open. Hissy sounds (s, f, ee) have many zero crossings = wide; oo and oh have few = round."""
    step = rate // LIP_FPS
    n = len(audio) // step
    if n == 0:
        return []
    a = np.asarray(audio[:n * step], dtype=np.float32).reshape(n, step)
    loud = np.sqrt(np.mean(a * a, axis=1))
    top = float(np.percentile(loud, 95)) or 1.0
    opened = np.clip(loud / top, 0, 1) ** 0.8
    opened[loud < 0.06 * top] = 0
    crossings = np.mean(np.abs(np.diff(np.signbit(a).astype(np.int8), axis=1)), axis=1) * rate / 2
    wide = np.clip((crossings - 300) / 2200, 0, 1)
    return [[int(round(9 * o)), int(round(9 * w))] for o, w in zip(opened, wide)]


# ---------- the screen ----------

class Screen:
    """Just enough of the ST7789 chip to show pictures."""

    DC, BACKLIGHT, RESETS = 25, 18, (24, 27)  # GPIO numbers; reset is 24 with jumper wires, 27 with the Beret

    def __init__(self):
        os.environ.setdefault("LG_WD", tempfile.gettempdir())  # lgpio keeps a small file in its working folder
        import lgpio
        import spidev
        self.rotate = int(os.environ.get("FACE_ROTATE", "0"))
        self.bgr = os.environ.get("FACE_BGR", "0") == "1"
        self.invert = os.environ.get("FACE_INVERT", "1") == "1"
        self.io = lgpio
        self.chip = self._open_chip()
        for pin in (self.DC, self.BACKLIGHT, *self.RESETS):
            lgpio.gpio_claim_output(self.chip, pin, 1)
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = FACE_HZ
        self.spi.mode = 0
        self.last = None
        self.start()

    def _open_chip(self):
        """The Pi 5's header pins are on the chip called pinctrl-rp1; its number depends on the Pi OS version."""
        first = None
        for n in range(16):
            try:
                chip = self.io.gpiochip_open(n)
            except self.io.error:
                continue
            label = self.io.gpio_get_chip_info(chip)[3]
            if "pinctrl" in (label.decode() if isinstance(label, bytes) else label):
                if first is not None:
                    self.io.gpiochip_close(first)
                return chip
            if first is None:
                first = chip
            else:
                self.io.gpiochip_close(chip)
        if first is None:
            raise OSError("no GPIO pins found")
        return first

    def cmd(self, c, data=b""):
        self.io.gpio_write(self.chip, self.DC, 0)
        self.spi.writebytes2(bytes([c]))
        if data:
            self.io.gpio_write(self.chip, self.DC, 1)
            self.spi.writebytes2(data)

    def start(self):
        for level, wait in ((0, 0.02), (1, 0.15)):
            for pin in self.RESETS:
                self.io.gpio_write(self.chip, pin, level)
            time.sleep(wait)
        self.cmd(0x01)  # software reset, in case the reset wire isn't connected
        time.sleep(0.15)
        self.cmd(0x11)  # wake up
        time.sleep(0.12)
        self.cmd(0x3A, b"\x55")  # 16-bit colour
        self.setup_view()
        self.cmd(0x13)
        self.clear()
        self.cmd(0x29)  # screen on
        time.sleep(0.02)

    def setup_view(self):
        """Sideways picture, either way up."""
        self.cmd(0x36, bytes([(0x60 if self.rotate == 180 else 0xA0) | (0x08 if self.bgr else 0)]))
        self.cmd(0x21 if self.invert else 0x20)  # IPS panels like this one need "inverted"
        self.last = None

    def clear(self):
        from PIL import Image
        self.show(Image.new("RGB", (W, H)))

    def show(self, img):
        """Send only the part of the picture that changed."""
        from PIL import ImageChops
        box = (0, 0, W, H) if self.last is None else ImageChops.difference(img, self.last).getbbox()
        if box is None:
            return
        x0, y0, x1, y1 = box
        a = np.asarray(img.crop(box), dtype=np.uint16)
        px = ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)
        self.cmd(0x2A, bytes([x0 >> 8, x0 & 255, (x1 - 1) >> 8, (x1 - 1) & 255]))
        self.cmd(0x2B, bytes([y0 >> 8, y0 & 255, (y1 - 1) >> 8, (y1 - 1) & 255]))
        self.cmd(0x2C, px.astype(">u2").tobytes())
        self.last = img

    def close(self):
        try:
            self.clear()
            self.cmd(0x28)  # screen off
            self.io.gpio_write(self.chip, self.BACKLIGHT, 0)
            self.spi.close()
            self.io.gpiochip_close(self.chip)
        except Exception:
            pass


# ---------- drawing ----------

SS = 3  # drawn at three times the size, then shrunk, for smooth edges
BLACK = (0, 0, 0)
CREAM = (255, 241, 214)
INK = (16, 26, 46)
ORANGE = (240, 130, 34)   # like Beepo's body
BLUE = (72, 150, 232)     # like Beepo's head
MOUTH_IN = (92, 20, 24)
TONGUE = (226, 92, 84)
EYES = (100, 220)         # x of each eye
EYE_Y, EYE_W, EYE_H = 98, 84, 100
MOUTH_X, MOUTH_Y = 160, 194

REST = dict(gx=0.0, gy=0.0, open_l=1.0, open_r=1.0, cheek=0.0, pupil=1.0, brow_l=0.0, brow_r=0.0, tilt=0.0,
            smile=0.55, mouth=0.0, width=0.5, dots=0.0, ears=0.0, zzz=0.0, glow=1.0, bob=0.0)

# How each state differs from the resting face.
LOOKS = {
    "idle": {},
    "listen": dict(open_l=1.08, open_r=1.08, pupil=1.12, brow_l=0.8, brow_r=0.8, smile=0.35, width=0.3, ears=1.0),
    "think": dict(gx=0.55, gy=-0.75, open_l=0.86, open_r=0.98, brow_l=-0.2, brow_r=1.0, dots=1.0),
    "talk": dict(brow_l=0.35, brow_r=0.35, smile=0.5),
    "happy": dict(cheek=1.0, pupil=0.6, brow_l=0.9, brow_r=0.9, smile=1.0, width=0.9),
    "oops": dict(gy=0.35, open_l=0.85, open_r=0.85, tilt=1.0, brow_l=0.5, brow_r=0.5, smile=-0.7, width=0.4),
    "sleep": dict(open_l=0.0, open_r=0.0, brow_l=-0.3, brow_r=-0.3, smile=0.25, width=0.15, zzz=1.0, glow=0.45),
}


def shade(colour, k):
    return tuple(int(c * k) for c in colour)


def draw_face(p, t=0.0, level=0.0):
    """One picture of Beepo's face from a pose (a dict like REST)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W * SS, H * SS), BLACK)
    d = ImageDraw.Draw(img)
    glow, bob = p["glow"], p["bob"]

    def s(*v):
        return [x * SS for x in v]

    def stroke(points, width, colour):
        """A smooth line with round ends: the outline of the line, filled in."""
        a, r = np.asarray(points, dtype=float) * SS, width * SS / 2
        along = np.gradient(a, axis=0)
        along /= np.maximum(np.hypot(along[:, 0], along[:, 1]), 1e-6)[:, None]
        across = np.stack([-along[:, 1], along[:, 0]], axis=1) * r
        d.polygon([tuple(q) for q in np.concatenate([a + across, (a - across)[::-1]])], fill=colour)
        for x, y in (a[0], a[-1]):
            d.ellipse([x - r, y - r, x + r, y + r], fill=colour)

    cream, orange = shade(CREAM, glow), shade(ORANGE, glow)

    for i, cx in enumerate(EYES):
        side = -1 if i == 0 else 1  # -1 = the eye on the left of the screen
        opened = max(0.0, p["open_l"] if i == 0 else p["open_r"])
        cy, h = EYE_Y + bob, EYE_H * opened
        w = EYE_W * (1 + 0.10 * max(0.0, 1 - opened))  # squash and stretch when blinking
        if h < 16:  # shut: a soft curve
            stroke([(cx + w / 2 * u, cy + 12 + 9 * (1 - u * u)) for u in np.linspace(-0.9, 0.9, 13)], 8, cream)
        else:
            x0, y0, x1, y1 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
            d.rounded_rectangle(s(x0, y0, x1, y1), radius=min(w, h) / 2 * 0.92 * SS, fill=cream)
            r = 23 * p["pupil"]
            px, py = cx + p["gx"] * 17, cy + p["gy"] * 22 * opened
            ry = min(r, h / 2 - 4)
            d.ellipse(s(px - r, py - ry, px + r, py + ry), fill=INK)
            if ry > 12:
                d.ellipse(s(px - 13, py - ry * 0.68, px - 1, py - ry * 0.68 + 12), fill=cream)
                d.ellipse(s(px + 6, py + ry * 0.30, px + 12, py + ry * 0.30 + 6), fill=shade(BLUE, glow))
            if p["cheek"] > 0.02:  # a smile pushes the bottom lids up
                top = y1 + 8 - p["cheek"] * h * 0.80
                d.ellipse(s(cx - w * 0.85, top, cx + w * 0.85, top + 140), fill=BLACK)
        # eyebrow; tilt lifts the inner end, which looks worried
        by = 32 + bob - 12 * (p["brow_l"] if i == 0 else p["brow_r"])
        lift = p["tilt"] * 10
        stroke([(cx + 27 * u, by + 5 * u * u + lift * u * side) for u in np.linspace(-1, 1, 9)], 9, orange)

    # mouth, or three dots while thinking
    dots = p["dots"]
    if dots < 0.5:
        k = 1 - 2 * dots
        half = (20 + 26 * p["width"]) * max(0.15, k)
        gap = 40 * p["mouth"]
        u = np.linspace(-1, 1, 25)
        base = MOUTH_Y + bob + p["smile"] * 15 * (0.5 - u * u) - gap * 0.25
        lower = base + gap * np.sqrt(np.clip(1 - u * u, 0, 1))
        top = [(MOUTH_X + half * a, y) for a, y in zip(u, base)]
        bottom = [(MOUTH_X + half * a, y) for a, y in zip(u, lower)]
        if gap > 3:
            ring = top + bottom[::-1]
            d.polygon([(x * SS, y * SS) for x, y in ring], fill=shade(MOUTH_IN, glow))
            if gap > 14:
                v = np.linspace(-0.6, 0.6, 15)
                low = np.interp(v, u, lower)
                hump = np.minimum(low, lower[12] - gap * 0.36 * np.sqrt(1 - (v / 0.6) ** 2) + 2)
                ring = [*zip(MOUTH_X + half * v, hump), *zip((MOUTH_X + half * v)[::-1], low[::-1])]
                d.polygon([(x * SS, y * SS) for x, y in ring], fill=shade(TONGUE, glow))
            stroke(bottom, 8, orange)
        stroke(top, 8, orange)
    else:
        for i in (-1, 0, 1):
            wave = max(0.0, math.sin(t * 5 - i * 0.9 - 0.9))
            r = (6 + 3 * wave) * (2 * dots - 1)
            x, y = MOUTH_X + 27 * i, MOUTH_Y + 2 - 9 * wave
            d.ellipse(s(x - r, y - r, x + r, y + r), fill=shade(ORANGE, 0.55 + 0.45 * wave))

    # listening: bars at both sides that jump with the voice Beepo hears
    if p["ears"] > 0.05:
        for i, (off, share) in enumerate(((36, 1.0), (23, 0.7), (10, 0.42))):
            wob = 0.5 + 0.5 * math.sin(t * 9 + i * 1.7)
            h = p["ears"] * (7 + 4 * wob + 60 * level * share * (0.7 + 0.3 * wob))
            for x in (off, W - off):
                d.rounded_rectangle(s(x - 3.5, EYE_Y - h, x + 3.5, EYE_Y + h), radius=3.5 * SS,
                                    fill=shade(BLUE, 0.45 + 0.55 * share))

    if p["zzz"] > 0.05:
        for i in range(3):
            age = (t / 3.6 + i / 3) % 1
            z = 4 + 5 * age
            x, y = 262 + 34 * age, 84 - 66 * age
            k = p["zzz"] * math.sin(math.pi * age) * 0.8
            for a, b in (((-z, -z), (z, -z)), ((z, -z), (-z, z)), ((-z, z), (z, z))):
                stroke([(x + a[0], y + a[1]), (x + b[0], y + b[1])], 3.5, shade(BLUE, k))

    return img.reduce(SS)


class Animator:
    """Works out the pose at each moment: eases between states, blinks, glances about, moves the mouth."""

    SPEED = dict(gx=16, gy=16, mouth=30, width=22, open_l=18, open_r=18, glow=7, zzz=6)  # others: 10

    def __init__(self, now, seed=None):
        self.rng = random.Random(seed)
        self.name, self.since, self.awake = "sleep", now, now
        self.pose = dict(REST, **LOOKS["sleep"])
        self.lips, self.lips_at, self.talked = [], 0.0, -9.0
        self.heard, self.level = 0.0, 0.0
        self.blink_at, self.look_at, self.look = now + 2, now + 1, (0.0, 0.0)
        self.t = now

    def set_state(self, name, now):
        if name in LOOKS:
            if name != self.name:
                self.since = now
            self.name = name
            self.awake = now

    def message(self, m, now):
        if "state" in m:
            self.set_state(m["state"], now)
        if "level" in m:
            self.heard = float(m["level"])
        if "talk" in m:
            self.lips, self.lips_at = m["talk"] or [], float(m.get("at", now))
            self.awake = now

    def step(self, now):
        dt, self.t = min(0.2, max(0.0, now - self.t)), now
        name = self.name
        i = int((now - self.lips_at) * LIP_FPS)
        lip = self.lips[i] if 0 <= i < len(self.lips) else None
        if lip:
            self.talked = self.awake = now
        if name in ("idle", "listen", "think") and now - self.talked < 0.5:  # short gaps between words and sentences
            name = "talk"
        if name == "idle" and FACE_SLEEP_MIN > 0 and now - self.awake > FACE_SLEEP_MIN * 60:
            name = "sleep"
        want = dict(REST, **LOOKS[name])

        if lip:
            want.update(mouth=lip[0] / 9, width=0.25 + 0.6 * lip[1] / 9, dots=0.0)
            want["bob"] = -2.5 * lip[0] / 9
        if name in ("idle", "talk"):  # glance around; mostly look at you while talking
            if now > self.look_at:
                far = 0.9 if name == "idle" else 0.35
                home = self.rng.random() < (0.45 if name == "idle" else 0.6)
                self.look = (0.0, 0.0) if home else (self.rng.uniform(-far, far), self.rng.uniform(-far, far) * 0.6)
                self.look_at = now + self.rng.uniform(1.0, 3.5)
            want["gx"], want["gy"] = self.look
        if name == "think":  # eyes drift from one top corner to the other
            want["gx"] = 0.6 if int((now - self.since) / 1.8) % 2 == 0 else -0.6
        if name == "sleep":
            want["bob"] = 3 * math.sin(now * 1.6)

        for k, v in want.items():
            self.pose[k] += (v - self.pose[k]) * (1 - math.exp(-self.SPEED.get(k, 10) * dt))
        rise = 25 if self.heard > self.level else 8
        self.level += (self.heard - self.level) * (1 - math.exp(-rise * dt))

        pose = dict(self.pose)
        if name != "sleep":
            since = now - self.blink_at
            if since > 0.22:
                again = self.rng.random() < 0.15  # now and then, two quick blinks
                self.blink_at = now + (0.15 if again else self.rng.uniform(2.0, 5.5))
            elif since >= 0:
                shut = math.sin(math.pi * since / 0.22) ** 0.6
                pose["open_l"] *= 1 - shut
                pose["open_r"] *= 1 - shut
        return pose

    def frame(self, now):
        return draw_face(self.step(now), now % 3600, self.level)


# ---------- running it ----------

def serve():
    """Draw the face, following the messages beepo_chat.py writes to stdin. Ends when Beepo does."""
    def bye(*_):
        raise SystemExit
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    inbox = queue.Queue()

    def read():
        for line in sys.stdin:
            try:
                inbox.put(json.loads(line))
            except ValueError:
                pass
        inbox.put(None)

    try:
        screen = Screen()
    except Exception as e:
        log(f"(screen not ready: {type(e).__name__}: {e}. Check: ~/beepo face-setup)")
        sys.exit(1)
    threading.Thread(target=read, daemon=True).start()
    try:
        os.nice(5)  # Beepo's ears and voice go first
        anim = Animator(time.time())
        while True:
            t0 = time.time()
            while not inbox.empty():
                m = inbox.get()
                if m is None:
                    return
                anim.message(m, t0)
            screen.show(anim.frame(t0))
            time.sleep(max(0.005, 1 / FPS - (time.time() - t0)))
    finally:
        screen.close()


def babble(seconds, seed=3):
    """Made-up lip movement for the demo."""
    r = random.Random(seed)
    out = []
    while len(out) < seconds * LIP_FPS:
        o, w = r.randint(4, 9), r.randint(0, 9)
        out += [[o // 2, w], [o, w], [o, w], [o // 2, w]] + ([[0, 4]] * 4 if r.random() < 0.2 else [])
    return out[:int(seconds * LIP_FPS)]


def demo(screen):
    anim = Animator(time.time())
    for name, seconds in (("sleep", 3), ("idle", 4), ("listen", 4), ("think", 4), ("talk", 5), ("happy", 3),
                          ("oops", 3), ("idle", 2)):
        print(f"  {name}", flush=True)
        start = time.time()
        anim.set_state("idle" if name == "talk" else name, start)
        if name == "talk":
            anim.message({"talk": babble(seconds), "at": start}, start)
        while time.time() - start < seconds:
            t0 = time.time()
            if name == "listen":
                anim.heard = abs(math.sin(t0 * 2.2) * math.sin(t0 * 7))
            screen.show(anim.frame(t0))
            time.sleep(max(0.005, 1 / FPS - (time.time() - t0)))


def test_card():
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=24)
    d.rectangle([0, 0, W - 1, H - 1], outline=(255, 255, 255), width=2)
    d.polygon([(160, 12), (130, 48), (190, 48)], fill=(255, 255, 255))
    d.text((160, 66), "THIS WAY UP", fill=(255, 255, 255), font=font, anchor="mm")
    for i, (name, c) in enumerate((("RED", (255, 0, 0)), ("GREEN", (0, 200, 0)), ("BLUE", (0, 0, 255)))):
        d.rectangle([14 + 98 * i, 94, 14 + 98 * i + 94, 180], fill=c)
        d.text((61 + 98 * i, 137), name, fill=(255, 255, 255), font=font, anchor="mm")
    d.text((160, 208), "Hi, I'm Beepo!", fill=ORANGE, font=font, anchor="mm")
    return img


def ask(q):
    while True:
        a = input(q + " (y/n): ").strip().lower()[:1]
        if a in ("y", "n"):
            return a == "y"


def setup():
    from beepo_drive import set_env
    if not os.path.exists("/dev/spidev0.0"):
        print("The Pi's SPI port is off. Turn it on, reboot, then run this again:")
        print("  sudo raspi-config nonint do_spi 0 && sudo reboot")
        sys.exit(1)
    try:
        screen = Screen()
    except Exception as e:
        print(f"Can't use the screen pins: {type(e).__name__}: {e}")
        print("If it says busy, another program is using them. Try: ~/beepo stop")
        sys.exit(1)
    try:
        card = test_card()
        screen.show(card)
        print("The screen should show a white arrow, RED, GREEN and BLUE boxes, and \"Hi, I'm Beepo!\".")
        if not ask("Do you see a picture?"):
            print("\nTurn the Pi off before touching wires. Then check, by physical pin number:")
            print("  Vin 1, GND 20, CLK 23, MOSI 19, CS 24, RST 18, D/C 22")
            print("Dark screen: Vin or GND. Lit but blank: CLK, MOSI, CS or D/C.")
            print("Speckled picture: add FACE_HZ=8000000 to ~/.beepo.env. Then run ~/beepo face-setup again.")
            return
        if not ask("Is it the right way up?"):
            screen.rotate = 0 if screen.rotate == 180 else 180
            screen.setup_view()
            screen.show(card)
        if not ask("Is the background black (not white)?"):
            screen.invert = not screen.invert
            screen.setup_view()
            screen.show(card)
        if not ask("Does each colour match its name?"):
            screen.bgr = not screen.bgr
            screen.setup_view()
            screen.show(card)
        set_env({"FACE": "1", "FACE_ROTATE": str(screen.rotate), "FACE_BGR": str(int(screen.bgr)),
                 "FACE_INVERT": str(int(screen.invert))})
        print("\nSaved. Here's Beepo's face:")
        demo(screen)
        print("\nDone. The face is on from now on. Turn it off with: ~/beepo face-off")
    finally:
        screen.close()


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "demo"
    try:
        if what == "serve":
            serve()
        elif what == "setup":
            setup()
        else:
            screen = Screen()
            try:
                demo(screen)
            finally:
                screen.close()
    except KeyboardInterrupt:
        pass
