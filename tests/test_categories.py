"""Category dictionary tests: review regressions, real receipts, and ordering."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from categories import short_alias, short_aliases, short_ru  # noqa: E402


class CategoryTests(unittest.TestCase):
    def test_review_cases(self) -> None:
        cases = {
            "Piena šokolāde": "Шоколад",
            "Tomātu sula": "Сок",
            "Водка": "Водка",
            "Saulespuķu eļļa": "Масло",
            "Saulespuķu elja": "Масло",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(short_ru(name), expected)

    def test_common_categories_still_work(self) -> None:
        cases = {
            "Piens 3,2%": "Молоко",
            "Skābais krējums 20%": "Сметана",
            "Siers": "Сыр",
            "Burkāni": "Морковь",
            "Saldējums": "Мороженое",
            "Kefīrs": "Кефир",
            "Marinēti gurķi": "Огурцы",
            "Tomāti": "Помидоры",
            "Vistas fileja": "Курица",
            "Cāļa kr.fileja XXL": "Курица",
            "Hurma 1gab.": "Хурма",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(short_ru(name), expected)

    def test_real_receipt_aliases(self) -> None:
        # Receipt 1 & 2 from user report (including OCR-damaged spellings).
        cases = {
            "Piens UHT 3,2%": "Молоко",
            "Kartup či psi ar paprikas garšu": "Чипсы",
            "PLOMBIRINI": "Конфеты",
            "BOCMANO Si Jķu fileja, senes": "Сельдь",
            "BOCMANO Siļķu fileja, sēnes": "Сельдь",
            "Kartupeļi": "Картофель",
            "Burkāni": "Морковь",
            "Sīpoli dzeļ tenie": "Лук",
            "Pilnpiena biezpiens 9%": "Творог",
            "Svalgās cūkgaļas desinas 85%": "Сосиски",
            "MELNAIS BARONS Doktordesa": "Колбаса",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(short_ru(name), expected)

    def test_product_beats_ingredient_or_modifier(self) -> None:
        cases = {
            # Processed meat & sausages vs raw meat / milk / cheese / cured / brand
            "Cūkgaļas cīsiņi": "Сосиски",
            "Piena cīsiņi": "Сосиски",
            "Siera cīsiņi": "Сосиски",
            "Ķekavas cīsiņi": "Сосиски",
            "Sardeles": "Сосиски",
            "Cūkgaļas desa": "Колбаса",
            "Piena desa": "Колбаса",
            "Tējas desa": "Колбаса",
            "Žāvēta desa": "Колбаса",
            "Servelāde": "Колбаса",
            "Salāmi": "Колбаса",
            "Cūkgaļas šķiņķis": "Ветчина",
            "Atkauloti cāļu šķiņķi": "Курица",
            "Cūkgaļas ribiņas": "Рёбрышки",
            "Cūkgaļas bekons": "Бекон",
            "Maltā cūkgaļa": "Фарш",
            "Maltā liellopu gaļa": "Фарш",
            "Vistas pelmeņi": "Пельмени",
            "Tītara fileja": "Индейка",
            # Fish in oil / sauce / cured
            "Tuncis eļļā": "Тунец",
            "Tuncis tomātu mērcē": "Тунец",
            "Žāvēta skumbrija": "Скумбрия",
            "Šprotes eļļā": "Шпроты",
            "LIEDAGS Brētliņu filejas eļļā": "Килька",
            "Laša fileja": "Лосось",
            # Bakery, pastry, meals & sweets
            "Pica ar sieru un šķiņķi": "Пицца",
            "Siera maizīte": "Булочка",
            "Pankūkas ar biezpienu": "Блины",
            "Kruasāns, karamēļu": "Круассан",
            "Virt ar šok skaid.": "Пончик",
            "PINK POP DOTS": "Пончик",
            "Piparkūkas": "Печенье",
            "Biezpiena sieriņš Kārums": "Сырок",
            "Krējuma siers": "Сыр",
            "Krējuma saldējums": "Мороженое",
            "Šokolāde ar riekstiem": "Шоколад",
            "Zemeņu ievārījums": "Варенье",
            # Drinks, coffee, oils, sauces & household
            "Ābolu sula": "Сок",
            "Apelsīnu nektārs": "Сок",
            "Citronu tēja": "Чай",
            "Piparmētru tēja": "Чай",
            "Tējas maisiņi": "Чай",
            "Minerālūdens": "Вода",
            "Malta kafija ROYAL": "Кофе",
            "Kafijas pupiņas": "Кофе",
            "Kafijas krējums": "Сливки",
            "Olīveļļa": "Масло",
            "Sviesta pupiņas": "Фасоль",
            "Sēņu mērce": "Соус",
            "Salātu mērce": "Соус",
            "Siera salāti": "Салат",
            "Trauku mazgāšanas līdzeklis ar citronu": "Средство для посуды",
            "Auzu milti": "Мука",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(short_ru(name), expected)

    def test_flavour_and_topping_do_not_hijack_unknown_product(self) -> None:
        self.assertEqual(
            short_ru("Nezināms ar paprikas garšu"),
            "Nezināms ar paprikas garšu",
        )
        self.assertEqual(
            short_ru("Rullītis ar kanēli"),
            "Rullītis ar kanēli",
        )
        # Leading `ar` is a modifier before the noun, not `HEAD ar TAIL`.
        self.assertEqual(short_ru("Ar rokām cepta maize"), "Хлеб")

    def test_false_positive_guards(self) -> None:
        # `liela` ends in `ela` (must not match oil)
        self.assertEqual(short_ru("Liela paprika"), "Перец")
        # `cepšanas` starts with `ceps` (must not match chips)
        self.assertEqual(short_ru("Cepšanas papīrs"), "Cepšanas papīrs")

    def test_unknown_name_is_kept(self) -> None:
        self.assertEqual(short_ru("Nezināms produkts XYZ"), "Nezināms produkts XYZ")

    def test_multilingual_aliases(self) -> None:
        self.assertEqual(short_aliases("Piens 3,2%"), {"ru": "Молоко", "en": "Milk", "lv": "Piens"})
        self.assertEqual(short_alias("Sviests 82%", "en"), "Butter")
        self.assertEqual(short_alias("Sviests 82%", "lv"), "Sviests")
        self.assertEqual(short_alias("Olīveļļa", "en"), "Oil")
        self.assertEqual(short_alias("Olīveļļa", "lv"), "Eļļa")
        self.assertEqual(short_alias("Depozīta maksa", "en"), "Deposit")
        self.assertEqual(short_alias("Depozīta maksa", "lv"), "Depozīts")


if __name__ == "__main__":
    unittest.main()
