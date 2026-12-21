import os
from pathlib import Path
import unittest

from study.corpus import Corpus, PassageError
from study.reference import Passage, embedded_reference, parse_reference, parse_url


class References(unittest.TestCase):
    def test_titus_numerical_spoken_ranges_include_the_end(self):
        expected = Passage("Titus",1,7,1,9)
        for text in ("Титу 1 глава 7–9 стих","Титу, глава 1, стихи с 7 по 9"):
            with self.subTest(text=text):
                self.assertEqual(parse_reference(text),expected)
                self.assertEqual(embedded_reference(f"Поясни {text}, пожалуйста"),expected)

    def test_russian_ordinal_and_spanning_range(self):
        self.assertEqual(parse_reference("1-е Кор. 13:1–14:2"), Passage("1Cor",13,1,14,2))

    def test_single_chapter_shorthand_and_full_book(self):
        self.assertEqual(parse_reference("Флм. 4–7"), Passage("Phlm",1,4,1,7))
        self.assertEqual(parse_reference("Руфь"), Passage("Ruth"))

    def test_title_starting_with_a_genre_word(self):
        self.assertEqual(parse_reference("Послание Иеремии 1:1"),Passage("EpJer",1,1))
        self.assertEqual(parse_reference("Послание к Римлянам 8:28"),Passage("Rom",8,28))

    def test_invalid_or_discontiguous_coordinates(self):
        for text in ("Ин. 3:16a","Ин. 3:16,18","Рим 8:28–0","Мф. 5:1–0:5"):
            with self.subTest(text=text):
                self.assertIsNone(parse_reference(text))
                self.assertIsNone(embedded_reference(text))

    def test_youtube_or_other_urls_cannot_supply_a_reference(self):
        self.assertIsNone(embedded_reference("https://example.net/JHN.3.16"))
        self.assertIsNone(parse_url("https://example.net/JHN.3.16"))

    def test_version_numbering_in_urls(self):
        self.assertEqual(parse_url("https://www.bible.com/ru/bible/400/PSA.22.1.RUSV"),Passage("Ps",22,1))
        self.assertEqual(parse_url("https://www.biblegateway.com/passage/?search=Psalms%2023%3A1"),
                         Passage("Ps",23,1,scheme="kjv"))


DB = Path(os.environ.get("BIBLE_DB","data/bible.sqlite"))


@unittest.skipUnless(DB.is_file(),"Build the Bible corpus first.")
class CorpusAlignment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = Corpus(DB)

    @classmethod
    def tearDownClass(cls):
        cls.corpus.db.close()

    def test_shepherd_psalm_numbering(self):
        p = self.corpus.native_passage(Passage("Ps",23,1,scheme="kjv"))
        self.assertEqual(p,Passage("Ps",22,1))
        self.assertIn("Пастырь", self.corpus.packet(p)["passage"][0]["text"])
        self.assertEqual(self.corpus.original("Ps",22,1)["original_numbering"],[(23,1)])

    def test_greek_traditional_reading_and_aramaic(self):
        self.assertIn("традиционное чтение",self.corpus.original("John",7,53)["source"])
        self.assertIn("арамейский",self.corpus.original("Dan",2,4)["source"])

    def test_full_book_pasted_quote_and_nonexistent_verse(self):
        self.assertGreater(len(self.corpus.packet(Passage("Ruth"))["passage"]), 80)
        self.assertEqual(self.corpus.identify_quote("В начале сотворил Бог небо и землю."),Passage("Gen",1,1))
        with self.assertRaises(PassageError):
            self.corpus.range(Passage("John",99,5))

    def test_epistle_of_jeremiah_contains_the_letter(self):
        packet = self.corpus.packet(Passage("EpJer",1,1))
        self.assertEqual(packet["passage"][0]["text"], self.corpus.related("Bar",6,1)[0]["text"])
        self.assertIsNone(packet["original_and_parallel_translation_samples"][0]["original"])


if __name__ == "__main__":
    unittest.main()
