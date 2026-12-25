#!/usr/bin/env python3
"""Hybrid query against the local knowledge base.

    export KB_ROOT=/absolute/path/to/index
    python3 engine/kb_query.py "что осталось по бэкапам"
    python3 engine/kb_query.py -k 15 --mode vector "merge queue"
    python3 engine/kb_query.py --json "ждёт владельца"

Fusion is Reciprocal Rank Fusion over the dense list and the FTS list, which is
what the estate's own RAG notes recommend when no weighting has been tuned:
sparse catches rare literals (ticket ids, error codes), dense catches paraphrase.

RRF orders the hybrid list; it is **not** the relevance figure. The number
reported per hit is the engine's own measurement — cosine similarity from the
dense channel (`1 - _distance`, so 1.0 is identical and 0.0 unrelated), BM25
from the sparse one. Both are reported, with `rrf` kept alongside as the
ordering weight, so a hit reads as "how well did this match" and not "where did
it land".

Reporting the RRF weight as the score made every query print the same three
leading numbers (1/61, 1/62, 1/63): a rank surrogate, identical for a query
that found the right document and for one that found nothing. A hit at cosine
0.31 now looks different from one at 0.78, which is the only reason to print a
number at all.
"""

from __future__ import annotations

import argparse
import json
import math
from itertools import zip_longest
import os
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Search an existing index. Set KB_ROOT to its absolute directory.",
    )
    ap.add_argument("query", nargs="+")
    ap.add_argument("-k", type=int, default=10)
    ap.add_argument("--mode", choices=["hybrid", "vector", "fts"],
                    help="defaults to hybrid for indexes with vectors and fts otherwise")
    ap.add_argument("--where", help="LanceDB SQL filter, e.g. \"domain = 'research'\"")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--compact", action="store_true",
                    help="one line per hit: path:line - snippet")
    ap.add_argument("--per-chunk", action="store_true",
                    help="do not collapse several chunks of one file into one hit")
    ap.add_argument("--collapse", default="path", choices=["path", "content", "none"],
                    help="one hit per file path (default), per distinct content "
                         "(folds two copies of the same bytes), or no collapsing")
    ap.add_argument("--chars", type=int, default=260)
    ap.add_argument("--no-rerank", action="store_true",
                    help="skip the cross-encoder stage (faster, much worse "
                         "ordering, and no honest \"nothing here answers this\")")
    ap.add_argument("--no-xlang", action="store_true",
                    help="do not also search with an on-device English translation "
                         "of a non-English query (same as KB_XLANG=0)")
    return ap


if __name__ == "__main__":
    import kb_runtime

    _cli_args = kb_runtime.parse_cli_args(_parser())

import kb_common as K  # noqa: E402

RRF_K = 60

# Cross-language search. A query in one script answered by a document in
# another (a Russian question whose answer is an English runbook) is the weak
# case: the full-text leg has no lexical overlap across scripts, and the dense
# leg often ranks the right English chunk outside the pool. Measured on gold-v2
# (12 Russian questions with English answers): full-text alone finds 0/12 in the
# top 5, dense alone 7/12; and for two of the five misses the cross-encoder
# scores the expected document 0.97-0.99 -- rank 1 -- yet no chunk of it is ever
# retrieved. Reweighting the fusion was tried and measured: it moved nothing on
# this slice and cost the Hebrew slice two answers, so the problem is candidate
# generation, not fusion.
#
# So a non-English query is also asked in English: translated on this Mac by
# the Translation framework (kb_translate), the translation gets its own dense
# and full-text legs, and their best hits join the reranker's candidate window
# (see search()). The reranker still judges against the ORIGINAL question;
# without it (--no-rerank) the translated hits only ever sit below the original
# window. Translation failing for any reason leaves the search exactly as
# before. Off switch: KB_XLANG=0, the CLI's --no-xlang, or search(xlang=False).
# KB_XLANG_PAIRS overrides which query languages are translated and into what
# ("ru:en,he:en"); only ru -> en is measured, see the gold-v2 numbers in git log.
XLANG_DEFAULT = os.environ.get("KB_XLANG", "1") not in ("0", "false", "no", "")


def _pairs(spec: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in spec.split(","):
        if ":" in item:
            src, dst = (x.strip() for x in item.split(":", 1))
            if src and dst and src != dst:
                out[src] = dst
    return out


XLANG_PAIRS = _pairs(os.environ.get("KB_XLANG_PAIRS", "ru:en"))
# How many new documents the translation may add to the reranker's window.
XLANG_EXTRA = int(os.environ.get("KB_XLANG_EXTRA", "8"))


def query_script(text: str) -> str | None:
    """The dominant script of the query as a language code (ru / he / en), or
    None when it carries no letters to judge. Cheap and deterministic: a
    Unicode-range count, no model."""
    cyr = sum(1 for c in text if "\u0400" <= c <= "\u04ff")
    heb = sum(1 for c in text if "\u0590" <= c <= "\u05ff")
    lat = sum(1 for c in text if c.isascii() and c.isalpha())
    best = max((("ru", cyr), ("he", heb), ("en", lat)), key=lambda t: t[1])
    return best[0] if best[1] else None


def translation_target(query: str) -> tuple[str, str] | None:
    """(src, dst) when this query should also be asked in another language."""
    src = query_script(query)
    dst = XLANG_PAIRS.get(src or "")
    return (src, dst) if dst else None


# A question that names the document's language ("the Hebrew contract",
# "ברוסית", "на иврите") lost to a same-language sibling on the same theme:
# the sibling shares the question's script, so both legs rank it first.
# Translating the question does not fix it (measured, BASELINE.md 2026-10-15).
# Appending candidates alone moved nothing either: the cross-encoder scores
# the cross-script answer near zero (0.013, 0.002) and it stays behind the
# sibling. So the question is also searched restricted to documents in the
# named language (the best new ones join the reranker window), and inside each
# reranker band hits in that language go first (band_sort). Never across a
# band. Gold, 15.10 → 16.10: cross-language hit@5 0.70 → 0.90, no slice lower.
# Exact word forms, never prefixes: "русло" is a river bed, not Russian.
_LANG_TOKEN_RE = re.compile(r"[\wЀ-ӿ֐-׿]+")


def _lang_words() -> dict[str, str]:
    out = {"hebrew": "he", "russian": "ru", "english": "en"}
    out.update(dict.fromkeys(("иврит", "иврите", "иврита", "ивриту", "ивритом"), "he"))
    endings = ("ий", "ая", "ое", "ие", "ого", "ому", "ом", "ую", "ой", "их", "и")
    for stem, lang in (("ивритск", "he"), ("русск", "ru"), ("английск", "en")):
        out.update(dict.fromkeys((stem + e for e in endings), lang))
    # Hebrew attaches the preposition or article to the word: ברוסית, העברית.
    for word, lang in (("עברית", "he"), ("רוסית", "ru"), ("אנגלית", "en")):
        out.update(dict.fromkeys([word] + [p + word for p in "בהלמו"], lang))
    return out


_LANG_WORDS = _lang_words()


def named_lang(query: str) -> str | None:
    """The language a question names for its answer, as ru / he / en; None
    when it names none."""
    for tok in _LANG_TOKEN_RE.findall(query.lower()):
        if tok in _LANG_WORDS:
            return _LANG_WORDS[tok]
    return None


def open_table():
    import lancedb

    db = lancedb.connect(str(K.LANCE_DIR))
    # table_names() is deprecated and warns on every single query, but
    # list_tables() returns a paginated response object rather than a list of
    # names, so it cannot be swapped in blind — reading it as a list made every
    # query answer "no index".
    lt = getattr(db, "list_tables", None)
    names = getattr(lt(), "tables", None) if lt else None
    if names is None:
        names = db.table_names()
    if K.TABLE not in names:
        raise SystemExit(f"no index at {K.LANCE_DIR} — run kb_index.py first")
    return db.open_table(K.TABLE)


META_COLS = ["domain", "project", "topic", "doc_kind", "status", "sensitivity",
             "origin", "also_at", "file_kind", "tier", "lang"]


def _cols(tbl) -> list[str]:
    """Only ask for columns the table actually has: an index built before the
    harvest columns existed still answers queries."""
    base = ["path", "heading_path", "chunk_idx", "start_line", "text", "mtime", "root"]
    have = set(tbl.schema.names)
    if "file_sha256" in have:
        base.append("file_sha256")
    if "ocr_page" in have:
        base.append("ocr_page")
    return base + [c for c in META_COLS if c in have]


def cosine(a, b) -> float:
    """Cosine similarity, on the same scale as the dense channel's
    `1 - _distance`."""
    num = na = nb = 0.0
    for x, y in zip(a, b):
        x = float(x)
        y = float(y)
        num += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return num / math.sqrt(na * nb)


def _rows(res, cols):
    out = []
    for r in res:
        row = {
            "path": r["path"],
            "heading_path": r.get("heading_path", ""),
            "chunk_idx": r.get("chunk_idx", 0),
            "start_line": r.get("start_line", 0),
            "text": r.get("text", ""),
            "mtime": r.get("mtime", 0.0),
            "root": r.get("root", ""),
            "file_sha256": r.get("file_sha256", ""),
        }
        # The engine's own numbers. `_distance` is the cosine distance of the
        # dense channel and `_score` the BM25 of the sparse one; both have to
        # be asked for by name, and dropping them left the ranker with nothing
        # but ranks to report.
        page = r.get("ocr_page")
        if type(page) is int and page > 0:
            row["ocr_page"] = page
        dist = r.get("_distance")
        row["cosine"] = None if dist is None else round(1.0 - float(dist), 4)
        bm25 = r.get("_score")
        row["bm25"] = None if bm25 is None else round(float(bm25), 3)
        if r.get("vector") is not None:
            row["_vector"] = r["vector"]
        for c in cols:
            if c in META_COLS:
                row[c] = r.get(c, "")
        out.append(row)
    return out


_FTS_WARNED: list[int] = []


# Function words carry no retrieval constraint, and embedding them is actively
# harmful: "кто такая X" scored documents that merely contain the phrase "кто
# ты" (prompt files) above anything about X. They are dropped from the
# grounding report for the same reason.
_STOP = set("""
кто что чей чья чьи какой какая какие какое где когда куда откуда почему зачем
как сколько ли же бы вот это этот эта эти тот та те такой такая такие такое
и а но или да не ни нет нету на в во с со из от до по за под над при про для
у о об обо без через между мне меня мой моя мои моё наш наша наши тебя твой
он она они его её их кого кому чём чем том тем там тут здесь ещё уже был была
было были быть есть надо нужно можно
who what where when why how which whose is are was were do does did of in on
at to for from with about and or not no my our your their this that these
those can could should would will shall have has had be been being
the its into than then any some all also they them she her his him you
איפה מתי כמה איזה איזו אילו למה מדוע האם הוא היא הם הן זה זאת אלה שלי שלך שלנו
""".split())

_WORD_RE = re.compile(r"[\w\u0400-\u04ff]{3,}")
_DF_CAP = 200


def grounding(tbl, query: str, *, where: str | None = None) -> list[tuple[str, int]]:
    """How often each content word of the query occurs in the corpus.

    This is the only honest "no answer exists" signal the index can give
    cheaply. Dense cosine cannot give it: measured over 5 answerable and 6
    unanswerable questions, the two classes overlap completely (answerable
    0.485-0.804, unanswerable 0.465-0.679 — "рецепт борща с ананасами" scores
    0.603, above a real question about the scrubber at 0.485). So there is no
    floor to put a threshold on, and a retriever that always returns k hits
    reads as k confident answers.

    A term frequency is a fact instead. "цой: 0" says plainly that the corpus
    has never heard the name, which is the actual answer to "кто такая ира
    цой" — and the 10 hits the ranker produced for it were all noise.

    It is deliberately only reported, never used to suppress results: a zero
    here can also mean the corpus covers the concept in another language
    ("скраббер" is 0 while the code and notes say "scrubber"), and abstaining
    on that would hide a real answer.
    """
    out: list[tuple[str, int]] = []
    for term in dict.fromkeys(w for w in _WORD_RE.findall(query.lower())
                              if w not in _STOP):
        try:
            out.append((term, _count(tbl, term, where)))
        except Exception:  # noqa: BLE001 — no FTS index: report nothing
            return []
    return out


def _count(tbl, text: str, where: str | None) -> int:
    search = tbl.search(text, query_type="fts").limit(_DF_CAP).select(["path", "_score"])
    if where:
        search = search.where(where, prefilter=True)
    return len(search.to_list())


def word_counts(tbl, counts: dict[str, int], *, where: str | None = None) -> dict[str, int]:
    """The `counts` of `grounding` for its words with a letter, found by more than a number.

    The index holds `report_2025` as two terms, so any document with the year
    finds it. A number is the same in every keyboard layout and says nothing
    about the word next to it.
    """
    out: dict[str, int] = {}
    for word, count in counts.items():
        terms = re.findall(r"[^\W_]+", word)
        named = [term for term in terms if any(map(str.isalpha, term))]
        if named:
            out[word] = _count(tbl, " ".join(named), where) if count and named != terms else count
    return out


# A word no document holds is often a typo of one the documents do hold. The
# full-text index cannot list its terms, and in a small probe its fuzzy matching
# (LanceDB 0.38) missed Hebrew and most Russian typos, so every spelling one
# edit away is searched as a term of its own, all in one query, and the words
# are read out of the matching text. No dictionary, nothing added to the index.
# The letters to add or put in place of another, by the script of the word.
_ALPHABETS = {"LATIN": "abcdefghijklmnopqrstuvwxyz", "CYRILLIC": "абвгдежзийклмнопрстуфхцчшщъыьэюяё",
              "HEBREW": "אבגדהוזחטיךכלםמןנסעףפץצקרשת"}
_NEAR_LENGTHS = range(4, 31)
_NEAR_WORDS = 3     # missing words looked up per query
_NEAR_ROWS = 1000   # best-matching chunks whose words are counted
_TERM_BYTES = 40    # from here on the index leaves a word out, as LanceDB does by default
_RUN_RE = re.compile(r"\w+")
# Between two characters of a word these signs do not end it, by their Unicode
# names, and neither do the accents that stand alone (Sk): both are typed for an
# apostrophe or for gershayim, some of them twice in a row.
_SIGN_RE = re.compile("APOSTROPHE|QUOTATION MARK|GERESH|GERSHAYIM|PRIME|DITTO MARK"
                      "|MIDDLE DOT|ANO TELEIA|DOT OPERATOR|HYPHENATION POINT")
# Letters in a circle or a square: signs for Python, letters for the index.
_LETTER_SIGNS = frozenset(chr(code) for first, last in ((0x24B6, 0x24E9), (0x1F130, 0x1F149), (0x1F150, 0x1F169),
                                                        (0x1F170, 0x1F189)) for code in range(first, last + 1))
# What no white space parts from one of these signs is taken for an address: most
# e-mail addresses and URLs are found so, `example.org/name` is not.
_ADDRESS_SIGNS = ("@", ":/")


def _in_word(char: str) -> bool:
    """Whether `char` can be part of a word: a letter, a number, a mark, an
    underscore or another connector, a format or control character that is no
    white space, or a private-use or unassigned code point."""
    return (char.isalnum() or char in _LETTER_SIGNS
            or (unicodedata.category(char) in ("Mn", "Mc", "Me", "Pc", "Cf", "Cc", "Co", "Cn") and not char.isspace()))


def _past_signs(text: str, at: int, step: int) -> int:
    """The first place from `at` on, in the direction of `step`, that has none of the
    signs above. A letter or a mark can have such a name too, for example the
    Hebrew accent geresh: it is part of a word."""
    while (0 <= at < len(text) and not _in_word(text[at])
           and (unicodedata.category(text[at]) == "Sk" or _SIGN_RE.search(unicodedata.name(text[at], "")))):
        at += step
    return at


def _continues(text: str, at: int, step: int) -> bool:
    """Whether the word next to `text[at]` goes on there, in the direction of `step`."""
    at = _past_signs(text, at, step)
    return 0 <= at < len(text) and _in_word(text[at])


def plain_words(text: str, wanted: set[str] | None = None):
    """The plain words of `text`, each in small letters with its place: unbroken
    runs of letters, unchanged by NFC, that are not part of something longer and,
    as written here, not too long for the index. With `wanted`, only those words."""
    for run in _RUN_RE.finditer(text):
        word = run[0]
        low = word.lower()
        if ((wanted is None or low in wanted) and word.isalpha() and unicodedata.is_normalized("NFC", word)
                and len(word.encode()) < _TERM_BYTES
                and not _continues(text, run.start() - 1, -1) and not _continues(text, run.end(), 1)):
            yield low, run.start()


def _scripts(word: str) -> set[str]:
    """The scripts of its letters, as their Unicode names begin: `é` is LATIN."""
    return {unicodedata.name(char, "").partition(" ")[0] for char in word}


def _widest(word: str) -> str:
    """`word` with each letter as the capital or the small one, whichever takes
    more bytes. The longer capitals of `ß`, `k` and `å` are signs of their own,
    which `upper` does not give, and those of `ɤ` and `ƛ` came with Unicode 16:
    the index knows them, Python 3.11 does not. A capital of two characters is
    not used."""
    signs = {"ß": "\u1e9e", "k": "\u212a", "å": "\u212b", "ɤ": "\ua7cb", "ƛ": "\ua7dc"}
    pairs = ((char, signs.get(char) or char.upper()) for char in word)
    return "".join(big if len(big) == 1 and len(big.encode()) > len(char.encode()) else char for char, big in pairs)


def one_edit(word: str) -> set[str]:
    """Every spelling one deletion, insertion, replacement or swap of
    neighbours away, with the alphabet of every script the word uses."""
    alphabet = "".join(_ALPHABETS.get(script, "") for script in sorted(_scripts(word)))
    splits = [(word[:i], word[i:]) for i in range(len(word) + 1)]
    out = {a + b[1:] for a, b in splits if b}
    out |= {a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1}
    out |= {a + c + b[1:] for a, b in splits if b for c in alphabet}
    out |= {a + c + b for a, b in splits for c in alphabet}
    out.discard(word)
    return out


def _body(row: dict) -> str:
    """The text of a chunk without the title that the indexer puts before it."""
    return row["text"].removeprefix(row["heading_path"] + "\n\n")


def _edges(text: str, words: set[str]):
    """The plain words of `text` that are in `words`, each with the sides of the text
    it stands at: -1, 1, both or none. Signs such as an apostrophe between it and the
    end change nothing, because they can join it to the next word."""
    for word, at in plain_words(text, words):
        yield word, [side for side, cut in ((-1, _past_signs(text, at - 1, -1) < 0),
                                            (1, _past_signs(text, at + len(word), 1) == len(text))) if cut]


def _held(tbl, *columns: str) -> list[str]:
    """Those of `columns` that the table has, as in `_cols`."""
    return [column for column in columns if column in tbl.schema.names]


def _uncut(tbl, places: list[tuple[str, tuple[str, str], int, list[int]]]):
    """The word and the path of each place where the document was not cut. A place is
    (word, file, chunk, sides): the word stands at those sides of the chunk. A file is
    its path and hash, so another version of it in the index is not asked. An old
    index has no hashes.
    The indexer cuts a long paragraph also inside a word, and only its chunks have
    the same start line. They overlap, so a whole word at a cut is inside the next
    chunk as well, and is read there if that one matches well enough."""
    names = ", ".join(_held(tbl, "path", "file_sha256"))

    def among(texts: set[str]) -> str:
        return "IN (" + ", ".join(sorted("'" + text.replace("'", "''") + "'" for text in texts)) + ")"

    def lines(where: str) -> dict[tuple[tuple[str, str], int], int]:
        """The start lines of the chunks for which `where` holds, if it asks for any."""
        if not where:
            return {}
        rows = (tbl.search().where(where).select(_held(tbl, "path", "file_sha256", "chunk_idx", "start_line"))
                .limit(tbl.count_rows()).to_list())
        return {((row["path"], row.get("file_sha256", "")), row["chunk_idx"]): row["start_line"] for row in rows}

    # Only the chunks at the places and next to them, each with its file: a file can
    # have thousands, and what is a place in one file is none in another.
    near = {f"{path}{sha}:{chunk + step}" for _, (path, sha), chunk, sides in places for step in (0, *sides)}
    held = lines(f"concat({names}, ':', CAST(chunk_idx AS STRING)) {among(near)}" if near else "")
    # A chunk that the index leaves out can have been cut from the one at the place.
    # Behind that one there was such a chunk if the file has a later one.
    gaps: dict[int, set[str]] = {}
    for _, file, chunk, sides in places:
        if 1 in sides and (file, chunk + 1) not in held:
            gaps.setdefault(chunk, set()).add("".join(file))
    last: dict[tuple[str, str], int] = {}
    for file, number in lines(" OR ".join(f"(chunk_idx > {chunk} AND concat({names}) {among(files)})"
                                          for chunk, files in sorted(gaps.items()))):
        last[file] = max(number, last.get(file, 0))
    for word, file, chunk, sides in places:
        if not any(held[file, chunk + side] == held[file, chunk] if (file, chunk + side) in held
                   else chunk > 0 if side < 0 else chunk < last.get(file, 0) for side in sides):
            yield word, file[0]


def near_word(tbl, word: str, *, where: str | None = None) -> str | None:
    """The word one edit from `word` that stands as a plain word in the most
    documents among the best-matching chunks, or None. Of two in as many it is
    the first by code points."""
    from lancedb.query import MatchQuery

    def rows(text: str, limit: int) -> list[dict]:
        search = (tbl.search(MatchQuery(text, "text")).limit(limit)
                  .select([*_held(tbl, "path", "file_sha256", "chunk_idx", "heading_path", "text"), "_score"]))
        if where:
            search = search.where(where, prefilter=True)
        return search.to_list()

    edits = one_edit(word)
    documents: dict[str, set[str]] = {}
    at_edges: list[tuple[str, tuple[str, str], int, list[int]]] = []
    for row in rows(" ".join(sorted(edits)), _NEAR_ROWS):
        path, body = row["path"], _body(row)
        for found, _ in plain_words(row["text"].removesuffix(body), edits):
            documents.setdefault(found, set()).add(path)
        for found, sides in _edges(body, edits):
            if sides:
                at_edges.append((found, (path, row.get("file_sha256", "")), row["chunk_idx"], sides))
            else:
                documents.setdefault(found, set()).add(path)
    # A file that has the word inside a chunk counts already.
    for found, path in _uncut(tbl, [place for place in at_edges if place[1][0] not in documents.get(place[0], ())]):
        documents.setdefault(found, set()).add(path)
    # A stop word is never offered. Nor is a word of the matching text that the
    # index does not hold.
    ranked = sorted(documents.keys() - _STOP, key=lambda w: (-len(documents[w]), w))
    return next((w for w in ranked if rows(w, 1)), None)


def near_words(tbl, query: str, counts: dict[str, int], *, where: str | None = None) -> list[dict]:
    """For the plain words of `query` that no document holds by its `counts`, a near
    word that one does: {"word", "near", "at"}, where `at` lists the places of the
    plain word in `query`. Only offered to the user: a correct word the documents
    lack often has a neighbour in them, so the query is never rewritten on its own.
    A word in an address gets none: with one letter changed it is another address."""
    in_address = {at for run in re.finditer(r"\S+", query) if any(sign in run[0] for sign in _ADDRESS_SIGNS)
                  for at in range(*run.span())}
    places: dict[str, list[int]] = {}
    for word, at in plain_words(query):
        if at not in in_address:
            places.setdefault(word, []).append(at)
    out: list[dict] = []
    try:
        # The index leaves out words of 40 bytes or more, as a document writes
        # them, and stop words unless it was built without that. For those a zero
        # count does not mean that no document holds the word. Nor is it to be
        # trusted for other scripts, not even for one letter of a word: Chinese
        # and Japanese are indexed as whole runs without spaces, also next to
        # Latin letters, and a Greek final sigma does not match the same word
        # written in capitals.
        missing = [word for word in places
                   if counts.get(word) == 0 and len(word) in _NEAR_LENGTHS
                   and _scripts(word) <= _ALPHABETS.keys()
                   and list(tbl.tokenize(_widest(word), column="text"))]
        for word in missing[:_NEAR_WORDS]:
            near = near_word(tbl, word, where=where)
            if near:
                out.append({"word": word, "near": near, "at": places[word]})
    except Exception as exc:  # noqa: BLE001 — the results do not depend on it
        print(f"warning: no spelling suggestion ({exc})", file=sys.stderr)
    return out


def render_grounding(g: list[tuple[str, int]]) -> str | None:
    """One line, or nothing when every word of the question is in the corpus."""
    if not g:
        return None
    missing = [t for t, n in g if n == 0]
    if not missing:
        return None
    known = ", ".join(f"{t} {n}{'+' if n >= _DF_CAP else ''}"
                      for t, n in g if n) or "ничего"
    return (f"нет в корпусе: {', '.join(chr(171) + m + chr(187) for m in missing)}"
            f" · есть: {known}"
            f"\n   (ниже — совпадения только по остальным словам; если пропавшее "
            f"слово и есть суть вопроса, ответа в базе нет)")


# A bi-encoder cosine cannot tell "no answer exists" on this corpus: the two
# classes overlap completely (see `grounding`). A cross-encoder can, because it
# reads the query and the passage together instead of comparing two independent
# summaries of them. Measured over the same 11 questions, top-1 rerank score:
#
#     answerable    0.719  0.998  0.981  0.980  0.186
#     unanswerable  0.003  0.144  0.154  0.033  0.003
#
# Two results worth keeping in mind. The single answerable question that scores
# 0.003 ("как устроен скраббер денилиста") fails in RETRIEVAL, not in reranking
# — the corpus writes it in English, so the right document is never in the pool
# and the reranker is correct to say nothing there answers. And "документы про
# свадьбу", which the bi-encoder answered with a photo-classification report at
# cosine 0.679, reranks to `Свидетельство о браке.pdf` — the actual document.
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"

# Bands, from the measurement above. The gap between the lowest answerable
# (0.186) and the highest unanswerable (0.154) is narrow, so these are labels
# on the answer, never a filter that hides rows.
RERANK_STRONG = 0.20
RERANK_WEAK = 0.05
# A fourth band above "answers": the cross-encoder is confident. With one
# "answers" band everything from 0.20 up kept the fused order, so a document
# scored 0.97 stayed below one scored 0.25 whenever fusion had it lower --
# which is the cross-language case, where the fused rank of an English answer
# to a Russian question is poor by construction. Measured offline on cached
# candidates (gold-v2, 54 answerable): hit@1 39 -> 42, cross-language 2/12 ->
# 5/12, hit@5 unchanged; the older 19-query set keeps hit@1 10 and hit@5 15
# (one name lookup 1 -> 4, one question 3 -> 1). The result is flat for any
# threshold from 0.4 to 0.8 on gold-v2; below 0.4 it starts costing Russian and
# Hebrew answers, and sorting purely by score still loses (see apply_rerank).
RERANK_SURE = 0.50

_CE = []


def reranker():
    """The cross-encoder, loaded once per process (~9s cold, ~3s per query).

    Kept lazy so `--no-rerank`, `--json` scripting and the import-only users
    (kb_todos, kb_clusters) never pay for torch.
    """
    if not _CE:
        from sentence_transformers import CrossEncoder
        import torch

        dev = "mps" if torch.backends.mps.is_available() else "cpu"
        # The weights are cached on disk; without this every load asks the hub
        # whether they changed, and a flaky network turned that into five
        # retries with backoff (~15s) in front of a local search.
        try:
            ce = CrossEncoder(RERANK_MODEL, device=dev, max_length=512,
                              local_files_only=True)
        except Exception:  # noqa: BLE001 — allow a first download for online development
            if K.hf_offline():
                raise
            ce = CrossEncoder(RERANK_MODEL, device=dev, max_length=512)
        _CE.append(ce)
    return _CE[0]


def _band(score: float) -> int:
    """0 = confident answer, 1 = answers the question, 2 = maybe, 3 = no.
    Coarse on purpose."""
    if score >= RERANK_SURE:
        return 0
    if score >= RERANK_STRONG:
        return 1
    return 2 if score >= RERANK_WEAK else 3


def apply_rerank(query: str, ranked: list[tuple[dict, float]]) -> list[tuple[dict, float]]:
    """Score with the cross-encoder; order by band, then keep RRF's order.

    Sorting purely by the rerank score was measured on the 20-question gold
    set and it LOST: hit@1 0.75 -> 0.65. Reading the four queries that flipped
    explains why, and it is not noise:

      - "урок введение в машинное обучение karpov courses" — the corpus holds a
        file literally named `…-Урок-Введение-в-Машинное-Обучение.pdf`. BM25
        finds it; the cross-encoder prefers a different, more "relevant-reading"
        ML module. A cross-encoder judges topical fit, not identity, so it is
        the wrong tool for a name lookup.
      - "эмбеддер ollama падает 400 на длинном чанке" — here the cross-encoder
        wins outright, surfacing the runbook where RRF returned a checkpoint
        file that merely mentions the words.

    So neither signal dominates, and replacing one with the other trades one
    class of question for another. Banding keeps both: the reranker demotes the
    obvious non-answers (which is where RRF has no floor at all and let "ира"
    inside "IRAC" reach rank 1), and inside a band the lexical+dense fusion
    keeps ordering, which is what wins name lookups.
    """
    score_rerank(query, ranked)
    return band_sort(ranked)


def score_rerank(query: str, ranked: list[tuple[dict, float]]) -> None:
    """Cross-encoder score for each hit, stored as `rerank`. Scores are per
    (query, passage) pair, so scoring a list in two parts and band-sorting the
    concatenation is the same as scoring it whole."""
    if not ranked:
        return
    ce = reranker()
    pairs = [(query, (r["text"] or "")[:1500]) for r, _ in ranked]
    scores = ce.predict(pairs, batch_size=8, show_progress_bar=False)
    for (r, _), sc in zip(ranked, scores):
        r["rerank"] = round(float(sc), 4)


def band_sort(ranked: list[tuple[dict, float]],
              prefer_lang: str | None = None) -> list[tuple[dict, float]]:
    """Order by band, then by fused order. With `prefer_lang` (the language the
    question names) hits in that language go first INSIDE each band: the
    cross-encoder scores a cross-script pair near zero, so a document the
    question asked for by language lost to a same-script sibling on score
    alone. The boost never crosses a band."""
    order = {id(r): i for i, (r, _) in enumerate(ranked)}

    def key(t):
        r = t[0]
        other = bool(prefer_lang) and r.get("lang") != prefer_lang
        return (_band(r["rerank"]), other, order[id(r)])

    return sorted(ranked, key=key)


def match_name(score: float) -> str:
    """The band of one reranker score, named for a reader: "strong" (it answers
    the question), "weak" (maybe) or "none" (it does not)."""
    if score >= RERANK_STRONG:
        return "strong"
    return "weak" if score >= RERANK_WEAK else "none"


def confidence(hits: list[dict]) -> str | None:
    """`match_name` of the best hit; None when no hit carries a reranker score
    (reranking off), because then there is nothing honest to say."""
    scores = [h["rerank"] for h in hits if h.get("rerank") is not None]
    return match_name(max(scores)) if scores else None


def query_payload(tbl, q: str, k: int, *, mode: str = "hybrid", where: str | None = None,
                  per_chunk: bool = False, collapse: str = "path", rerank: bool = True,
                  xlang: bool | None = None, suggest: str | None = None) -> dict:
    """What `--json` prints, as a dict: the hits, the grounding report, the
    verdict line and its machine-readable twin `confidence`. Each reranked hit
    also carries `match`, so a client labels rows with the same thresholds.
    `suggest` is `q` as a client sent it: `suggestions` then offers near indexed
    words for its missing ones, with their places in it."""
    hits, translation = search_with_translation(
        tbl, q, k=k, mode=mode, where=where, per_chunk=per_chunk,
        collapse=collapse, rerank=rerank, xlang=xlang)
    for h in hits:
        if h.get("rerank") is not None:
            h["match"] = match_name(h["rerank"])
    def scoped_grounding(text: str) -> dict[str, int]:
        return dict(grounding(tbl, text, where=where) if where else grounding(tbl, text))

    if translation:
        # The translated words a document holds: a client marks them on a hit
        # in the translation's language, which the question's words never reach.
        translation["grounding"] = scoped_grounding(translation["text"])
    counts = scoped_grounding(q) if mode != "vector" else {}
    payload = {"grounding": counts,
               "verdict": verdict(hits) if rerank else None,
               "confidence": confidence(hits) if rerank else None,
               "translation": translation,
               "hits": hits}
    if suggest is not None:
        payload["suggestions"] = near_words(tbl, suggest, counts, where=where)
    return payload


def verdict(hits: list[dict]) -> str | None:
    """One honest line about whether anything here answers the question."""
    top = max((h.get("rerank") or 0.0) for h in hits) if hits else 0.0
    if top >= RERANK_STRONG:
        return None
    if top >= RERANK_WEAK:
        return (f"слабое совпадение (лучшее {top:.2f}) — возможно, это не ответ "
                f"на твой вопрос, а просто похожий текст")
    return (f"в базе, похоже, нет ответа (лучшее совпадение {top:.2f}). "
            f"Ниже — то, что ранкер счёл наиболее близким; относись как к "
            f"догадке, не как к ответу")


def _dense_leg(tbl, qv, cols, pool, where, with_vector=False):
    sel = cols + ["_distance"] + (["vector"] if with_vector else [])
    q = tbl.search(qv).metric("cosine").limit(pool).select(sel)
    if where:
        q = q.where(where, prefilter=True)
    return _rows(q.to_list(), cols)


def _sparse_leg(tbl, text, cols, pool, where, with_vector):
    fts_cols = cols + ["_score"] + (["vector"] if with_vector else [])
    try:
        q = tbl.search(text, query_type="fts").limit(pool).select(fts_cols)
        if where:
            q = q.where(where, prefilter=True)
        return _rows(q.to_list(), cols)
    except Exception as exc:  # noqa: BLE001 — dense still answers
        # Not silently. A build once failed to create this index and every
        # "hybrid" query answered dense-only for a day without a word.
        if not _FTS_WARNED:
            print(f"warning: full-text half of the hybrid search is "
                  f"unavailable, answering dense-only ({exc}). Rebuild it: "
                  f"kb_index.py --manifest … (its last step) or "
                  f"tbl.create_fts_index('text', replace=True)",
                  file=sys.stderr)
            _FTS_WARNED.append(1)
        return []


def _rrf(lists: list[list[dict]]) -> list[tuple[dict, float]]:
    """Reciprocal Rank Fusion of ranked hit lists, one entry per chunk."""
    rrf: dict[tuple, float] = {}
    keep: dict[tuple, dict] = {}
    for lst in lists:
        for i, r in enumerate(lst):
            key = (r["path"], r["chunk_idx"])
            rrf[key] = rrf.get(key, 0.0) + 1.0 / (RRF_K + i + 1)
            held = keep.setdefault(key, r)
            if held is not r:
                # one channel measured cosine, the other BM25 — a fused hit
                # reports both
                for field in ("cosine", "bm25"):
                    if held.get(field) is None and r.get(field) is not None:
                        held[field] = r[field]
    return sorted(((keep[key], s) for key, s in rrf.items()), key=lambda t: -t[1])


def _with_translation(tbl, ranked, window, translated, emb, qv, cols, pool,
                      where, want_vec):
    """Append the best hits of the translated question to the reranker window.

    The translated legs only ADD candidates; they never reorder what the
    question found in its own language. Fusing all four lists was measured
    first: at equal weight cross-language hit@5 rose 0.58 -> 0.83, but on the
    older gold set Russian questions with Russian answers fell 0.78 -> 0.44 (at
    half weight still 0.78 -> 0.67), because English hits pushed the right note
    down and the band sort keeps the fused order. So the original ranking
    stays, and the best translated hits it did not already put in the window
    are appended to it: only the cross-encoder can lift them above it.

    Without an embedding of the translation only its words are searched: what
    the question already found must not be lost to an addition that failed.

    Returns the new ranking and the appended hits (still to be scored).
    """
    try:
        tv = emb.encode([translated], kind="query")[0]
    except K.EmbeddingError as e:
        print(f"translation searched by words only: {e}", file=sys.stderr, flush=True)
        t_dense = []
    else:
        t_dense = _dense_leg(tbl, tv, cols, pool, where, with_vector=want_vec)
    t_sparse = _sparse_leg(tbl, translated, cols, pool, where, want_vec)
    # The number printed next to a hit must mean "how well does this match what
    # was ASKED", so cosine is recomputed against the original question.
    for r in t_dense:
        r["cosine"] = None  # measured against the translation, not the question
    for r in t_dense + t_sparse:
        if qv is not None and r.get("_vector") is not None:
            r["cosine"] = round(cosine(qv, r["_vector"]), 4)
    # New DOCUMENTS only, best chunk of each: results are one per document, so
    # a second chunk of a note already in the window, or a fifth chunk of a new
    # one, buys a cross-encoder call (~0.09s) and no new answer.
    seen = {r["path"] for r, _ in ranked[:window]}
    extra = []
    for r, s in _rrf([t_dense, t_sparse]):
        if r["path"] not in seen:
            seen.add(r["path"])
            extra.append((r, s))
            if len(extra) >= XLANG_EXTRA:
                break
    moved = {(r["path"], r["chunk_idx"]) for r, _ in extra}
    rest = [(r, s) for r, s in ranked[window:]
            if (r["path"], r["chunk_idx"]) not in moved]
    return ranked[:window] + extra + rest, extra


def _with_lang_filter(tbl, ranked, window, query, qv, cols, pool, where, want_vec):
    """Append the best new documents of the question searched only among
    documents in the language it names (see `named_lang`). Same rule as
    `_with_translation`: only add to the window, never reorder it. The legs use
    the question itself, so their cosine is already against what was asked."""
    l_dense = (_dense_leg(tbl, qv, cols, pool, where, with_vector=want_vec)
               if qv is not None else [])
    l_sparse = _sparse_leg(tbl, query, cols, pool, where, want_vec)
    seen = {r["path"] for r, _ in ranked[:window]}
    extra = []
    for r, s in _rrf([l_dense, l_sparse]):
        if r["path"] not in seen:
            seen.add(r["path"])
            extra.append((r, s))
            if len(extra) >= XLANG_EXTRA:
                break
    if not extra:
        return ranked, []
    moved = {(r["path"], r["chunk_idx"]) for r, _ in extra}
    rest = [(r, s) for r, s in ranked[window:]
            if (r["path"], r["chunk_idx"]) not in moved]
    return ranked[:window] + extra + rest, extra


def search(tbl, query: str, k: int = 10, mode: str = "hybrid", where: str | None = None,
           emb=None, per_chunk: bool = False, collapse: str = "path",
           rerank: bool = True, xlang: bool | None = None, *, require_dense: bool = False):
    return search_with_translation(tbl, query, k=k, mode=mode, where=where, emb=emb,
                                   per_chunk=per_chunk, collapse=collapse,
                                   rerank=rerank, xlang=xlang, require_dense=require_dense)[0]


def _and(where: str | None, clause: str) -> str:
    return f"({where}) AND {clause}" if where else clause


def _validate_hybrid_candidates(dense, sparse):
    from andantino_hybrid import validate_vector

    if any(row["cosine"] is None or not -1 <= row["cosine"] <= 1 for row in dense):
        raise ValueError("Dense search returned an invalid cosine score.")
    for row in (*dense, *sparse):
        validate_vector(row.get("_vector"))


def _book_candidates(tbl, query, qv, cols, pool, where, mode, want_vec, limit, *, require_dense=False):
    """The best passage of each document among the rows the full-books option
    added. They are searched apart, so a long book cannot push notes out of the
    candidate pool."""
    dense = (_dense_leg(tbl, qv, cols, pool, where, with_vector=want_vec)
             if qv is not None and mode != "fts" else [])
    sparse = _sparse_leg(tbl, query, cols, pool, where, want_vec) if mode != "vector" else []
    if require_dense:
        _validate_hybrid_candidates(dense, sparse)
    for r in sparse:
        if qv is not None and r["cosine"] is None and r.get("_vector") is not None:
            r["cosine"] = round(cosine(qv, r["_vector"]), 4)
    if mode == "vector":
        ranked = [(r, r["cosine"]) for r in dense]
    elif mode == "fts":
        ranked = [(r, r["bm25"]) for r in sparse]
    else:
        ranked = _rrf([dense, sparse])
    best: dict[str, tuple] = {}
    for r, order in ranked:
        r["_added"] = True
        best.setdefault(r["path"], (r, order))
    return list(best.values())[:limit]


def _keep_room(docs: list[tuple], k: int, reranked: bool) -> list[tuple]:
    """Cut to `k` while passages from the added rows take at most half, as long
    as there are other documents that answer."""
    held = [r for r, _ in docs
            if not r.get("_added") and not (reranked and r["rerank"] < RERANK_WEAK)]
    held = {id(r) for r in held[: k - k // 2]}
    free = k - len(held)
    out = []
    for r, order in docs:
        if id(r) in held:
            out.append((r, order))
        elif free > 0:
            out.append((r, order))
            free -= 1
    return out


def search_with_translation(tbl, query: str, k: int = 10, mode: str = "hybrid",
                            where: str | None = None, emb=None, per_chunk: bool = False,
                            collapse: str = "path", rerank: bool = True,
                            xlang: bool | None = None, *,
                            require_dense: bool = False) -> tuple[list[dict], dict | None]:
    """`search`, plus the translation the question was also asked in:
    {"lang": "en", "text": "..."}, or None when it was asked as typed only."""
    cols = _cols(tbl)
    pool = max(k * 5, 40)
    have = set(tbl.schema.names)
    if "vector" not in have:
        if mode != "fts":
            raise ValueError("This index has no embeddings. Use --mode fts.")
        rerank = False
        xlang = False
    # Document-level browsing reserves room for notes by searching added book
    # rows separately. Explicit passage requests need the raw chunk ranking:
    # _book_candidates would otherwise discard all but one added passage per
    # book before per_chunk/collapse='none' can take effect.
    added = (not per_chunk and collapse != "none" and "depth" in have
             and tbl.count_rows(filter="depth = 'extra'") > 0)
    added_where = _and(where, "depth = 'extra'") if added else None
    if added:
        where = _and(where, "depth IS NULL")
    if xlang is None:
        xlang = XLANG_DEFAULT

    # Started before anything else, so the on-device translation (~2s, mostly
    # model load) runs while the original legs are searched and reranked.
    # Only with the reranker: without it the translated hits sit below the
    # original window and cannot change the top k, so they are not worth ~2s.
    pending = None
    pair = None
    if xlang and rerank and mode == "hybrid":
        pair = translation_target(query)
        if pair:
            import kb_translate  # noqa: PLC0415 — only a translated query pays for it
            pending = kb_translate.start(query, *pair)

    qv = None
    dense = []
    if mode in ("hybrid", "vector"):
        emb = emb or K.query_embedder()
        qv = emb.encode([query], kind="query")[0]
        dense = _dense_leg(tbl, qv, cols, pool, where, with_vector=require_dense)
        if require_dense and not dense:
            raise ValueError("Dense search returned no candidates.")

    sparse = []
    # A hit only the sparse channel found still needs a comparable relevance
    # figure, so fetch its vector and score it against the query here rather
    # than leaving a blank next to the dense hits.
    want_vec = qv is not None and "vector" in have
    if mode in ("hybrid", "fts"):
        sparse = _sparse_leg(tbl, query, cols, pool, where, want_vec)

    if require_dense:
        _validate_hybrid_candidates(dense, sparse)

    if qv is not None:
        for r in sparse:
            if r["cosine"] is None and r.get("_vector") is not None:
                r["cosine"] = round(cosine(qv, r["_vector"]), 4)

    if mode == "vector":
        ranked = [(r, r["cosine"]) for r in dense]
    elif mode == "fts":
        ranked = [(r, r["bm25"]) for r in sparse]
    else:
        ranked = _rrf([dense, sparse])
    # The cross-encoder sees a bounded candidate list, so cut the pool before
    # paying for it: reranking 40 chunks costs ~3s, reranking 200 would not
    # improve an answer the retriever already failed to surface.
    window = max(k * 3, 24)
    if rerank:
        # Scored first, so a pending translation (~2s on-device) finishes
        # behind this (~3s) instead of in front of it.
        score_rerank(query, ranked[:window])
    translated = pending.result() if pending else None
    if translated:
        ranked, extra = _with_translation(tbl, ranked, window, translated, emb,
                                          qv, cols, pool, where, want_vec)
        score_rerank(query, extra)
        window += len(extra)
    # Without the reranker an appended hit sits below the window and cannot
    # change the top k, so the extra legs are not worth running.
    lang = named_lang(query) if rerank and mode == "hybrid" and "lang" in have else None
    if lang:
        lw = f"lang = '{lang}'" if not where else f"({where}) AND lang = '{lang}'"
        ranked, lang_extra = _with_lang_filter(tbl, ranked, window, query, qv,
                                               cols, pool, lw, want_vec)
        score_rerank(query, lang_extra)
        window += len(lang_extra)
    books = (_book_candidates(tbl, query, qv, cols, pool, added_where, mode,
                              want_vec, max(k, 3), require_dense=require_dense) if added else [])
    if rerank:
        score_rerank(query, books)
        ranked = band_sort(ranked[:window] + books, prefer_lang=lang)
    elif books:
        # No common score to merge on: take turns, the rest of the index first.
        pairs = zip_longest(ranked, books)
        ranked = [hit for pair_ in pairs for hit in pair_ if hit is not None]
    # One answer per document. Five chunks of the same note are one answer, and
    # showing them five times spent the whole result list on one file — measured
    # on this corpus, two of five slots were repeats of a hit already listed.
    # `--per-chunk` restores the raw chunk ranking for debugging the ranker.
    #
    # `--collapse content` goes further and folds two *paths* holding the same
    # bytes into one hit. A `--manifest` build prunes nothing, so rows written
    # before the harvest learned to dedup by sha256 still sit in the table under
    # the other copy's path; by path they look like two answers.
    out: list[dict] = []
    seen: set[str] = set()
    docs = []
    for r, order in ranked:
        key = r["path"]
        if collapse == "content" and r.get("file_sha256"):
            key = r["file_sha256"]
        if not per_chunk and collapse != "none" and key in seen:
            continue
        seen.add(key)
        docs.append((r, order))
    if added:
        docs = _keep_room(docs, k, rerank)
    for r, order in docs:
        r = dict(r)
        r.pop("_vector", None)
        r.pop("_added", None)
        if r.get("rerank") is not None:
            # The only number here that is comparable ACROSS queries.
            r["score"], r["score_kind"] = r["rerank"], "rerank"
        elif mode == "fts" or r.get("cosine") is None:
            r["score"], r["score_kind"] = r.get("bm25"), "bm25"
        else:
            r["score"], r["score_kind"] = r["cosine"], "cosine"
        if r["score"] is None:
            r["score"], r["score_kind"] = 0.0, "unscored"
        r["rrf"] = round(order, 5) if mode == "hybrid" else None
        r["rank"] = len(out) + 1
        out.append(r)
        if len(out) >= k:
            break
    return out, ({"lang": pair[1], "text": translated} if pair and translated else None)


def main(args: argparse.Namespace | None = None) -> int:
    if args is None:
        args = _parser().parse_args()

    tbl = open_table()
    q = " ".join(args.query)
    mode = args.mode or ("hybrid" if "vector" in tbl.schema.names else "fts")
    try:
        payload = query_payload(tbl, q, args.k, mode=mode, where=args.where,
                                per_chunk=args.per_chunk, collapse=args.collapse,
                                rerank=not args.no_rerank,
                                xlang=False if args.no_xlang else None)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0
    hits, note = payload["hits"], payload["verdict"]
    ground = list(payload["grounding"].items())
    for line in (note, render_grounding(ground)):
        if line:
            print(f"⚠  {line}")
    if note or render_grounding(ground):
        print()
    if args.compact:
        # One line per hit, for the `kb` entry point. Same hits, same order,
        # same score — only the per-hit detail block is dropped.
        for h in hits:
            rel = h["path"].replace(str(Path.home()), "~")
            body = " ".join(h["text"].split())[: args.chars]
            print(f"{h['rank']:>2}. {h['score']:.3f} {rel}:{h['start_line']} "
                  f"- {body}")
        return 0
    for h in hits:
        rel = h["path"].replace(str(Path.home()), "~")
        tags = " ".join(
            f"[{h[c]}]" for c in ("domain", "doc_kind", "status", "file_kind")
            if h.get(c)
        )
        print(f"{h['score']:.4f} {h['score_kind']:<7} {rel}:{h['start_line']}  {tags}")
        detail = []
        if h["score_kind"] != "bm25" and h.get("bm25") is not None:
            detail.append(f"bm25 {h['bm25']:.2f}")
        if h.get("rrf") is not None:
            detail.append(f"rrf {h['rrf']:.4f}")
        if detail:
            print(f"        {' · '.join(detail)}")
        if h.get("also_at"):
            print(f"        also_at: {h['also_at'].replace(str(Path.home()), '~')[:200]}")
        if h["heading_path"]:
            print(f"        § {h['heading_path'][:150]}")
        body = " ".join(h["text"].split())[: args.chars]
        print(f"        {body}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(_cli_args))
