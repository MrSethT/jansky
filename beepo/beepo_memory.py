"""Beepo's long-term memory, kept on the Pi in ~/jansky-v2/models/beepo/memory.db (SQLite).

Two kinds of memory:
  talks  every question and Beepo's answer, with the time. Searched for each new question, and the best
         one or two matches are handed to the brain, so Beepo can say "last time you asked about sharks...".
  facts  things about Parker: "remember that my dog is called Max", "my favourite colour is green",
         "I love Minecraft". Saved straight from what he says (no AI guessing), used when they fit.

Only a few short memories go to the brain each time: the small HAT models get muddled by long prompts.

    ~/beepo memory            show the facts and the latest talks
    ~/beepo memory forget X   forget every fact and talk that mentions X
    ~/beepo memory clear      forget everything (asks first)

Voice: "remember that ...", "what do you remember about me?", "what did we talk about yesterday?",
"forget that" (the last fact).
"""
import datetime
import os
import re
import sqlite3
import sys
from pathlib import Path

MODELS = Path(os.environ.get("MODELS", Path.home() / "jansky-v2" / "models"))
DB = MODELS / "beepo" / "memory.db"
CHILD = os.environ.get("CHILD", "Parker")

STOP = set("""a an and are as at be because been but by can could did do does doing for from had has have how i
if in into is it its just like make me more most my no not now of on or our please say so some tell than that the
their them then there these they this to too up us very was we were what when where which who why will with would
you your yeah yes ok okay hey hi hello beepo really much many about know think want go going get got thing things
one two lot little big good""".split())


def words(text):
    return [w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 2 and w not in STOP]


def _db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, check_same_thread=False)  # used from Beepo's answer threads
    con.executescript("""
        CREATE TABLE IF NOT EXISTS talks(id INTEGER PRIMARY KEY, at TEXT, asked TEXT, answered TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS talks_fts USING fts5(asked, answered, content='talks', content_rowid='id',
                                                               tokenize='porter');
        CREATE TRIGGER IF NOT EXISTS talks_ai AFTER INSERT ON talks BEGIN
            INSERT INTO talks_fts(rowid, asked, answered) VALUES (new.id, new.asked, new.answered); END;
        CREATE TRIGGER IF NOT EXISTS talks_ad AFTER DELETE ON talks BEGIN
            INSERT INTO talks_fts(talks_fts, rowid, asked, answered) VALUES ('delete', old.id, old.asked, old.answered); END;
        CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, at TEXT, fact TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT, said TEXT);
    """)
    return con


def _person(text):
    """'my dog is Max' -> "Parker's dog is Max"."""
    t = " " + text.strip().rstrip(".!?") + " "
    for a, b in ((" my ", f" {CHILD}'s "), (" I'm ", f" {CHILD} is "), (" I am ", f" {CHILD} is "),
                 (" I don't ", f" {CHILD} doesn't "), (" I do not ", f" {CHILD} does not "),
                 (" I really like ", f" {CHILD} really likes "), (" I really love ", f" {CHILD} really loves "),
                 (" I like ", f" {CHILD} likes "), (" I love ", f" {CHILD} loves "), (" I hate ", f" {CHILD} hates "),
                 (" I have ", f" {CHILD} has "), (" I've ", f" {CHILD} has "), (" I was ", f" {CHILD} was "),
                 (" I ", f" {CHILD} "), (" me ", f" {CHILD} "), (" mine ", f" {CHILD}'s ")):
        t = re.sub(re.escape(a), b, t, flags=re.I)
    t = t.strip()
    return t[0].upper() + t[1:] if t else t


FACT_PATTERNS = [
    re.compile(r"\b(?:please )?remember (?:that )?(.{4,})", re.I),
    re.compile(r"\b(my (?:favou?rite|best) [\w ]{2,25}? (?:is|are) .{2,})", re.I),
    re.compile(r"\b(my (?:name|dog|cat|pet|fish|hamster|brother|sister|mom|mum|dad|friend|best friend|teacher|"
               r"school|birthday)(?:'s name)? (?:is|are|was) .{2,})", re.I),
    re.compile(r"\b(I (?:really )?(?:like|love|hate|don't like|do not like) (?!you\b|it\b|that\b|this\b).{3,})", re.I),
    re.compile(r"\b(I(?:'m| am) (?:in|on|at|good at|bad at|learning|building|making|scared of|afraid of) .{3,})", re.I),
    re.compile(r"\b(I have (?:a|an|two|three) .{3,})", re.I),
]


# Things that happen or are planned: "we're going to dinner at Chick-fil-A tonight", "I went swimming".
# Saved with the time they were said, so "what did we have for dinner?" can be answered later.
EVENT_PATTERNS = [
    re.compile(r"\b((?:we|i|mom|mum|dad|grandma|grandpa|nana|papa)(?:'re| are| were|'ll| will|'m| am| is)? "
               r"(?:going|gonna|went|go|had|have|having|ate|eat|eating|got|get|saw|see|seeing|visited|visiting|"
               r"played|playing|did|made|making|watched|watching|bought|found|lost|won|finished|started)\b.{3,})",
               re.I),
    re.compile(r"\b((?:today|tonight|tomorrow|yesterday|this (?:morning|afternoon|evening|weekend)|last night) "
               r".{6,})", re.I),
]
PAST_CUES = re.compile(r"\b(did|do|does|had|have|went|go|going|ate|eat|today|tonight|tomorrow|yesterday|earlier|"
                       r"we|us|our|when|where|what time|plan|plans|happened)\b", re.I)


class Memory:
    def __init__(self):
        self.con = _db()
        self.last_fact = None

    # ---- saving ----
    def save_talk(self, asked, answered):
        if asked and answered:
            self.con.execute("INSERT INTO talks(at, asked, answered) VALUES (?,?,?)",
                             (datetime.datetime.now().isoformat(timespec="seconds"), asked, answered))
            self.con.commit()

    def notice(self, text):
        """Save any facts and events in what Parker said. Returns (fact, explicit) for the first fact."""
        for pat in EVENT_PATTERNS:
            m = pat.search(text or "")
            if m and not re.match(r"\W*(what|when|where|why|how|who|which|did|do|does|are|is|can|will)\b",
                                  text, re.I):  # a question isn't news
                said = re.split(r"[.!?]", m.group(1))[0].strip()
                if len(said.split()) >= 3:
                    self.con.execute("INSERT INTO events(at, said) VALUES (?,?)",
                                     (datetime.datetime.now().isoformat(timespec="seconds"), said))
                    self.con.commit()
                    break
        return self._notice_fact(text)

    def _notice_fact(self, text):
        for i, pat in enumerate(FACT_PATTERNS):
            m = pat.search(text or "")
            if m:
                fact = _person(re.split(r"\b(?:and then|but|because|so)\b|[.!?]", m.group(1))[0])
                if len(fact.split()) >= 3:
                    self.con.execute("INSERT OR REPLACE INTO facts(at, fact) VALUES (?,?)",
                                     (datetime.datetime.now().isoformat(timespec="seconds"), fact))
                    self.con.commit()
                    self.last_fact = fact
                    return fact, i == 0
        return None, False

    # ---- recalling ----
    def recall(self, text, already=()):
        """A few short memories that fit this question, as text for the brain, or ''.
        already: questions the brain can already see in this conversation (not repeated)."""
        keys = words(text)
        about_me = re.search(r"\b(about me|my|remember|last time|before|earlier|told you|yesterday|do you know)\b",
                             text or "", re.I)
        past = PAST_CUES.search(text or "")
        lines = []
        since = (datetime.datetime.now() - datetime.timedelta(days=3)).isoformat()
        events = self.con.execute("SELECT at, said FROM events WHERE at >= ? ORDER BY id DESC LIMIT 30",
                                  (since,)).fetchall()
        fitting = [(at, said) for at, said in events if set(keys) & set(words(said))]
        if past and not fitting:
            fitting = events[:2]  # "what did we do today?": the latest news, even without a shared word
        for at, said in fitting[:3]:
            t = datetime.datetime.fromisoformat(at)
            lines.append(f"{when(at)} at {t:%-I:%M %p} you were told: \"{said}\"")
        facts = [r[0] for r in self.con.execute("SELECT fact FROM facts ORDER BY id DESC LIMIT 200")]
        scored = sorted(((len(set(keys) & set(words(f))), f) for f in facts), reverse=True)
        lines += [f for s, f in scored[:3] if s > 0]
        if about_me and len(lines) < 3:
            lines += [f for f in facts[:5] if f not in lines][:3 - len(lines)]
        if keys:
            q = " OR ".join(f'"{k}"' for k in keys[:8])
            try:
                rows = self.con.execute(
                    "SELECT t.at, t.asked, t.answered, bm25(talks_fts) FROM talks_fts JOIN talks t ON t.id = talks_fts.rowid "
                    "WHERE talks_fts MATCH ? ORDER BY bm25(talks_fts) LIMIT 6", (q,)).fetchall()
            except sqlite3.OperationalError:
                rows = []
            rows = [r for r in rows if r[1] not in already and r[1] != text][:2]
            for at, asked, answered, score in rows:
                shared = set(keys) & set(words(asked + " " + answered))
                if len(shared) >= (1 if (about_me or past) else 2):
                    lines.append(f"{when(at)}, {CHILD} asked \"{asked[:90]}\" and you said \"{answered[:140]}\"")
        return "\n".join(f"- {l}" for l in lines[:6])

    def facts_spoken(self, n=4):
        facts = [r[0] for r in self.con.execute("SELECT fact FROM facts ORDER BY id DESC LIMIT ?", (n,))]
        if not facts:
            return f"I don't know much about you yet, {CHILD}. Tell me things, like your favourite animal!"
        return "I remember that " + "; and ".join(to_you(f) for f in facts) + "."

    def topics_on(self, day):
        start, end = day.isoformat(), (day + datetime.timedelta(days=1)).isoformat()
        asked = [r[0] for r in self.con.execute("SELECT asked FROM talks WHERE at >= ? AND at < ? ORDER BY id",
                                                (start, end))]
        topics = []
        for a in asked:
            k = words(a)
            if k:
                t = " ".join(k[:3])
                if t not in topics:
                    topics.append(t)
        return topics[:6]

    def forget_last(self):
        if not self.last_fact:
            return False
        self.con.execute("DELETE FROM facts WHERE fact = ?", (self.last_fact,))
        self.con.commit()
        self.last_fact = None
        return True

    # ---- voice ----
    def command(self, text):
        """Memory questions answered straight from the database. Returns what to say, or None."""
        t = (text or "").lower()
        if re.search(r"\bforget (that|it|what i (just )?said)\b", t):
            return "Okay, I forgot it." if self.forget_last() else "There's nothing new to forget."
        if re.search(r"\bwhat do you (remember|know) about me\b|\bwhat have i told you\b|\bdo you remember me\b", t):
            return self.facts_spoken()
        m = re.search(r"\bwhat (did|have) (we|i) (talk|talked|chat|chatted|say|said|ask|asked)( you)?( about)? ?"
                      r"(yesterday|today|last time|before)?", t)
        if m:
            today = datetime.date.today()
            which = m.group(6) or "last time"
            if which in ("last time", "before"):
                row = self.con.execute("SELECT at FROM talks WHERE at < ? ORDER BY id DESC LIMIT 1",
                                       (today.isoformat(),)).fetchone()
                day = datetime.date.fromisoformat(row[0][:10]) if row else today
            else:
                day = today - datetime.timedelta(days=1) if which == "yesterday" else today
            topics = self.topics_on(day)
            if not topics:
                return "I don't remember talking then."
            label = "Today" if day == today else "Yesterday" if day == today - datetime.timedelta(days=1) \
                else f"On {day:%A}"
            return f"{label} we talked about " + ", ".join(topics[:-1]) + (" and " if len(topics) > 1 else "") \
                + topics[-1] + "."
        m = re.match(r"\W*(?:please )?remember (?:that )?", t)
        if m:
            fact, _ = self.notice(text)
            return "Okay, I'll remember that." if fact else None
        return None


def to_you(fact):
    """Say a fact back to Parker: "Parker's dog is Max" -> "your dog is Max"."""
    swaps = {"'s": "your", " is": "you are", " was": "you were", " has": "you have", " doesn't": "you don't",
             " does not": "you do not", " really likes": "you really like", " really loves": "you really love",
             " likes": "you like", " loves": "you love", " hates": "you hate"}
    for tail, said in swaps.items():
        fact = re.sub(rf"\b{re.escape(CHILD)}{re.escape(tail)}\b", said, fact)
    return re.sub(rf"\b{re.escape(CHILD)}\b", "you", fact)


def when(at):
    d = datetime.date.fromisoformat(at[:10])
    today = datetime.date.today()
    if d == today:
        return "Earlier today"
    if d == today - datetime.timedelta(days=1):
        return "Yesterday"
    if (today - d).days < 7:
        return f"On {d:%A}"
    return f"On {d:%B} {d.day}"


def cli():
    con = _db()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "clear":
        if input("Forget EVERYTHING Beepo remembers? Type yes: ").strip().lower() == "yes":
            con.executescript("DELETE FROM talks; DELETE FROM facts; DELETE FROM events; "
                              "INSERT INTO talks_fts(talks_fts) VALUES('rebuild');")
            con.commit()
            print("Beepo's memory is empty.")
        return
    if cmd == "forget" and len(sys.argv) > 2:
        w = " ".join(sys.argv[2:])
        n1 = con.execute("DELETE FROM facts WHERE fact LIKE ?", (f"%{w}%",)).rowcount
        n2 = con.execute("DELETE FROM talks WHERE asked LIKE ? OR answered LIKE ?", (f"%{w}%", f"%{w}%")).rowcount
        n2 += con.execute("DELETE FROM events WHERE said LIKE ?", (f"%{w}%",)).rowcount
        con.commit()
        print(f"Forgot {n1} facts and {n2} talks mentioning {w!r}.")
        return
    facts = con.execute("SELECT at, fact FROM facts ORDER BY id").fetchall()
    print(f"Facts ({len(facts)}):")
    for at, f in facts:
        print(f"  {at[:10]}  {f}")
    events = con.execute("SELECT at, said FROM events ORDER BY id DESC LIMIT 15").fetchall()
    print(f"\nNews and plans (newest {len(events)}):")
    for at, said in reversed(events):
        print(f"  {at[5:16].replace('T', ' ')}  {said}")
    total = con.execute("SELECT count(*) FROM talks").fetchone()[0]
    print(f"\nTalks ({total}), newest 15:")
    for at, a, b in reversed(con.execute("SELECT at, asked, answered FROM talks ORDER BY id DESC LIMIT 15").fetchall()):
        print(f"  {at[5:16].replace('T', ' ')}  {CHILD}: {a[:70]}\n{'':20}Beepo: {b[:70]}")
    print("\nForget something:  ~/beepo memory forget <word>      Forget everything:  ~/beepo memory clear")


if __name__ == "__main__":
    cli()
