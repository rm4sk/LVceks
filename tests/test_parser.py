"""Reference tests for the receipt parser.

The first test is the one that would have caught the 0.00 € PDF bug from the
review: a real Maxima receipt must give 9 items and 7.69 €.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import parser  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class PdfTests(unittest.TestCase):
    def test_reference_maxima_receipt(self) -> None:
        data = (FIXTURES / "maxima_769.pdf").read_bytes()
        result = parser.parse_pdf(data, filename="maxima_769.pdf")

        self.assertEqual(result["total"], 7.69)
        self.assertEqual(len(result["items"]), 9)
        self.assertTrue(result["total_match"])
        self.assertEqual(result["mismatch"], 0.0)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["date"], "2026-02-25")
        self.assertEqual(result["store"], "Maxima")

        prices = [item["price"] for item in result["items"]]
        self.assertAlmostEqual(sum(prices), 7.69, places=2)
        self.assertTrue(all(price > 0 for price in prices))
        by_name = {item["name"]: item for item in result["items"]}
        self.assertEqual(by_name["Siers TILZĪTES CESVAINES PIENS 50% kg"]["weight"], 282)
        self.assertEqual(by_name["Kartupeļi 50+ kg"]["weight"], 1440)
        self.assertEqual(by_name["Papildus depozīta maksa"]["price"], 0.10)

    def test_pdf_text_is_not_ocr_corrected(self) -> None:
        # These exact cases were broken by applying photo fixes to PDF text.
        self.assertEqual(parser.normalize_name("Kafija 2019", ocr=False), "Kafija 2019")
        self.assertEqual(parser.normalize_name("[BIO] Piens", ocr=False), "[BIO] Piens")
        # OCR mode still repairs the common 400g -> 4009 damage.
        self.assertEqual(parser.normalize_name("4009", ocr=True), "400g")


class PhotoLineTests(unittest.TestCase):
    def test_identical_products_are_not_deduplicated(self) -> None:
        lines = [
            "7612007 Piens 3,2% 1l",
            "1,49 X 1,000 gab. 1,49 A",
            "7612008 Piens 3,2% 1l",
            "1,49 X 1,000 gab. 1,49 A",
            "SUMMA 2,98 EUR",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["total"], 2.98)
        self.assertFalse(any("Депозит" in item["name"] for item in result["items"]))

    def test_bad_ocr_price_is_reported_not_hidden(self) -> None:
        # Shape of a real Tesseract result: the tortilla line lost its decimal
        # point (19 173,88 €) while the receipt total is 7,46 €.
        lines = [
            "7612007 Mini pica",
            "1,39 X 1,000 gab. 1,39 A",
            "Lidl Plus atlaide -0,55 A",
            "7601696 Tortiljas",
            "1,17 X 1,000 gab. 19174B",
            "Lidl Plus atlaide -0,12 B",
            "7801206 Biezpiens 9% 180g",
            "0,75 X 1,000 gab. 0,75 A",
            "SUMMA 7,46 EUR",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))

        self.assertFalse(result["total_match"])
        self.assertGreater(result["mismatch"], 19000)
        joined = " ".join(result["warnings"])
        self.assertIn("19174,00", joined)
        self.assertIn("не изменены", joined)
        # The bad price must stay visible for the user, not be fitted to total.
        tortilla = next(item for item in result["items"] if "Tortiljas" in item["name"])
        self.assertGreater(tortilla["price"], 19000)
        self.assertFalse(any("Депозит / прочее" in item["name"] for item in result["items"]))

    def test_store_detection_uses_word_boundaries(self) -> None:
        self.assertEqual(parser.detect_store("Lidl Primitivo vīns"), "Lidl")
        self.assertEqual(parser.detect_store("SIA MAXIMA Latvija"), "Maxima")
        self.assertEqual(parser.detect_store("RIMI Latvija"), "Rimi")

    def test_split_diacritic_word_is_repaired(self) -> None:
        # EasyOCR read `kartupeļi` as `kartupe] i`; after ] -> ļ the space stayed.
        self.assertEqual(parser.normalize_name("Jaunie kartupeļ i", ocr=True), "Jaunie kartupeļi")
        self.assertEqual(parser.normalize_name("kartupeļ I", ocr=True), "Kartupeļi")
        self.assertEqual(
            parser.normalize_name("Kartup či psi ar paprikas garšu", ocr=True),
            "Kartup čipsi ar paprikas garšu",
        )
        self.assertEqual(
            parser.normalize_name("BOCMANO Si Jķu fileja, senes", ocr=True),
            "BOCMANO Siļķu fileja, sēnes",
        )
        self.assertEqual(
            parser.normalize_name("Sīpoli dzeļ tenie", ocr=True),
            "Sīpoli dzeltenie",
        )
        self.assertEqual(
            parser.normalize_name("Svalgās cūkgaļas desinas 85%", ocr=True),
            "Svaigās cūkgaļas desiņas 85%",
        )

    def test_unit_price_noise_is_not_reported_when_total_matches(self) -> None:
        # Real 05.11 receipt: the quantity column was read as 9,79 while the
        # amount and the receipt total are 0,79.  A "цена не совпадает"
        # warning here is pure noise — the amount is correct.
        lines = [
            "5561128 Ābolu-burkānu-aveņu dzēriens",
            "9,79 X 1,000 gab",
            "0,79 A",
            "Kopā apmaksai 0,79",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines), forced_date="2026-11-05")
        self.assertTrue(result["total_match"])
        self.assertEqual(result["warnings"], [])

    def test_unreadable_price_is_reported(self) -> None:
        # The 07.11 receipt saved two items with 0,00 € and no warning at all:
        # a grocery item is never free, so it must be flagged for manual entry.
        lines = [
            "6017759 Grieķu jogurts 10% 400g",
            "0,00",
            "Kopā apmaksai 0,00",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))
        joined = " ".join(result["warnings"])
        self.assertIn("цена не распознана", joined)
        self.assertEqual(result["items"][0]["price"], 0.0)

    def test_lidl_0711_receipt_with_summary_discount(self) -> None:
        # Real 07.11 receipt after deskew.  It has `Atlaide 1,90` (the sum of
        # all Lidl Plus discounts) under the items; applying it to the last
        # item again zeroed the 1,98 € persimmon.  The photo was tilted, so
        # prices arrived glued to the following code (`5509080 ... 5,36 B`).
        lines = [
            "5509080 CaJa kr. fileja XXL",
            "4,75 X 1,129 KG 5,36 B",
            "5509080 Cala kr. fileja XXL",
            "4,75 X 0,921 KG 4,37 B",
            "5502370 Grieķu jogurts 10% 400g",
            "0,65 X 1 ,000 gab _ 0,65 A",
            "Lidl Plus atlaide ~0,65 A",
            "0072589 Aug]u jogurts zemeru 3,5%",
            "0,29 X 1,000 gab _ 0 ,29 A",
            "7609158 Biezpiens 9%",
            "3,59 X 1,000 gab . 3,59 a",
            "0208880 Virt ar šok skaid-",
            "0,49 X 1,000 gab . 0 , 49 A",
            "7800891 DZINTARS Kausētais siers klas",
            "1,79 X 1,000 gab . 1,79 A",
            "Lidl Plus atlaide ~0,54 A",
            "0072589 Auglu jogurts ķiršu 3,58",
            "0,29 X 1,000 gab _ 0 ,29 A",
            "0120914 Maizrte ar pekanr _",
            "0,49 X 1,000 gab _ 0 ,49 A",
            "Lidi Plus atlaide ~0,05 A",
            "0083700 Tomati aveņu",
            "2,99 X 0,226 KG 0,68 B",
            "0028260 Saldā kukurūza",
            "1,09 X 1,000 gab _ 1,09 A",
            "0080656 Hurma Igab _",
            "0,99 X 2,000 gab . 1,98 A",
            "Lidl Plus atlaide ~0,66 A",
            "Atlaide 1,90",
            "Kopā apmaksai 19,17",
        ]
        result = parser._parse_lidl_lines(
            lines, "\n".join(lines), forced_date="2026-11-07"
        )

        self.assertEqual(len(result["items"]), 12)
        self.assertEqual(result["total"], 19.17)
        self.assertEqual(result["mismatch"], 0.0)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(
            [item["price"] for item in result["items"]],
            [5.36, 4.37, 0.0, 0.29, 3.59, 0.49, 1.25, 0.29, 0.44, 0.68, 1.09, 1.32],
        )
        self.assertEqual(
            [item["weight"] for item in result["items"]],
            [1129, 921, 400, 0, 0, 0, 0, 0, 0, 226, 0, 0],
        )
        names = [item["name"] for item in result["items"]]
        self.assertEqual(names[0], "Cāļa kr. fileja XXL")
        self.assertEqual(names[1], "Cāļa kr. fileja XXL")
        self.assertEqual(names[2], "Grieķu jogurts 10% 400g")
        self.assertEqual(names[3], "Augļu jogurts zemeņu 3,5%")
        self.assertEqual(names[5], "Virt ar šok skaid.")
        self.assertEqual(names[8], "Maizīte ar pekanr.")
        self.assertEqual(names[9], "Tomāti aveņu")
        self.assertEqual(names[11], "Hurma 1gab.")

    def test_lidl_0911_discount_on_next_line_and_lost_total_cent(self) -> None:
        # Real 09.11 receipt.  EasyOCR printed the discount amount on the line
        # after `Lid] Plus atlaide` and lost the leading `9,` of `Kopā
        # apmaksai` (`69`).  The old code took `7,49 A` (the coffee's own
        # price) as the discount, saved it as 0,00 € and found no total at all.
        lines = [
            "7601105",
            "Bal tmaize .ķēlēs",
            "0,62 X 1,00O gab_",
            "0,62 B",
            "0188042",
            "Malta kafija ROYAL",
            "7,49 X 1,000 gab",
            "7,49 A",
            "Lid] Plus atlaide",
            "-1,90 A",
            "7611203 Sviests 82%",
            "0,59 X 3,000 gab 1,77 A",
            "7804574",
            "LIEDAGS Brētliņu filejas e]jā",
            "2,19 X 1,000 gab 2,19 A",
            "Lidl Plus atlaide",
            "~0,54 A",
            "0083325 STpol i dzel tenie",
            "0,28 X 0,226 KG",
            "0,06 B",
            "Atlaide",
            "2,44",
            "bez PVN PVN",
            "kopā",
            "A-21 ,00% 7 45 1 56 9,01",
            "B-12,00% 0 , 61 0,07 0,68",
            "8 ,06 1,63 9 ,69",
            "69",
            "Kopā apmaksai",
            "69",
            "Apmaksa (Bankas karte)",
        ]
        result = parser._parse_lidl_lines(
            lines, "\n".join(lines), forced_date="2026-11-09"
        )

        self.assertEqual(len(result["items"]), 5)
        self.assertEqual(result["total"], 9.69)
        self.assertEqual(result["mismatch"], 0.0)
        self.assertTrue(result["total_match"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(
            [item["price"] for item in result["items"]],
            [0.62, 5.59, 1.77, 1.65, 0.06],
        )
        self.assertEqual(
            [item["weight"] for item in result["items"]], [0, 0, 0, 0, 226]
        )
        self.assertEqual(
            [item["name"] for item in result["items"]],
            [
                "Baltmaize ķēlēs",
                "Malta kafija ROYAL",
                "Sviests 82%",
                "LIEDAGS Brētliņu filejas eļļā",
                "Sīpoli dzeltenie",
            ],
        )

    def test_plausible_dates(self) -> None:
        self.assertEqual(parser.detect_date("2026-02-25 11:48"), "2026-02-25")
        self.assertIsNone(parser.detect_date("2099-01-01"))
        self.assertEqual(parser.date_from_filename("P_20261105_141938.jpg"), "2026-11-05")


class SoftPhotoTests(unittest.TestCase):
    """The 13.11 Lidl photo: soft, over-compressed, and read badly by EasyOCR."""

    def test_mangled_vat_row_is_not_taken_as_the_total(self) -> None:
        # OCR read the VAT row `B=12,00%` as `Bel2, 00%`, so the old
        # `[ABN]=` test missed it and its "kopā" column (2,20) was reported as
        # the receipt total instead of 8,14.
        lines = [
            "7610244 Kruasāns, karamēļu",
            "0,59 X 2,000 gab 1,18 A",
            "bez PVN PVN kopā",
            "A-21,00% 4,91 1,03 5,94",
            "Bel2, 00% 1,96 0,24 2,20",
            "6,87 1,27 8,14",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))

        self.assertEqual(result["total"], 8.14)
        self.assertEqual(result["total_source"], "table")

    def test_stray_punctuation_before_item_code_does_not_drop_the_item(self) -> None:
        lines = [
            '"7610247 Tumšā maiz. CIABATTA',
            "0,25 X 1,000 gab. 0,25 B",
            "Kopā apmaksai 0,25",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))

        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["price"], 0.25)
        self.assertTrue(result["total_match"])

    def test_second_pass_triggers_only_on_a_broken_receipt(self) -> None:
        good = {"items": [1, 2, 3], "mismatch": 0.0, "total_source": "kopa"}
        self.assertFalse(parser._needs_second_pass(good))
        # nothing read at all
        self.assertTrue(parser._needs_second_pass(None))
        # EasyOCR returned one item out of eight
        self.assertTrue(
            parser._needs_second_pass({"items": [1], "mismatch": 0.0})
        )
        # items do not add up to the printed total
        self.assertTrue(
            parser._needs_second_pass({"items": [1, 2], "mismatch": -6.96})
        )
        # no printed total at all (a folded photo)
        self.assertTrue(
            parser._needs_second_pass({"items": [1, 2], "mismatch": None})
        )

    def test_candidate_with_more_items_wins_when_both_are_consistent(self) -> None:
        few = {"items": [1], "mismatch": 0.0}
        many = {"items": [1, 2, 3], "mismatch": 0.0}
        self.assertGreater(
            parser._candidate_score(many), parser._candidate_score(few)
        )
        self.assertGreater(
            parser._candidate_score(few), parser._candidate_score(None)
        )

    def test_weaker_total_never_hides_a_mismatch(self) -> None:
        # Tesseract recovered the items but summed them to a misread 5,05 €;
        # the printed `Kopā apmaksai` said 8,14 €.  The mismatch must stay
        # visible instead of the receipt looking balanced.
        lines = [
            "7610244 Kruasāns, karamēļu",
            "0,59 X 2,000 gab 1,18 A",
            "Kopā apmaksai 1,18",
        ]
        result = parser._parse_lidl_lines(lines, "\n".join(lines))
        self.assertTrue(result["total_match"])

        parser._retotal(result, 2.00)

        self.assertEqual(result["total"], 2.00)
        self.assertFalse(result["total_match"])
        self.assertAlmostEqual(result["mismatch"], -0.82, places=2)
        self.assertTrue(any("итога чека" in w for w in result["warnings"]))
        # The stale "balanced" warning must not survive the retotal.
        self.assertEqual(
            sum("итога чека" in w for w in result["warnings"]), 1
        )

    def test_paper_crop_cuts_the_table_away(self) -> None:
        from PIL import Image

        # grey table with a bright receipt in the middle
        image = Image.new("RGB", (600, 800), (90, 90, 90))
        image.paste(Image.new("RGB", (300, 700), (235, 235, 235)), (150, 50))

        cropped = parser._paper_crop(image)

        self.assertLess(cropped.width, image.width)
        self.assertLess(cropped.height, image.height)
        self.assertGreater(cropped.width, 250)

    def test_paper_crop_keeps_a_photo_that_is_already_only_receipt(self) -> None:
        from PIL import Image

        image = Image.new("RGB", (400, 700), (240, 240, 240))
        cropped = parser._paper_crop(image)

        self.assertEqual(cropped.size, image.size)

    def test_printed_date_survives_when_the_second_engine_wins(self) -> None:
        # EasyOCR read the date but only one item; Tesseract read the items but
        # lost the date line.  The printed date must win over the file name.
        easy_lines = [
            "7610244 Kruasāns, karamēļu",
            "0,59 X 2,000 gab 1,18 A",
            "LAIKS 2026-11-12 13:37:17",
            "Kopā apmaksai 8,14",
        ]
        tess_lines = [
            "7610244 Kruasāns, karamēļu",
            "0,59 X 2,000 gab 1,18 A",
            "0080656 Hurma 1gab",
            "0,99 X 2,000 gab 1,98 A",
            "Kopā apmaksai 3,16",
        ]
        with mock.patch.object(parser, "_preprocess_image", return_value=object()), \
             mock.patch.object(parser, "_ocr_easyocr", return_value=(easy_lines, [])), \
             mock.patch.object(parser, "_paper_variant", return_value=object()), \
             mock.patch.object(parser, "_ocr_tesseract", return_value=tess_lines):
            result = parser.parse_photo(b"", "P_20261113_163759_1.jpg")

        self.assertEqual(result["engine"], "tesseract")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["date"], "2026-11-12")
        self.assertNotIn(
            "Дата не найдена — выставлена сегодняшняя.", result["warnings"]
        )


class RimiTests(unittest.TestCase):
    def test_rimi_lines_with_discounts_and_multiline_names(self) -> None:
        lines = [
            "SIA RIMI LATVIA",
            "Rimi Sample",
            "--------- Elektroniska izdruka ---------",
            "KLIENTS: XXXXXXXXXXXXXXXX0000",
            "Granulēti ķiploki Rimi",
            "Smart 30g",
            "1 gab X 0,55 EUR 0,55 A",
            "Cāļa pusspārnu augšdaļas",
            "Rimi 500g",
            "2 gab X 2,30 EUR 4,60 C",
            "Atl. -1,42 Gala cena 3,18",
            "Baltmaize Rimi Beķera 300g",
            "1 gab X 0,31 EUR 0;:31./GC",
            "ATLAIDES:",
            "Citas akcijas -1,42",
            "Tavs ietaupījums 1,42",
            "LAIKS 2026-10-14 12:30:42",
            "KOPĀ: 4,04 EUR",
            "Samaksai EUR po SD",
            "Bankas karte 4,04",
        ]
        result = parser.parse_ocr_text("\n".join(lines), filename="rimi.pdf", source="pdf")
        self.assertEqual(result["store"], "Rimi")
        self.assertEqual(result["date"], "2026-10-14")
        self.assertEqual(result["total"], 4.04)
        self.assertTrue(result["total_match"])
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual([it["price"] for it in result["items"]], [0.55, 3.18, 0.31])
        self.assertEqual([it["weight"] for it in result["items"]], [30, 1000, 300])
        self.assertEqual(result["items"][0]["aliases"]["en"], "Garlic")
        self.assertEqual(result["items"][1]["aliases"]["en"], "Chicken")
        self.assertEqual(result["items"][2]["aliases"]["lv"], "Maize")

    def test_rimi_ocr_liquid_and_lkg_repairs(self) -> None:
        lines = [
            "SIA RIMI LATVIA",
            "Dzeramais ūdens Rimi Smart",
            "negāzēts 1,51",
            "1 gab X 0,29 EUR 0,29 A",
            "Cala burgerkotletes Jelgava",
            "XL lkg",
            "1 gab X 4,99 EUR 4,99 A",
            "Atl. -2,00 Gala cena 2,99",
            "Depozita maksa",
            "1 gab X 0,10 EUR 0,10 D",
            "LAIKS 2026-07-17 16:03:47",
            "KOPA: 3,38 EUR",
        ]
        result = parser.parse_ocr_text("\n".join(lines), source="pdf")
        self.assertTrue(result["total_match"])
        self.assertEqual(result["items"][0]["weight"], 1500)
        self.assertIn("1,5l", result["items"][0]["name"])
        self.assertEqual(result["items"][1]["weight"], 1000)
        self.assertEqual(result["items"][1]["price"], 2.99)
        self.assertEqual(result["items"][2]["price"], 0.10)

    def test_reference_rimi_image_only_pdf(self) -> None:
        data = (FIXTURES / "rimi_sample.pdf").read_bytes()
        images = parser.extract_pdf_images(data)
        self.assertEqual(len(images), 1)
        result = parser.parse_pdf(data, filename="rimi_sample.pdf")
        self.assertEqual(result["store"], "Rimi")
        self.assertEqual(result["date"], "2026-10-14")
        self.assertEqual(result["total"], 4.04)
        self.assertTrue(result["total_match"])
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual([it["price"] for it in result["items"]], [0.55, 3.18, 0.31])
        self.assertEqual([it["weight"] for it in result["items"]], [30, 1000, 300])

    def test_noisy_lidl_discount_and_copsi_fix(self) -> None:
        lines = [
            "0036645 Rievoti c0psi ar sieru un sIp",
            "0,99 X 1,000 gab. 0,99 A",
            "Lidl Plus atlaide ~0,20 A",
            "0080000 Banani",
            "0,99 X 0,872 KG 0,86 A",
            "Lidl Plus atlaide ~0 ,C 08 A",
            "Kopā apmaksai 1,57",
        ]
        result = parser.parse_ocr_text("\n".join(lines))
        self.assertTrue(result["total_match"])
        self.assertEqual(result["items"][0]["aliases"]["en"], "Chips")
        self.assertEqual([it["price"] for it in result["items"]], [0.79, 0.78])

    def test_noisy_summary_discount_and_clipped_price_and_barcode_date(self) -> None:
        # Real 13.11 Tesseract output patterns:
        # 1) `1,95 X 1,000 gab,` lost its right-column price -> fall back to 1.95
        # 2) `S Atlaide 1,14` is the summary discount, not a second discount on Hurma
        # 3) `4009` (`400g`) must not be treated as a 4009.00 € price
        # 4) Lidl barcode `0888010009569284121126` encodes 2026-11-12
        lines = [
            "0122476 Tortiljas no kviešu miltiem",
            "1,95 X 1,000 gab,",
            "5502370 Grieķu jogurts 10%",
            "4009",
            "0,65 X 1,000 gab. 0,65 A",
            "0080656 Hurma 1gab.",
            "0,99 X 2,000 gab. 1,98 A",
            "Lidl Plus atlaide -0,66 A",
            "S Atlaide 1,14",
            "Kopā apmaksai 3,92",
            "0888010009569284121126",
        ]
        result = parser.parse_ocr_text("\n".join(lines), filename="P_20261113_163759_1.jpg")
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual([it["price"] for it in result["items"]], [1.95, 0.65, 1.32])
        self.assertEqual(result["date"], "2026-11-12")
        self.assertTrue(result["total_match"])
        self.assertEqual(result["mismatch"], 0.0)

    def test_landscape_photo_probes_with_tesseract_and_runs_single_full_pass(self) -> None:
        # Sideways landscape photo must NOT run full EasyOCR 3 times:
        # _fast_tesseract_probe finds the upright angle (+90), then
        # _parse_photo_single runs exactly once on that angle.
        fake_good = {
            "store": "Lidl",
            "date": "2026-12-06",
            "items": [{"name": "A", "price": 1.0, "weight": 0}, {"name": "B", "price": 2.0, "weight": 0}],
            "total": 3.0,
            "mismatch": 0.0,
            "total_match": True,
            "total_source": "kopa",
            "source": "photo",
            "warnings": [],
            "raw_text": "",
        }

        def fake_probe(img_bytes: bytes, filename=None):
            return fake_good if img_bytes == b"rot_90" else None

        with mock.patch.object(parser, "_is_landscape_photo", return_value=True), \
             mock.patch.object(parser, "_rotated_bytes", side_effect=lambda _d, a: f"rot_{a}".encode()), \
             mock.patch.object(parser, "_fast_tesseract_probe", side_effect=fake_probe) as m_probe, \
             mock.patch.object(parser, "_parse_photo_single", return_value=fake_good) as m_single:
            res = parser.parse_photo(b"raw_landscape", "receipt.jpg")

        self.assertEqual(res["total"], 3.0)
        # Probed -90 (None), then +90 (hit -> stopped before 0!).
        self.assertEqual(m_probe.call_count, 2)
        # Full pipeline ran ONLY ONCE, on the detected upright angle (+90).
        m_single.assert_called_once_with(b"rot_90", filename="receipt.jpg")

    def test_verified_tesseract_with_printed_date_skips_easyocr(self) -> None:
        tess_lines = [
            "7610244 Kruasāns, karameļu",
            "0,59 X 2,000 gab 1,18 A",
            "0080656 Hurma 1gab",
            "0,99 X 2,000 gab 1,98 A",
            "Kopā apmaksai 3,16",
            "LAIKS 2026-12-14 15:00:00",
        ]
        with mock.patch.object(parser, "_paper_variant", return_value=object()), \
             mock.patch.object(parser, "_ocr_tesseract", return_value=tess_lines), \
             mock.patch.object(parser, "_ocr_easyocr") as m_easy:
            res = parser.parse_photo(b"", "receipt.jpg")

        self.assertEqual(res["engine"], "tesseract")
        self.assertEqual(res["date"], "2026-12-14")
        self.assertEqual(res["total"], 3.16)
        self.assertTrue(res["total_match"])
        m_easy.assert_not_called()

    def test_missing_total_one_item_tesseract_does_not_beat_multi_item_easyocr(self) -> None:
        # Regression: when Tesseract read 1 garbled item with NO printed total
        # (mismatch=None) while EasyOCR read multiple items + printed total with
        # a small mismatch, missing-total used to outrank EasyOCR and discard it.
        tess_lines = [
            "Alitmai ze skeles | 0,62 X; 00 gab. 0,62 B",
            "1,29 X 1,340 KG 1,73 B",
        ]
        easy_lines = [
            "7601105 Baltmaize šķēlēs",
            "0,62 X 1,000 gab. 0,62 B",
            "0080001 Kartupeļi",
            "1,29 X 1,340 KG 1,73 B",
            "Lidl Plus atlaide -0,18 B",
            "Kopā apmaksai 1,95",
        ]
        with mock.patch.object(parser, "_paper_variant", return_value=object()), \
             mock.patch.object(parser, "_ocr_tesseract", return_value=tess_lines), \
             mock.patch.object(parser, "_preprocess_image", return_value=object()), \
             mock.patch.object(parser, "_ocr_easyocr", return_value=(easy_lines, [])):
            res = parser.parse_photo(b"", "receipt.jpg")

        self.assertEqual(res["engine"], "easyocr")
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["total"], 1.95)

    def test_ollama_glm_ocr_balances_and_skips_easyocr(self) -> None:
        # When Tesseract fails on a soft/noisy receipt and local Ollama glm-ocr
        # reads all items matching the printed total, EasyOCR must not even run.
        glm_lines = [
            "7601105 Baltmaize šķēlēs 600g",
            "0,62 X 1,000 gab. 0,62 B",
            "0080000 Banāni",
            "1,29 X 1,340 KG 1,73 B",
            "Lidl Plus atlaide -0,40 B",
            "Kopā apmaksai 1,95",
        ]
        with mock.patch.object(parser, "_is_landscape_photo", return_value=False), \
             mock.patch.object(parser, "_paper_variant", return_value=None), \
             mock.patch.object(parser, "_ocr_ollama", return_value=("glm-ocr", glm_lines)) as m_oll, \
             mock.patch.object(parser, "_ocr_easyocr") as m_easy:
            res = parser.parse_photo(b"fake-jpeg-bytes", "P_20261214_165000.jpg")

        self.assertEqual(res["engine"], "glm-ocr")
        self.assertTrue(res["total_match"])
        self.assertEqual(res["total"], 1.95)
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual([it["weight"] for it in res["items"]], [600, 1340])
        self.assertEqual([it["price"] for it in res["items"]], [0.62, 1.33])
        m_oll.assert_called_once()
        m_easy.assert_not_called()

    def test_lidl_promo_and_next_line_negative_discounts(self) -> None:
        # Discounts without "Lidl Plus" wording (`Akcija -0,40 B`,
        # `Cenas samazinājums -0,30 A`, or `Atlaide` followed by `-0,25 B`)
        # must all subtract from the preceding item instead of being ignored
        # or treated as a summary discount.
        lines = [
            "7601105 Baltmaize šķēlēs",
            "0,62 X 1,000 gab. 0,62 B",
            "0080000 Banāni",
            "1,29 X 1,340 KG 1,73 B",
            "Akcija -0,40 B",
            "0080001 Āboli",
            "1,50 X 1,000 KG 1,50 B",
            "Atlaide",
            "-0,25 B",
            "Atlaide 0,65",
            "Kopā apmaksai 3,20",
        ]
        res = parser.parse_ocr_text("\n".join(lines))
        self.assertTrue(res["total_match"])
        self.assertEqual(res["mismatch"], 0.0)
        self.assertEqual([it["price"] for it in res["items"]], [0.62, 1.33, 1.25])


if __name__ == "__main__":
    unittest.main()
