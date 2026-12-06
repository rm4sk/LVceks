"""Short multilingual (RU / EN / LV) product aliases for receipt items.

Receipts from Lidl, Maxima, and Rimi are printed in Latvian, while the summary
can display compact aliases in the user's chosen language ("Молоко" / "Milk" /
"Piens") or the original receipt name.

Rule ordering follows a simple semantic hierarchy so modifiers/ingredients do
not hijack the actual product:
  0. Deposit and household goods (often scented with lemon, honey, milk, olive)
  1. Ready meals, snacks, sauces, bakery and pastry (often with cheese, meat,
     vegetables, berries or spices)
  2. Processed meat and fish/seafood (often mention pork/chicken/milk/cheese/
     mushrooms/oil/sauce/cured)
  3. Sweets, confectionery and drinks (often mention milk/fruits/berries/nuts/
     mint)
  4. Dairy, pasta, eggs, raw meat, grains, oils and condiments
  5. Vegetables, herbs, mushrooms, olives, fruits, berries, nuts and bags

In addition, flavour phrases (`ar ... garšu`, `со вкусом ...`) are stripped and
for Latvian `HEAD ar TAIL` ("X with Y") only the main product `HEAD` is matched
so toppings/fillings never masquerade as the product itself.

Unrecognised names are returned unchanged, so no information is lost.
"""
from __future__ import annotations

import re

# Latvian and common European Latin diacritics -> ASCII, so rules do not have
# to care about accents (without touching Cyrillic `й`).
_DIACRITICS = str.maketrans({
    "ā": "a", "č": "c", "ē": "e", "ģ": "g", "ī": "i", "ķ": "k",
    "ļ": "l", "ņ": "n", "š": "s", "ū": "u", "ž": "z",
    "ä": "a", "ö": "o", "ü": "u", "é": "e", "è": "e", "ê": "e",
    "á": "a", "í": "i", "ó": "o", "ú": "u", "ñ": "n", "ç": "c",
})

# Each entry: ((ru, en, lv), [regex patterns...]). First match wins.
RAW_RULES_I18N: list[tuple[tuple[str, str, str], list[str]]] = [
    # --- 0. Deposit & household -------------------------------------------
    (("Депозит", "Deposit", "Depozīts"), [r"\bdepozit", r"\bдепозит", r"\bзалог\b", r"\bdeposit\b"]),
    (("Зубная паста", "Toothpaste", "Zobu pasta"), [r"\bzobu\s+past", r"\bзубн\w*\s+паст", r"\btoothpaste\b"]),
    (("Средство для посуды", "Dish soap", "Trauku līdzeklis"), [r"\btrauku\b", r"\bсредств\w*\s+для\s+посуд"]),
    (("Стирка", "Laundry", "Veļas līdzeklis"), [r"\bmazgas", r"\bvelas\s+(?:pulver|mikstin|kapsul|gel)", r"\bстиральн"]),
    (("Мыло", "Soap", "Ziepes"), [r"\bziep", r"\bмыло", r"\bsoap\b"]),
    (("Шампунь", "Shampoo", "Šampūns"), [r"\bsampun", r"\bшампунь", r"\bshampoo\b"]),
    (("Гель для душа", "Shower gel", "Dušas želeja"), [r"\bdusas\b", r"\bгель\s+для\s+душ"]),
    (("Туалетная бумага", "Toilet paper", "Tualetes papīrs"), [r"\btualet", r"\bтуалетн"]),
    (("Салфетки", "Napkins", "Salvetes"), [r"\bsalvet", r"\bpapira\s+dviel", r"\bсалфетк", r"\bбумажн\w*\s+полотен"]),
    (("Батарейки", "Batteries", "Baterijas"), [r"\bbaterij", r"\bбатарейк"]),
    (("Свечи", "Candles", "Sveces"), [r"\bsvec[ei]", r"\bсвеч"]),

    # --- 1. Snacks, ready meals, bakery & pastry --------------------------
    (("Чипсы", "Chips", "Čipsi"), [
        r"\bc[ei]\s*ps(?:i|u|us|iem|os)\b",
        r"\bchips\b", r"\bnachos\b", r"\bpringles\b", r"\blays\b", r"\bestrella\b",
        r"\bчипс",
    ]),
    (("Попкорн", "Popcorn", "Popkorns"), [r"\bpopkorn", r"\bpopcorn\b", r"\bпопкорн"]),
    (("Сухарики", "Croutons", "Grauzdiņi"), [r"\bgrauzdin", r"\bsausin", r"\bсухарик", r"\bсухар"]),
    (("Закуска", "Snack", "Uzkoda"), [r"\buzkoda", r"\bborek\b", r"\bзакуск"]),
    (("Пицца", "Pizza", "Pica"), [r"\bpica\b", r"\bpicas\b", r"\bpizza\b", r"\bпицц"]),
    (("Пельмени", "Dumplings", "Pelmeņi"), [r"\bpelmen", r"\bпельмен"]),
    (("Вареники", "Vareniki", "Vareņiki"), [r"\bvarenik", r"\bвареник"]),
    (("Блины", "Pancakes", "Pankūkas"), [r"\bpankuk", r"\bблин"]),
    (("Суп", "Soup", "Zupa"), [r"\bzupa\b", r"\bzupas\b", r"\bborsc", r"\bsoljank", r"\bсуп\b", r"\bборщ"]),
    (("Салат", "Salad", "Salāti"), [r"\bsalat(?!u\s+merc)", r"\bсалат"]),
    (("Тортилья", "Tortilla", "Tortilja"), [r"\btortil", r"\blavas", r"\bтортиль", r"\bлаваш"]),
    (("Круассан", "Croissant", "Kruasāns"), [r"\bkruasan", r"\bcroissant", r"\bкруассан"]),
    (("Пончик", "Donut", "Virtulis"), [r"\bvirtul", r"\bvirt\b", r"\bdonut", r"\bpop\s+dots\b", r"\bпончик"]),
    (("Крекеры", "Crackers", "Krekeri"), [r"\bkreker", r"\bкрекер"]),
    # Must be `keks`, not `kek` (which would hijack the poultry brand `Ķekavas`).
    (("Кекс", "Muffin", "Kēkss"), [r"\bkeks", r"\bmafin", r"\bmuffin", r"\bкекс", r"\bмаффин"]),
    (("Печенье", "Cookies", "Cepumi"), [r"\bcepum", r"\bpiparkuk", r"\bbiskvit", r"\boreo\b", r"\bselga\b", r"\bпечень", r"\bпряник"]),
    (("Вафли", "Waffles", "Vafeles"), [r"\bvafel", r"\bвафл"]),
    (("Торт", "Cake", "Torte"), [r"kuka\b", r"kukas\b", r"\btorte\b", r"\btortes\b", r"\bторт"]),
    (("Пирог", "Pie", "Pīrāgs"), [r"\bpirag", r"\bpiradzin", r"\bstrudel", r"\bпирог", r"\bпирож"]),
    (("Булочка", "Bun", "Maizīte"), [r"\bmaizit", r"\bbulcin", r"\bradzin", r"\bsmalkmaiz", r"\bбулочк"]),
    (("Багет", "Baguette", "Bagete"), [r"\bbaguet", r"\bbaget", r"\bбагет"]),
    (("Батон", "Loaf", "Batons"), [r"\bbatons?\b", r"\bbatonu\b", r"\bbatona\b", r"\bбатон\b"]),
    (("Хлеб", "Bread", "Maize"), [r"maiz", r"\bciabatt", r"\bcabat", r"\bхлеб", r"\bbread\b"]),

    # --- 2. Processed meat & fish/seafood ---------------------------------
    (("Сосиски", "Sausages", "Cīsiņi"), [r"cisin", r"desin[aou]", r"\bsardel", r"\bfrankfurt", r"\bсосиск", r"\bсардельк"]),
    (("Колбаса", "Sausage", "Desa"), [
        r"desa\b", r"desas\b", r"desu\b", r"desai\b",
        r"\bservelad", r"\bsalam[ij]", r"\bkabanos", r"\bmortadel",
        r"\bch?orizo\b", r"\bfuet\b", r"\bколбас",
    ]),
    (("Бекон", "Bacon", "Bekons"), [r"\bbekon", r"\bcauraudz", r"\bбекон", r"\bbacon\b"]),
    (("Рёбрышки", "Ribs", "Ribiņas"), [r"\bribin", r"\bребрыш"]),
    (("Фарш", "Minced meat", "Maltā gaļa"), [
        r"\bfars",
        r"\bmalta\s+(?:gala|cukgal|liellop|vist|titar)",
        r"\bmaltas\s+galas",
        r"\bфарш",
    ]),
    (("Паштет", "Pate", "Pastēte"), [r"\bpastet", r"\bпаштет"]),
    (("Котлеты", "Patties", "Kotletes"), [r"kotlet", r"\bfrikadel", r"\bкотлет", r"\bфрикадельк"]),
    (("Наггетсы", "Nuggets", "Nageti"), [r"\bnaget", r"\bnugget", r"\bнаггетс"]),
    (("Сельдь", "Herring", "Siļķe"), [r"\bsilk", r"\bsi\s*[lj]k", r"\bсельд"]),
    (("Лосось", "Salmon", "Lasis"), [r"\blasis\b", r"\blasa\b", r"\blasu\b", r"\bлосос", r"\bсемг", r"\bsalmon\b"]),
    (("Форель", "Trout", "Forele"), [r"\bforel", r"\bфорел"]),
    (("Тунец", "Tuna", "Tuncis"), [r"\btunc", r"\bтунец", r"\bтунц", r"\btuna\b"]),
    (("Скумбрия", "Mackerel", "Skumbrija"), [r"\bskumbrij", r"\bскумбри"]),
    (("Шпроты", "Sprats", "Šprotes"), [r"\bsprot", r"\bшпрот"]),
    (("Килька", "Brisling", "Brētliņas"), [r"\bbretlin", r"\bkilav", r"\bkilk", r"\bкильк"]),
    (("Креветки", "Shrimp", "Garneles"), [r"\bgarnel", r"\bкреветк"]),
    (("Крабовые палочки", "Crab sticks", "Krabju nūjiņas"), [r"\bkrabj", r"\bsurimi\b", r"\bкрабов"]),
    (("Рыба", "Fish", "Zivis"), [r"\bziv", r"\bmenc[aou]?", r"\bheks\b", r"\bheka\b", r"\bmintaj", r"\btilapij", r"\bрыб", r"\bfish\b"]),

    # --- 3. Sauces --------------------------------------------------------
    (("Томатная паста", "Tomato paste", "Tomātu pasta"), [r"\btomatu\s+past", r"\bтоматн\w*\s+паст"]),
    (("Кетчуп", "Ketchup", "Kečups"), [r"\bkecup", r"\bketchup\b", r"\bкетчуп"]),
    (("Майонез", "Mayonnaise", "Majonēze"), [r"\bmajonez", r"\bмайонез"]),
    (("Горчица", "Mustard", "Sinepes"), [r"\bsinep", r"\bгорчиц"]),
    (("Хрен", "Horseradish", "Mārrutki"), [r"\bmarrutk", r"\bхрен"]),
    (("Соус", "Sauce", "Mērce"), [r"\bmerc[ei]s?\b", r"\bpesto\b", r"\bсоус", r"\bпесто"]),
    (("Уксус", "Vinegar", "Etiķis"), [r"\betik", r"\bуксус"]),

    # --- 4. Ice cream, sweets, yogurt, curd bars --------------------------
    (("Мороженое", "Ice cream", "Saldējums"), [r"\bsaldejum", r"\bplombir(?!in)", r"\bморожен"]),
    (("Конфеты", "Candy", "Konfektes"), [
        r"\bkonfekt", r"\bcukuri\b", r"\bcukurus\b", r"\bplombirini\b",
        r"\bkarameles\b", r"\bledenes\b", r"\bmarmelad", r"\bzefir",
        r"\btrifel", r"\bpralin", r"\bgotin[au]s?\b",
        r"\braffaello\b", r"\bferrero\b", r"\bharibo\b", r"\bskittles\b",
        r"\bконфет",
    ]),
    (("Варенье", "Jam", "Ievārījums"), [r"\bievar", r"\bварень"]),
    (("Джем", "Jam", "Džems"), [r"\bdzem", r"\bkonfitur", r"\bджем\b"]),
    (("Йогурт", "Yogurt", "Jogurts"), [r"\bjogurt", r"\bactimel\b", r"\bactivia\b", r"\bйогурт", r"\byogurt\b"]),
    (("Сырок", "Curd snack", "Sieriņš"), [r"\bsierin", r"\bsirok", r"\bсырок"]),

    # --- 5. Drinks --------------------------------------------------------
    (("Энергетик", "Energy drink", "Enerģijas dzēriens"), [r"\benerg", r"\benergy\b", r"\bmonster\b", r"\bred\s+bull\b", r"\bэнергет"]),
    (("Какао", "Cocoa", "Kakao"), [r"\bkakao", r"\bкакао"]),
    (("Напиток", "Drink", "Dzēriens"), [r"\bdzerien", r"\bsmuzij", r"\bнапит", r"\bсмузи"]),
    (("Сок", "Juice", "Sula"), [r"\bsula", r"\bsulu\b", r"\bnektars?\b", r"\bnektaru\b", r"\bсок\b", r"\bjuice\b"]),
    (("Кола", "Cola", "Kola"), [r"\bkola\b", r"\bcoca\s+cola\b", r"\bpepsi\b", r"\bкола\b"]),
    (("Лимонад", "Lemonade", "Limonāde"), [r"\blimonad", r"\bfanta\b", r"\bsprite\b", r"\bschweppes\b", r"\bлимонад"]),
    (("Квас", "Kvass", "Kvass"), [r"\bkvass?\b", r"\bkvasa\b", r"\bквас"]),
    (("Чай", "Tea", "Tēja"), [r"\bteja\b", r"\btejas\b", r"\btea\b", r"\bчай\b"]),
    (("Водка", "Vodka", "Degvīns"), [r"\bvodk", r"\bводк"]),
    (("Шампанское", "Sparkling wine", "Dzirkstošais vīns"), [r"\bsampan", r"\bprosecco\b", r"\bcava\b", r"\bdzirkstosais\s+vins\b", r"\bшампан"]),
    (("Сидр", "Cider", "Sidrs"), [r"\bsidr", r"\bсидр"]),
    (("Вино", "Wine", "Vīns"), [r"(?:\b|balt|sarkan|karst)vins\b", r"\bвино", r"\bwine\b"]),
    (("Пиво", "Beer", "Alus"), [r"\balus\b", r"\bradler\b", r"\bпиво", r"\bbeer\b"]),
    (("Вода", "Water", "Ūdens"), [r"(?:\b|mineral)udens\b", r"\bвод(?!к)", r"\bwater\b"]),

    (("Шоколад", "Chocolate", "Šokolāde"), [
        r"\bsokolad", r"\bbatonin", r"\bnutella\b",
        r"\bsnickers\b", r"\btwix\b", r"\bbounty\b", r"\bkitkat\b", r"\bmilka\b",
        r"\bшоколад", r"\bchocolate\b",
    ]),
    (("Сладости", "Sweets", "Saldumi"), [r"\bsaldum", r"\bhalva\b", r"\bdeserts?\b", r"\bpuding", r"\bсладост", r"\bдесерт"]),

    # --- 6. Dairy & coffee ------------------------------------------------
    (("Сметана", "Sour cream", "Skābais krējums"), [r"\bskabais\s+krejum", r"\bskaba\s+krejum", r"\bсметан"]),
    (("Творог", "Cottage cheese", "Biezpiens"), [r"\bbiezpien", r"\bтворог"]),
    (("Сыр", "Cheese", "Siers"), [
        r"\bsier", r"\bmocarel", r"\bmozzarel", r"\bparmezan", r"\bparmesan",
        r"\bcedar", r"\bcheddar", r"\bfeta\b", r"\bbrie\b", r"\bcamembert",
        r"\bkamamber", r"\bgauda\b", r"\bgouda\b", r"\bmascarpon", r"\brikot",
        r"\bricott", r"\bсыр\b", r"\bcheese\b",
    ]),
    (("Сливки", "Cream", "Saldais krējums"), [r"\bsaldais\s+krejum", r"\bputukrejum", r"\bkrejum", r"\bсливк"]),
    (("Кефир", "Kefir", "Kefīrs"), [r"\bkefir", r"\bкефир"]),
    (("Ряженка", "Ryazhenka", "Rjaženka"), [r"\brjazenk", r"\bряженк"]),
    (("Кофе", "Coffee", "Kafija"), [r"\bkafij", r"\bespresso\b", r"\bcappuccino\b", r"\blatte\b", r"\bкофе", r"\bcoffee\b"]),
    (("Молоко", "Milk", "Piens"), [r"\bpien", r"\bpilnpien", r"\bмолок", r"\bmilk\b"]),

    # --- 7. Pasta, eggs, raw meat, grains, oils & pantry ------------------
    (("Макароны", "Pasta", "Makaroni"), [r"\bmakar", r"\bpasta\b", r"\bpenne\b", r"\bfusilli\b", r"\bmacaroni", r"\bмакарон"]),
    (("Спагетти", "Spaghetti", "Spageti"), [r"\bspaget", r"\bспагетти"]),
    (("Лапша", "Noodles", "Nūdeles"), [r"\bnudel", r"\bramen\b", r"\bлапш"]),
    (("Яйца", "Eggs", "Olas"), [r"\bola\b", r"\bolas\b", r"\bolu\b", r"\bolam\b", r"\bяйц", r"\beggs?\b"]),
    (("Курица", "Chicken", "Vista"), [r"\bvist", r"\bcal(?:a|u|is|i)\b", r"\bcaj[au]\b", r"\bкуриц", r"\bкурин", r"\bchicken\b"]),
    (("Ветчина", "Ham", "Šķiņķis"), [r"\bskink", r"\bветчин"]),
    (("Индейка", "Turkey", "Tītars"), [r"\btitar", r"\bиндейк", r"\bиндюш"]),
    (("Свинина", "Pork", "Cūkgaļa"), [r"\bcukgal", r"\bcukas\b", r"\bсвинин", r"\bpork\b"]),
    (("Говядина", "Beef", "Liellopu gaļa"), [r"\bliellop", r"\bговядин", r"\bbeef\b"]),
    (("Баранина", "Lamb", "Jēra gaļa"), [r"\bjers\b", r"\bjera\b", r"\bбаранин"]),
    (("Мясо", "Meat", "Gaļa"), [r"\bgala\b", r"\bgalas\b", r"\bkarbonad", r"\bsaslik", r"\bмясо", r"\bмясн"]),
    (("Мука", "Flour", "Milti"), [r"\bmilt", r"\bмук"]),
    (("Рис", "Rice", "Rīsi"), [r"\brisi\b", r"\brisu\b", r"\brisa\b", r"\bрис\b", r"\brice\b"]),
    (("Гречка", "Buckwheat", "Griķi"), [r"\bgrik", r"\bгречк", r"\bгречн"]),
    (("Овсянка", "Oats", "Auzas"), [r"\bauzu\b", r"\bовсян"]),
    (("Хлопья", "Flakes", "Pārslas"), [r"\bparsl", r"\bхлопь"]),
    (("Мюсли", "Muesli", "Musli"), [r"\bmusli\b", r"\bgranola\b", r"\bмюсли", r"\bгранол"]),
    (("Крупа", "Groats", "Putraimi"), [r"\bputraim", r"\bmannas?\b", r"\bkuskus", r"\bbulgur", r"\bkvinoj", r"\bперловк", r"\bкруп"]),
    (("Сахар", "Sugar", "Cukurs"), [r"\bcukurs\b", r"\bcukuru\b", r"\bpudercukur", r"\bсахар", r"\bsugar\b"]),
    # Butter & cooking oil share Russian "Масло", but stay distinct in EN/LV.
    (("Масло", "Butter", "Sviests"), [r"\bsviest(?!a\s+pupin)", r"\bbutter\b"]),
    (("Масло", "Oil", "Eļļa"), [r"\bsaulespuk", r"\bolivel(?:l|j)as?\b", r"\bel(?:l|j)as?\b", r"\bмасло", r"\boil\b"]),
    (("Маргарин", "Margarine", "Margarīns"), [r"\bmargarin", r"\bмаргарин"]),
    (("Мёд", "Honey", "Medus"), [r"\bmedus\b", r"\bмед\b", r"\bhoney\b"]),
    (("Соль", "Salt", "Sāls"), [r"\bsals\b", r"\bсоль", r"\bsalt\b"]),
    (("Специи", "Spices", "Garšvielas"), [r"\bgarsviel", r"\bkanel", r"\bkurkum", r"\boregano\b", r"\btimian", r"\brozmarin", r"\bспеци", r"\bприправ"]),
    (("Консервы", "Canned food", "Konservi"), [r"\bkonserv", r"\bконсерв"]),

    # --- 8. Vegetables, herbs, mushrooms & olives -------------------------
    (("Картофель", "Potatoes", "Kartupeļi"), [r"\bkartupel", r"\bкартоф", r"\bкартош"]),
    (("Морковь", "Carrots", "Burkāni"), [r"\bburkan", r"\bморков"]),
    (("Огурцы", "Cucumbers", "Gurķi"), [r"\bgurk", r"\bогур"]),
    (("Помидоры", "Tomatoes", "Tomāti"), [r"\btomat", r"\bпомидор", r"\bтомат"]),
    (("Цветная капуста", "Cauliflower", "Ziedkāposti"), [r"\bziedkapost", r"\bцветн\w*\s+капуст"]),
    (("Капуста", "Cabbage", "Kāposti"), [r"\bkapost", r"\bкапуст"]),
    (("Лук", "Onions", "Sīpoli"), [r"\bsipol", r"\blocin", r"\bлук\b", r"\bлуков"]),
    (("Чеснок", "Garlic", "Ķiploki"), [r"\bkiplok", r"\bчеснок"]),
    (("Свекла", "Beetroot", "Bietes"), [r"\bbiet", r"\bbiesu\b", r"\bсвекл"]),
    (("Редис", "Radish", "Redīsi"), [r"\bredis", r"\bредис"]),
    (("Перец", "Pepper", "Paprika"), [r"\bpaprik", r"\bpipar(?!metr|kuk)", r"\bперец"]),
    (("Баклажан", "Eggplant", "Baklažāni"), [r"\bbaklazan", r"\bбаклажан"]),
    (("Кабачок", "Zucchini", "Kabači"), [r"\bkabac", r"\bcukini\b", r"\bкабачк", r"\bцукини"]),
    (("Тыква", "Pumpkin", "Ķirbis"), [r"\bkirb", r"\bтыкв"]),
    (("Брокколи", "Broccoli", "Brokoļi"), [r"\bbrokol", r"\bброкколи"]),
    (("Кукуруза", "Corn", "Kukurūza"), [r"\bkukuruz", r"\bкукуруз"]),
    (("Горошек", "Peas", "Zirņi"), [r"\bzirn", r"\bгорош", r"\bгорох"]),
    (("Фасоль", "Beans", "Pupiņas"), [r"\bpupin", r"\bpupas\b", r"\bфасол"]),
    (("Грибы", "Mushrooms", "Sēnes"), [r"\bsenes\b", r"\bsenu\b", r"\bsen[eu]m\b", r"\bsampinjon", r"\bgailen", r"\bbaravik", r"\bгриб", r"\bшампиньон"]),
    (("Шпинат", "Spinach", "Spināti"), [r"\bspinat", r"\bшпинат"]),
    (("Авокадо", "Avocado", "Avokado"), [r"\bavokado\b", r"\bавокадо"]),
    (("Укроп", "Dill", "Dilles"), [r"\bdill", r"\bукроп"]),
    (("Петрушка", "Parsley", "Pētersīļi"), [r"\bpetersil", r"\bпетрушк"]),
    (("Базилик", "Basil", "Baziliks"), [r"\bbazilik", r"\bбазилик"]),
    (("Зелень", "Greens", "Zaļumi"), [r"\bzalum", r"\brukol", r"\bзелень"]),
    (("Оливки", "Olives", "Olīvas"), [r"\boliv", r"\bоливк"]),
    (("Маслины", "Black olives", "Melnās olīvas"), [r"\bmaslin", r"\bмаслин"]),

    # --- 9. Fruits, berries, dried fruits, nuts & seeds -------------------
    (("Бананы", "Bananas", "Banāni"), [r"\bbanan", r"\bбанан"]),
    (("Яблоки", "Apples", "Āboli"), [r"\babol", r"\bяблок"]),
    (("Апельсины", "Oranges", "Apelsīni"), [r"\bapelsin", r"\bапельсин"]),
    (("Мандарины", "Tangerines", "Mandarīni"), [r"\bmandarin", r"\bмандарин"]),
    (("Лимоны", "Lemons", "Citroni"), [r"\bcitron", r"\bлимон"]),
    (("Лайм", "Lime", "Laims"), [r"\blaim", r"\bлайм"]),
    (("Грейпфрут", "Grapefruit", "Greipfrūts"), [r"\bgreipfrut", r"\bгрейпфрут"]),
    (("Груши", "Pears", "Bumbieri"), [r"\bbumbier", r"\bгруш"]),
    (("Виноград", "Grapes", "Vīnogas"), [r"\bvinog", r"\bвиноград"]),
    (("Киви", "Kiwi", "Kivi"), [r"\bkivi\b", r"\bкиви\b"]),
    (("Персики", "Peaches", "Persiki"), [r"\bpersik", r"\bперсик"]),
    (("Абрикосы", "Apricots", "Aprikozes"), [r"\baprikoz", r"\babrikoz", r"\bабрикос"]),
    (("Хурма", "Persimmon", "Hurma"), [r"\bhurma\b", r"\bхурм"]),
    (("Нектарины", "Nectarines", "Nektarīni"), [r"\bnektarin", r"\bнектарин"]),
    (("Сливы", "Plums", "Plūmes"), [r"\bplum", r"\bслив"]),
    (("Арбуз", "Watermelon", "Arbūzs"), [r"\barbuz", r"\bарбуз"]),
    (("Дыня", "Melon", "Melone"), [r"\bmelon", r"\bдын"]),
    (("Ананас", "Pineapple", "Ananass"), [r"\bananas", r"\bананас"]),
    (("Манго", "Mango", "Mango"), [r"\bmango\b", r"\bманго"]),
    (("Гранат", "Pomegranate", "Granātābols"), [r"\bgranatabol", r"\bгранат"]),
    (("Клубника", "Strawberries", "Zemenes"), [r"\bzemen", r"\bклубник"]),
    (("Малина", "Raspberries", "Avenes"), [r"\baven", r"\bмалин"]),
    (("Черника", "Blueberries", "Mellenes"), [r"\bmellen", r"\bчерник"]),
    (("Клюква", "Cranberries", "Dzērvenes"), [r"\bdzerven", r"\bклюкв"]),
    (("Вишня", "Cherries", "Ķirši"), [r"\bvish", r"\bвишн"]),
    (("Черешня", "Sweet cherries", "Saldie ķirši"), [r"\bkirsi\b", r"\bkirsu\b", r"\bчерешн"]),
    (("Сухофрукты", "Dried fruit", "Žāvēti augļi"), [
        r"\brozin", r"\bdatel", r"\bfigas\b",
        r"\bzavet\w*\s+(?:augl|plum|aprikoz|dzerven|ogas)",
        r"\bсухофрукт", r"\bизюм", r"\bкураг", r"\bчернослив", r"\bфиник",
    ]),
    (("Орехи", "Nuts", "Rieksti"), [r"riekst", r"\bpistacij", r"\bорех", r"\bарахис", r"\bфисташк"]),
    (("Миндаль", "Almonds", "Mandeles"), [r"\bmandel", r"\bминдал"]),
    (("Семечки", "Seeds", "Sēklas"), [r"\bsekl", r"\bсемечк"]),
    (("Ягоды", "Berries", "Ogas"), [r"\bogas\b", r"\bogu\b", r"\bягод"]),
    (("Фрукты", "Fruit", "Augļi"), [r"\baugl", r"\bфрукт"]),
    (("Овощи", "Vegetables", "Dārzeņi"), [r"\bdarzen", r"\bовощ"]),

    # --- 10. Bags (last so `tējas maisiņi` matches Tea) -------------------
    (("Пакеты", "Bags", "Maisiņi"), [r"\bsoma\b", r"\bsomas\b", r"\bmaisins\b", r"\bmaisin[aou]", r"\bпакет"]),
]

# Legacy alias list kept for external callers inspecting RAW_RULES.
RAW_RULES: list[tuple[str, list[str]]] = [
    (labels[0], patterns) for labels, patterns in RAW_RULES_I18N
]

_COMPILED = [
    (labels, [re.compile(pattern) for pattern in patterns])
    for labels, patterns in RAW_RULES_I18N
]

_FLAVOR_RE = re.compile(r"\bar\b.*?\bgar[sg]u\b|\bсо\s+вкусом\b.*$")
_WITH_HEAD_RE = re.compile(r"^(.+?)\s+\bar\b")


def normalize(text: str) -> str:
    """Lower-case, drop Latvian diacritics and punctuation, collapse spaces."""
    value = str(text or "").lower().replace("ё", "е")
    value = value.translate(_DIACRITICS)
    value = re.sub(r"[^0-9a-zа-я]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _match_rules(text: str) -> tuple[str, str, str] | None:
    for labels, patterns in _COMPILED:
        for pattern in patterns:
            if pattern.search(text):
                return labels
    return None


def _fallback_name(name: str) -> str:
    fallback = re.sub(r"\s+", " ", str(name or "")).strip()
    if len(fallback) > 60:
        fallback = fallback[:57].rstrip() + "…"
    if fallback:
        fallback = fallback[0].upper() + fallback[1:]
    return fallback


def short_aliases(name: str) -> dict[str, str]:
    """Return short category aliases in RU, EN, and LV for a receipt line."""
    text = normalize(name)
    if not text:
        return {"ru": "", "en": "", "lv": ""}
    stripped = re.sub(r"\s+", " ", _FLAVOR_RE.sub("", text)).strip()
    if stripped:
        m = _WITH_HEAD_RE.match(stripped)
        target = m.group(1).strip() if m else stripped
        matched = _match_rules(target)
        if matched:
            return {"ru": matched[0], "en": matched[1], "lv": matched[2]}
    fallback = _fallback_name(name)
    return {"ru": fallback, "en": fallback, "lv": fallback}


def short_alias(name: str, lang: str = "ru") -> str:
    """Return a short category alias in the requested language (ru/en/lv)."""
    aliases = short_aliases(name)
    key = str(lang or "ru").lower()
    if key not in {"ru", "en", "lv"}:
        key = "ru"
    return aliases[key]


def short_ru(name: str) -> str:
    """Return a short Russian category for a receipt line."""
    return short_alias(name, "ru")
