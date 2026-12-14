"""Beepo's treads: the Hiwonder 4-channel encoder motor driver over I2C (address 0x34).

    ~/beepo drive-setup   wheels-up test: finds which channel is which track, which way is forward
    ~/beepo drive         drive with the keyboard (w a s d, space = stop, q = quit)
    ~/beepo stop-motors   stop the motors right now

Voice (handled here, not by the AI): "go forward", "back up", "turn left", "turn around", "spin",
"wander around" / "go exploring", and "stop". Saying "Hey Beepo" while it's moving also stops it.

There's no camera yet, so wandering is blind: short random drives and turns, at a slow speed, for at
most WANDER_MAX_S. If the encoders show the tracks aren't turning while they should (stuck on a wall),
it backs up and turns away.

Settings (~/.beepo.env, written by drive-setup): DRIVE=1, LEFT_MOTORS, RIGHT_MOTORS (channels 1-4,
a minus sign means that motor runs backwards, e.g. LEFT_MOTORS=1 RIGHT_MOTORS=-2), DRIVE_POWER (percent,
default 45), WANDER_POWER (default 35), TURN_S (seconds for a 90 degree turn, default 0.9),
WANDER_MAX_S (default 120), MOTOR_TYPE (3 = JGB37 encoder motors), I2C_BUS (1).
"""
import atexit
import os
import random
import re
import signal
import struct
import sys
import threading
import time
from pathlib import Path

ADDR = 0x34
ADC_BAT = 0          # battery voltage, 2 bytes, millivolts
MOTOR_TYPE_REG = 20
POLARITY_REG = 21
PWM_REG = 31         # open-loop power per motor, int8 -100..100
ENCODER_REG = 60     # 4 x int32 pulse totals

ENV = Path.home() / ".beepo.env"
DRIVE = os.environ.get("DRIVE", "0") == "1"
I2C_BUS = int(os.environ.get("I2C_BUS", "1"))
MOTOR_TYPE = int(os.environ.get("MOTOR_TYPE", "3"))
DRIVE_POWER = int(os.environ.get("DRIVE_POWER", "45"))
WANDER_POWER = int(os.environ.get("WANDER_POWER", "35"))
TURN_S = float(os.environ.get("TURN_S", "0.9"))
WANDER_MAX_S = float(os.environ.get("WANDER_MAX_S", "120"))
ENC_RATE = float(os.environ.get("ENC_RATE", "0"))  # encoder pulses a second at WANDER_POWER (0 = no stall check)


def parse_motors(spec):
    """'1 -3' -> [(0, 1), (2, -1)]: (channel index, direction)."""
    out = []
    for tok in re.findall(r"-?\d", spec or ""):
        n = int(tok)
        if 1 <= abs(n) <= 4:
            out.append((abs(n) - 1, -1 if n < 0 else 1))
    return out


LEFT = parse_motors(os.environ.get("LEFT_MOTORS", "1"))
RIGHT = parse_motors(os.environ.get("RIGHT_MOTORS", "2"))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Board:
    """The motor driver board itself."""

    def __init__(self):
        from smbus2 import SMBus
        self.bus = SMBus(I2C_BUS)
        self.lock = threading.Lock()
        self.bus.write_byte_data(ADDR, MOTOR_TYPE_REG, MOTOR_TYPE)
        time.sleep(0.05)
        self.bus.write_byte_data(ADDR, POLARITY_REG, 0)
        self.pwm([0, 0, 0, 0])

    def pwm(self, four):
        data = [max(-100, min(100, int(v))) & 0xFF for v in four]
        with self.lock:
            self.bus.write_i2c_block_data(ADDR, PWM_REG, data)

    def encoders(self):
        with self.lock:
            raw = self.bus.read_i2c_block_data(ADDR, ENCODER_REG, 16)
        return list(struct.unpack("<4i", bytes(raw)))

    def battery(self):
        with self.lock:
            raw = self.bus.read_i2c_block_data(ADDR, ADC_BAT, 2)
        return (raw[0] | raw[1] << 8) / 1000.0


class Driver:
    """Moves Beepo. Every move has an end time, and a watchdog stops the motors when it passes."""

    def __init__(self, board):
        self.b = board
        self.until = 0.0
        self.gen = 0          # goes up on stop(), so a running wander or move ends
        self.wandering = False
        self.last = (0, 0)
        threading.Thread(target=self._watchdog, daemon=True).start()
        atexit.register(self.halt)

    # ---- low level ----
    def tracks(self, left, right):
        four = [0, 0, 0, 0]
        for ch, d in LEFT:
            four[ch] = left * d
        for ch, d in RIGHT:
            four[ch] = right * d
        self.b.pwm(four)
        self.last = (left, right)

    def halt(self):
        try:
            self.b.pwm([0, 0, 0, 0])
        except Exception:
            pass
        self.last = (0, 0)

    def _watchdog(self):
        while True:
            time.sleep(0.05)
            if self.last != (0, 0) and time.time() > self.until:
                self.halt()

    def moving(self):
        return self.last != (0, 0) or self.wandering

    def stop(self):
        self.gen += 1
        self.wandering = False
        self.until = 0
        self.halt()

    def _run(self, left, right, seconds, gen):
        """Drive for a time. Returns 'stopped', 'stuck' or 'done'."""
        end = time.time() + seconds
        enc0, t0 = self._enc(), time.time()
        while time.time() < end:
            if gen != self.gen:
                return "stopped"
            self.until = time.time() + 0.4
            self.tracks(left, right)
            time.sleep(0.1)
            if ENC_RATE > 0 and time.time() - t0 > 0.8 and left == right > 0:  # only checked going forward
                enc1 = self._enc()
                if enc0 is not None and enc1 is not None:
                    moved = sum(abs(a - b) for a, b in zip(enc1, enc0)) / max(1, len(LEFT) + len(RIGHT))
                    expect = ENC_RATE * (time.time() - t0) * left / WANDER_POWER
                    if moved < 0.3 * expect:
                        self.halt()
                        return "stuck"
                    enc0, t0 = enc1, time.time()
        self.halt()
        return "done"

    def _enc(self):
        try:
            return self.b.encoders()
        except Exception:
            return None

    def move(self, left, right, seconds):
        self.stop()
        gen = self.gen
        threading.Thread(target=self._run, args=(left, right, seconds, gen), daemon=True).start()

    # ---- what Beepo can do ----
    def forward(self, s=1.5):
        self.move(DRIVE_POWER, DRIVE_POWER, s)

    def back(self, s=1.0):
        self.move(-DRIVE_POWER, -DRIVE_POWER, s)

    def turn(self, degrees):  # positive = right
        p = DRIVE_POWER if degrees > 0 else -DRIVE_POWER
        self.move(p, -p, TURN_S * abs(degrees) / 90)

    def wander(self):
        self.stop()
        gen = self.gen
        self.wandering = True
        threading.Thread(target=self._wander, args=(gen,), daemon=True).start()

    def _wander(self, gen):
        end = time.time() + WANDER_MAX_S
        p = WANDER_POWER
        try:
            while time.time() < end and gen == self.gen:
                r = self._run(p, p, random.uniform(1.5, 4.0), gen)
                if r == "stopped":
                    return
                if r == "stuck":
                    log("(wander: bumped into something, backing up)")
                    if self._run(-p, -p, 0.8, gen) == "stopped":
                        return
                    deg = random.choice((-1, 1)) * random.uniform(100, 180)
                else:
                    deg = random.choice((-1, 1)) * random.uniform(30, 120)
                tp = p if deg > 0 else -p
                if self._run(tp, -tp, TURN_S * abs(deg) / 90 * DRIVE_POWER / p, gen) == "stopped":
                    return
                time.sleep(0.3)
        finally:
            if gen == self.gen:
                self.wandering = False
                self.halt()

    # ---- voice ----
    def command(self, text):
        """If text is a driving command, do it and return what to say. Otherwise None."""
        t = re.sub(r"[^a-z0-9 ]", " ", (text or "").lower())
        t = re.sub(r"\b(hey|hi|okay|ok|beepo|please|can you|could you|will you|now|go ahead and)\b", " ", t)
        t = " ".join(t.split())
        if not t:
            return None
        if re.fullmatch(r"(stop|halt|freeze|stay|stop moving|stop driving|stop wandering|stop exploring|"
                        r"stand still|stay there|don t move|wait)", t):
            was = self.moving()
            self.stop()
            return "Stopped." if was else None
        secs = 1.5
        m = re.search(r"(\d+|one|two|three|four|five) seconds?", t)
        if m:
            words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
            secs = min(5.0, float(words.get(m.group(1), m.group(1))))
        elif re.search(r"\ba (little|bit|little bit)\b", t):
            secs = 0.7
        elif re.search(r"\ba lot\b|\bfar\b", t):
            secs = 3.0
        t2 = re.sub(r"\b(for )?(\d+|one|two|three|four|five) seconds?\b|\ba (little|lot|bit|little bit)\b|\bfar\b", "", t)
        t2 = " ".join(t2.split())
        if re.fullmatch(r"(go|drive|move|roll)? ?(forward|forwards|ahead|straight)( ahead)?|come forward", t2):
            self.forward(secs)
            return "Going forward!"
        if re.fullmatch(r"(go|drive|move|roll)? ?(back|backward|backwards|reverse)|back up|reverse", t2):
            self.back(min(secs, 3.0))
            return "Backing up!"
        m = re.fullmatch(r"(turn|go|spin|rotate) (left|right)", t2)
        if m:
            self.turn(90 if m.group(2) == "right" else -90)
            return f"Turning {m.group(2)}!"
        if re.fullmatch(r"turn around|turn round|about face", t2):
            self.turn(180)
            return "Turning around!"
        if re.fullmatch(r"(do a )?(spin|twirl)( around| round)?|spin in a circle|do a circle", t2):
            self.turn(360)
            return "Wheee!"
        if re.fullmatch(r"(go )?(wander|explore|roam)( around| about)?( the room)?|go exploring|drive around|"
                        r"move around|explore the room|go for a drive|look around", t2):
            self.wander()
            return "Exploring! Say hey Beepo to stop me."
        return None


def connect():
    """The Driver, or None if driving is off or the board isn't there (Beepo still talks)."""
    if not DRIVE:
        return None
    try:
        return Driver(Board())
    except Exception as e:
        log(f"(treads not ready: {e}. Beepo will talk but not drive. Check: ~/beepo drive-setup)")
        return None


# ---------- setup and keyboard driving ----------

def set_env(values):
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    lines = [l for l in lines if l.split("=", 1)[0] not in values]
    lines += [f"{k}={v}" for k, v in values.items()]
    ENV.write_text("\n".join(lines) + "\n")
    ENV.chmod(0o600)


def ask(q, options):
    while True:
        a = input(q).strip().lower()[:1]
        if a in options:
            return a


def setup():
    print("Beepo drive setup. PUT BEEPO ON A BOX SO THE TRACKS ARE OFF THE TABLE before going on.")
    input("Tracks off the table? Press Enter. ")
    try:
        b = Board()
    except Exception as e:
        print(f"\nCan't talk to the motor board: {e}")
        print("Check: the board has battery power, SDA->Pi pin 3, SCL->pin 5, GND->pin 6,")
        print("I2C is on (sudo raspi-config > Interface > I2C), and `i2cdetect -y 1` shows 34.")
        sys.exit(1)
    atexit.register(lambda: b.pwm([0, 0, 0, 0]))
    try:
        print(f"Board found. Battery: {b.battery():.1f} V")
    except Exception:
        print("Board found.")
    left, right = [], []
    for ch in range(4):
        e0 = b.encoders()
        four = [0, 0, 0, 0]
        four[ch] = 40
        print(f"\nChannel {ch + 1}: running for 1.5 seconds...")
        b.pwm(four)
        time.sleep(1.5)
        b.pwm([0, 0, 0, 0])
        moved = b.encoders()[ch] - e0[ch]
        print(f"  (encoder counted {moved} pulses)")
        side = ask("  Which track moved? (l)eft, (r)ight, (n)othing: ", "lrn")
        if side == "n":
            continue
        way = ask("  Did the top of the track move toward the FRONT (f) or the BACK (b)? ", "fb")
        # wheels up, the top of a track moving to the front = the robot rolling forwards on the floor
        d = 1 if way == "f" else -1
        (left if side == "l" else right).append(f"{'-' if d < 0 else ''}{ch + 1}")
    if not left or not right:
        print("\nNeed at least one motor on each side. Check the motor plugs, then run this again.")
        sys.exit(1)
    set_env({"DRIVE": "1", "LEFT_MOTORS": '"' + " ".join(left) + '"', "RIGHT_MOTORS": '"' + " ".join(right) + '"'})
    global LEFT, RIGHT
    LEFT, RIGHT = parse_motors(" ".join(left)), parse_motors(" ".join(right))
    d = Driver(b)
    print("\nNow both tracks should roll the robot FORWARD for 2 seconds.")
    e0 = b.encoders()
    d._run(WANDER_POWER, WANDER_POWER, 2.0, d.gen)
    e1 = b.encoders()
    pulses = sum(abs(e1[ch] - e0[ch]) for ch, _ in LEFT + RIGHT) / len(LEFT + RIGHT)
    if ask("Did both go the FORWARD way? (y/n) ", "yn") != "y":
        print("Run ~/beepo drive-setup again and watch carefully which way each one turns.")
        sys.exit(1)
    rate = pulses / 2.0
    set_env({"ENC_RATE": f"{rate:.0f}" if rate > 20 else "0"})
    print("Encoders work: Beepo can tell when it's stuck." if rate > 20
          else "The encoders didn't count, so Beepo can't tell when it's stuck. It will still drive.")
    print("\nNow a right turn, then a left turn.")
    d._run(DRIVE_POWER, -DRIVE_POWER, TURN_S, d.gen)
    time.sleep(0.5)
    d._run(-DRIVE_POWER, DRIVE_POWER, TURN_S, d.gen)
    print("\nAll set. Try it on the floor with:  ~/beepo drive   (keyboard), then restart Beepo:")
    print("  ~/beepo stop; ~/beepo start      and say: Hey Beepo, go forward / turn left / go exploring / stop")


def keyboard():
    import termios
    import tty
    try:
        d = Driver(Board())
    except Exception as e:
        print(f"Can't talk to the motor board: {e}. Run ~/beepo drive-setup first.")
        sys.exit(1)
    print("w forward, s back, a left, d right, space stop, q quit. Each press moves a short bit; hold to keep going.")
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            c = sys.stdin.read(1).lower()
            p = DRIVE_POWER
            moves = {"w": (p, p), "s": (-p, -p), "a": (-p, p), "d": (p, -p)}
            if c == "q":
                break
            if c in moves:
                d.until = time.time() + 0.6  # key repeat keeps it going
                d.tracks(*moves[c])
            elif c == " ":
                d.stop()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        d.stop()


def stop_motors():
    try:
        Board().pwm([0, 0, 0, 0])
        print("Motors stopped.")
    except Exception as e:
        print(f"Couldn't reach the motor board: {e}")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "keyboard"
    {"setup": setup, "keyboard": keyboard, "stop": stop_motors}.get(cmd, keyboard)()
