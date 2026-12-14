"""Parsing of shopping receipts.

Supported import paths:
  * digital PDF receipts (Maxima) - text layer with PyMuPDF;
  * image-only PDF receipts (Rimi) - extracted page image + OCR;
  * photos of paper receipts (Lidl, Rimi) - EasyOCR / Tesseract;
  * client-side browser OCR text - parsed directly via parse_ocr_text().

The parser never persists anything: it returns a plain dict which the web UI
shows in an editable preview before the user saves it.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unicodedata
from datetime import date
from typing import Any
from urllib import request as urlrequest

from categories import short_aliases, short_ru

# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

NUM = r"\d+(?:[.,]\d+)?"
QTY_UNIT = r"(?:gab|gal|gai|kg|g|l|ml)[._]?"
# The unit must be captured: without the parentheses the amount was read from
# the unit column ("kg") and every PDF line got price 0.00.
QTY_RE = re.compile(
    rf"^\s*({NUM})\s*[xX×]\s*({NUM})\s*({QTY_UNIT})\s+(-?{NUM})\s*([A-ZА-Я])?\s*$",
    re.IGNORECASE,
)
QTY_LOOSE_RE = re.compile(
    rf"({NUM})\s*[xX×]\s*({NUM})\s*{QTY_UNIT}(?=\s|$|[-,.])", re.IGNORECASE
)
SIZE_RE = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g|l|ml)\b", re.IGNORECASE)
# OCR often puts one stray punctuation mark in front of a printed item code
# (`"7610247`, `,0128725`).  Without this the whole item was dropped silently.
CODE_LEAD = "\"',.;:|`"
CODE_RE = re.compile(
    rf"^\s*[{re.escape(CODE_LEAD)}]{{0,1}}\s*(\d{{7,8}})\s+(.+?)\s*$"
)
CODE_ONLY_RE = re.compile(rf"^\s*[{re.escape(CODE_LEAD)}]{{0,1}}\s*(\d{{7,8}})\s*$")
DATE_ISO_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
DATE_DOT_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
# Lidl receipt barcode ends in DDMMYY, e.g. `0888010009569284121126` -> 2026-11-12.
DATE_LIDL_BARCODE_RE = re.compile(r"(?<!\d)0888\d{12}(\d{2})(\d{2})(\d{2})(?!\d)")
DATE_FILE_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)")
DATE_FILE_DASH_RE = re.compile(r"(?<!\d)(20\d{2})[-_.](\d{2})[-_.](\d{2})(?!\d)")
DATE_FILE_DOT_RE = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(20\d{2})(?!\d)")
TOTAL_RE = re.compile(
    rf"(?:summa|kopa|kopā)\s*apmaksai\s*[:\s]*({NUM})", re.IGNORECASE
)
DEPOSIT_RE = re.compile(r"depoz[īi]t", re.IGNORECASE)


def to_float(value: str | float | int) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(" ", "").replace("\u00a0", "")
    s = s.replace("−", "-").replace("–", "-").replace(",", ".")
    s = re.sub(r"[^0-9.\-]", "", s)
    if not s or s in {"-", ".", "-."}:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def to_int(value: str | float | int) -> int:
    return int(round(to_float(value)))


def clean_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def strip_diacritics(text: str) -> str:
    text = text.replace("ā", "a").replace("č", "c").replace("ē", "e")
    text = text.replace("ģ", "g").replace("ī", "i").replace("ķ", "k")
    text = text.replace("ļ", "l").replace("ņ", "n").replace("š", "s")
    text = text.replace("ū", "u").replace("ž", "z")
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


# A small, deliberately conservative dictionary of grocery words that OCR
# regularly loses the diacritics from.  Unknown words are left untouched.
_WORD_FIXES = {
    "cipsi": "čipsi",
    "copsi": "čipsi",
    "cepsi": "čipsi",
    "čepsi": "čipsi",
    "cips1": "čipsi",
    "cips0": "čipsi",
    "tomatu": "tomātu",
    "tomats": "tomāts",
    "gargu": "garšu",
    "garsu": "garšu",
    "tortiijas": "tortiljas",
    "kupinatas": "kūpinātas",
    "kūpinatas": "kūpinātas",
    "depoztts": "Depozīts",
    "tocinu": "lociņu",
    "skabais": "skābais",
    "skabal": "skābais",
    "skabals": "skābais",
    "krejums": "krējums",
    "kefirs": "kefīrs",
    "keftrs": "kefīrs",
    "marineti": "marinēti",
    "gurki": "gurķi",
    "burkani": "burkāni",
    "kartupeli": "kartupeļi",
    "kartupelis": "kartupelis",
    "jaunie": "jaunie",
    "depozits": "depozīts",
    "kopa": "kopā",
    "majoneze": "majonēze",
    "etikis": "etiķis",
    "sals": "sāls",
    "aboli": "āboli",
    "apelsini": "apelsīni",
    "banani": "banāni",
    "kaposta": "kāposta",
    "sipoli": "sīpoli",
    "udens": "ūdens",
    "saldejums": "saldējums",
    "risi": "rīsi",
    "griki": "griķi",
    "elja": "eļļa",
    "kecups": "kečups",
    "ke cups": "kečups",
    "mini pca": "Mini pica",
    "cāja": "cāļa",
    "cala": "cāļa",
    "cāla": "cāļa",
    "caja": "cāļa",
    "zemenu": "zemeņu",
    "zemeru": "zemeņu",
    "auglu": "augļu",
    "tomati": "tomāti",
    "avenu": "aveņu",
    "maizrte": "maizīte",
    "maiztte": "maizīte",
    "igab": "1gab",
    "miitiem": "miltiem",
    # `Sīpoli dzeltenie` is often split as `STpol i dzel tenie` or `dzeļ tenie`.
    "stpol i": "Sīpoli",
    "dzel tenie": "dzeltenie",
    "dzeļ tenie": "dzeltenie",
    # Common OCR drops on Lidl meat/fish/snack lines.
    "svalgas": "svaigās",
    "svalgās": "svaigās",
    "desinas": "desiņas",
    "cisini": "cīsiņi",
    "cukgalas": "cūkgaļas",
    "senes": "sēnes",
    # `eļļā` loses one ļ and is read as a bracket.
    "eļjā": "eļļā",
    "eļja": "eļļa",
    "depozita": "depozīta",
}

_LIQUID_NAME_RE = re.compile(
    r"\b(?:udens|sula|piens|kefir|dzerien|kola|limonad|kvas|alus|vins|ella|negazet|gazet)",
    re.IGNORECASE,
)


def _digit_9_to_g(name: str) -> str:
    """OCR reads the final `g` as `9` (400g -> 4009), but `2019` is a year.

    Only touch 3-4 digit numbers that are not a plausible year (19xx/20xx).
    """

    def replace(match: re.Match[str]) -> str:
        number = match.group(0)
        if len(number) == 4 and number[:2] in {"19", "20"}:
            return number
        if len(number) not in {3, 4}:
            return number
        return number[:-1] + "g"

    return re.sub(r"\b\d{3,4}9\b", replace, name)


def restore_latvian(name: str) -> str:
    """Repair typical OCR damage in Latvian product names.

    This is called for photos only: applying it to a clean PDF text layer used
    to turn `Kafija 2019` into `Kafija 201g` and `[BIO] Piens` into
    `ĻBIOļ Piens`.
    """
    name = name.replace("`", "").replace("´", "")
    # OCR turns dots into underscores at the end of abbreviations:
    # `Virt _ ar šok skaid_`, `klas _`, `Hurma 1gab_`.
    name = name.replace("_", ".")
    # `[`/`]` are OCR's view of `ļ`, but genuine brackets occur as well.
    # Only convert them next to lower-case letters, so `[BIO]` stays intact.
    name = re.sub(r"\[(?=[a-zā-ž])", "ļ", name)
    name = re.sub(r"(?<=[a-zā-ž])\]", "ļ", name)
    name = re.sub(r"(?<=[a-zā-ž])\]\s*i\b", "ļi", name)
    name = re.sub(r"'(\d)", r"\1", name)
    name = re.sub(r"\bjauni\s+e\b", "jaunie", name, flags=re.IGNORECASE)
    # OCR often splits a word after ļ/ņ/ķ: `kartupeļ i` -> `kartupeļi`.
    name = re.sub(r"([āčēģīķļņšūž])\s+[iI]\b", r"\1i", name)
    name = re.sub(r"\bskabal\s+s\b", "skābais", name, flags=re.IGNORECASE)
    name = re.sub(r"(?i)\bgar\s+[sš]u\b", "garšu", name)
    name = re.sub(r"(?i)\bbal\s+tmaize\b", "Baltmaize", name)
    name = re.sub(r"(?i)\b[il]auk\s+iem\b", "laukiem", name)
    name = re.sub(r"(?i)\bkaul\s+iem\b", "kauliem", name)
    name = re.sub(r"(?i)\bcāj([ui])\b", r"cāļ\1", name)
    name = re.sub(r"(?i)\b[cč]i\s+psi\b", "čipsi", name)
    name = re.sub(r"(?i)\b(s)i\s*[jl\]1]\s*[kķ](u|es?|em|im)\b", r"\1iļķ\2", name)
    name = re.sub(r"(?i)\bbiezpiens\s+98\b", "Biezpiens 9%", name)
    # OCR: letter O/0 confused inside words (Zaļ0 -> Zaļo, 2Ocm -> 20cm)
    name = re.sub(r"(?<=[A-Za-zĀ-ž])0(?=[A-Za-zĀ-ž])", "o", name)
    name = re.sub(r"(?<=[A-Za-zĀ-ž])0\b", "o", name)
    name = re.sub(r"(?<=\d)[oO](?=[A-Za-z])", "0", name)
    # OCR: 2* -> 2%, 4009 -> 400g, lkg -> 1kg
    name = re.sub(r"(?<=\d)\s*\*\s*", "% ", name)
    name = re.sub(r"\blkg\b", "1kg", name, flags=re.IGNORECASE)
    if _LIQUID_NAME_RE.search(strip_diacritics(name)):
        # Monospace receipt fonts print `1,5l` identically to `1,51`.
        name = re.sub(r"(?<!\d)(\d+[.,]\d)1\b", r"\1l", name)
    name = _digit_9_to_g(name)
    for src, dst in sorted(_WORD_FIXES.items(), key=lambda kv: -len(kv[0])):
        name = re.sub(rf"(?i)(?<!\w){re.escape(src)}(?!\w)", dst, name)
    # A dot at the end of an abbreviation is often read as a dash.
    name = re.sub(r"(?<=[a-zā-ž])-\s*$", ".", name)
    name = clean_spaces(name)
    name = re.sub(r"\s+([,.;:%])", r"\1", name)
    name = re.sub(r"(\d)\s+(g|kg|ml|l)\b", r"\1\2", name, flags=re.IGNORECASE)
    return name


def normalize_name(name: str, ocr: bool = False) -> str:
    """Clean a product name.

    ``ocr`` enables the aggressive OCR repairs; a digital PDF has a perfect
    text layer and must not be "corrected".
    """
    name = clean_spaces(name)
    if ocr:
        # `Bal tmaize .ķēlēs`: remove the spurious space before the dot before
        # the generic punctuation cleanup below glues it to the word.
        name = re.sub(r"\s+\.\s*", " ", name)
    name = re.sub(r"^[\s\-–—*•]+", "", name)
    name = re.sub(r"\s+([,.;:])", r"\1", name)
    name = name.strip(" ,;")
    if not name:
        return name
    if ocr:
        # OCR often turns 400g into 4oog / 4OOg / 4o0g
        name = re.sub(r"(?<=\d)[oO](?=\d|[gGkKlL])", "0", name)
        name = re.sub(r"(?<=[gGkKlL])[oO](?=\b)", "0", name)
        name = restore_latvian(name)
    if name[0].islower():
        name = name[0].upper() + name[1:]
    return name


def detect_store(text: str, fallback: str = "Lidl") -> str:
    """Store name from the receipt text.

    Word boundaries matter: a plain ``"rimi" in text`` turned a Lidl receipt
    with the wine `Primitivo` into a Rimi receipt.
    """
    low = strip_diacritics(text).lower()
    if re.search(r"\bmaxima\b", low):
        return "Maxima"
    if re.search(r"\brimi\b", low):
        return "Rimi"
    if re.search(r"\blidl\b", low):
        return "Lidl"
    return fallback


def _plausible_date(y: int, mo: int, d: int) -> str | None:
    """A receipt date must exist and look like a purchase, not a card expiry."""
    try:
        value = date(y, mo, d)
    except ValueError:
        return None
    if not (2015 <= value.year <= date.today().year + 1):
        return None
    return value.isoformat()


def detect_date(text: str) -> str | None:
    m = DATE_ISO_RE.search(text)
    if m:
        y, mo, d = map(int, m.groups())
        value = _plausible_date(y, mo, d)
        if value:
            return value
    m = DATE_DOT_RE.search(text)
    if m:
        d, mo, y = map(int, m.groups())
        value = _plausible_date(y, mo, d)
        if value:
            return value
    m = DATE_LIDL_BARCODE_RE.search(text)
    if m:
        d, mo, yy = map(int, m.groups())
        value = _plausible_date(2000 + yy, mo, d)
        if value:
            return value
    return None


def date_from_filename(filename: str | None) -> str | None:
    """Date embedded in a photo name, e.g. P_20261105_141938.jpg or 05.11.2026.jpg."""
    if not filename:
        return None
    name = str(filename).strip()
    for pattern in (DATE_FILE_RE, DATE_FILE_DASH_RE):
        m = pattern.search(name)
        if m:
            y, mo, d = map(int, m.groups())
            try:
                return date(y, mo, d).isoformat()
            except ValueError:
                pass
    m = DATE_FILE_DOT_RE.search(name)
    if m:
        d, mo, y = map(int, m.groups())
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            pass
    return None


def size_from_name(name: str) -> int:
    """Weight in grams encoded in the product name (500g, 1kg, 0,5L)."""
    m = SIZE_RE.search(name)
    if not m:
        return 0
    value = to_float(m.group(1))
    unit = m.group(2).lower()
    if unit == "kg":
        return int(round(value * 1000))
    if unit in {"l"}:
        return int(round(value * 1000))
    if unit == "ml":
        return int(round(value))
    return int(round(value))


def weight_for(unit: str, qty: float, name: str) -> int:
    unit = unit.lower().rstrip(".")
    if unit == "kg":
        return int(round(qty * 1000))
    if unit == "g":
        return int(round(qty))
    if unit == "l":
        return int(round(qty * 1000))
    if unit == "ml":
        return int(round(qty))
    # pieces: use the size printed in the name, multiplied by the count
    size = size_from_name(name)
    if size and qty:
        return int(round(size * qty))
    return 0


def make_item(name: str, weight: int, price: float, ocr: bool = False) -> dict[str, Any]:
    clean_name = normalize_name(name, ocr=ocr)
    aliases = short_aliases(clean_name)
    return {
        "name": clean_name,
        "short": aliases["ru"],
        "aliases": aliases,
        "weight": max(0, int(weight)),
        "price": round(max(0.0, float(price)), 2),
    }


def sum_items(items: list[dict[str, Any]]) -> tuple[int, float]:
    return sum(int(i["weight"]) for i in items), round(sum(float(i["price"]) for i in items), 2)


# --------------------------------------------------------------------------
# PDF (Maxima text-layer, Rimi image-only / text-layer)
# --------------------------------------------------------------------------

def _open_pdf(data: bytes):
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24; `fitz` is deprecated
    except Exception:  # pragma: no cover - older PyMuPDF
        try:
            import fitz  # type: ignore
        except Exception as exc:
            raise RuntimeError("PyMuPDF не установлен") from exc
    try:
        return fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ValueError("Не удалось открыть PDF") from exc


def extract_pdf_images(data: bytes, max_pages: int = 10) -> list[bytes]:
    """Extract readable PNG page images from an image-only PDF (e.g. Rimi).

    Rimi e-receipts are narrow (~346 px wide) raster JPEGs wrapped inside a PDF
    with no text layer. Extracting the embedded raster directly (when a page
    contains a single image) and upscaling cleanly avoids double resampling.
    """
    from PIL import Image, ImageOps

    doc = _open_pdf(data)
    images: list[bytes] = []
    for page_idx, page in enumerate(doc):
        if page_idx >= max_pages:
            break
        embedded = page.get_images(full=True)
        im = None
        if len(embedded) == 1:
            try:
                raw = doc.extract_image(embedded[0][0])
                im = Image.open(io.BytesIO(raw["image"])).convert("RGB")
            except Exception:
                im = None
        if im is None:
            pix = page.get_pixmap(dpi=250)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

        # Narrow digital thermal receipts (~346 px) need ~3x upscaling for OCR.
        if im.width < 950:
            factor = min(3.5, max(2.0, 1050.0 / max(1, im.width)))
            im = im.resize(
                (max(1, int(im.width * factor)), max(1, int(im.height * factor))),
                Image.LANCZOS,
            )
        im = ImageOps.autocontrast(im.convert("L"), cutoff=1)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        images.append(buf.getvalue())
    return images


def _parse_image_pdf(data: bytes, filename: str | None = None) -> dict[str, Any]:
    """OCR fallback for PDFs that contain no text layer (such as Rimi e-receipts)."""
    from PIL import Image

    page_pngs = extract_pdf_images(data)
    if not page_pngs:
        raise ValueError("В PDF нет ни текстового слоя, ни изображений.")

    forced_date = date_from_filename(filename)
    attempts: list[tuple[str, list[str], dict[str, Any]]] = []
    errors: list[Exception] = []

    def _run_tesseract_pages(psm: int) -> list[str]:
        all_lines: list[str] = []
        for png in page_pngs:
            im = Image.open(io.BytesIO(png)).convert("L")
            all_lines.extend(_ocr_tesseract(im, psm=psm))
        return all_lines

    def _run_easyocr_pages() -> list[str]:
        all_lines: list[str] = []
        for png in page_pngs:
            im = Image.open(io.BytesIO(png)).convert("L")
            lines, _boxes = _ocr_easyocr(im)
            all_lines.extend(lines)
        return all_lines

    # Digital bitmap PDFs (like Rimi) have clean uniform single-column text, so
    # Tesseract --psm 6 is both ~10x faster and preserves exact line order.
    for engine_name, runner in (
        ("tesseract", lambda: _run_tesseract_pages(6)),
        ("tesseract-psm4", lambda: _run_tesseract_pages(4)),
        ("easyocr", _run_easyocr_pages),
    ):
        best_so_far = max((a[2] for a in attempts), key=_candidate_score, default=None)
        if attempts and not _needs_second_pass(best_so_far):
            # Single-item consistent Rimi receipts (e.g. 1 product matching total)
            # do not need slower fallback passes.
            if best_so_far is not None and best_so_far.get("total_match") and best_so_far.get("items"):
                break
        try:
            lines = runner()
        except Exception as exc:
            errors.append(exc)
            continue
        if not lines:
            continue
        parsed = _photo_attempt(lines, filename, source="pdf")
        if parsed is not None:
            attempts.append((engine_name, lines, parsed))
            if parsed.get("total_match") and parsed.get("items") and parsed.get("total_source") in {"kopa", "summa"}:
                break

    best_entry = max(attempts, key=lambda a: _candidate_score(a[2]), default=None)
    if best_entry is None:
        if errors and not attempts:
            raise RuntimeError(f"Не удалось распознать PDF: {errors[0]}")
        raise ValueError("Не удалось найти позиции в PDF. Проверьте файл чека.")

    engine, best_lines, best = best_entry
    source_result = max(
        attempts,
        key=lambda a: TOTAL_SOURCE_RANK.get(a[2].get("total_source"), 0),
        default=None,
    )
    if source_result is not None:
        printed_total = source_result[2]["total"]
        stronger = TOTAL_SOURCE_RANK.get(
            source_result[2].get("total_source"), 0
        ) > TOTAL_SOURCE_RANK.get(best.get("total_source"), 0)
        if stronger and source_result[2].get("total_source"):
            best = _retotal(best, printed_total)

    best["engine"] = engine
    best["source"] = "pdf"
    best["raw_text"] = "\n".join(best_lines)[:20000]
    if not detect_date("\n".join(best_lines)):
        for _name, lines, _res in attempts:
            printed_date = detect_date("\n".join(lines))
            if printed_date:
                best["date"] = printed_date
                best["warnings"] = [w for w in best["warnings"] if "Дата не найдена" not in w]
                break
    return best


def parse_pdf(data: bytes, filename: str | None = None) -> dict[str, Any]:
    doc = _open_pdf(data)

    pages = []
    for page in doc:
        pages.append(page.get_text("text"))
    text = "\n".join(pages)
    if not text.strip():
        return _parse_image_pdf(data, filename=filename)

    text = (
        text.replace("\u00a0", " ")
        .replace("\u00ad", "-")
        .replace("\u2010", "-")
        .replace("\u2011", "-")
        .replace("\u2212", "-")
    )
    lines = [ln.rstrip() for ln in text.splitlines()]
    if _looks_like_rimi(lines, text):
        return _parse_rimi_lines(
            lines,
            text,
            source="pdf",
            forced_date=date_from_filename(filename),
            ocr=False,
        )
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_from_receipt: float | None = None

    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        line = raw.strip()
        if not line:
            i += 1
            continue

        if re.match(r"^=+\s*$", line):
            i += 1
            continue

        m = QTY_RE.match(raw)
        if not m:
            i += 1
            continue

        unit_price, qty, unit = m.group(1), m.group(2), m.group(3)
        amount = to_float(m.group(4))

        # product name = nearest previous non-empty line(s) directly above
        # the quantity line (long names are sometimes wrapped)
        name = ""
        j = i - 1
        name_parts: list[str] = []
        while j >= 0 and len(name_parts) < 3:
            candidate = lines[j].strip()
            if not candidate:
                break
            if QTY_LOOSE_RE.search(candidate):
                break
            if re.match(r"^Atlaide\b", candidate, re.IGNORECASE):
                break
            if re.match(r"^(=+|-+)\s*$", candidate):
                break
            if re.match(r"^(Čeks|Ceks|SUMMA|TAVS|Kopā|Kopa|PVN|A=|B=|N=)", candidate, re.IGNORECASE):
                break
            name_parts.insert(0, candidate)
            # a normal product name is one line; only keep looking up if the
            # line looks like a continuation (no price/quantity on it)
            prev = lines[j - 1].strip() if j - 1 >= 0 else ""
            if not prev or QTY_LOOSE_RE.search(prev) or re.match(r"^Atlaide\b", prev, re.IGNORECASE):
                break
            j -= 1
        name = clean_spaces(" ".join(name_parts))
        name = re.sub(r"^\d{7,8}\s+", "", name)
        if not name:
            i += 1
            continue

        # discounts directly below the item (final price = amount + discounts)
        discount_total = 0.0
        k = i + 1
        while k < n:
            nxt = lines[k].strip()
            if not nxt:
                k += 1
                continue
            if re.match(r"^Atlaide\b", nxt, re.IGNORECASE):
                norm_nxt = (
                    nxt.replace("\u00ad", "-")
                    .replace("\u2010", "-")
                    .replace("\u2011", "-")
                    .replace("\u2212", "-")
                    .replace("\u2013", "-")
                )
                nums = re.findall(rf"(-?{NUM})\s*[A-ZА-Я]?\s*$", norm_nxt)
                if nums:
                    discount_total += to_float(nums[-1])
                k += 1
                continue
            break

        final_price = round(amount + discount_total, 2)
        weight = weight_for(unit, to_float(qty), name)
        expected = round(to_float(unit_price) * to_float(qty), 2)
        if expected > 0 and abs(expected - amount) > 0.02:
            warnings.append(
                f"{name}: цена {fmt_money(amount)} € не совпадает с "
                f"{fmt_money(to_float(unit_price))} × {fmt_money(to_float(qty))} = "
                f"{fmt_money(expected)} €."
            )
        items.append(make_item(name, weight, final_price, ocr=False))
        i += 1

    # receipt total
    totals = []
    for line in lines:
        for m in TOTAL_RE.finditer(line):
            totals.append(to_float(m.group(1)))
    if totals:
        total_from_receipt = totals[-1]

    # fall back: "Kopā apmaksai" may be split / worded differently
    if total_from_receipt is None:
        for line in lines:
            if re.search(r"apmaksai", line, re.IGNORECASE):
                nums = re.findall(NUM, line)
                if nums:
                    total_from_receipt = to_float(nums[-1])
                    break

    store = detect_store(text, fallback="Maxima")
    # The printed date belongs to this receipt; a file name may be the date of
    # downloading or rescanning, so the text layer wins for PDF.
    iso_date = detect_date(text) or date_from_filename(filename)

    # drop obvious non-items
    items = [it for it in items if it["name"] and not re.match(r"^[-=]+$", it["name"])]

    if not items:
        raise ValueError("Не удалось найти позиции в PDF. Проверьте, что это чек Maxima.")

    items_sum = round(sum(it["price"] for it in items), 2)
    mismatch: float | None = None
    if total_from_receipt is not None:
        mismatch = round(items_sum - total_from_receipt, 2)
        if abs(mismatch) > 0.02:
            direction = "больше" if mismatch > 0 else "меньше"
            warnings.append(
                f"Сумма позиций {fmt_money(items_sum)} € {direction} итога чека "
                f"{fmt_money(total_from_receipt)} € на {fmt_money(abs(mismatch))} €. "
                "Цены не изменены — проверьте позиции и скидки."
            )

    return {
        "store": store,
        "date": iso_date or date.today().isoformat(),
        "items": items,
        "total": total_from_receipt if total_from_receipt is not None else items_sum,
        "mismatch": mismatch,
        "total_match": mismatch is None or abs(mismatch) <= 0.02,
        "source": "pdf",
        "warnings": warnings,
        "raw_text": text[:20000],
    }


# --------------------------------------------------------------------------
# photo (Lidl and other paper receipts)
# --------------------------------------------------------------------------

_ocr_lock = threading.RLock()
_easyocr_reader = None

# EasyOCR is the slowest part on the N100.  Both knobs are configurable so the
# 1800 vs 2600 px and mag_ratio questions from the review can be measured on
# the real machine without editing code.
OCR_MAX_SIDE = max(1000, min(4000, int(os.environ.get("EASYOCR_MAX_SIDE") or "2600")))
OCR_MAG_RATIO = max(1.0, min(3.0, float(os.environ.get("EASYOCR_MAG_RATIO") or "1.6")))

# Optional local on-demand Vision/OCR model via Ollama (e.g. `glm-ocr`, 0.9B).
# Uses `keep_alive=0` by default so the model unloads from RAM right after each
# receipt is parsed.  Set LVCEKS_OLLAMA_URL=off to disable completely.
OLLAMA_URL = (os.environ.get("LVCEKS_OLLAMA_URL") or "http://127.0.0.1:11434").strip().rstrip("/")
OLLAMA_MODEL = (os.environ.get("LVCEKS_OLLAMA_MODEL") or "").strip()
OLLAMA_KEEP_ALIVE_RAW = (os.environ.get("LVCEKS_OLLAMA_KEEP_ALIVE") or "0").strip()
OLLAMA_MAX_SIDE = max(500, min(1400, int(os.environ.get("LVCEKS_OLLAMA_MAX_SIDE") or "860")))
OLLAMA_TIMEOUT = max(30, int(os.environ.get("LVCEKS_OLLAMA_TIMEOUT") or "180"))


def _ollama_keep_alive() -> int | str:
    if OLLAMA_KEEP_ALIVE_RAW.isdigit():
        return int(OLLAMA_KEEP_ALIVE_RAW)
    return OLLAMA_KEEP_ALIVE_RAW or 0


def _ollama_model() -> str | None:
    """Return an available local OCR model name from Ollama, or None if unreachable."""
    if not OLLAMA_URL or OLLAMA_URL.lower() in {"0", "off", "none", "false"}:
        return None
    try:
        with urlrequest.urlopen(f"{OLLAMA_URL}/api/tags", timeout=0.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    models = [str(m.get("name") or "") for m in payload.get("models") or []]
    if OLLAMA_MODEL:
        for name in models:
            if name == OLLAMA_MODEL or name.split(":")[0] == OLLAMA_MODEL:
                return name
        return OLLAMA_MODEL if models else None
    for name in models:
        if name.split(":")[0] == "glm-ocr":
            return name
    return None


def _ollama_image_b64(data: bytes) -> str:
    """Crop table background with a safe margin and resize for fast VLM OCR."""
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    cropped = _paper_crop(im)
    if cropped is not im:
        im = cropped
    if max(im.size) > OLLAMA_MAX_SIDE:
        ratio = OLLAMA_MAX_SIDE / max(im.size)
        im = im.resize(
            (max(1, int(im.width * ratio)), max(1, int(im.height * ratio))),
            Image.LANCZOS,
        )
    if im.width > 520:
        ratio = 520 / im.width
        im = im.resize((520, max(1, int(im.height * ratio))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _ocr_ollama(data: bytes, model: str | None = None) -> tuple[str, list[str]] | None:
    """Run on-demand local OCR via Ollama (`glm-ocr`), unloading weights after use."""
    if not data:
        return None
    chosen = model or _ollama_model()
    if not chosen:
        return None
    b64 = _ollama_image_b64(data)
    payload = {
        "model": chosen,
        "messages": [
            {
                "role": "user",
                "content": "Text Recognition:",
                "images": [b64],
            }
        ],
        "stream": True,
        "keep_alive": _ollama_keep_alive(),
        "options": {
            "temperature": 0,
            "num_predict": 900,
            "stop": ["KARTES APMAKSAS", "SAGLABĀJIET", "Paldies par"],
        },
    }
    req = urlrequest.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    chunks: list[str] = []
    with _ocr_lock:
        with urlrequest.urlopen(req, timeout=OLLAMA_TIMEOUT) as resp:
            for raw_line in resp:
                if not raw_line.strip():
                    continue
                obj = json.loads(raw_line.decode("utf-8"))
                piece = (obj.get("message") or {}).get("content")
                if piece:
                    chunks.append(piece)
    text = "".join(chunks)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    engine_label = chosen.split(":")[0] or "ollama"
    return engine_label, lines


def _gpu_available() -> bool:
    """GPU есть — используем его (ПК), нет — тихо остаёмся на CPU (N100)."""
    override = os.environ.get("EASYOCR_GPU")
    if override:
        return override.strip().lower() not in {"0", "false", "no", "off"}
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _get_easyocr():
    global _easyocr_reader
    if _easyocr_reader is None:
        import easyocr  # type: ignore

        _easyocr_reader = easyocr.Reader(["lv", "en"], gpu=_gpu_available(), verbose=False)
    return _easyocr_reader


def _deskew_image(image):
    """Straighten a slightly tilted phone photo before OCR.

    Even a 2° tilt makes the right-aligned price column line up with the next
    item's code, so EasyOCR returns `5509080 5,36 B` and every following item
    is shifted by one.  Tesseract suffers from the same problem.
    """
    try:
        import cv2
        import numpy as np
    except Exception:  # OpenCV comes with EasyOCR; without it simply skip
        return image

    arr = np.asarray(image)
    if arr.ndim != 2:
        return image
    h, w = arr.shape
    # Small photos (already upscaled from 500 px) only lose detail when
    # rotated; their skew also does not shift the price column as badly.
    if min(h, w) < 1000:
        return image
    scale = 1200.0 / max(h, w)
    if scale < 1:
        small = cv2.resize(
            arr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA
        )
    else:
        small = arr
    # Ignore the table around the receipt: only the central part is analysed.
    margin_y, margin_x = int(small.shape[0] * 0.08), int(small.shape[1] * 0.08)
    roi = small[margin_y : small.shape[0] - margin_y, margin_x : small.shape[1] - margin_x]
    edges = cv2.Canny(roi, 50, 150, apertureSize=3)
    min_len = max(60, int(roi.shape[1] * 0.25))

    angle: float | None = None
    for threshold, gap in ((80, 20), (50, 30), (30, 40)):
        lines = cv2.HoughLinesP(
            edges, 1, np.pi / 180, threshold=threshold, minLineLength=min_len, maxLineGap=gap
        )
        if lines is None:
            continue
        angles = []
        # OpenCV versions differ: (N, 1, 4) on the PC, (N, 4) on the miniPC.
        for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
            if x2 == x1:
                continue
            value = float(np.degrees(np.arctan2(float(y2 - y1), float(x2 - x1))))
            if abs(value) <= 7.0:
                angles.append(value)
        if len(angles) >= 2:
            angle = float(np.median(angles))
            break

    if angle is None or abs(angle) < 1.2:
        # Below ~1° the rotation itself blurs more than it aligns; the
        # straight 05.11 photo lost `Zaļo`/`laukjem` when it was rotated.
        return image

    matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_w, new_h = int(h * sin + w * cos), int(h * cos + w * sin)
    matrix[0, 2] += new_w / 2.0 - w / 2.0
    matrix[1, 2] += new_h / 2.0 - h / 2.0
    rotated = cv2.warpAffine(
        arr,
        matrix,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )
    from PIL import Image

    return Image.fromarray(rotated)


def _preprocess_image(data: bytes):
    from PIL import Image, ImageOps

    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode != "RGB":
        im = im.convert("RGB")
    if max(im.size) < 400:
        raise ValueError("Фото слишком маленькое. Сделайте снимок чека крупнее.")
    # limit the size for speed (EASYOCR_MAX_SIDE, default 2600 px)
    if max(im.size) > OCR_MAX_SIDE:
        ratio = OCR_MAX_SIDE / max(im.size)
        im = im.resize((max(1, int(im.width * ratio)), max(1, int(im.height * ratio))), Image.LANCZOS)
    gray = ImageOps.autocontrast(im.convert("L"), cutoff=1)
    # modest upscale helps small phone photos
    if gray.width < 900:
        factor = min(3.0, 900 / gray.width)
        gray = gray.resize((int(gray.width * factor), int(gray.height * factor)), Image.LANCZOS)
    return _deskew_image(gray)


def _boxes_to_lines(boxes: list[tuple[list[list[float]], str, float]]) -> list[str]:
    """Group OCR boxes into visual lines and join them left-to-right."""
    entries = []
    for bbox, text, conf in boxes:
        text = clean_spaces(text)
        if not text:
            continue
        ys = [p[1] for p in bbox]
        xs = [p[0] for p in bbox]
        entries.append(
            {
                "text": text,
                "y": sum(ys) / len(ys),
                "x": sum(xs) / len(xs),
                "conf": float(conf),
            }
        )
    entries.sort(key=lambda e: (e["y"], e["x"]))

    # Keep this tight: OCR boxes that share a visual line are already close in
    # y, while neighbouring receipt lines are only ~45 px apart in the
    # upscaled image.  A large tolerance merges an item with the line above.
    tolerance = 8.0

    lines: list[list[dict[str, Any]]] = []
    for entry in entries:
        placed = False
        for line in lines:
            if abs(line["y"] - entry["y"]) <= tolerance:
                line["items"].append(entry)
                line["y"] = sum(it["y"] for it in line["items"]) / len(line["items"])
                placed = True
                break
        if not placed:
            lines.append({"y": entry["y"], "items": [entry]})

    lines.sort(key=lambda line: line["y"])
    result = []
    for line in lines:
        parts = sorted(line["items"], key=lambda e: e["x"])
        result.append(clean_spaces(" ".join(p["text"] for p in parts)))
    return result


def _ocr_easyocr(image) -> tuple[list[str], list[tuple[list[list[float]], str, float]]]:
    import numpy as np

    arr = np.array(image)
    # Model creation is inside the same lock: two first requests used to load
    # the model twice, doubling memory and time on the N100.
    with _ocr_lock:
        reader = _get_easyocr()
        boxes = reader.readtext(arr, detail=1, paragraph=False, mag_ratio=OCR_MAG_RATIO)
    return _boxes_to_lines(boxes), boxes


def _ocr_tesseract(image, psm: int = 4) -> list[str]:
    """Fallback when easyocr is not installed."""
    tessdata = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tessdata")
    if not os.path.isdir(tessdata):
        tessdata = os.environ.get("TESSDATA_PREFIX", "")
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "receipt.png")
        image.save(src)
        cmd = ["tesseract", src, "stdout", "-l", "lav+eng", "--psm", str(psm)]
        if tessdata:
            cmd += ["--tessdata-dir", tessdata]
        try:
            # Tesseract always writes UTF-8; without an explicit encoding
            # Python uses the system locale (cp1251 on Windows) and mangles
            # every Latvian name.
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "OCR недоступен: установите easyocr или Tesseract с языком lav."
            ) from exc
        if proc.returncode != 0:
            raise RuntimeError("Tesseract не смог распознать изображение")
        return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


_SEP_RE = re.compile(r"^\s*[=\-]{3,}\s*$")
QTY_LINE_RE = re.compile(
    rf"({NUM})\s*[xX×]\s*({NUM})\s*({QTY_UNIT})(?=\s|$|[-,.])", re.IGNORECASE
)


def _squeeze_numbers(line: str) -> str:
    """OCR sometimes splits a number: `1 ,000` -> `1,000`, `gab .` -> `gab.`."""
    # Only pull the punctuation towards digits: `Bal tmaize .ķēlēs` is a name,
    # and gluing that dot to the word turned it into `Baltmaize.ķēlēs`.
    line = re.sub(r"(?<=\d)\s*([.,])\s*(?=\d)", r"\1", line)
    line = re.sub(r"(?i)\b(gab|gal|gai|kg|g|l|ml)\s+([.,])", r"\1\2", line)
    # A decimal comma read as a space in the quantity column: `1 79 X 1,000`.
    # Only a single leading digit plus exactly two digits, so `2 500 X 3`
    # (a real 2500-piece quantity) is not turned into 2,50.
    line = re.sub(r"(\d)\s+(\d{2})(?=\s*[xX×])", r"\1,\2", line)
    # `0;49 X` — semicolon instead of a decimal comma.
    line = re.sub(r"(\d);(\d)", r"\1,\2", line)
    # Letter O instead of zero inside a quantity: `1,O06 X`.  Only on a line
    # with `X`: a lone `4o09` is the size `400g` from the name line, and
    # turning it into 4009 made the parser take it for a 4009 € price.
    if re.search(r"[xX×]", line):
        line = re.sub(r"(?<=\d)[oO](?=\d)", "0", line)
        line = re.sub(r"(?<=\d)[oO](?=\s|$)", "0", line)
        line = re.sub(r"(?<=[.,])[oO](?=\d)", "0", line)
    return line


_SPLIT_QTY_TAIL_RE = re.compile(rf"{NUM}\s*[xX×]\s*{NUM}\s*$")
_UNIT_START_RE = re.compile(rf"^\s*{QTY_UNIT}(?=\s|$|[-,.])", re.IGNORECASE)


def _join_split_qty(lines: list[str]) -> list[str]:
    """Join a quantity line split by OCR: `0,75 X 1,000` + `gab_ 0,75 A`."""
    result: list[str] = []
    for line in lines:
        if result and _SPLIT_QTY_TAIL_RE.search(result[-1]) and _UNIT_START_RE.match(line):
            result[-1] = f"{result[-1]} {line}"
        else:
            result.append(line)
    return result


def _is_money_only(line: str) -> bool:
    return bool(re.fullmatch(r"\s*[-~−]?\s*\d+[.,]\d{1,2}\s*[A-ZА-Я]?\s*", line, re.IGNORECASE))


def _is_negative_discount_line(line: str) -> bool:
    """Any non-item line in Lidl's item area carrying a negative EUR amount.

    Lidl uses several discount labels (`Lidl Plus atlaide`, `Akcija`,
    `Cenas samazinājums`, `Nocenošana`, `Kupons`, `-30%`, etc.) and OCR may
    mangle the label text, but every item discount ends in `-X,XX [A-Z]?`.
    """
    squeezed = _squeeze_numbers(line)
    if CODE_RE.match(squeezed) or CODE_ONLY_RE.match(squeezed) or QTY_LINE_RE.search(squeezed):
        return False
    return bool(re.search(r"[-−~]\s*\d+[.,]\d{2}(?!\d)\s*[A-ZА-Я]?\s*$", squeezed))


def _is_discount(line: str) -> bool:
    low = strip_diacritics(line).lower()
    if re.search(r"at[l1i]a[i1l]d", low):
        return True
    # Item-level Lidl Plus / promo / price-reduction discount lines
    if re.search(r"\blid[l1i\]\)]\s+plus\b", low) and not re.search(r"ietaup", low):
        return True
    if re.search(r"\b(?:akcij|kupon|noceno|samazinaj)\w*", low) and _is_negative_discount_line(line):
        return True
    if _is_negative_discount_line(line) and not _is_money_only(line):
        return True
    return False


def _is_summary_discount(line: str, next_line: str = "") -> bool:
    """`Atlaide 1,90` under the items is the total of all Lidl Plus discounts.

    It is not another discount for the last item: applying it again used to
    turn a 1,98 € item into 0,00 €.  Item-level lines say `Lidl Plus atlaide`
    and carry a minus sign (either on the same line or the following line).
    OCR may prepend table-edge noise (`S Atlaide 1,14`, `ZS = Atlaide 0,67`).
    """
    low = strip_diacritics(line).lower()
    if not re.search(r"\batla[i1l]d[e6c]?\b", low):
        return False
    if any(tok in low for tok in ("lidl", "plus", "lid]", "lid)")):
        return False
    if re.search(r"[-−~]\s*\d", low):
        return False
    if next_line and _is_money_only(next_line) and re.search(r"[-−~]\s*\d", next_line):
        return False
    return True


def _amount_from_line(line: str) -> float | None:
    """Amount from a totals line; tolerates `7 46` when OCR lost the comma."""
    text = _squeeze_numbers(line)
    match = re.search(r"(\d+)[.,](\d{2})(?!\d)", text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    match = re.search(r"(\d+)\s+(\d{2})\s*$", text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    match = re.search(r"(\d+)[.,](\d)(?!\d)", text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    return None


def _discount_amount(line: str, lines: list[str], idx: int, used: set[int]) -> float | None:
    """Amount of a `Lidl Plus atlaide` line; OCR may put it on a neighbour line.

    The amount is printed below the label (`Lidl Plus atlaide` then `-1,90 A`),
    so the next line must be checked first.  Looking at the previous line first
    stole the item's own price (`7,49 A`) and turned a 5,59 € coffee into 0,00 €.
    """
    squeezed = _squeeze_numbers(line)
    match = re.search(r"(\d+[.,]\d{2})(?!\d)", squeezed)
    if match:
        return abs(to_float(match.group(1)))
    # OCR sometimes inserts one stray letter/space around the decimal comma: `~0 ,C 08 A`.
    noisy = re.search(r"(\d+)\s*[.,]\s*[A-Za-z]\s*(\d{2})(?!\d)", squeezed)
    if noisy:
        return abs(float(f"{noisy.group(1)}.{noisy.group(2)}"))
    if idx + 1 < len(lines) and idx + 1 not in used and _is_money_only(lines[idx + 1]):
        value = abs(to_float(lines[idx + 1]))
        if value:
            used.add(idx + 1)
            return value
    # An amount above the label is only trusted when it is explicitly negative;
    # otherwise it is almost certainly the price of the item above.
    if idx - 1 >= 0 and idx - 1 not in used and _is_money_only(lines[idx - 1]):
        if re.search(r"[-−~]", lines[idx - 1]):
            value = abs(to_float(lines[idx - 1]))
            if value:
                used.add(idx - 1)
                return value
    return None


def _total_from_totals_table(lines: list[str]) -> float | None:
    """Grand total from the `bez PVN | PVN | kopā` table.

    `Kopā apmaksai` is the primary source, but OCR sometimes loses the leading
    `9,` and prints only `69`.  The table above repeats the same total on a line
    with three amounts (`8,06 1,63 9,69`), which survives OCR far more often.
    """
    start = None
    for idx, line in enumerate(lines):
        if re.search(r"\bbe\s*z\s+pvn\b", strip_diacritics(line).lower()):
            start = idx
            break
    if start is None:
        return None

    total: float | None = None
    for line in lines[start + 1 : start + 12]:
        low = strip_diacritics(line).lower()
        if re.search(r"apmaks|summa|atlaide", low):
            break
        squeezed = _squeeze_numbers(line)
        # A VAT-rate row is not the grand total.  Its "kopā" column used to be
        # taken as the receipt total when OCR mangled the leading letter
        # (`B=12,00%` -> `Bel2, 00%`) and the `[ABN]=` test no longer matched,
        # which reported 2,20 € instead of 8,14 €.  The rate is always printed
        # as a two-decimal number followed by `%` (or a misread `X`) near the
        # start of the row, so detect the rate itself, not just the letter.
        if re.match(r"^\s*[ABN]\s*[=:\-–—]", line, re.IGNORECASE) or re.search(
            rf"^\s*\S{{0,4}}\s*{NUM}\s*[%Xx]", squeezed
        ):
            continue
        amounts = [
            to_float(value)
            for value in re.findall(r"\d+[.,]\d{2}(?!\d)", squeezed)
        ]
        if len(amounts) >= 3:
            total = amounts[-1]
    return total


def _build_lidl_item(
    name: str, block: list[str], warnings: list[str] | None = None
) -> dict[str, Any] | None:
    """One item from its code line plus the lines up to the next code/discount."""
    price: float | None = None
    expected: float | None = None
    weight = 0
    qty_seen = False

    # Some receipts print the amount on the product-name line.  Keep it as a
    # fallback only: a name ending in `3,58` may be `3,5%` (yogurt), and
    # stripping it before the quantity line is read used to cut the name.
    trailing = re.search(rf"\s+(-?{NUM})\s*([A-ZА-Я]{{1,3}})?\s*$", name)
    trailing_price: float | None = None
    trailing_clean = name
    if trailing and re.search(r"[.,]", trailing.group(1)):
        trailing_price = to_float(trailing.group(1))
        trailing_clean = name[: trailing.start()]

    extra: list[str] = []
    for line in block:
        qm = QTY_LINE_RE.search(line)
        if qm:
            if qty_seen:
                # A second quantity line belongs to the next product; OCR just
                # missed that product's code.
                break
            unit_price = to_float(qm.group(1))
            qty = to_float(qm.group(2))
            weight = weight_for(qm.group(3), qty, name)
            qty_seen = True
            if unit_price > 0 and qty > 0:
                expected = round(unit_price * qty, 2)
            tail = re.findall(rf"-?{NUM}", line[qm.end():])
            if tail:
                price = to_float(tail[-1])
                break
            continue
        if _is_money_only(line):
            if price is None:
                price = abs(to_float(line))
            break
        if qty_seen:
            break
        if len(extra) < 2 and not re.search(
            r"(?i)atlaide|summa|kopa|pvn|apmaks", line
        ):
            extra.append(line)

    if trailing_price is not None and (
        price is None or abs(price - trailing_price) < 0.005
    ):
        # The name line repeated the same amount (`Depozīts 0,10 EW`): drop the
        # duplicate.  If the amounts differ (`3,58` is really `3,5%`), keep
        # the full name.
        if price is None:
            price = trailing_price
        name = trailing_clean

    if price is None and qty_seen and expected is not None and expected > 0:
        # OCR sometimes clips or mangles the right-column amount (`1,95 X 1,000 gab,`),
        # leaving unit_price × qty intact.  Use it instead of dropping the item.
        price = expected

    full_name = normalize_name(" ".join([name, *extra]), ocr=True)
    if not full_name or price is None:
        return None
    if not weight:
        weight = size_from_name(full_name)
    if price <= 0 and not DEPOSIT_RE.search(full_name):
        # A real grocery line is never free.  Keep it so the name is not lost,
        # but say loudly that the amount was not read instead of silently
        # saving 0,00 €.
        if warnings is not None:
            warnings.append(
                f"{full_name}: цена не распознана (0,00 €) — проверьте позицию."
            )
        return make_item(full_name, weight, price, ocr=True)
    if warnings is not None and expected is not None and abs(expected - price) > 0.02:
        warnings.append(
            f"{full_name}: цена {fmt_money(price)} € не совпадает с "
            f"ценой × количество ({fmt_money(expected)} €)."
        )
    return make_item(full_name, weight, price, ocr=True)


def _parse_lidl_lines(
    lines: list[str],
    full_text: str,
    source: str = "photo",
    forced_date: str | None = None,
) -> dict[str, Any]:
    """Parse already recognised receipt lines into items.

    The parser is anchored on item codes (7-8 digits) when available, which is
    exactly how Lidl receipts are printed.  It also works for code-less lines by
    attaching each quantity line to the text line right above it.
    """
    squeezed = _join_split_qty([_squeeze_numbers(ln) for ln in lines])
    sep_idx = next(
        (
            i
            for i, ln in enumerate(squeezed)
            if _SEP_RE.match(ln) or re.search(r"\bbe\s*z\s+pvn\b", strip_diacritics(ln).lower())
        ),
        len(squeezed),
    )
    item_area = squeezed[:sep_idx]

    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_from_receipt: float | None = None

    consumed: set[int] = set()
    last_discount: tuple[int, float] | None = None
    i = 0
    while i < len(item_area):
        if i in consumed:
            i += 1
            continue
        line = item_area[i]
        code = CODE_RE.match(line)
        code_only = CODE_ONLY_RE.match(line)
        if code or code_only:
            if code:
                name = code.group(2)
                j = i + 1
            else:
                # Some receipts print the PLU code and the product name on
                # separate lines; use the next line as the name.
                name = ""
                j = i + 1
                if j < len(item_area):
                    nxt = item_area[j]
                    if not (
                        CODE_RE.match(nxt)
                        or CODE_ONLY_RE.match(nxt)
                        or QTY_LINE_RE.search(nxt)
                        or _is_money_only(nxt)
                    ):
                        name = nxt
                        j += 1
            block: list[str] = []
            while j < len(item_area):
                nxt = item_area[j]
                if (
                    CODE_RE.match(nxt)
                    or CODE_ONLY_RE.match(nxt)
                    or _is_discount(nxt)
                    or (block and _is_negative_discount_line(nxt))
                ):
                    break
                block.append(nxt)
                j += 1
            if name:
                item = _build_lidl_item(name, block, warnings)
                if item is not None:
                    items.append(item)
            i = j
            continue
        next_ln = item_area[i + 1] if i + 1 < len(item_area) else ""
        if _is_summary_discount(line, next_ln):
            # `Atlaide 1,90` is a summary, not a discount for the last item.
            i += 1
            continue
        if items and (_is_discount(line) or _is_negative_discount_line(line)):
            discount = _discount_amount(line, item_area, i, consumed)
            if discount:
                # `Lidl Plus atlaide` + `Atlaide 0,14` often describe the same
                # discount; subtract it only once.
                duplicate = (
                    last_discount is not None
                    and abs(last_discount[1] - discount) < 0.005
                    and i - last_discount[0] <= 2
                )
                if not duplicate:
                    last = items[-1]
                    last["price"] = round(max(0.0, float(last["price"]) - discount), 2)
                last_discount = (i, discount)
        i += 1

    if not items:
        # fallback: quantity line without an item code, name = previous line
        for idx, line in enumerate(item_area):
            qm = QTY_LINE_RE.search(line)
            if not qm:
                continue
            name = ""
            for back in range(idx - 1, max(-1, idx - 4), -1):
                cand = item_area[back]
                if not cand or QTY_LINE_RE.search(cand) or _is_money_only(cand):
                    continue
                if re.search(r"(?i)atlaide|summa|kopa|apmaks|pvn", cand):
                    continue
                cand = re.sub(r"^\d{7,8}\s+", "", cand)
                if len(cand) > 2:
                    name = cand
                    break
            if not name:
                continue
            tail_vals = re.findall(rf"-?{NUM}", line[qm.end():])
            if not tail_vals:
                continue
            items.append(
                make_item(
                    name,
                    weight_for(qm.group(3), to_float(qm.group(2)), name),
                    to_float(tail_vals[-1]),
                )
            )

    # No de-duplication: two identical cartons of milk are two real purchases.
    # The old block replaced the second one with a fake "deposit" line.

    # ---- receipt total / discount ----------------------------------------
    normalized_lines = [strip_diacritics(ln).lower() for ln in squeezed]
    kopa_candidates: list[float] = []
    summa_candidates: list[float] = []
    for idx, low in enumerate(normalized_lines):
        is_kopa = bool(re.search(r"kop[aā]?\s*ap[a-z]*maksai", low))
        is_summa = bool(re.search(r"\bsumma\b", low))
        if not (is_kopa or is_summa):
            continue
        # The amount is often printed on the following line.  Prefer
        # `Kopā apmaksai`; the card slip's `SUMMA` can be a partial amount
        # (e.g. after using a deposit coupon).
        for candidate in (squeezed[idx], squeezed[idx + 1] if idx + 1 < len(squeezed) else ""):
            amount = _amount_from_line(candidate)
            if amount is not None:
                (kopa_candidates if is_kopa else summa_candidates).append(amount)
                break
    total_source: str | None = None
    if kopa_candidates:
        total_from_receipt = kopa_candidates[-1]
        total_source = "kopa"
    elif summa_candidates:
        total_from_receipt = summa_candidates[-1]
        total_source = "summa"
    if total_from_receipt is None:
        # `Kopā apmaksai` printed `69` instead of `9,69`, but the VAT table
        # above still had the full total.
        total_from_receipt = _total_from_totals_table(squeezed)
        if total_from_receipt is not None:
            total_source = "table"

    items_sum = round(sum(it["price"] for it in items), 2)
    mismatch: float | None = None
    if total_from_receipt is not None:
        mismatch = round(items_sum - total_from_receipt, 2)
        if abs(mismatch) > 0.02:
            # Never adjust prices to make the receipt add up: the old code
            # turned 4,00 + 6,00 into 0,40 + 0,60 when the total was misread.
            direction = "больше" if mismatch > 0 else "меньше"
            warnings.append(
                f"Сумма позиций {fmt_money(items_sum)} € {direction} итога чека "
                f"{fmt_money(total_from_receipt)} € на {fmt_money(abs(mismatch))} €. "
                "Цены не изменены — проверьте позиции, скидки и депозит."
            )
        else:
            # The printed amounts do add up to the printed total.  In that case
            # a unit-price misread (0,79 -> 9,79) in the quantity column is OCR
            # noise: the amount is what the receipt actually charges, so a
            # "цена не совпадает" warning would only confuse the user.
            warnings = [w for w in warnings if "ценой × количество" not in w]
    else:
        warnings.append("Итоговая сумма чека не найдена — проверьте цены.")

    store = detect_store(full_text, fallback="Lidl")
    # Printed date first; the file name is only a fallback for photos where
    # the date is unreadable.
    iso_date = detect_date(full_text) or forced_date
    if not iso_date:
        warnings.append("Дата не найдена — выставлена сегодняшняя.")

    if not items:
        raise ValueError(
            "Не удалось распознать позиции на фото. Попробуйте снять чек ровнее "
            "или введите данные вручную."
        )

    return {
        "store": store,
        "date": iso_date or date.today().isoformat(),
        "items": items,
        "total": total_from_receipt if total_from_receipt is not None else items_sum,
        "mismatch": mismatch,
        "total_match": mismatch is None or abs(mismatch) <= 0.02,
        "total_source": total_source,
        "source": source,
        "warnings": warnings,
        "raw_text": "\n".join(lines)[:20000],
    }


# Width the receipt paper is normalised to for the offline second pass.
# EasyOCR spends its internal 2560 px budget on the whole frame, most of which
# is table; Tesseract does noticeably better when it only sees the paper at a
# known scale.
PAPER_WIDTH = max(800, min(3000, int(os.environ.get("OCR_PAPER_WIDTH") or "1900")))


def _paper_crop(image):
    """Crop away the table around the receipt.

    The receipt is the bright region of a phone photo.  Cutting it out gives
    the OCR the whole image budget for text instead of background.
    """
    try:
        import numpy as np
    except Exception:  # numpy comes with the app dependencies
        return image

    arr = np.asarray(image.convert("L"))
    if arr.ndim != 2:
        return image
    bright = arr >= float(np.percentile(arr, 75))
    # A row/column belongs to the paper when a meaningful part of it is bright;
    # this ignores small highlights on the table.
    min_col = max(1, int(arr.shape[0] * 0.02))
    min_row = max(1, int(arr.shape[1] * 0.02))
    cols = np.where(bright.sum(axis=0) >= min_col)[0]
    rows = np.where(bright.sum(axis=1) >= min_row)[0]
    if cols.size == 0 or rows.size == 0:
        return image
    box = (
        int(cols.min()),
        int(rows.min()),
        int(cols.max()) + 1,
        int(rows.max()) + 1,
    )
    if box[2] - box[0] < image.width * 0.3 or box[3] - box[1] < image.height * 0.3:
        return image
    return image.crop(box)


def _paper_variant(data: bytes):
    """The receipt alone, normalised in width, for the second OCR pass."""
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = _paper_crop(im)
    if im.width < 200 or im.height < 200:
        return None
    ratio = PAPER_WIDTH / im.width
    im = im.resize(
        (PAPER_WIDTH, max(1, int(im.height * ratio))), Image.LANCZOS
    )
    return ImageOps.autocontrast(im.convert("L"), cutoff=1)


# --------------------------------------------------------------------------
# Rimi receipt parser (image-only PDFs, text PDFs, and photos)
# --------------------------------------------------------------------------

RIMI_QTY_RE = re.compile(
    rf"^\s*({NUM})\s*({QTY_UNIT})\s*[xX×]\s*({NUM})\s*(?:EUR|EVR)?(.*)$",
    re.IGNORECASE,
)
RIMI_DISCOUNT_RE = re.compile(r"(?:^\s*atl\.?\b|gala\s+cena\b)", re.IGNORECASE)
RIMI_GALA_CENA_RE = re.compile(rf"gala\s+cena\s*[:\s]*({NUM})", re.IGNORECASE)
RIMI_ATL_RE = re.compile(rf"atl\.?\s*([-~−]?\s*{NUM})", re.IGNORECASE)
_RIMI_HEADER_RE = re.compile(
    r"(?:^|\b)(?:sia\s+rimi|rimi\s+(?:latvia|super|mini|hyper|express)|"
    r"gudra\s+izv|jur\.?\s*adrese|kase\s+nr|pvn\s+maks|sasijas\s+numurs|"
    r"elektroniska\s+izdruka|klients|ceks\b|veikals\b)",
    re.IGNORECASE,
)
_RIMI_FOOTER_RE = re.compile(
    r"(?:^|\b)(?:atlaides\s*:|citas\s+akcijas|tavs\s+ietaup|"
    r"maksajumu\s+karte|bezkontakta|bankas\s+kvits|terminala\s+id|"
    r"samaksai\b|nodoklis\b|dok\.\s*nr|mans\s+rimi\s+nauda|"
    r"nopelnita\s+mans\s+rimi|skaidra\s+nauda)",
    re.IGNORECASE,
)
_RIMI_NOISE_NAME_RE = re.compile(
    r"(?:saglabajiet\s+dokumentu|konta\s+parbaude|rrn\s*:|autorizacijas|master\s*card|debit\s+mastercard)",
    re.IGNORECASE,
)


def _looks_like_rimi(lines: list[str], full_text: str) -> bool:
    """True when the receipt uses Rimi's `qty unit X price EUR amount` layout."""
    squeezed = [_squeeze_numbers(ln) for ln in lines]
    rimi_qty_hits = sum(1 for ln in squeezed if RIMI_QTY_RE.match(ln))
    if rimi_qty_hits > 0:
        return True
    if detect_store(full_text, fallback="") == "Rimi":
        # Check for Rimi-specific markers even if OCR slightly damaged the qty line.
        low = strip_diacritics(full_text).lower()
        if "samaksai" in low or "gala cena" in low or "mans rimi" in low:
            return True
    return False


def _rimi_squeezed_amount(line: str) -> float | None:
    """Parse an amount from a Rimi line, tolerating stretched digits like `2 , 5 5` or `2:55`."""
    cleaned = re.sub(r"(\d)\s*[:;]\s*(\d{2})(?!\d)", r"\1,\2", line)
    cleaned = re.sub(r"(\d)\s*([.,])\s*(\d)\s+(\d)(?!\d)", r"\1\2\3\4", cleaned)
    cleaned = _squeeze_numbers(cleaned)
    m = re.search(r"(\d+)[.,](\d{2})(?!\d)", cleaned)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    return None


def _rimi_vat_total(lines: list[str]) -> float | None:
    """Sum the `Ar PVN` column in Rimi's `Nodoklis | Ar PVN | Bez PVN | PVN summa` table."""
    start = None
    for idx, line in enumerate(lines):
        low = strip_diacritics(line).lower()
        if "nodoklis" in low and "pvn" in low:
            start = idx
            break
    if start is None:
        return None
    total = 0.0
    found = 0
    for line in lines[start + 1 : start + 10]:
        low = strip_diacritics(line).lower()
        if re.search(r"bankas\s+karte|skaidra|dok\.\s*nr", low):
            break
        squeezed = _squeeze_numbers(line)
        m = re.match(r"^\s*[A-Z]\s+\d+[.,]\d+\s*%(.*)$", squeezed, re.IGNORECASE)
        if not m:
            continue
        nums = [to_float(v) for v in re.findall(r"\d+[.,]\d{2}(?!\d)", m.group(1))]
        if nums:
            total += nums[0]
            found += 1
    return round(total, 2) if found else None


def _parse_rimi_lines(
    lines: list[str],
    full_text: str,
    source: str = "photo",
    forced_date: str | None = None,
    ocr: bool = True,
) -> dict[str, Any]:
    """Parse Rimi receipt lines (`qty unit X unit_price EUR amount`, `Atl. ... Gala cena ...`)."""
    squeezed = [_squeeze_numbers(ln.strip()) for ln in lines if ln.strip()]

    # Find footer start so card-slip/summary lines never pollute item names.
    footer_idx = len(squeezed)
    for idx, line in enumerate(squeezed):
        if _RIMI_FOOTER_RE.search(strip_diacritics(line)):
            footer_idx = idx
            break

    item_area = squeezed[:footer_idx]
    items: list[dict[str, Any]] = []
    warnings: list[str] = []

    n = len(item_area)
    i = 0
    while i < n:
        line = item_area[i]
        m = RIMI_QTY_RE.match(line)
        if not m:
            i += 1
            continue

        qty = to_float(m.group(1))
        unit = m.group(2)
        unit_price = to_float(m.group(3))
        tail = m.group(4) or ""

        # Extract printed line amount from tail; fall back to qty * unit_price
        # if OCR mangled the right-hand price (`0;:31./GC`) while qty & unit
        # price survived cleanly.
        tail_amount = _rimi_squeezed_amount(tail)
        expected = round(qty * unit_price, 2) if qty > 0 and unit_price >= 0 else None
        if tail_amount is not None:
            amount = tail_amount
        elif expected is not None:
            amount = expected
        else:
            amount = 0.0

        # Collect 1..3 name lines directly above the quantity line.
        name_parts: list[str] = []
        j = i - 1
        while j >= 0 and len(name_parts) < 3:
            cand = item_area[j]
            cand_ascii = strip_diacritics(cand)
            if not cand or _SEP_RE.match(cand) or re.match(r"^[=\-\s]{4,}$", cand):
                break
            if RIMI_QTY_RE.match(cand) or RIMI_DISCOUNT_RE.search(cand_ascii):
                break
            if _RIMI_HEADER_RE.search(cand_ascii):
                break
            if _RIMI_NOISE_NAME_RE.search(cand_ascii):
                # Stray column line interleaved by OCR: skip it, keep looking above.
                j -= 1
                continue
            if re.match(r"^[A-Z]{2,}:?\s*X{4,}", cand, re.IGNORECASE):
                break
            name_parts.insert(0, cand)
            j -= 1

        raw_name = clean_spaces(" ".join(name_parts))
        if not raw_name:
            i += 1
            continue

        # Check for Rimi discount line(s) right below the quantity line:
        # e.g. `Atl. -1,14 Gala cena 2,55`
        final_price = amount
        k = i + 1
        while k < n:
            nxt = item_area[k]
            nxt_ascii = strip_diacritics(nxt)
            if RIMI_DISCOUNT_RE.search(nxt_ascii):
                gala = RIMI_GALA_CENA_RE.search(nxt_ascii)
                atl = RIMI_ATL_RE.search(nxt_ascii)
                if gala:
                    final_price = round(max(0.0, to_float(gala.group(1))), 2)
                elif atl:
                    disc = abs(to_float(atl.group(1)))
                    final_price = round(max(0.0, amount - disc), 2)
                k += 1
                continue
            break

        clean_name = normalize_name(raw_name, ocr=ocr)
        weight = weight_for(unit, qty, clean_name)
        if not weight:
            weight = size_from_name(clean_name)

        if expected is not None and tail_amount is not None and abs(expected - tail_amount) > 0.02:
            warnings.append(
                f"{clean_name}: цена {fmt_money(tail_amount)} € не совпадает с "
                f"ценой × количество ({fmt_money(expected)} €)."
            )
        if final_price <= 0 and not DEPOSIT_RE.search(clean_name):
            warnings.append(
                f"{clean_name}: цена не распознана (0,00 €) — проверьте позицию."
            )

        items.append(make_item(clean_name, weight, final_price, ocr=ocr))
        i = max(i + 1, k)

    # ---- Rimi receipt total ----------------------------------------------
    samaksai_candidates: list[float] = []
    kopa_candidates: list[float] = []
    card_candidates: list[float] = []

    for idx, line in enumerate(squeezed):
        low = strip_diacritics(line).lower()
        if re.search(r"\bsamaksai\b", low):
            amt = _rimi_squeezed_amount(line)
            if amt is None and idx + 1 < len(squeezed):
                amt = _rimi_squeezed_amount(squeezed[idx + 1])
            if amt is not None:
                samaksai_candidates.append(amt)
        elif re.search(r"\bkopa\s*:", low) or re.search(r"\bkopa\b.*\beur\b", low):
            amt = _rimi_squeezed_amount(line)
            if amt is not None:
                kopa_candidates.append(amt)
        elif re.search(r"\b(?:bankas\s+karte|skaidra\s+nauda)\b", low):
            amt = _rimi_squeezed_amount(line)
            if amt is not None:
                card_candidates.append(amt)

    total_from_receipt: float | None = None
    total_source: str | None = None
    if kopa_candidates:
        total_from_receipt = kopa_candidates[-1]
        total_source = "kopa"
    elif samaksai_candidates:
        total_from_receipt = samaksai_candidates[-1]
        total_source = "kopa"
    elif card_candidates:
        total_from_receipt = card_candidates[-1]
        total_source = "summa"
    else:
        vat_total = _rimi_vat_total(squeezed)
        if vat_total is not None:
            total_from_receipt = vat_total
            total_source = "table"

    items_sum = round(sum(it["price"] for it in items), 2)
    mismatch: float | None = None
    if total_from_receipt is not None:
        mismatch = round(items_sum - total_from_receipt, 2)
        if abs(mismatch) > 0.02:
            direction = "больше" if mismatch > 0 else "меньше"
            warnings.append(
                f"Сумма позиций {fmt_money(items_sum)} € {direction} итога чека "
                f"{fmt_money(total_from_receipt)} € на {fmt_money(abs(mismatch))} €. "
                "Цены не изменены — проверьте позиции, скидки и депозит."
            )
        else:
            warnings = [w for w in warnings if "ценой × количество" not in w]
    else:
        warnings.append("Итоговая сумма чека не найдена — проверьте цены.")

    store = detect_store(full_text, fallback="Rimi")
    iso_date = detect_date(full_text) or forced_date
    if not iso_date:
        warnings.append("Дата не найдена — выставлена сегодняшняя.")

    if not items:
        raise ValueError(
            "Не удалось распознать позиции в чеке Rimi. Проверьте файл или введите данные вручную."
        )

    return {
        "store": store,
        "date": iso_date or date.today().isoformat(),
        "items": items,
        "total": total_from_receipt if total_from_receipt is not None else items_sum,
        "mismatch": mismatch,
        "total_match": mismatch is None or abs(mismatch) <= 0.02,
        "total_source": total_source,
        "source": source,
        "warnings": warnings,
        "raw_text": "\n".join(lines)[:20000],
    }


def _photo_attempt(lines: list[str], filename: str | None, source: str = "photo"):
    """Parse one OCR result (Lidl or Rimi), or None when it yields no usable items."""
    full_text = "\n".join(lines)
    forced_date = date_from_filename(filename)
    if _looks_like_rimi(lines, full_text):
        try:
            return _parse_rimi_lines(lines, full_text, source=source, forced_date=forced_date, ocr=True)
        except Exception:
            pass
    try:
        return _parse_lidl_lines(lines, full_text, source=source, forced_date=forced_date)
    except Exception:
        pass
    try:
        return _parse_rimi_lines(lines, full_text, source=source, forced_date=forced_date, ocr=True)
    except Exception:
        return None


def parse_ocr_text(
    text: str,
    filename: str | None = None,
    source: str = "photo",
    engine: str = "browser-tesseract",
) -> dict[str, Any]:
    """Parse raw OCR text produced by the browser (client-side Tesseract.js)."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Пустой текст распознавания. Попробуйте другое фото или серверный OCR.")
    result = _photo_attempt(lines, filename, source=source)
    if result is None:
        raise ValueError(
            "Не удалось распознать позиции из текста OCR. Попробуйте серверный OCR или введите данные вручную."
        )
    result["engine"] = engine
    result["totalWeight"] = sum(int(it["weight"]) for it in result["items"])
    return result


def _candidate_score(result) -> tuple[int, int, int, float]:
    """How well an OCR attempt explains the receipt's own arithmetic.

    A verified balance against a printed total wins first; an attempt with no
    printed total (`mismatch is None`) must NEVER outrank an engine that found
    the printed total and recovered more items.  Nothing is ever adjusted to match.
    """
    if result is None:
        return (-1, -1, -1, -1e9)
    items = result.get("items") or []
    valid_items = sum(
        1
        for it in items
        if not isinstance(it, dict)
        or float(it.get("price") or 0) > 0
        or DEPOSIT_RE.search(str(it.get("name") or ""))
    )
    mismatch = result.get("mismatch")
    has_total = bool(result.get("total_source"))
    if mismatch is not None and abs(mismatch) <= 0.02:
        rank = 2 if has_total else 1
        closeness = 0.0
    else:
        rank = 0
        closeness = -abs(float(mismatch)) if mismatch is not None else -1e6
    return (rank, valid_items, len(items), closeness)


def _needs_second_pass(result) -> bool:
    """True when the first engine clearly did not read this receipt."""
    if result is None or len(result["items"]) < 2:
        return True
    mismatch = result.get("mismatch")
    if mismatch is None:
        # No printed total was found: the photo may be a partial fold.
        return True
    return abs(mismatch) > 0.02


# How much a printed total can be trusted, best first.  `Kopā apmaksai` is a
# dedicated line; the VAT table is a fallback used when that line is unreadable.
TOTAL_SOURCE_RANK = {"kopa": 3, "summa": 2, "table": 1, None: 0}


def _retotal(result, total: float) -> dict[str, Any]:
    """Replace the receipt total and recompute the mismatch honestly."""
    result["total"] = total
    items_sum = round(sum(it["price"] for it in result["items"]), 2)
    mismatch = round(items_sum - total, 2)
    result["mismatch"] = mismatch
    result["total_match"] = abs(mismatch) <= 0.02
    warnings = [
        w
        for w in result["warnings"]
        if "итога чека" not in w and "Итоговая сумма чека не найдена" not in w
    ]
    if abs(mismatch) > 0.02:
        direction = "больше" if mismatch > 0 else "меньше"
        warnings.append(
            f"Сумма позиций {fmt_money(items_sum)} € {direction} итога чека "
            f"{fmt_money(total)} € на {fmt_money(abs(mismatch))} €. "
            "Цены не изменены — проверьте позиции, скидки и депозит."
        )
    else:
        warnings = [w for w in warnings if "ценой × количество" not in w]
    result["warnings"] = warnings
    return result


def _rotated_bytes(data: bytes, angle: int) -> bytes:
    """Return EXIF-transposed image rotated by angle degrees (90/-90) as JPEG bytes."""
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = im.rotate(angle, expand=True)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _is_landscape_photo(data: bytes) -> bool:
    """True when EXIF-transposed photo is wider than tall (sideways phone shot)."""
    if not data:
        return False
    try:
        from PIL import Image, ImageOps

        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        return im.width > im.height * 1.05
    except Exception:
        return False


def _fast_tesseract_probe(data: bytes, filename: str | None = None):
    """Quick low-res Tesseract pass (~1-2s on N100) to detect photo orientation."""
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = _paper_crop(im)
    if im.width < 150 or im.height < 150:
        return None
    if im.width > 1200:
        im = im.resize((1200, max(1, int(im.height * 1200 / im.width))), Image.LANCZOS)
    gray = ImageOps.autocontrast(im.convert("L"), cutoff=1)
    lines = _ocr_tesseract(gray, psm=6)
    return _photo_attempt(lines, filename)


def _apply_strongest_total(
    attempts: list[tuple[str, list[str], dict[str, Any]]],
) -> None:
    """Propagate the strongest printed total across weaker attempts before scoring.

    Without this, an attempt that failed to read the total at all (`mismatch=None`)
    cannot be compared fairly against an attempt that read `Kopā apmaksai`.
    """
    source_result = max(
        attempts,
        key=lambda a: (TOTAL_SOURCE_RANK.get(a[2].get("total_source"), 0)),
        default=None,
    )
    if source_result is None or not source_result[2].get("total_source"):
        return
    src_name = source_result[2]["total_source"]
    src_rank = TOTAL_SOURCE_RANK.get(src_name, 0)
    printed_total = source_result[2]["total"]
    for _name, _lines, res in attempts:
        if TOTAL_SOURCE_RANK.get(res.get("total_source"), 0) < src_rank:
            _retotal(res, printed_total)
            res["total_source"] = src_name


def _is_verified_fast_result(result: dict[str, Any] | None, lines: list[str] | None) -> bool:
    """True when fast Tesseract already read a complete, balanced receipt with printed date."""
    if result is None or not lines:
        return False
    if not result.get("total_source"):
        return False
    mismatch = result.get("mismatch")
    if mismatch is None or abs(mismatch) > 0.02:
        return False
    if len(result.get("items") or []) < 2:
        return False
    if any("цена не распознана" in w for w in result.get("warnings") or []):
        return False
    return bool(detect_date("\n".join(lines)))


def _parse_photo_single(data: bytes, filename: str | None = None) -> dict[str, Any]:
    attempts: list[tuple[str, list[str], dict[str, Any]]] = []
    attempt_notes: list[str] = []

    # Fast offline pass first (Tesseract on cropped paper: ~2-4s on N100 vs ~37s
    # for EasyOCR).  Try PSM 6 (uniform block) and, if needed, PSM 4 (variable
    # column).  Skip slow EasyOCR only when Tesseract already produced a balanced
    # receipt with a verified printed total AND printed date.
    tess_variant = None
    try:
        tess_variant = _paper_variant(data)
    except Exception:
        tess_variant = None

    best: dict[str, Any] | None = None
    if tess_variant is not None:
        seen_tess_texts: set[str] = set()
        for psm in (6, 4):
            if best is not None and not _needs_second_pass(best) and best.get("total_source"):
                break
            try:
                t_lines = _ocr_tesseract(tess_variant, psm=psm)
            except Exception:
                break
            joined = "\n".join(t_lines)
            if not joined or joined in seen_tess_texts:
                continue
            seen_tess_texts.add(joined)
            t_result = _photo_attempt(t_lines, filename)
            if t_result is not None:
                attempts.append(("tesseract", t_lines, t_result))
                attempt_notes.append(
                    f"tess{psm}:{len(t_result['items'])}/{t_result['total']}({t_result.get('total_source')})"
                )
            else:
                attempt_notes.append(f"tess{psm}:0")
            if attempts:
                _apply_strongest_total(attempts)
                best = max((a[2] for a in attempts), key=_candidate_score)

    best_tess_lines = next(
        (lines for _name, lines, result in attempts if result is best), None
    )
    need_heavy = not _is_verified_fast_result(best, best_tess_lines)

    # Local on-demand Vision/OCR model (Ollama `glm-ocr`, 0.9B, keep_alive=0).
    # Much cleaner than EasyOCR on wrinkled/blurry thermal paper and unloads
    # from RAM immediately after each receipt instead of holding PyTorch open.
    if need_heavy and data:
        try:
            ollama_out = _ocr_ollama(data)
        except Exception:
            ollama_out = None
        if ollama_out is not None:
            o_engine, o_lines = ollama_out
            o_result = _photo_attempt(o_lines, filename)
            if o_result is not None:
                attempts.append((o_engine, o_lines, o_result))
                attempt_notes.append(
                    f"{o_engine}:{len(o_result['items'])}/{o_result['total']}({o_result.get('total_source')})"
                )
                _apply_strongest_total(attempts)
                best = max((a[2] for a in attempts), key=_candidate_score)
                # GLM-OCR is substantially more accurate than legacy EasyOCR on
                # thermal paper: once it extracted items AND a printed total,
                # skip slow PyTorch/EasyOCR (saves ~45s and ~4 GB RAM on N100).
                if best.get("total_source") and len(best.get("items") or []) >= 1:
                    need_heavy = False
            else:
                attempt_notes.append(f"{o_engine}:0")

    primary_error: Exception | None = None
    primary_lines: list[str] | None = None
    if need_heavy:
        try:
            image = _preprocess_image(data)
            primary_lines, _boxes = _ocr_easyocr(image)
        except Exception as exc:  # easyocr missing/broken
            primary_error = exc

        if primary_lines is not None:
            primary_result = _photo_attempt(primary_lines, filename)
            if primary_result is not None:
                attempts.append(("easyocr", primary_lines, primary_result))
                attempt_notes.append(
                    f"easy:{len(primary_result['items'])}/{primary_result['total']}({primary_result.get('total_source')})"
                )
            else:
                attempt_notes.append("easy:0")

    if not attempts:
        if primary_lines is None and primary_error is not None:
            raise RuntimeError(f"Не удалось распознать фото: {primary_error}")
        raise ValueError(
            "Не удалось распознать позиции на фото. Попробуйте снять чек ровнее "
            "или введите данные вручную."
        )

    # Compare all attempts fairly against the strongest printed total found.
    _apply_strongest_total(attempts)
    best_attempt = max(attempts, key=lambda a: _candidate_score(a[2]))
    engine, best_lines, best = best_attempt
    best["engine"] = engine
    best["_attempts"] = ", ".join(attempt_notes)
    best["raw_text"] = "\n".join(best_lines)[:20000]
    if not detect_date("\n".join(best_lines)):
        for _name, lines, _result in attempts:
            printed_date = detect_date("\n".join(lines))
            if printed_date:
                best["date"] = printed_date
                best["warnings"] = [
                    w for w in best["warnings"] if "Дата не найдена" not in w
                ]
                break
    return best


def parse_photo(data: bytes, filename: str | None = None) -> dict[str, Any]:
    """Parse a receipt photo, auto-rotating sideways (stripped-EXIF) shots."""
    if not _is_landscape_photo(data):
        try:
            return _parse_photo_single(data, filename=filename)
        except ValueError:
            # Rare case: portrait photo taken upside-down (180°).  Check cheaply
            # with Tesseract before giving up.
            try:
                flipped = _rotated_bytes(data, 180)
                probe = _fast_tesseract_probe(flipped, filename=filename)
                if probe is not None and len(probe.get("items") or []) >= 1:
                    return _parse_photo_single(flipped, filename=filename)
            except Exception:
                pass
            raise

    def _orient_score(res: dict[str, Any] | None) -> tuple[int, int]:
        if res is None:
            return (-1, -1)
        mismatch = res.get("mismatch")
        has_total = bool(res.get("total_source"))
        if has_total and mismatch is not None and abs(mismatch) <= 0.02:
            rank = 2
        elif has_total:
            rank = 1
        else:
            rank = 0
        return (rank, len(res.get("items") or []))

    # Chat apps often strip EXIF orientation, leaving receipt photos sideways
    # (wider than tall).  Never run 40-second EasyOCR three times just to find
    # which way is up: probe (-90, 90, 0) with fast low-res Tesseract (~1-2s
    # each) first, pick the upright orientation, and run full OCR only once.
    angles = (-90, 90, 0)
    rotated_cache: dict[int, bytes] = {0: data}
    best_probe_angle: int | None = None
    best_probe_score: tuple[int, int] = (-1, -1)
    for angle in angles:
        cand = data if angle == 0 else _rotated_bytes(data, angle)
        rotated_cache[angle] = cand
        try:
            probe = _fast_tesseract_probe(cand, filename=filename)
        except Exception:
            best_probe_angle = None
            break
        score = _orient_score(probe)
        if score > best_probe_score and probe is not None and len(probe.get("items") or []) >= 1:
            best_probe_score = score
            best_probe_angle = angle
        # Upright orientation stands out cleanly (upside-down/sideways yield 0
        # items), so stop probing remaining angles as soon as we have a clear hit.
        if probe is not None and (
            (score[0] >= 1 and score[1] >= 2) or score[1] >= 3
        ):
            break

    if best_probe_angle is not None:
        return _parse_photo_single(rotated_cache[best_probe_angle], filename=filename)

    # Fallback (Tesseract unavailable or photo too soft for quick probe):
    # try full pipeline per angle, stopping as soon as an upright orientation
    # clearly parses items + total so CPU-only servers don't burn 2+ minutes.
    best: dict[str, Any] | None = None
    last_error: Exception | None = None
    for angle in angles:
        candidate_bytes = rotated_cache.get(angle) or (data if angle == 0 else _rotated_bytes(data, angle))
        try:
            res = _parse_photo_single(candidate_bytes, filename=filename)
        except Exception as exc:
            last_error = exc
            continue
        if _orient_score(res) > _orient_score(best):
            best = res
        if res.get("total_source") and len(res.get("items") or []) >= 2:
            break
    if best is not None:
        return best
    if last_error is not None:
        raise last_error
    raise ValueError(
        "Не удалось распознать позиции на фото. Попробуйте снять чек ровнее "
        "или введите данные вручную."
    )


def fmt_money(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")
