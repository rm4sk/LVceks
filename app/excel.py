"""Excel (.xlsx) export with EN / LV / RU localization and display options.

The workbook contains two sheets:
  * Receipts summary - one row per receipt (store, date, owner, goods, total);
  * Items detail     - every item, with store/date/owner merged per receipt.

The file is plain OOXML, so it opens both in Excel and in Google Sheets.
"""
from __future__ import annotations

import io
import math
from datetime import date
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from categories import short_alias

GREEN = "356854"
GREEN_DARK = "2B5443"
LIGHT_GREEN = "EEF4F0"
BORDER = "D9DEE2"
TEXT = "202124"
MUTED = "5F6368"

THIN = Side(style="thin", color=BORDER)
MEDIUM = Side(style="medium", color="B7C2BC")
HEADER_SIDE = Side(style="thin", color="4C7A68")
ALL_THIN = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Calibri", size=11, color=TEXT)
BOLD_FONT = Font(name="Calibri", size=11, bold=True, color=TEXT)
MUTED_FONT = Font(name="Calibri", size=10, color=MUTED)
HEADER_FILL = PatternFill("solid", fgColor=GREEN)
TOTAL_FILL = PatternFill("solid", fgColor=LIGHT_GREEN)

LEFT = Alignment(horizontal="left", vertical="center", wrap_text=False, indent=1)
LEFT_WRAP = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=False)
RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=False)
HEADER_LEFT = Alignment(horizontal="left", vertical="center", indent=1)
HEADER_RIGHT = Alignment(horizontal="right", vertical="center", indent=1)
HEADER_CENTER = Alignment(horizontal="center", vertical="center")

I18N: dict[str, dict[str, Any]] = {
    "ru": {
        "title": "LVceks",
        "sheet_summary": "Чеки",
        "sheet_items": "Позиции",
        "summary_headers": ["Магазин", "Дата", "Кто", "Товар", "Цена"],
        "items_headers": ["Магазин", "Дата", "Кто", "№", "Товар", "Вес (г)", "Цена"],
        "total": "Итого",
        "receipt_total": "Итого по чеку",
        "default_me": "Я",
    },
    "en": {
        "title": "LVceks",
        "sheet_summary": "Receipts",
        "sheet_items": "Items",
        "summary_headers": ["Store", "Date", "User", "Items", "Price"],
        "items_headers": ["Store", "Date", "User", "#", "Item", "Weight (g)", "Price"],
        "total": "Total",
        "receipt_total": "Receipt total",
        "default_me": "Me",
    },
    "lv": {
        "title": "LVceks",
        "sheet_summary": "Čeki",
        "sheet_items": "Pozīcijas",
        "summary_headers": ["Veikals", "Datums", "Kas", "Preces", "Cena"],
        "items_headers": ["Veikals", "Datums", "Kas", "Nr.", "Prece", "Svars (g)", "Cena"],
        "total": "Kopā",
        "receipt_total": "Čeka summa",
        "default_me": "Es",
    },
}


def _lang_strings(lang: str) -> dict[str, Any]:
    key = str(lang or "ru").lower()
    return I18N.get(key, I18N["ru"])


def _safe_text(value: Any) -> str:
    """Text that is safe for OOXML and cannot become an Excel formula."""
    text = str(value if value is not None else "")
    text = text.encode("utf-8", "replace").decode("utf-8")
    text = "".join(ch for ch in text if ch >= " " or ch in "\t\n\r")
    return text


def _write_text(cell, value: Any) -> None:
    text = _safe_text(value)
    cell.value = text
    # openpyxl infers data_type "f" for values starting with "="; force a
    # literal string so receipt data can never be evaluated by Excel.
    if text.startswith(("=", "+", "-", "@")):
        cell.data_type = "s"


def _as_date(value: str) -> date | str:
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return _safe_text(value)


def _money(value: float) -> float:
    return round(float(value), 2)


def _weight(value: float) -> int:
    return int(round(float(value)))


def _owner_label(
    receipt: dict[str, Any],
    owners_map: dict[str, str] | None,
    strings: dict[str, Any],
) -> str:
    owner_id = str(receipt.get("owner") or "me")
    if owners_map and owner_id in owners_map and owners_map[owner_id]:
        return owners_map[owner_id]
    if owner_id == "me":
        return strings["default_me"]
    return owner_id


def _item_display(item: dict[str, Any], lang: str, name_mode: str) -> str:
    if name_mode == "original":
        return _safe_text(item.get("name") or "")
    aliases = item.get("aliases")
    if isinstance(aliases, dict) and aliases.get(lang):
        return _safe_text(aliases[lang])
    if lang == "ru" and item.get("short"):
        return _safe_text(item["short"])
    return _safe_text(short_alias(str(item.get("name") or ""), lang) or item.get("name") or "")


def _row_height(text: str, chars_per_line: int = 82, base: int = 22) -> int:
    lines = max(1, math.ceil(len(text) / chars_per_line))
    return max(base, 15 * lines + 6)


def _style_header(ws, row: int, columns: int, aligns=None, height: int = 30) -> None:
    ws.row_dimensions[row].height = height
    for col in range(1, columns + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = aligns[col - 1] if aligns else HEADER_CENTER
        cell.border = Border(
            left=HEADER_SIDE if col > 1 else Side(style="thin", color=GREEN),
            right=HEADER_SIDE if col < columns else Side(style="thin", color=GREEN),
            top=Side(style="thin", color=GREEN),
            bottom=Side(style="thin", color=GREEN_DARK),
        )


def _page_setup(ws) -> None:
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = 0.35
    ws.page_margins.right = 0.35
    ws.page_margins.top = 0.45
    ws.page_margins.bottom = 0.45


def _summary_sheet(
    wb: Workbook,
    receipts: list[dict[str, Any]],
    lang: str,
    name_mode: str,
    owners_map: dict[str, str] | None,
) -> None:
    strings = _lang_strings(lang)
    ws = wb.active
    ws.title = strings["sheet_summary"]
    _page_setup(ws)

    headers = strings["summary_headers"]
    for idx, title in enumerate(headers, start=1):
        ws.cell(row=1, column=idx, value=title)
    _style_header(
        ws,
        1,
        len(headers),
        [HEADER_LEFT, HEADER_LEFT, HEADER_CENTER, HEADER_LEFT, HEADER_RIGHT],
    )
    ws.freeze_panes = "A2"

    widths = {"A": 15, "B": 13, "C": 12, "D": 82, "E": 12}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    row = 2
    total_price = 0.0
    sep = ", " if name_mode == "original" else " "
    for receipt in receipts:
        items = receipt.get("items", [])
        goods = sep.join(_item_display(it, lang, name_mode) for it in items)
        price = round(sum(_money(it["price"]) for it in items), 2)
        total_price = round(total_price + price, 2)

        _write_text(ws.cell(row=row, column=1), receipt.get("store", ""))
        ws.cell(row=row, column=2, value=_as_date(receipt.get("date", ""))).number_format = "DD.MM.YYYY"
        _write_text(ws.cell(row=row, column=3), _owner_label(receipt, owners_map, strings))
        _write_text(ws.cell(row=row, column=4), goods)
        ws.cell(row=row, column=5, value=price).number_format = "0.00"

        ws.row_dimensions[row].height = _row_height(goods)
        for col in range(1, 6):
            cell = ws.cell(row=row, column=col)
            cell.font = BODY_FONT
            cell.border = ALL_THIN
            if col == 4:
                cell.alignment = LEFT_WRAP
            elif col == 5:
                cell.alignment = RIGHT
            elif col in (2, 3):
                cell.alignment = CENTER
            else:
                cell.alignment = LEFT
        row += 1

    # totals
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
    ws.cell(row=row, column=1, value=strings["total"])
    ws.cell(row=row, column=5, value=round(total_price, 2)).number_format = "0.00"
    ws.row_dimensions[row].height = 24
    total_aligns = [RIGHT, LEFT, LEFT, LEFT, RIGHT]
    for col in range(1, 6):
        cell = ws.cell(row=row, column=col)
        cell.font = BOLD_FONT
        cell.fill = TOTAL_FILL
        cell.border = Border(
            left=THIN,
            right=THIN,
            top=MEDIUM,
            bottom=Side(style="medium", color=BORDER),
        )
        cell.alignment = total_aligns[col - 1]

    if receipts:
        ws.auto_filter.ref = f"A1:E{max(2, row - 1)}"


def _items_sheet(
    wb: Workbook,
    receipts: list[dict[str, Any]],
    lang: str,
    name_mode: str,
    owners_map: dict[str, str] | None,
) -> None:
    strings = _lang_strings(lang)
    ws = wb.create_sheet(strings["sheet_items"])
    _page_setup(ws)

    headers = strings["items_headers"]
    for idx, title in enumerate(headers, start=1):
        ws.cell(row=1, column=idx, value=title)
    _style_header(
        ws,
        1,
        len(headers),
        [HEADER_LEFT, HEADER_LEFT, HEADER_CENTER, HEADER_CENTER, HEADER_LEFT, HEADER_RIGHT, HEADER_RIGHT],
    )
    ws.freeze_panes = "A2"

    widths = {"A": 15, "B": 13, "C": 12, "D": 5, "E": 68, "F": 12, "G": 12}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    row = 2
    for receipt in receipts:
        items = receipt.get("items", [])
        if not items:
            continue
        first = row
        last = row + len(items) - 1

        # A single-item receipt must not produce <mergeCell ref="A2"/>: some
        # Excel versions complain about a one-cell merge.
        if last > first:
            ws.merge_cells(start_row=first, start_column=1, end_row=last, end_column=1)
            ws.merge_cells(start_row=first, start_column=2, end_row=last, end_column=2)
            ws.merge_cells(start_row=first, start_column=3, end_row=last, end_column=3)
        store_cell = ws.cell(row=first, column=1)
        _write_text(store_cell, receipt.get("store", ""))
        date_cell = ws.cell(row=first, column=2, value=_as_date(receipt.get("date", "")))
        owner_cell = ws.cell(row=first, column=3)
        _write_text(owner_cell, _owner_label(receipt, owners_map, strings))
        date_cell.number_format = "DD.MM.YYYY"
        store_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False, indent=1)
        date_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)
        owner_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)
        store_cell.font = BODY_FONT
        date_cell.font = BODY_FONT
        owner_cell.font = BODY_FONT

        for idx, item in enumerate(items, start=1):
            name = _item_display(item, lang, name_mode)
            ws.cell(row=row, column=4, value=idx)
            _write_text(ws.cell(row=row, column=5), name)
            ws.cell(row=row, column=6, value=_weight(item["weight"])).number_format = "#,##0"
            ws.cell(row=row, column=7, value=_money(item["price"])).number_format = "0.00"
            ws.row_dimensions[row].height = _row_height(name, chars_per_line=70)
            for col in range(1, 8):
                cell = ws.cell(row=row, column=col)
                cell.font = BODY_FONT
                cell.border = ALL_THIN
                if col == 5:
                    cell.alignment = LEFT_WRAP
                elif col in (6, 7):
                    cell.alignment = RIGHT
                elif col == 4:
                    cell.alignment = CENTER
                else:
                    cell.alignment = LEFT
            row += 1

        # receipt subtotal
        subtotal_weight = sum(_weight(it["weight"]) for it in items)
        subtotal_price = round(sum(_money(it["price"]) for it in items), 2)
        ws.merge_cells(start_row=row, start_column=4, end_row=row, end_column=5)
        ws.cell(row=row, column=4, value=strings["receipt_total"])
        ws.cell(row=row, column=6, value=subtotal_weight).number_format = "#,##0"
        ws.cell(row=row, column=7, value=subtotal_price).number_format = "0.00"
        ws.row_dimensions[row].height = 22
        for col in range(1, 8):
            cell = ws.cell(row=row, column=col)
            cell.font = BOLD_FONT
            cell.fill = TOTAL_FILL
            cell.border = Border(
                left=THIN,
                right=THIN,
                top=MEDIUM,
                bottom=Side(style="thin", color=BORDER),
            )
            if col in (4, 5):
                cell.alignment = Alignment(horizontal="right", vertical="center", indent=1)
            elif col in (6, 7):
                cell.alignment = RIGHT
            else:
                cell.alignment = LEFT
        row += 1


def build_xlsx(
    receipts: list[dict[str, Any]],
    lang: str = "ru",
    name_mode: str = "alias",
    owners_map: dict[str, str] | None = None,
) -> bytes:
    lang_key = str(lang or "ru").lower()
    if lang_key not in I18N:
        lang_key = "ru"
    mode = "original" if name_mode == "original" else "alias"

    wb = Workbook()
    wb.properties.title = "LVceks"
    wb.properties.creator = "LVceks"
    _summary_sheet(wb, receipts, lang_key, mode, owners_map)
    _items_sheet(wb, receipts, lang_key, mode, owners_map)
    wb.active = 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
