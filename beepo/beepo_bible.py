"""Beepo's Bible: the King James Version, stored on the Pi, so verses are quoted exactly instead of from memory.

    python beepo_bible.py build                 download the KJV (public domain) and build the search database
    python beepo_bible.py "John 3:16"           look something up, the same way Beepo does
    python beepo_bible.py "who was Goliath"
"""
import json
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

DB = Path.home() / "jansky-v2" / "models" / "beepo" / "kjv.db"
SOURCE = "https://raw.githubusercontent.com/thiagobodruk/bible/master/json/en_kjv.json"
MAX_READ = 10     # verses read aloud at once
MAX_CONTEXT = 5   # verses handed to the AI for a question

BOOKS = ["Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy", "Joshua", "Judges", "Ruth", "1 Samuel",
         "2 Samuel", "1 Kings", "2 Kings", "1 Chronicles", "2 Chronicles", "Ezra", "Nehemiah", "Esther", "Job",
         "Psalms", "Proverbs", "Ecclesiastes", "Song of Solomon", "Isaiah", "Jeremiah", "Lamentations", "Ezekiel",
         "Daniel", "Hosea", "Joel", "Amos", "Obadiah", "Jonah", "Micah", "Nahum", "Habakkuk", "Zephaniah", "Haggai",
         "Zechariah", "Malachi", "Matthew", "Mark", "Luke", "John", "Acts", "Romans", "1 Corinthians",
         "2 Corinthians", "Galatians", "Ephesians", "Philippians", "Colossians", "1 Thessalonians",
         "2 Thessalonians", "1 Timothy", "2 Timothy", "Titus", "Philemon", "Hebrews", "James", "1 Peter", "2 Peter",
         "1 John", "2 John", "3 John", "Jude", "Revelation"]
ALIASES = {"psalm": "Psalms", "song of songs": "Song of Solomon", "songs": "Song of Solomon",
           "revelations": "Revelation", "acts of the apostles": "Acts", "the acts": "Acts"}

# Questions that sound like they're about the Bible get a search, even without a verse reference.
BIBLE_WORDS = re.compile(
    r"\b(bible|scripture|verses?|gospels?|jesus|christ|god|lord|psalms?|proverbs?|apostles?|disciples?|prophets?|"
    r"moses|noah|ark|abraham|isaac|jacob|joseph|david|goliath|solomon|jonah|daniel|adam|eve|eden|cain|abel|"
    r"elijah|samson|ruth|esther|paul|peter|mary|pharaoh|commandments?|parables?|heaven|angels?|sabbath|"
    r"creation|flood|exodus|genesis|revelation|israel|egypt|bethlehem|jerusalem|pray(?:er)?)\b", re.I)
# A verse reference only counts when the question is asking for one ("how many numbers 1 2 3" isn't).
ASKS_FOR_VERSE = re.compile(r"\b(read|say|says|said|verses?|chapter|quote|recite|bible|psalm|look up|find)\b", re.I)
EXPLAIN = re.compile(r"\b(mean|meaning|explain|why|about|understand|teach|lesson)\b", re.I)
# Famous stories, so a question like "why did God send the flood" gets the right passage, not just matching words.
TOPICS = [
    (r"flood|noah|ark\b|rainbow", [("Genesis", 6, 5, 8), ("Genesis", 6, 13, 14), ("Genesis", 9, 13, 15)]),
    (r"goliath", [("1 Samuel", 17, 4, 4), ("1 Samuel", 17, 45, 45), ("1 Samuel", 17, 49, 50)]),
    (r"jonah|whale|big fish", [("Jonah", 1, 1, 3), ("Jonah", 1, 17, 17), ("Jonah", 2, 10, 10)]),
    (r"ten commandments|the commandments", [("Exodus", 20, 3, 17)]),
    (r"creation|creat(e|ed) the world|made the world|in the beginning|seven days", [("Genesis", 1, 1, 5), ("Genesis", 2, 2, 3)]),
    (r"lord'?s prayer|our father|how (do i|to|should i) pray", [("Matthew", 6, 9, 13)]),
    (r"christmas|jesus (was )?born|birth of jesus|shepherds|manger", [("Luke", 2, 7, 14)]),
    (r"easter|resurrect|rose (again|from)|empty tomb", [("Matthew", 28, 5, 7)]),
    (r"lions'? den|daniel", [("Daniel", 6, 16, 16), ("Daniel", 6, 22, 22)]),
    (r"golden rule", [("Matthew", 7, 12, 12)]),
    (r"love is|what is love|charity", [("1 Corinthians", 13, 4, 7)]),
    (r"armou?r of god", [("Ephesians", 6, 11, 17)]),
    (r"beatitudes|blessed are", [("Matthew", 5, 3, 10)]),
    (r"prodigal|lost son", [("Luke", 15, 11, 24)]),
    (r"good samaritan|samaritan", [("Luke", 10, 30, 37)]),
    (r"coat of many colou?rs|joseph", [("Genesis", 37, 3, 4), ("Genesis", 50, 20, 20)]),
    (r"red sea|parted", [("Exodus", 14, 21, 22)]),
    (r"burning bush", [("Exodus", 3, 2, 5)]),
    (r"babel", [("Genesis", 11, 4, 9)]),
    (r"adam|eve|eden|forbidden fruit|serpent", [("Genesis", 2, 7, 8), ("Genesis", 3, 1, 6)]),
    (r"abraham|isaac", [("Genesis", 22, 1, 2), ("Genesis", 22, 11, 13)]),
    (r"samson", [("Judges", 16, 17, 17), ("Judges", 16, 28, 30)]),
    (r"elijah", [("1 Kings", 18, 36, 39)]),
    (r"baby moses|moses.*(basket|river|born)", [("Exodus", 2, 1, 10)]),
    (r"loaves|fishes|feed(ing)? (the )?(5|five) thousand", [("John", 6, 9, 13)]),
    (r"water (in)?to wine", [("John", 2, 7, 10)]),
    (r"walk(ed|s)? on (the )?water", [("Matthew", 14, 25, 29)]),
    (r"zacchaeus|zacchaeus", [("Luke", 19, 2, 6)]),
    (r"cain|abel", [("Genesis", 4, 2, 9)]),
    (r"lost sheep", [("Luke", 15, 4, 7)]),
    (r"twelve disciples|12 disciples|apostles", [("Matthew", 10, 2, 4)]),
    (r"last supper", [("Luke", 22, 19, 20)]),
    (r"shepherd", [("Psalms", 23, 1, 6)]),
]

STOP = set("""a an and are as at be but by can could did do does for from had has have he her him his how i if in
into is it its me my no not of on or our she so tell than that the their them then there these they this to
us was we were what when where which who whom why will with would you your about bible say says said verse
verses beepo hey please know read story god lord send sent did happen happened""".split())

ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                   "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if i > 1}
ORDINALS = {"first": "1", "1st": "1", "second": "2", "2nd": "2", "third": "3", "3rd": "3"}


def words_to_digits(text):
    """'john three sixteen' -> 'john 3 16', 'psalm one hundred and nineteen' -> 'psalm 119'."""
    out, num = [], None
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?|[:\-]", text.lower())
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if w == "hundred" and num is not None:
            num *= 100
        elif w == "and" and num is not None and num >= 100 and (nxt in ONES or nxt in TENS):
            continue
        elif w in TENS and (num is None or num % 100 == 0 and num >= 100):
            num = (num or 0) + TENS[w]
        elif w in ONES and (num is None or (num % 10 == 0 and num % 100 != 0 and ONES[w] < 10)
                            or (num >= 100 and num % 100 == 0)):
            num = (num or 0) + ONES[w]
        else:
            if num is not None:
                out.append(str(num))
                num = None
            if w in ONES:
                num = ONES[w]
            elif w in TENS:
                num = TENS[w]
            else:
                out.append(w)
    if num is not None:
        out.append(str(num))
    return " ".join(out)


def _book_pattern():
    names = {b.lower(): b for b in BOOKS}
    names.update(ALIASES)
    for b in BOOKS:  # "first john", "1st john", "one john"
        m = re.match(r"(\d) (.+)", b)
        if m:
            for spoken in ("first second third".split()[int(m[1]) - 1], m[1]):
                names[f"{spoken} {m[2].lower()}"] = b
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    return names, re.compile(
        rf"\b({alt})\s+(?:chapter\s+)?(\d+)(?:\s*(?::|verses?|v)?\s*(\d+)(?:\s*(?:-|to|through|and)\s*(\d+))?)?\b")


NAMES, REF = _book_pattern()


def spoken_book(book):
    return book.replace("Psalms", "Psalm").replace("1 ", "First ").replace("2 ", "Second ").replace("3 ", "Third ")


def tidy(text):
    return re.sub(r"\s+([,.;:!?])", r"\1", text).replace("’", "'")


def for_speech(text):
    return tidy(text).replace("LORD", "Lord").replace("GOD", "God")


class Bible:
    def __init__(self, path=None):
        self.db = sqlite3.connect(str(path or DB), check_same_thread=False)

    def verses(self, book, chapter, first=None, last=None):
        q = "SELECT verse, text FROM verses WHERE book=? AND chapter=?"
        args = [book, chapter]
        if first:
            q += " AND verse BETWEEN ? AND ?"
            args += [first, last or first]
        return self.db.execute(q + " ORDER BY verse", args).fetchall()

    def search(self, text, n=MAX_CONTEXT):
        words = [w for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP and len(w) > 2]
        if not words:
            return []
        q = " OR ".join(f'"{w}"' for w in words)
        return self.db.execute(
            "SELECT book, chapter, verse, verses.text FROM fts JOIN verses ON verses.id = fts.rowid "
            "WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT ?", (q, n)).fetchall()

    def find_reference(self, text):
        m = REF.search(words_to_digits(text))
        if not m or not (ASKS_FOR_VERSE.search(text) or EXPLAIN.search(text) or len(text.split()) <= 5):
            return None
        book = NAMES[m[1]]
        chapter, first, last = int(m[2]), m[3] and int(m[3]), m[4] and int(m[4])
        if book == "John" and re.search(r"\b(first|second|third|[123])\s+john\b", words_to_digits(text)):
            return None  # "1 John" handled by its own name; never mistake it for John
        rows = self.verses(book, chapter, first, last)
        return (book, chapter, first, last, rows) if rows else None

    def handle(self, text):
        """('read', [sentences to say]) to read verses straight out,
        ('context', passages) to give the AI real verses for a question, or None."""
        ref = self.find_reference(text)
        if ref:
            book, chapter, first, last, rows = ref
            passages = "\n".join(f"{book} {chapter}:{v} {tidy(t)}" for v, t in rows[:MAX_READ])
            if EXPLAIN.search(text):
                return "context", passages
            where = f"{spoken_book(book)} {chapter}" if not first else f"{spoken_book(book)} chapter {chapter}"
            if first:
                where += f", verse {first}" if not last or last == first else f", verses {first} to {last}"
            say = [where + "."] + [for_speech(t) for _, t in rows[:MAX_READ]]
            if len(rows) > MAX_READ:
                say.append(f"That's the first {MAX_READ} verses. There are {len(rows)} in this chapter.")
            return "read", say
        rows = []
        for pattern, refs in TOPICS:
            if re.search(pattern, text, re.I):
                for book, chapter, first, last in refs:
                    rows += [(book, chapter, v, t) for v, t in self.verses(book, chapter, first, last)]
                break
        if not rows and BIBLE_WORDS.search(text):
            rows = self.search(text)
        if rows:
            return "context", "\n".join(f"{b} {c}:{v} {tidy(t)}" for b, c, v, t in rows[:12])
        return None


def build():
    print("Downloading the King James Bible...")
    data = json.loads(urllib.request.urlopen(SOURCE, timeout=60).read().decode("utf-8-sig"))
    count = sum(len(c) for b in data for c in b["chapters"])
    if len(data) != 66 or count != 31102 or [b["name"] for b in data] != BOOKS:
        raise SystemExit(f"Unexpected file: {len(data)} books, {count} verses. Not building.")
    DB.parent.mkdir(parents=True, exist_ok=True)
    tmp = DB.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(str(tmp))
    db.execute("CREATE TABLE verses (id INTEGER PRIMARY KEY, book TEXT, chapter INT, verse INT, text TEXT)")
    db.executemany("INSERT INTO verses (book, chapter, verse, text) VALUES (?, ?, ?, ?)",
                   ((b["name"], c + 1, v + 1, t) for b in data
                    for c, ch in enumerate(b["chapters"]) for v, t in enumerate(ch)))
    db.execute("CREATE INDEX ref ON verses (book, chapter, verse)")
    db.execute("CREATE VIRTUAL TABLE fts USING fts5(text, content='verses', content_rowid='id', "
               "tokenize='porter unicode61')")
    db.execute("INSERT INTO fts (rowid, text) SELECT id, text FROM verses")
    db.commit()
    db.close()
    tmp.replace(DB)
    check = Bible().verses("John", 3, 16)[0][1]
    assert check.startswith("For God so loved the world"), check
    print(f"Done: {count} verses in {DB}")


if __name__ == "__main__":
    if sys.argv[1:] == ["build"]:
        build()
    elif sys.argv[1:]:
        print(Bible().handle(" ".join(sys.argv[1:])))
    else:
        print(__doc__)
