"""A missing word gets a near word that the index really holds, never a rewrite."""

import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_common as K
    import kb_query as query
    import kb_serve as serve


ROWS = [
    ("a.txt", "The apartment rental agreement lists the deposit. Their keys are there."),
    ("b.txt", "Signed rental agreement for the garage."),
    ("c.txt", "An agreemant copy with a spelling mistake."),
    ("d.txt", "Договор аренды квартиры. Ещё один ёжик."),
    ("e.txt", "חוזה שכירות לדירה ברחוב הרצל"),
    ("f.txt", "A single parcel receipt."),
    ("g.txt", "Parcel parcels parcel, then a parce on its own."),
    ("g.txt", "A second chunk of the same file with a parce."),
]


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class SuggestionTests(unittest.TestCase):
    def setUp(self):
        import lancedb

        root = self.enterContext(tempfile.TemporaryDirectory())
        rows = [{"path": path, "file_sha256": "0" * 64, "heading_path": "", "chunk_idx": [p for p, _ in ROWS[:i]].count(path), "start_line": i + 1,
                 "text": text, "mtime": 0.0, "root": "synthetic"} for i, (path, text) in enumerate(ROWS)]
        self.table = lancedb.connect(root).create_table(K.TABLE, rows)
        self.table.create_fts_index("text", with_position=True, **K.fts_index_kwargs())

    def index(self, *texts):
        """A second index that holds only `texts`, one file each."""
        import lancedb

        root = self.enterContext(tempfile.TemporaryDirectory())
        table = lancedb.connect(root).create_table(
            K.TABLE, [{"path": f"{i}.txt", "file_sha256": "0" * 64, "heading_path": "", "chunk_idx": 0,
                       "start_line": 1, "text": text}
                      for i, text in enumerate(texts)])
        table.create_fts_index("text", with_position=True, **K.fts_index_kwargs())
        self.table = table

    def index_documents(self, *documents, left_out=(), versions=False):
        """A second index with the chunks that the indexer makes of `documents`, which
        are files of their own or, with `versions`, versions of one file."""
        import lancedb

        root = self.enterContext(tempfile.TemporaryDirectory())
        rows = [{"path": f"it's {0 if versions else i}.txt", "file_sha256": str(i) * 64,
                 "heading_path": c.heading_path, "chunk_idx": c.idx, "start_line": c.start_line, "text": c.text}
                for i, text in enumerate(documents) for c in K.chunk_markdown(text, title="Title") if c.idx not in left_out]
        self.table = lancedb.connect(root).create_table(K.TABLE, rows)
        self.table.create_fts_index("text", with_position=True, **K.fts_index_kwargs())
        return [row["text"] for row in rows]

    def offers(self, text, **options):
        return query.near_words(self.table, text, dict(query.grounding(self.table, text, **options)), **options)

    def suggest(self, text, **options):
        return {offer["word"]: offer["near"] for offer in self.offers(text, **options)}

    def test_every_single_edit_in_three_scripts(self):
        cases = {
            "apartmnt": "apartment", "apartmennt": "apartment", "apartmant": "apartment",
            "apratment": "apartment", "xpartment": "apartment",
            "apartmen": "apartment", "apartmentx": "apartment",
            "догвор": "договор", "договвор": "договор", "договир": "договор", "догвоор": "договор",
            "ежик": "ёжик",
            "שכרות": "שכירות", "שכיררות": "שכירות", "שכירוח": "שכירות", "שכריות": "שכירות",
        }
        for typed, expected in cases.items():
            with self.subTest(typed=typed):
                self.assertEqual(self.suggest(typed), {typed: expected})

    def test_the_word_in_the_most_documents_wins(self):
        # "agreement" is in two files, the misspelled "agreemant" in one.
        self.assertEqual(self.suggest("agreemont"), {"agreemont": "agreement"})
        # Repeats and further chunks of one file count once.
        self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})
        self.index("parce parce parce", "parcel", "parcel")
        self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})

    def test_only_long_missing_letter_words_are_corrected(self):
        for typed in ("agreement",      # held by a document
                      "kes",            # too short
                      "depositz9",      # not letters only
                      "there",          # a stop word: not indexed, so not known missing
                      "zzzzzzzz",       # nothing near
                      "apartmetn2"):
            with self.subTest(typed=typed):
                self.assertEqual(self.suggest(typed), {})

    def test_only_a_word_the_index_finds_is_offered(self):
        # "the" is in the text but the index leaves stop words out; "Thor" is in both.
        self.index("the Thor rental", "the lease", "the deposit")
        self.assertEqual(self.suggest("ther rental"), {"ther": "thor"})
        self.index("the rental")
        self.assertEqual(self.suggest("ther rental"), {})
        # "such" is in more files, but only the index leaves it out.
        self.index("such rich", "such sic")
        self.assertEqual(self.suggest("sich"), {"sich": "rich"})

    def test_a_part_of_a_word_cut_between_two_chunks_is_not_offered(self):
        def document(word, at):
            """A paragraph of more than MAX_CHARS without a line or sentence end, `word` at `at`."""
            return ("lorem " * 1000)[:at - 1] + " " + word + " " + "lorem " * 500

        end, start = K.TARGET_CHARS, K.TARGET_CHARS - K.OVERLAP_CHARS
        for word, cut, typed in (("\u05e9\u05db\u05d9\u05e8\u05d5\u05ea", 5, "\u05e9\u05db\u05d9\u05e8\u05d5\u05d7"),
                                 ("agreements", 9, "agreementz"), ("subagreement", 9, "subagreemenz")):
            for edge in (end, start):
                at = edge - cut
                with self.subTest(word=ascii(word), edge=edge):
                    texts = self.index_documents(document(word, at))
                    part = word[:cut] if edge == end else word[cut:]
                    self.assertTrue(any(text.endswith(" " + part) or f"\n\n{part} " in text for text in texts))
                    self.assertEqual(self.suggest(typed), {typed: word})
        # Alone, the part is one error away and the whole word is not.
        for word, edge, cut, typed in (("rentalist", end, 6, "rentaq"), ("prerental", start, 3, "rentaq"),
                                       ("rental_agreement", start, 7, "agreemant"), ("rental_agreement", end, 6, "rentaq"),
                                       ("l'agreement", start, 1, "agreemant"), ("agreement's", end, 10, "agreemant"),
                                       ("l''agreement", start, 1, "agreemant"), ("agreement''s", end, 11, "agreemant")):
            with self.subTest(word=word, edge=edge):
                self.index_documents(document(word, edge - cut))
                self.assertEqual(self.suggest(typed), {})
                # With the neighbour left out of the index the cut is still there.
                self.index_documents(document(word, edge - cut), left_out=(1,) if edge == end else (0,))
                self.assertEqual(self.suggest(typed), {})
        # The later chunks of one file say nothing about where another one ends.
        texts = self.index_documents(document("rentalist", end - 6), "A signed rental", left_out=(1,))
        self.assertTrue(len(texts) > 2 and texts[0].endswith(" rental") and texts[-1].endswith(" rental"))
        self.assertEqual(self.suggest("rentaq"), {"rentaq": "rental"})

    def test_a_word_that_fills_a_chunk_is_looked_up_at_both_ends(self):
        # One chunk holds only signs and "agreement": the first one, where the word goes on
        # behind it, the last one, where the signs join it to an "x" before it, or the only one.
        signs = "'" * (K.TARGET_CHARS - len("agreement"))
        last = ("lorem " * 600)[:2 * (K.TARGET_CHARS - K.OVERLAP_CHARS) - 20] + "x" + "'" * 500 + "agreement"
        for name, document, at, expected in (("first", signs + "agreements " + "lorem " * 750, 0, {}), ("last", last, -1, {}),
                                             ("only", signs + "agreement", 0, {"agreemant": "agreement"})):
            with self.subTest(name):
                texts = self.index_documents(document)
                self.assertEqual(len(texts) == 1, name == "only")
                self.assertRegex(texts[at], r"\ATitle\n\n'+agreement\Z")
                self.assertEqual(self.suggest("agreemant"), expected)

    def test_a_whole_word_at_the_edge_of_a_chunk_is_offered(self):
        filler = "lorem ipsum\n\n" * 200
        for name, document in (("only word", "agreement"), ("first and last", f"agreement {filler} rental"),
                               ("sections", f"# One\n\n{filler}rental\n\n# Two\n\nagreement {filler}"),
                               ("whole at a cut", "lorem " * 315 + "agreement rental " + "lorem " * 500),
                               ("title of a section", f"{filler}\n\n# Agreement\n\n{filler}\n\n# Rental\n\n{filler}")):
            with self.subTest(name):
                self.index_documents(document)
                self.assertEqual(self.suggest("agrement"), {"agrement": "agreement"})
                if name != "only word":
                    self.assertEqual(self.suggest("rentl"), {"rentl": "rental"})

    def test_a_word_at_a_cut_is_read_only_inside_the_neighbour(self):
        # The first chunk ends in the word. The second, where it stands inside, is
        # long and ranks last. The same for a word that begins the second chunk of
        # a document whose first one ranks last.
        first = "x" * (K.TARGET_CHARS - 7) + " parcel " + "filler " * 1000
        second = "filler " * 243 + "x" * 9 + " parcel " + "x" * 3000
        # Here the first chunk ends in a part of a word, and the second has "parcel" further on.
        part = "x" * (K.TARGET_CHARS - 7) + " parceling " + "filler " * 100 + "parcel " + "filler " * 500
        for name, document, near, far in (("end", first, 0, 1), ("start", second, 1, 0), ("part", part, 0, 1)):
            with self.subTest(name):
                texts = self.index_documents(document, "parcer")
                self.assertTrue(texts[near].endswith(" parcel") or texts[near].startswith("Title\n\nparcel ") or name == "part")
                self.assertIn("parcel", texts[far])
                self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})
                with patch.object(query, "_NEAR_ROWS", 2):
                    self.assertEqual(self.suggest("parcet"), {"parcet": "parcer"})

    def test_a_word_at_the_edge_of_the_neighbour_counts_only_when_it_is_whole(self):
        # One chunk ends in the first part of "rentalist", the next begins with the last part of "prerental".
        start, end = K.TARGET_CHARS - K.OVERLAP_CHARS, K.TARGET_CHARS
        document = ("lorem " * 400)[:start - 4] + " prerental "
        document += ("lorem " * 400)[:end - 7 - len(document)] + " rentalist " + "lorem " * 500
        texts = self.index_documents(document)
        self.assertTrue(texts[0].endswith(" rental") and texts[1].startswith("Title\n\nrental "))
        self.assertEqual(self.suggest("rentaq"), {})
        # The last chunk ends right behind the cut, so the word is at its end too, but whole.
        last = 2 * start + end
        texts = self.index_documents(("lorem " * 600 + "parcer " * 200 + "lorem " * 100)[:last - 7] + " parcel.")
        self.assertTrue(texts[-2].endswith(" parcel") and texts[-1].endswith(" parcel."))
        self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})

    def test_a_cut_is_looked_up_in_the_same_version_of_the_file(self):
        # The first chunk ends in "parcel" in both versions, and only one has it as a
        # word: inside its next chunk, or at the end of a paragraph, so without a cut.
        before = ("lorem " * 400)[:K.TARGET_CHARS - 7] + " "
        part, inside, ending = (before + word + "filler " * 500 for word in ("parceling ", "parcel ", "parcel\n\n"))
        for documents in ((part, inside), (inside, part), (part, ending), (ending, part)):
            texts = self.index_documents(*documents, versions=True)
            self.assertEqual(sum(text.endswith(" parcel") for text in texts), 2)
            for i, document in enumerate(documents):
                with self.subTest(cut=ending not in documents, first=documents[0] is part, asked=document is part):
                    where = f"concat(path, file_sha256) IN ('it''s 0.txt{str(i) * 64}')"
                    self.assertEqual(self.suggest("xarcel", where=where),
                                     {} if document is part else {"xarcel": "parcel"})
            self.assertEqual(self.suggest("xarcel"), {"xarcel": "parcel"})

    def test_only_the_chunks_at_the_places_and_next_to_them_are_read(self):
        from lancedb.query import LanceEmptyQueryBuilder

        # "parcel" ends the first chunk of one file and the last chunk of two others.
        start = K.TARGET_CHARS - K.OVERLAP_CHARS
        filler = "lorem " * 2000
        documents = (filler[:K.TARGET_CHARS - 7] + " parceling " + filler, filler[:3 * start + 900] + " parcel", "A parcel")
        self.index_documents(*documents)
        read, to_list = [], LanceEmptyQueryBuilder.to_list

        def reading(builder, *args, **options):
            rows = to_list(builder, *args, **options)
            read.extend((row["path"], row["chunk_idx"]) for row in rows)
            return rows

        with patch.object(LanceEmptyQueryBuilder, "to_list", reading):
            self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})
        self.assertEqual(sorted(read), [("it's 0.txt", 0), ("it's 0.txt", 1), ("it's 1.txt", 3), ("it's 2.txt", 0)])

    def test_of_two_words_in_as_many_documents_the_first_by_code_points_wins(self):
        self.index("parcet", "parcel")
        self.assertEqual(self.suggest("parcex"), {"parcex": "parcel"})
        # "ё" has the higher code point, although the alphabet puts it before "у".
        self.index("тёрка", "турка")
        self.assertEqual(self.suggest("тэрка"), {"тэрка": "турка"})

    def test_a_stop_word_is_not_offered(self):
        self.index("когда придёт дождь", "איפה הבית")
        for typed in ("когдв", "איפח"):
            with self.subTest(typed=typed):
                self.assertEqual(self.suggest(typed), {})

    def test_each_filter_on_the_typed_word_matters(self):
        # Each of these has a word one edit away in the documents.
        longest = "abcdefghij" * 3
        self.index("three keys", "deposit", longest)
        for typed in ("there",          # a stop word of the index
                      "deposit9",       # not letters only
                      "kes",            # three letters
                      longest + "k"):   # 31 letters
            with self.subTest(typed=typed):
                self.assertEqual(self.suggest(typed), {})
        typed = "x" + longest[1:]
        self.assertEqual(self.suggest(typed), {typed: longest})

    def test_a_word_too_long_for_the_index_gets_no_suggestion(self):
        # The index leaves out a word of 40 bytes or more, which is 20 letters here.
        for held in ("электрооборудование", "א" * 9 + "ב" * 10):
            self.index(held)
            with self.subTest(held=held):
                longer = held[:2] + held[1:]
                self.assertEqual((len(held.encode()), len(longer.encode())), (38, 40))
                self.assertEqual(self.suggest(longer), {})
                shorter = held[:2] + held[3:]
                self.assertEqual(self.suggest(shorter), {shorter: held})
        # So its count is zero when a document holds it, wherever its neighbour is.
        self.index("электрооборудованием", "электрооборудование")
        self.assertEqual(self.suggest("электрооборудованием"), {})

    def test_a_word_too_long_only_in_its_longer_letters_gets_no_suggestion(self):
        # One letter of each takes more bytes in capitals or in small letters, and
        # the index leaves the word out when a document has it in the longer ones.
        accents = "\u00c0\u00c1\u00c2\u00c3\u00c4\u00d8\u00c6\u00c7\u00c8\u00c9\u00ca\u00cb\u00cc\u00cd\u00ce\u00cf"
        for held in (accents + "\u00d0\u00d1A\u1e9e",                 # the capital sharp s is longer
                     accents + "ABCDE\u2c62",                       # so is the capital l with a tilde
                     accents.lower() + "abcde\u212a",               # and the Kelvin sign
                     accents.lower()[1:] + "abcdefg\u212b",        # and the angstrom sign
                     "a" + "\u2c65" * 13):                          # here the small letter is longer
            for typed in (held, held.lower(), held.upper()):
                near = typed.lower()[1:]
                self.index(held, near)
                with self.subTest(held=ascii(held), typed=ascii(typed)):
                    self.assertGreaterEqual(len(held.encode()), 40)
                    self.assertEqual(self.suggest(typed), {})
        # A shorter word with such letters still gets one.
        self.index("stra\u00dfenk\u00e5\u2c65")
        self.assertEqual(self.suggest("stra\u00dfnk\u00e5\u2c65"),
                         {"stra\u00dfnk\u00e5\u2c65": "stra\u00dfenk\u00e5\u2c65"})

    def test_a_near_word_too_long_where_it_stands_on_its_own_is_not_offered(self):
        # In capitals the word takes 40 bytes, so the index has it only from the longer name.
        near = "\u00e0" * 18 + "\u00dfs"
        capital, name = "\u00c0" * 18 + "\u1e9eS", near + "_suffix"
        self.assertEqual([len(near.encode()), len(capital.encode()), capital.lower()], [39, 40, near])
        self.index(f"{capital} {name}")
        self.assertEqual(self.suggest(near[:-1]), {})
        self.index(f"{near} {name}")
        self.assertEqual(self.suggest(near[:-1]), {near[:-1]: near})

    def test_the_index_decides_which_words_it_leaves_out(self):
        # Not the setting of the moment, which is for the next index.
        for built, now, held, expected in (("", "ru", "there three", {}), ("", "ru", "three", {}),
                                           ("ru", "", "there three", {}), ("ru", "", "three", {"there": "three"})):
            with self.subTest(built=built, held=held):
                with patch.dict(os.environ, {"KB_FTS_LANG": built}):
                    self.index(held)
                with patch.dict(os.environ, {"KB_FTS_LANG": now}):
                    self.assertEqual(self.suggest("there"), expected)

    def test_the_counts_are_over_the_best_matching_chunks(self):
        # The longer chunks rank last, and there are more of them.
        self.index(*["parce"] * 11, *["parcel and a few more words of filler text"] * 12)
        self.assertEqual(self.suggest("parcet"), {"parcet": "parcel"})
        self.assertEqual(query._NEAR_ROWS, 1000)
        with patch.object(query, "_NEAR_ROWS", 11):
            self.assertEqual(self.suggest("parcet"), {"parcet": "parce"})

    def test_the_places_are_those_of_the_plain_word_in_the_query(self):
        # Places count Unicode scalars: the emoji is one, the decomposed "é" two.
        text = "\U0001f44d cafe\u0301 Agrement, agrement_x AGREMENT rentl"
        self.assertEqual(self.offers(text), [
            {"word": "agrement", "near": "agreement", "at": [8, 29]},
            {"word": "rentl", "near": "rental", "at": [38]},
        ])

    def test_a_word_that_is_part_of_something_longer_gets_no_offer(self):
        for before, after in (
                ("", "\u0301"), ("q\u0301", ""), ("", "\u180b"), ("", "\u05b0"), ("", "\u064e"), ("", "\u093e"),
                ("", "\ufe0f"), ("1\ufe0f\u20e3", ""), ("2", ""), ("", "2"), ("", "\u00b2"), ("", "\u2167"),
                ("x_", ""), ("", "_x"), ("", "\u203f"), ("", "\u00ad"), ("", "\u200bface"), ("inter\u200d", ""),
                ("", "\u2060"), ("\u200e", ""), ("", "\ue000"), ("", "'s"), ("l'", ""), ("", "'2"), ("", "\u2019s"),
                ("", "\u05f3s"), ("", '"s'), ("", "\u00b7s"),
                ("", "\u2032s"), ("", "\u2033s"), ("s\u2033", ""), ("", "\u2057s"), ("", "\u3003s"), ("", "\u02dds"),
                ("", "\u00a8s"), ("", "\u02f6s"), ("", "\u1fbds"), ("", "\u0387s"), ("", "\u22c5s"),
                ("", "''s"), ("s''", ""), ("", "\u2032\u2032s"), ("", "'\u2019'2"), ("s``", ""),
                ("", "\u2018s"), ("", "\uff07s"), ("", "\u05f4s"), ("", "\u2027s"), ("", "`s"), ("", "\u00b4s"),
                ("", "\u201cs"), ("", "\u201ds"), ("", "\u201es"), ("s\u201d", ""), ("", "\u201as"), ("", "\u201bs"),
                ("", "\u201fs"), ("", "\u00abs"), ("", "\u00bbs"), ("", "\u2039s"), ("", "\u203as"), ("", "\uff02s"),
                ("", "\u059c"), ("", "\u059d"), ("\u05d0\u059e", ""), ("", "\u02bc"), ("", "\U000e0027"),
                ("x\u275c", ""), ("", "\u301es"), ("\u05d0\u2e42", ""), ("", "\u30fbs"), ("", "\u055as"),
                ("", "\U000e0080"), ("", "\uff40s"), ("", "\0suffix"), ("\0", ""), ("", "\x1b"), ("\x7f", ""), ("", "\x9b")):
            text = f"{before}agrement{after}"
            with self.subTest(text=ascii(text)):
                self.assertEqual([offer for offer in self.offers(text) if offer["word"] == "agrement"], [])
                # The same word on its own in the query is still offered, and only it.
                both = f"{text} agrement"
                self.assertEqual(self.offers(both),
                                 [{"word": "agrement", "near": "agreement", "at": [len(text) + 1]}])

    def test_a_word_in_an_address_gets_no_offer(self):
        for text in ("agrement@example.org", "first.agrement@example.org", "info@agrement.example", "@agrement", "<agrement@x>",
                     "https://example.org/agrement", "agrement://x", "mailto:x@y?subject=agrement", "file:/agrement.txt"):
            with self.subTest(text=text):
                self.assertEqual(self.offers(text), [])
                # The same word outside the address still gets one.
                self.assertEqual(self.offers(f"{text} agrement"),
                                 [{"word": "agrement", "near": "agreement", "at": [len(text) + 1]}])
        for text in ("agrement @ work", "agrement.pdf", "agrement: x", "agrement // x", "agrement/x", "agrement:x",
                     'agrement dept"@example.org'):
            with self.subTest(text=text):
                self.assertIn({"word": "agrement", "near": "agreement", "at": [0]}, self.offers(text))

    def test_a_long_query_does_not_take_quadratic_time(self):
        # No white space at all, and an address for each word. The HTTP API refuses such lengths.
        for text in ("!" * 100_000, "agrement@x " * 10_000):
            with self.subTest(text=text[:11]):
                began = time.process_time()
                self.assertEqual(query.near_words(self.table, text, {"agrement": 0}), [])
                self.assertLess(time.process_time() - began, 3)

    def test_a_part_of_an_abbreviation_is_not_offered(self):
        # Gershayim, and what is typed for them.
        for sign in ("\u05f4", '"', "\u2033", "\u201d", "''", "\u05f3\u05f3", "\u2032\u2032", "\u02dd"):
            with self.subTest(sign=ascii(sign)):
                self.index(f"\u05e8\u05de\u05d8\u05db{sign}\u05dc \u05e0\u05d1\u05d7\u05e8")
                self.assertEqual(self.suggest("\u05e8\u05de\u05d8\u05e7"), {})
        self.index("\u05e8\u05de\u05d8\u05db \u05e0\u05d1\u05d7\u05e8")
        self.assertEqual(self.suggest("\u05e8\u05de\u05d8\u05e7"), {"\u05e8\u05de\u05d8\u05e7": "\u05e8\u05de\u05d8\u05db"})

    def test_an_index_without_file_hashes_still_gives_a_suggestion(self):
        # One word inside the only chunk, one at its end, which asks for the next chunk.
        for text in ("The agreement covers rental.", "The agreement"):
            with self.subTest(text=text):
                self.index(text)
                self.table.drop_columns(["file_sha256"])
                self.assertEqual(self.suggest("agrement"), {"agrement": "agreement"})

    def test_the_index_ends_a_word_wherever_the_lookup_does(self):
        # Every character that is no part of a word here must split a word there.
        ends = [c for c in map(chr, range(sys.maxunicode + 1)) if not "\ud800" <= c <= "\udfff" and not query._in_word(c)]
        self.assertGreater(len(ends), 5000)
        tokens = [token.text for token in self.table.tokenize("".join("qz" + c for c in ends) + "qz", column="text")]
        self.assertEqual((set(tokens), len(tokens)), ({"qz"}, len(ends) + 1))

    def test_a_near_word_joined_to_a_control_character_is_not_offered(self):
        self.index("agreement\0suffix")
        self.assertEqual(self.suggest("agrement"), {})
        self.index("agreement suffix")
        self.assertEqual(self.suggest("agrement"), {"agrement": "agreement"})

    def test_a_word_too_long_only_with_each_letter_in_its_longer_form_gets_no_suggestion(self):
        # 25 bytes in small letters and in capitals, but a file can write each k as the Kelvin sign.
        self.index("keskuskirkkokokouksissakin")
        self.assertEqual(self.suggest("keskuskirkkokokouksisakin"), {})

    def test_a_word_too_long_only_with_a_capital_that_python_may_not_know_gets_no_suggestion(self):
        # Unicode 16 added both capitals. The index puts them in small letters, Python 3.11 does not.
        for small, capital in (("\u0264", "\ua7cb"), ("\u019b", "\ua7dc")):
            typed = small + "\u00e0" * 17 + "abc"
            held = capital + "\u00c0" * 17 + "ABC"
            with self.subTest(small=ascii(small)):
                self.assertEqual([len(typed.encode()), len(held.encode())], [39, 40])
                self.index(held, "a" + typed[1:])
                self.assertEqual(self.suggest(typed), {})
                # One letter less, and the index has the word in capitals too.
                self.index(held[:-1])
                self.assertEqual(query.grounding(self.table, typed[:-1]), [(typed[:-1], 1)])
                self.index("a" + typed[1:-1])
                self.assertEqual(self.suggest(typed[:-1]), {typed[:-1]: "a" + typed[1:-1]})

    def test_a_near_word_too_long_in_small_letters_is_not_offered(self):
        # The passage writes it with 28 bytes, but in small letters it takes 40.
        self.index("\u023a" * 12 + "ABCD")
        self.assertEqual(self.suggest("\u2c65" * 12 + "abc"), {})

    def test_punctuation_next_to_a_word_leaves_it_plain(self):
        for before, after in (("'", ""), ("", "'"), ("'", "'"), ('"', '"'), ("\u2018", "\u2019"), ("(", ")."), ("", "-based"),
                              ("\u00ab", "\u00bb"), ("\u201e", "\u201c"), ("\u201c", "\u201d."), ("`", "`"),
                              ("''", "''"), ("", "\u2033 rent"), ("'''", "'''."), ("", "'', 'rent'"),
                              ("", "' rent"), ("rent\n", "\t"), ("\u05d0 ", "?"), ("rent\x1f", "\x85rent")):
            text = f"{before}agrement{after}"
            with self.subTest(text=ascii(text)):
                self.assertIn({"word": "agrement", "near": "agreement", "at": [len(before)]}, self.offers(text))

    def test_a_word_with_a_letter_of_another_script_gets_no_offer(self):
        # A document holds each typed word, though the index does not count it:
        # inside a run written without spaces, and in capitals with a final sigma.
        self.index("\u6771\u4eac\u90fd\u5e81\u820e\u306e\u6848\u5185", "\u6771\u4eac\u90fd\u5e81 \u5165\u53e3",
                   "\u039d\u039f\u039c\u039f\u03a3", "\u03bd\u03bf\u03bc\u03bf", "K\u00fcche")
        for typed in ("\u6771\u4eac\u90fd\u5e81\u820e", "\u039d\u039f\u039c\u039f\u03a3", "\u03bd\u03bf\u03bc\u03bf\u03c2"):
            with self.subTest(typed=ascii(typed)):
                self.assertEqual(self.offers(typed), [])
        # One Latin letter in a run without spaces does not make the count reliable.
        for typed, longer, shorter in (
                ("iPhone\u624b\u673a\u58f3", "\u5f88\u597d", "iPhone\u624b\u673a \u4ef7\u683c"),
                ("T\u30b7\u30e3\u30c4\u3092", "\u8cb7\u3046", "T\u30b7\u30e3\u30c4 \u5728\u5eab")):
            self.index(typed + longer, shorter)
            with self.subTest(typed=ascii(typed)):
                self.assertEqual(self.offers(typed), [])
        # An accented letter is Latin.
        self.index("K\u00fcche")
        self.assertEqual(self.suggest("K\u00fcch"), {"k\u00fcch": "k\u00fcche"})
        # The name of the small letter decides: a Roman numeral has a Latin one, and
        # the raised h, though of the Latin script, is a modifier letter by name.
        self.index("absurd salon")
        self.assertEqual(self.suggest("ab\u2183urd"), {"ab\u2184urd": "absurd"})
        self.assertEqual(self.offers("sa\u02b0on"), [])

    def test_the_letters_to_add_are_three_whole_alphabets(self):
        self.assertEqual({script: "".join(sorted(letters)) for script, letters in query._ALPHABETS.items()},
                         {"LATIN": "".join(map(chr, range(ord("a"), ord("z") + 1))),
                          "CYRILLIC": "".join(map(chr, range(ord("а"), ord("я") + 1))) + "ё",
                          "HEBREW": "".join(map(chr, range(0x5d0, 0x5eb)))})

    def test_only_the_alphabets_of_the_typed_word_add_letters(self):
        self.index("agr\u0435ement")  # a Cyrillic letter among Latin ones
        self.assertEqual(self.suggest("agrement"), {})
        # The script decides, so a word without a letter of the alphabet itself gets them too.
        for held, replaced, missing in (("þýða", "þýðð", "þýðað"), ("їїєа", "їїєє", "їїєає")):
            self.index(held)
            with self.subTest(held=held):
                self.assertEqual(self.suggest(replaced), {replaced: held})
            self.index(missing)
            typed = missing.replace("а", "").replace("a", "")
            with self.subTest(typed=typed):
                self.assertEqual(self.suggest(typed), {typed: missing})

    def test_a_stop_word_the_documents_lack_gets_no_offer(self):
        # It has no count at all, which is not a count of zero.
        self.index("\u043c\u043e\u0436\u043d\u043e\u0435")
        self.assertEqual(self.suggest("\u043c\u043e\u0436\u043d\u043e"), {})

    def test_a_word_that_nfc_changes_gets_no_offer(self):
        self.index("район cafés λόγος 한글한글 keyring")
        for typed in (unicodedata.normalize("NFD", "район"), unicodedata.normalize("NFD", "cafés"),
                      unicodedata.normalize("NFD", "한글한"),    # letters that NFC joins
                      "λ\u1f79γοςς",     # a Greek vowel with oxia
                      "\u212aeyringg"):  # the Kelvin sign, which NFC replaces
            with self.subTest(typed=ascii(typed)):
                self.assertEqual(self.offers(typed), [])

    def test_candidates_are_plain_words_of_the_documents(self):
        for text in ("agrement\u0301", "agrement\u05b0", "agrement\u200bs", "rental_agrement", "agrement2",
                     "agrement's", unicodedata.normalize("NFD", "agrementé")):
            with self.subTest(text=ascii(text)):
                self.index(text)
                self.assertEqual(self.suggest("agremnt"), {})
        self.index("'agrement'")
        self.assertEqual(self.suggest("agremnt"), {"agremnt": "agrement"})

    def test_a_better_match_outside_the_folder_does_not_hide_a_candidate(self):
        self.index("garage", "a much longer note about the garage and many other things")
        self.assertEqual(self.suggest("garge", where="path = '1.txt'"), {"garge": "garage"})

    def test_a_failed_lookup_costs_only_the_suggestion(self):
        with patch.object(query, "near_word", side_effect=RuntimeError("synthetic")), \
             patch("sys.stderr"):
            self.assertEqual(query.near_words(self.table, "apartmnt", {"apartmnt": 0}), [])

    def test_a_word_that_one_passage_holds_gets_no_suggestion(self):
        self.index("garage", "barage", "barage")
        self.assertEqual(query.grounding(self.table, "garage"), [("garage", 1)])
        self.assertEqual(self.suggest("garage"), {})

    def test_only_signs_that_can_join_words_leave_a_word_at_the_end_of_a_text(self):
        for before, after, sides in (("", " y", [-1]), ("''", " y", [-1]), ("x ", "", [1]), ("x ", "\u2033", [1]),
                                     ("", "", [-1, 1]), ("'", "'", [-1, 1]), ("x ", " y", []), (" ", ".", []), ("(", ")", [])):
            with self.subTest(before=before, after=after):
                self.assertEqual(list(query._edges(f"{before}agreement{after}", {"agreement"})), [("agreement", sides)])

    def test_letters_that_only_nfkc_changes_leave_a_word_plain(self):
        self.index("the su\ufb03x report")
        self.assertEqual(self.suggest("su\ufb03z"), {"su\ufb03z": "su\ufb03x"})

    def test_a_capital_of_two_characters_does_not_split_a_word_that_is_too_long(self):
        # The capital of the caron letter is a letter and a mark, where the index splits a word.
        held = "\u00e0" * 8 + "\u01f0" + "\u00e0" * 10
        typed = "\u00e0" + held
        self.assertEqual([len(held.encode()), len(typed.encode()), len("\u01f0".upper())], [38, 40, 2])
        self.index(held, typed)
        self.assertEqual(self.suggest(typed), {})
        self.assertEqual(self.suggest("a" + held), {"a" + held: held})

    # The next three guard behaviour that the offer must not change.

    def test_a_stop_word_typed_with_a_stress_mark_is_not_counted(self):
        self.index("договор")
        self.assertEqual(query.grounding(self.table, "когда\u0301 договор"), [("договор", 1)])

    def test_a_pointed_hebrew_word_is_counted_by_its_letters_before_the_point(self):
        # The preview line of a hit is chosen by these words.
        self.index("מכתב")
        self.assertEqual([word for word, _ in query.grounding(self.table, "מכת\u05bcב")], ["מכת"])

    def test_a_word_too_long_for_the_index_is_counted_nowhere(self):
        self.index("электрооборудованием")
        self.assertEqual(query.grounding(self.table, "электрооборудованием"), [("электрооборудованием", 0)])

    def test_the_app_and_the_server_agree_on_the_query_length(self):
        source = (Path(__file__).resolve().parents[1] / "Andantino/Sources/APIClient.swift").read_text()
        found = re.search(r"maxQueryLength = (\d+)", source)
        self.assertEqual(int(found.group(1)), serve.MAX_QUERY_CHARS)

    def test_the_folder_filter_limits_the_candidates(self):
        self.assertEqual(self.suggest("garge", where="path = 'b.txt'"), {"garge": "garage"})
        self.assertEqual(self.suggest("garge", where="path = 'a.txt'"), {})

    def test_several_words_are_looked_up_up_to_the_limit(self):
        self.assertEqual(self.suggest("rentl depost"), {"rentl": "rental", "depost": "deposit"})
        self.assertEqual(len(self.suggest("rentl depost garge recipt")), 3)
        # The limit is on the words looked up, not on those with an offer.
        self.assertEqual(self.suggest("qqqqqq wwwwww zzzzzz depost"), {})

    def test_payload_keeps_suggestions_inside_the_folder(self):
        options = {"mode": "fts", "rerank": False, "xlang": False, "suggest": "garge"}
        offer = {"word": "garge", "near": "garage", "at": [0]}
        for where, expected in (("path = 'b.txt'", [offer]), ("path = 'a.txt'", [])):
            with self.subTest(where=where):
                payload = query.query_payload(self.table, "garge", 5, where=where, **options)
                self.assertEqual(payload["suggestions"], expected)

    def test_the_server_accepts_500_characters_and_no_more(self):
        for handle, sent in ((serve.KBQueryHandler._handle_api_search, "_send_response"),
                             (serve.KBQueryHandler._handle_api_grounding, "_send_json")):
            for length, accepted in ((500, True), (501, False)):
                with self.subTest(handler=handle.__name__, length=length):
                    handler = MagicMock()
                    handler._get_filter.return_value = (True, None)
                    with patch.object(serve, "run_kb_query", return_value="{}"), \
                         patch.object(query, "open_table", return_value=self.table):
                        handle(handler, urlencode({"q": "я" * length}))
                    self.assertEqual(getattr(handler, sent).called, accepted)
                    self.assertEqual(handler._send_error.called, not accepted)

    def test_the_server_limits_the_query_without_the_space_at_its_ends(self):
        for sent, accepted in (("   ", False), (" " + "a" * 500 + " ", True)):
            with self.subTest(length=len(sent)):
                handler = MagicMock()
                handler._get_filter.return_value = (True, None)
                with patch.object(serve, "run_kb_query", return_value="{}") as run:
                    serve.KBQueryHandler._handle_api_search(handler, urlencode({"q": sent}))
                self.assertEqual(run.called, accepted)
                self.assertEqual(handler._send_error.called, not accepted)

    def test_payload_offers_suggestions_only_when_asked_and_keeps_the_query(self):
        options = {"mode": "fts", "rerank": False, "xlang": False}
        payload = query.query_payload(self.table, "apartmnt deposit", 5, suggest="  apartmnt deposit", **options)
        self.assertEqual(payload["suggestions"], [{"word": "apartmnt", "near": "apartment", "at": [2]}])
        self.assertEqual(payload["grounding"], {"apartmnt": 0, "deposit": 1})
        self.assertNotIn("suggestions", query.query_payload(self.table, "apartmnt", 5, **options))

    def test_the_app_server_asks_for_suggestions(self):
        with patch.object(query, "open_table", return_value=self.table), \
             patch.object(query, "query_payload", return_value={"hits": []}) as payload:
            self.assertEqual(json.loads(serve.run_kb_query(" fixture ", 5)), {"hits": []})
        payload.assert_called_once_with(self.table, "fixture", 5, suggest=" fixture ")

    def test_the_app_server_asks_for_suggestions_in_a_folder(self):
        with patch.object(query, "open_table", return_value=self.table), \
             patch.object(query, "query_payload", return_value={"hits": []}) as payload:
            serve.run_kb_query(" fixture ", 5, where="path = 'a.txt'")
        payload.assert_called_once_with(self.table, "fixture", 5, where="path = 'a.txt'", suggest=" fixture ")

    def test_the_server_keeps_the_query_as_sent_for_the_places(self):
        for where, options in ((None, {}), ("path = 'a.txt'", {"where": "path = 'a.txt'"})):
            with self.subTest(where=where):
                handler = MagicMock()
                handler._get_filter.return_value = (True, where)
                with patch.object(serve, "run_kb_query", return_value="{}") as run:
                    serve.KBQueryHandler._handle_api_search(handler, urlencode({"q": " apartmnt "}))
                run.assert_called_once_with(" apartmnt ", 5, **options)


if __name__ == "__main__":
    unittest.main()
