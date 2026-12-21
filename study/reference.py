"""Recognize Bible references and decode verse coordinates in supported URLs."""

from dataclasses import dataclass
import re
from urllib.parse import parse_qs, unquote, urlsplit

# OSIS, USFM, display title and common Russian aliases.
BOOK_DATA = """
Gen|GEN|Бытие|быт;бытия;генезис
Exod|EXO|Исход|исх;исхода
Lev|LEV|Левит|лев;левита
Num|NUM|Числа|чис;чисел
Deut|DEU|Второзаконие|втор;второзакония
Josh|JOS|Иисус Навин|нав;иисуса навина;исус навин
Judg|JDG|Судьи|суд;судей
Ruth|RUT|Руфь|руф;руфи
1Sam|1SA|1 Царств|1 цар;1 царс;1 сам
2Sam|2SA|2 Царств|2 цар;2 царс;2 сам
1Kgs|1KI|3 Царств|3 цар;3 царс;1 kings
2Kgs|2KI|4 Царств|4 цар;4 царс;2 kings
1Chr|1CH|1 Паралипоменон|1 пар;1 хроник
2Chr|2CH|2 Паралипоменон|2 пар;2 хроник
Ezra|EZR|Ездра|езд;ездры;1 ездры
Neh|NEH|Неемия|неем;неемии
Esth|EST|Есфирь|есф;есфири;эстер
Job|JOB|Иов|иова
Ps|PSA|Псалтирь|пс;псалмы;псалом;псалма;псалтири;psalm;psalms
Prov|PRO|Притчи|прит;притч;притчи соломона
Eccl|ECC|Екклесиаст|еккл;екклесиаста;экклезиаст
Song|SNG|Песнь песней|песн;песнь;песни песней;песнь песней соломона
Isa|ISA|Исаия|ис;исаии;исайя;исайи
Jer|JER|Иеремия|иер;иеремии
Lam|LAM|Плач Иеремии|плач
Ezek|EZK|Иезекииль|иез;иезекииля
Dan|DAN|Даниил|дан;даниила
Hos|HOS|Осия|ос;осии
Joel|JOL|Иоиль|иоил;иоиля
Amos|AMO|Амос|ам;амоса
Obad|OBA|Авдий|авд;авдия
Jonah|JON|Иона|иона;ионы
Mic|MIC|Михей|мих;михея
Nah|NAM|Наум|наума;наум
Hab|HAB|Аввакум|авв;аввакума
Zeph|ZEP|Софония|соф;софонии
Hag|HAG|Аггей|агг;аггея
Zech|ZEC|Захария|зах;захарии
Mal|MAL|Малахия|мал;малахии
Matt|MAT|Матфей|мф;мат;матф;матфея;маттея;от матфея;matthew
Mark|MRK|Марк|мк;мар;марка;от марка
Luke|LUK|Лука|лк;лук;луки;от луки
John|JHN|Иоанн|ин;иоан;иоанна;от иоанна
Acts|ACT|Деяния|деян;деяний;деяния апостолов
Rom|ROM|Римлянам|рим;римлянам
1Cor|1CO|1 Коринфянам|1 кор;1 коринф
2Cor|2CO|2 Коринфянам|2 кор;2 коринф
Gal|GAL|Галатам|гал
Eph|EPH|Ефесянам|еф;ефес
Phil|PHP|Филиппийцам|флп;фил;филип;филиппийцам
Col|COL|Колоссянам|кол
1Thess|1TH|1 Фессалоникийцам|1 фес;1 фесс;1 сол;1 солунянам
2Thess|2TH|2 Фессалоникийцам|2 фес;2 фесс;2 сол;2 солунянам
1Tim|1TI|1 Тимофею|1 тим
2Tim|2TI|2 Тимофею|2 тим
Titus|TIT|Титу|тит;тита
Phlm|PHM|Филимону|флм;филим;филимон
Heb|HEB|Евреям|евр
Jas|JAS|Иаков|иак;иакова;james
1Pet|1PE|1 Петра|1 пет;1 пт
2Pet|2PE|2 Петра|2 пет;2 пт
1John|1JN|1 Иоанна|1 ин;1 иоан
2John|2JN|2 Иоанна|2 ин;2 иоан
3John|3JN|3 Иоанна|3 ин;3 иоан
Jude|JUD|Иуда|иуд;иуды
Rev|REV|Откровение|откр;апокалипсис;откровение иоанна;revelation
Tob|TOB|Товит|тов;товита
Jdt|JDT|Иудифь|иф;иудиф;иудифи
Wis|WIS|Премудрость Соломона|прем;прем сол
Sir|SIR|Премудрость Иисуса, сына Сирахова|сир;сирах;сираха;книга сираха
Bar|BAR|Варух|вар;варуха
EpJer|LJE|Послание Иеремии|посл иер
1Macc|1MA|1 Маккавейская|1 мак;1 макк;1 маккавейская книга
2Macc|2MA|2 Маккавейская|2 мак;2 макк;2 маккавейская книга
3Macc|3MA|3 Маккавейская|3 мак;3 макк;3 маккавейская книга
1Esd|1ES|2 Ездры|2 езд;2 ездры
2Esd|4ES|3 Ездры|3 езд;3 ездры
PrMan|PRM|Молитва Манассии|мол ман
GkEsth|ESG|Греческая Есфирь|греч есф
Ps151|PSX|Псалом 151|пс 151
4Macc|4MA|4 Маккавейская|4 мак;4 макк

""".strip()
BOOKS = {}
USFM = {}
ALIASES = {}
for row in BOOK_DATA.splitlines():
    osis, usfm, title, aliases = row.split("|")
    BOOKS[osis] = title
    USFM[usfm] = osis
    for alias in (osis, usfm, title, *aliases.split(";")):
        ALIASES[alias.casefold().replace(" ", "")] = osis
USFM.update(SOL="Song", EZE="Ezek", JOE="Joel", NAH="Nah", MAR="Mark",
            JOH="John", PHI="Phil", JAM="Jas", **{"1JO": "1John", "2JO": "2John", "3JO": "3John"})
ENGLISH = (
    "Genesis|Exodus|Leviticus|Numbers|Deuteronomy|Joshua|Judges|Ruth|1 Samuel|2 Samuel|"
    "1 Kings|2 Kings|1 Chronicles|2 Chronicles|Ezra|Nehemiah|Esther|Job|Psalms|Proverbs|"
    "Ecclesiastes|Song of Solomon|Isaiah|Jeremiah|Lamentations|Ezekiel|Daniel|Hosea|Joel|"
    "Amos|Obadiah|Jonah|Micah|Nahum|Habakkuk|Zephaniah|Haggai|Zechariah|Malachi|Matthew|"
    "Mark|Luke|John|Acts|Romans|1 Corinthians|2 Corinthians|Galatians|Ephesians|Philippians|"
    "Colossians|1 Thessalonians|2 Thessalonians|1 Timothy|2 Timothy|Titus|Philemon|Hebrews|"
    "James|1 Peter|2 Peter|1 John|2 John|3 John|Jude|Revelation"
)
ALIASES.update((name.lower().replace(" ", ""), book) for name, book in zip(ENGLISH.split("|"), BOOKS))
ONE_CHAPTER = {"Obad","Phlm","2John","3John","Jude","PrMan","Ps151"}
OLD_TESTAMENT = set(list(BOOKS)[:39]) | set(list(BOOKS)[66:])
ALIASES.update((code.lower(), book) for code, book in USFM.items() if code != "JON")

BOOK_PATTERN = "|".join(
    r"[. \t]*".join(re.escape(char) for char in alias)
    if alias[0].isdigit() else re.escape(alias)
    for alias in sorted(ALIASES, key=len, reverse=True)
)
for row in BOOK_DATA.splitlines():
    _, _, title, aliases = row.split("|")
    for alias in (title, *aliases.split(";")):
        if " " in alias and not alias[0].isdigit():
            ALIASES[alias.casefold().replace(" ", "")] = ALIASES[title.casefold().replace(" ", "")]
            BOOK_PATTERN = re.escape(alias.casefold()).replace(r"\ ", r"\s+") + "|" + BOOK_PATTERN

NUMBERS = r"(?P<chapter>\d{1,3})(?:\s*[:,.]\s*(?P<verse>\d{1,3}))?(?:\s*-\s*(?:(?P<endchapter>\d{1,3})\s*[:,.]\s*)?(?P<end>\d{1,3}))?"
REF = re.compile(rf"(?<!\w)(?P<book>{BOOK_PATTERN})\.?\s*{NUMBERS}(?!\w)", re.I)
SPAN = re.compile(NUMBERS)
URL = re.compile(r"https?://[^\s<>]+", re.I)


@dataclass(frozen=True)
class Passage:
    book: str
    chapter: int | None = None
    verse: int | None = None
    end_chapter: int | None = None
    end_verse: int | None = None
    scheme: str = "rst"

    @property
    def title(self):
        title = BOOKS[self.book]
        if self.chapter is None:
            return title
        title += f" {self.chapter}"
        if self.verse is not None:
            title += f":{self.verse}"
        if self.end_verse is not None:
            end = (f"{self.end_chapter}:" if self.end_chapter != self.chapter else "")
            title += f"–{end}{self.end_verse}"
        elif self.end_chapter is not None:
            title += f"–{self.end_chapter}"
        return title


def _coordinates(book, match, scheme="rst"):
    chapter, verse, end_chapter, end = [
        int(val) if val is not None else None
        for val in (match["chapter"], match["verse"], match["endchapter"], match["end"])
    ]
    if 0 in (chapter, verse, end_chapter, end):
        return None
    if verse is None and end_chapter is None:
        if book in ONE_CHAPTER and (chapter != 1 or end):
            return Passage(book, 1, chapter, 1 if end else None, end, scheme)
        return Passage(book, chapter, end_chapter=end, scheme=scheme)
    return Passage(book, chapter, verse, (end_chapter or chapter) if end else None, end, scheme)


SPOKEN_NUMBERS = re.compile(
    r"[,\s]+(?:(?P<leading>\d{1,3})\s+глав[аеуы]|глав[аеуы]\s+(?P<trailing>\d{1,3}))"
    r"[,\s]+(?:стих(?:и|ов|а)?\s+)?(?:с\s+)?(?P<first>\d{1,3})"
    r"(?:\s*(?:-|\bпо\b)\s*(?P<last>\d{1,3}))?(?:\s+стих(?:и|ов|а)?)?(?!\w)"
)


def normalize(text):
    text = re.sub(r"[‐‑‒–—−]", "-", text.casefold().replace("ё", "е"))
    text = re.sub(r"(?<!\w)([1-4])\s*-\s*(?:е|я|й)\s+", r"\1 ", text)
    text = re.sub(r"(?<!\w)(iii|iv|ii|i)\s+(?=[а-я])", lambda m: str(
        {"i": 1, "ii": 2, "iii": 3, "iv": 4}[m[1]]) + " ", text)
    def coordinates(match):
        chapter = match["leading"] or match["trailing"]
        end = "-" + match["last"] if match["last"] else ""
        return f" {chapter}:{match['first']}{end}"

    return SPOKEN_NUMBERS.sub(coordinates,text)


def parse_reference(text):
    cleaned = normalize(text).strip(" .«»\"()")
    without_prefix = re.sub(r"^(?:евангелие\s+|книга\s+|послание\s+(?:к\s+)?)", "", cleaned)
    for candidate in (cleaned,without_prefix):
        book = ALIASES.get(re.sub(r"[.\s]", "", candidate))
        if book:
            return Passage(book)
        match = REF.fullmatch(candidate)
        if match:
            return _coordinates(ALIASES[re.sub(r"[.\s]", "", match["book"])], match)
    return None


def embedded_reference(text):
    cleaned = normalize(URL.sub("",text))
    match = REF.search(cleaned)
    if match and not re.match(r"[.:,–-]\s*\d",cleaned[match.end():]):
        return _coordinates(ALIASES[re.sub(r"[.\s]", "", match["book"])], match)
    return None


SYNODAL_BIBLE_COM = {"400", "rsz", "synodal", "rusv"}
BIBLE_BY_NAME = {
    "ofs": "Matt", "mrk": "Mark", "luk": "Luke", "jhn": "John",
    "mt": "Matt", "mk": "Mark", "lk": "Luke", "jn": "John",
}


def parse_url(text):
    match = URL.search(text)
    if not match:
        return None
    try:
        url = urlsplit(match[0].rstrip(".,!);»"))
    except ValueError:
        return None
    host = (url.hostname or "").removeprefix("www.")
    path = unquote(url.path).strip("/")
    if host == "bible.com" and path.startswith(("bible/", "ru/bible/")):
        parts = path.split("/")
        if len(parts) < 3:
            return None
        version, code = parts[-2:]
        found = re.fullmatch(r"([a-z0-9]+)\.(\d{1,3})(?:\.(\d{1,3})(?:[-–](?:(\d{1,3})\.)?(\d{1,3}))?)?(?:\.([a-z0-9_-]+))?", code, re.I)
        if found and found[1].upper() in USFM:
            scheme = "rst" if version in SYNODAL_BIBLE_COM or found[6] in SYNODAL_BIBLE_COM else "kjv"
            coords = [int(n) if n else None for n in found.groups()[1:5]]
            chapter, verse, end_chapter, end_verse = coords
            return Passage(USFM[found[1].upper()], chapter, verse,
                           (end_chapter or chapter) if end_verse else None, end_verse, scheme)
    if host in {"biblegateway.com", "biblehub.com"}:
        if host == "biblegateway.com":
            ref = parse_qs(url.query).get("search", [""])[0]
            direct = parse_reference(ref)
            if direct:
                return Passage(direct.book, direct.chapter, direct.verse, direct.end_chapter,
                               direct.end_verse, "kjv")
        if host == "biblehub.com":
            parts = path.split("/")
            if len(parts) == 3:
                book = ALIASES.get(parts[0])
                verse = parts[2].removesuffix(".htm")
                if book and parts[1].isdigit() and verse.isdigit():
                    return Passage(book, int(parts[1]), int(verse), scheme="kjv")
    if host in {"bible.by", "azbyka.ru"}:
        if host == "azbyka.ru" and path in {"biblia", "biblia/"}:
            match = re.match(r"^([a-zA-Z0-9]+)\.(\d[\d:,.–-]*)", unquote(url.query))
            if match:
                book = ALIASES.get(match[1].lower()) or BIBLE_BY_NAME.get(match[1].lower())
                span = SPAN.fullmatch(normalize(match[2]))
                if book and span:
                    return _coordinates(book, span)
        if host == "bible.by":
            parts = path.lower().split("/")
            if len(parts) == 4 and parts[0] == "verse" and all(part.isdigit() for part in parts[1:]):
                book, chapter, verse = map(int, parts[1:])
                if 1 <= book <= 66:
                    return Passage(list(BOOKS)[book - 1], chapter, verse)
    return None
