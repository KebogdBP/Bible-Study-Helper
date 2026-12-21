"""Combine pinned source-language data, Russian editions and linked passages into SQLite."""

from pathlib import Path
import re
import shutil
import sqlite3
import sys
import zipfile

from .reference import OLD_TESTAMENT, USFM


def read_zip(path, filename):
    with zipfile.ZipFile(path) as archive, archive.open(filename) as lines:
        for line in lines:
            yield line.decode("utf-8-sig").strip()


def scripture(path, file, edition, extras_only=False):
    for line in read_zip(path, file):
        matched = re.fullmatch(r"(\w+) (\d+):(\d+) (.+)", line)
        if not matched:
            continue
        code, chapter, verse, text = matched.groups()
        book = USFM.get(code)
        if book is None or extras_only and book not in set(USFM_EXTRA.values()):
            continue
        yield book, int(chapter), int(verse), text, edition


USFM_EXTRA = {
    "TOB": "Tob", "JDT": "Jdt", "WIS": "Wis", "SIR": "Sir", "BAR": "Bar",
    "1MA": "1Macc", "2MA": "2Macc", "3MA": "3Macc", "1ES": "1Esd", "4ES": "2Esd",
    "PRM": "PrMan", "ESG": "GkEsth", "PSX": "Ps151", "4MA": "4Macc",
}


def links(path):
    for line in read_zip(path, "cross_references.txt"):
        source, target, votes, *_ = line.split("\t")
        # A reference of multiple verses is stored under its starting verse.
        parts = source.split("-")[0].split(".")
        if len(parts) != 3 or not votes.isdigit():
            continue
        book, chapter, verse = parts
        yield book, int(chapter), int(verse), target, int(votes)


def build(source, synodal, extra, refs, output):
    output = Path(output)
    temporary = output.with_suffix(".building")
    shutil.copyfile(source, temporary)
    try:
        with sqlite3.connect(temporary) as db:
            db.executescript("""
                CREATE TABLE scripture (
                    book TEXT, chapter INTEGER, verse INTEGER, text TEXT, edition TEXT,
                    PRIMARY KEY(book,chapter,verse)
                ) WITHOUT ROWID;
                CREATE TABLE verse_alignment (
                    book TEXT, chapter INTEGER, verse INTEGER, kc INTEGER, kv INTEGER,
                    PRIMARY KEY(book,chapter,verse,kc,kv)
                ) WITHOUT ROWID;
                CREATE INDEX alignment_reverse ON verse_alignment(book,kc,kv);
                CREATE TABLE links (book TEXT, chapter INTEGER, verse INTEGER, target TEXT, votes INTEGER);
                CREATE INDEX cross_ref ON links(book,chapter,verse,votes DESC);
            """)
            db.executemany("INSERT INTO scripture VALUES (?,?,?,?,?)",
                           scripture(synodal, "russyn_vpl.txt", "Синодальный перевод (eBible.org)"))
            USFM.update(USFM_EXTRA)
            db.executemany("INSERT OR IGNORE INTO scripture VALUES (?,?,?,?,?)",
                           scripture(extra, "rusfb_vpl.txt", "Библия свободы (eBible.org)", extras_only=True))
            db.execute("INSERT OR IGNORE INTO scripture "
                       "SELECT 'EpJer', 1, verse, text, edition FROM scripture WHERE book='Bar' AND chapter=6")
            db.execute("""
                INSERT OR IGNORE INTO verse_alignment
                SELECT s.book,s.chapter,s.verse,w.chapter,MAX(w.verse,1)
                FROM rst_verses r
                CROSS JOIN scripture s ON s.book=r.book AND s.chapter=r.chapter AND s.verse=r.verse
                CROSS JOIN words w INDEXED BY idx_words_href
                   ON w.book=r.book AND w.heb_chapter=r.heb_chapter AND w.heb_verse=r.heb_verse
                WHERE s.edition LIKE 'Синодальный%'
            """)
            rows = db.execute("SELECT book,chapter,verse,native_ref FROM translation_verses WHERE version='rst'").fetchall()
            slots = []
            for book, c, v, native in rows:
                if book in OLD_TESTAMENT:
                    continue
                numbers = re.fullmatch(r"(\d+):(\d+)(?:-(?:(\d+):)?(\d+))?", native or f"{c}:{v}")
                if numbers is None:
                    continue
                nc,nv,ec,ev = [int(x) if x else None for x in numbers.groups()]
                slots.extend((book,nc,t,c,v) for t in range(nv,(ev if ev and ec in (None,nc) else nv)+1))
                if ec and ec != nc:
                    slots.extend((book,ec,t,c,v) for t in range(1,ev+1))
            db.executemany("INSERT OR IGNORE INTO verse_alignment SELECT ?,?,?,?,? WHERE EXISTS "
                           "(SELECT 1 FROM scripture WHERE book=? AND chapter=? AND verse=?)",
                           (row + row[:3] for row in slots))
            db.executemany("INSERT INTO links VALUES (?,?,?,?,?)", links(refs))
            db.executescript("""
                DELETE FROM translation_verses WHERE version<>'darby';
                DROP TABLE lexicon;
                DROP TABLE names;
                DROP TABLE morphology;
                DROP TABLE strongs_hebrew;
                DROP TABLE bdb;
                DROP TABLE bdb_strong;
                DROP INDEX idx_words_strong;
                DROP INDEX idx_words_base;
            """)
        with sqlite3.connect(temporary) as db:
            db.execute("VACUUM")
            assert db.execute("SELECT COUNT(DISTINCT book) FROM scripture").fetchone()[0] >= 76
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    build(*sys.argv[1:])
