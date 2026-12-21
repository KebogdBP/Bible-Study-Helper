"""Offline primary-text and cross-reference retrieval."""

from itertools import groupby
from pathlib import Path
import math
import re
import sqlite3

from .reference import BOOKS, OLD_TESTAMENT, Passage

# Traditional literary groupings. The analysis prompt requires authorship qualifications.
AUTHOR_GROUPS = (
    {"Matt"}, {"Luke","Acts"}, {"John","1John","2John","3John","Rev"},
    {"Rom","1Cor","2Cor","Gal","Eph","Phil","Col","1Thess","2Thess","1Tim","2Tim","Titus","Phlm"},
    {"Gen","Exod","Lev","Num","Deut"}, {"1Pet","2Pet"}, {"Jer","Lam"},
)


def terms(text):
    return re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е"))


def chunks(values, count):
    if len(values) <= count:
        return values
    return [values[round(i * (len(values) - 1) / (count - 1))] for i in range(count)]


def short_ref(book, chapter, verse):
    return f"{book} {chapter}:{verse}"


class PassageError(ValueError):
    pass


class Corpus:
    def __init__(self, path: str | Path):
        db = Path(path).resolve().as_uri() + "?mode=ro"
        self.db = sqlite3.connect(db, uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.execute("SELECT text FROM scripture LIMIT 1").fetchone()
        self.quote_cache = None

    def rows(self, sql, *params):
        return self.db.execute(sql, params).fetchall()

    def book(self, book):
        return self.rows(
            "SELECT chapter, verse, text, edition FROM scripture WHERE book=? ORDER BY chapter, verse", book
        )

    def aligned(self, book, chapter, verse):
        return self.rows(
            """SELECT kc, kv FROM verse_alignment
               WHERE book=? AND chapter=? AND verse=? ORDER BY kc,kv""", book, chapter, verse
        )

    def from_kjv(self, book, chapter, verse):
        return self.rows(
            """SELECT chapter,verse FROM verse_alignment
               WHERE book=? AND kc=? AND kv=? ORDER BY chapter,verse""", book, chapter, verse
        )

    def native_passage(self, passage):
        if passage.scheme != "kjv" or passage.chapter is None:
            return passage
        book = passage.book
        if passage.verse is None:
            last = passage.end_chapter or passage.chapter
            starts = self.rows("SELECT chapter,verse FROM verse_alignment WHERE book=? AND kc=? ORDER BY kv LIMIT 1",
                               book, passage.chapter)
            ends = self.rows("SELECT chapter,verse FROM verse_alignment WHERE book=? AND kc=? ORDER BY kv DESC LIMIT 1",
                             book, last)
        else:
            starts = self.from_kjv(book, passage.chapter, passage.verse)
            ends = self.from_kjv(book, passage.end_chapter or passage.chapter, passage.end_verse or passage.verse)
        if not (starts and ends):
            raise PassageError("Не удалось сопоставить этот номер стиха с русским изданием. Пришлите ссылку в нумерации Синодального перевода.")
        c, v = starts[0]
        ec, ev = ends[-1]
        if (c, v) == (ec, ev):
            return Passage(book, c, v)
        whole = self.book(book)
        start_of_chapter = next(row["verse"] for row in whole if row["chapter"] == c)
        end_of_chapter = next(row["verse"] for row in reversed(whole) if row["chapter"] == ec)
        if passage.verse is None and (v, ev) == (start_of_chapter, end_of_chapter):
            return Passage(book, c, end_chapter=ec if ec != c else None)
        return Passage(book, c, v, ec, ev)

    def range(self, passage):
        p = self.native_passage(passage)
        book = self.book(p.book)
        if not book:
            raise PassageError("Этой книги пока нет в подключённом корпусе.")
        if p.chapter is None:
            return p, book, 0, len(book)
        start = (p.chapter, p.verse or 0)
        end = (p.end_chapter or p.chapter, p.end_verse or (p.verse if p.end_chapter is None else 0) or math.inf)
        keys = [(row["chapter"], row["verse"]) for row in book]
        chapters = set(c for c, v in keys)
        if (p.chapter not in chapters or end[0] not in chapters or end < start
                or (p.verse is not None and start not in keys)
                or (p.end_verse is not None and end not in keys)):
            raise PassageError(f"В подключённом издании нет такого отрывка: {p.title}. Проверьте главу и стихи.")
        low = next(i for i, key in enumerate(keys) if key >= start)
        high = len(keys) - next(i for i, key in enumerate(reversed(keys)) if key <= end)
        return p, book, low, high

    def identify_quote(self, text):
        query = terms(text)
        if len(query) < 3 or len(query) > 1600:
            return None
        if self.quote_cache is None:
            self.quote_cache = {}
            rows = self.rows("SELECT book, chapter,verse,text FROM scripture ORDER BY book,chapter,verse")
            for book, lines in groupby(rows, lambda row: row["book"]):
                indexes, words = [], []
                for item in lines:
                    words_here = terms(item["text"])
                    indexes.extend([(item["chapter"], item["verse"])] * len(words_here))
                    words.extend(words_here)
                self.quote_cache[book] = (" " + " ".join(words) + " ", indexes)
        key = " " + " ".join(query) + " "
        resolved = []
        for book, (content, refs) in self.quote_cache.items():
            first = content.find(key)
            if first < 0:
                continue
            if content.find(key, first + 1) >= 0:
                return None
            start_index = content.count(" ", 0, first)
            c, v = refs[start_index]
            ec, ev = refs[start_index + len(query) - 1]
            resolved.append(Passage(book, c, v, ec, ev) if (c, v) != (ec, ev) else Passage(book, c, v))
            if len(resolved) > 1:
                return None
        return resolved[0] if resolved else None

    def original(self, book, c, v):
        if book in OLD_TESTAMENT:
            rows = self.rows(
                """SELECT DISTINCT w.* FROM rst_verses r JOIN words w ON
                   w.book=r.book AND w.heb_chapter=r.heb_chapter AND w.heb_verse=r.heb_verse
                   WHERE r.book=? AND r.chapter=? AND r.verse=?
                   ORDER BY w.heb_chapter,w.heb_verse,w.position,w.id""", book, c, v
            )
            if not rows:
                return None
            # Ketiv/Qere alternatives are annotated by STEPBible. Keep one reading with its label.
            words = [w for w in rows if not w["text_type"].startswith("K(")]
            language = "/".join(l for tag, l in (("H", "иврит"), ("A", "арамейский"))
                                if any(w["morph_raw"].startswith(tag) for w in words)) or "масоретский текст"
            edition = f"STEPBible TAHOT, {language}"
        else:
            aligned = [(row["kc"], row["kv"]) for row in self.aligned(book, c, v)]
            # TAGNT uses English (NRSV) slots. These verses split differently in KJV.
            special = {
                ("2Cor", 13, 13): [(13, 12)], ("2Cor", 13, 14): [(13, 13)],
                ("3John", 1, 14): [(1, 14), (1, 15)],
                ("Rev", 13, 1): [(12, 18), (13, 1)],
            }
            if book == "3John" and c == 1 and v in {14, 15}:
                aligned = [(1, v)]
                special = {}
            rows = [w for kc,kv in aligned
                    for sc,sv in special.get((book,kc,kv), [(kc,kv)])
                    for w in self.rows("SELECT * FROM words WHERE book=? AND chapter=? AND verse=? ORDER BY position,id",
                                       book, sc, sv)]
            if not rows:
                return None
            words = [w for w in rows if re.search("[Nn]", w["text_type"])]
            edition = "STEPBible TAGNT, греческий Nestle–Aland"
            if not words:
                words = [w for w in rows if re.search("[Kk]", w["text_type"])] or rows
                edition = "STEPBible TAGNT, традиционное чтение (в основном тексте Nestle–Aland отсутствует)"
        tokens = [f'{w["original"]} [{w["lemma"] or w["strong"] or "—"}; {w["morph_raw"]}; {w["gloss"]}]'
                  for w in words]
        coordinates = (
            sorted({(w["heb_chapter"], w["heb_verse"]) for w in words}) if book in OLD_TESTAMENT
            else sorted({(w["chapter"], w["verse"]) for w in words})
        )
        return {"source": edition, "original_numbering": coordinates, "tagged_words": " ".join(tokens)}

    def translation(self, book, c, v):
        rows = self.rows(
            """SELECT t.text FROM verse_alignment a JOIN translation_verses t
               ON t.book=a.book AND t.chapter=a.kc AND t.verse=a.kv
               WHERE a.book=? AND a.chapter=? AND a.verse=? AND t.version='darby'
               ORDER BY a.kc,a.kv""", book, c, v
        )
        return " ".join(row["text"] for row in rows) or None

    def related(self, book, chapter, verse, end_verse=None):
        rows = self.rows(
            """SELECT chapter,verse,text,edition FROM scripture
               WHERE book=? AND chapter=? AND verse BETWEEN ? AND ? ORDER BY verse""",
            book, chapter, verse, min(end_verse or verse, verse + 5)
        )
        return self.lines(book, rows)

    @staticmethod
    def lines(book, rows):
        return [{"ref": short_ref(book,row["chapter"],row["verse"]), "text": row["text"],
                 "edition": row["edition"]} for row in rows]

    def xrefs(self, book, rows):
        ranked = {}
        for row in chunks(rows, 20):
            for kc,kv in self.aligned(book, row["chapter"], row["verse"]):
                pairs = self.rows(
                    "SELECT target, votes FROM links WHERE book=? AND chapter=? AND verse=? ORDER BY votes DESC LIMIT 20",
                    book,kc,kv)
                for target, votes in pairs:
                    ranked[target] = max(votes, ranked.get(target, 0))
        result = []
        coverage = {}
        same_author = next((group - {book} for group in AUTHOR_GROUPS if book in group), set())
        for target in sorted(ranked, key=ranked.get, reverse=True):
            first, _, last = target.partition("-")
            parts = first.split(".")
            if len(parts) != 3 or parts[0] not in BOOKS:
                continue
            target_book, c, v = parts
            if target_book == book:
                category = "same_book"
            elif target_book in same_author:
                category = "traditionally_same_author"
            else:
                category = "OT" if target_book in OLD_TESTAMENT else "NT"
            if coverage.get(category, 0) >= 4:
                continue
            native = self.from_kjv(target_book, int(c), int(v))
            if not native:
                continue
            last_parts = last.split(".")
            end = self.from_kjv(target_book, int(last_parts[1]), int(last_parts[2])) if len(last_parts) == 3 else []
            nc,nv = native[0]
            lines = self.related(target_book, nc, nv, end[-1]["verse"] if end and end[-1]["chapter"] == nc else None)
            if lines:
                result.append({"category": category, "texts": lines})
                coverage[category] = coverage.get(category, 0) + 1
        return result

    def packet(self, passage):
        p, book, low, high = self.range(passage)
        selected = book[low:high]
        anchored = []
        for row in chunks(selected, 52 if p.verse is not None else 22):
            c, v = row["chapter"], row["verse"]
            anchored.append({"ref": short_ref(p.book,c,v), "original": self.original(p.book,c,v),
                             "darby_english": self.translation(p.book,c,v)})
        previous = book[max(0, low-18):low]
        following = book[high:high+18]
        return {
            "title": p.title, "book": p.book,
            "coverage": "whole book" if p.chapter is None else "selected passage",
            "before": self.lines(p.book,previous),
            "passage": self.lines(p.book,selected),
            "after": self.lines(p.book,following),
            "original_and_parallel_translation_samples": anchored,
            "cross_reference_candidates": self.xrefs(p.book,selected),
        }
