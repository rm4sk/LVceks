"""Machine-readable CSV and JSON exporters for LVceks."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from categories import short_aliases

DEFAULT_ME_LABELS = {"ru": "Я", "en": "Me", "lv": "Es"}


def _to_cents(value: Any) -> int:
    try:
        amount = Decimal(str(value).replace(",", "."))
    except Exception:
        return 0
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _money_str(cents: int) -> str:
    return f"{(Decimal(int(cents)) / Decimal(100)).quantize(Decimal('0.01'))}"


def _money_float(cents: int) -> float:
    return float((Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.01")))


def _owner_name(owner_id: str, owners_map: dict[str, str] | None, lang: str) -> str:
    if owners_map and owner_id in owners_map and owners_map[owner_id]:
        return owners_map[owner_id]
    if owner_id == "me":
        return DEFAULT_ME_LABELS.get(lang, "Me")
    return owner_id


def _item_aliases(item: dict[str, Any]) -> dict[str, str]:
    raw = item.get("aliases")
    if isinstance(raw, dict) and {"ru", "en", "lv"}.issubset(raw.keys()):
        return {"ru": str(raw["ru"]), "en": str(raw["en"]), "lv": str(raw["lv"])}
    return short_aliases(str(item.get("name") or ""))


def build_csv(
    receipts: list[dict[str, Any]],
    owners_map: dict[str, str] | None = None,
    lang: str = "en",
) -> bytes:
    """RFC 4180 UTF-8 CSV: one normalized row per receipt item.

    Uses ISO-8601 dates, dot-decimal EUR amounts, integer gram weights, and
    includes both the original receipt item name and its localized/all aliases.
    """
    lang_key = lang if lang in {"ru", "en", "lv"} else "en"
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([
        "receipt_id",
        "store",
        "date",
        "owner_id",
        "owner_name",
        "source",
        "item_index",
        "name",
        "alias",
        "alias_en",
        "alias_lv",
        "alias_ru",
        "weight_g",
        "price_eur",
        "price_cents",
        "receipt_total_eur",
    ])

    for receipt in receipts:
        items = receipt.get("items") or []
        receipt_cents = sum(
            int(it["price_cents"]) if "price_cents" in it else _to_cents(it.get("price", 0))
            for it in items
        )
        owner_id = str(receipt.get("owner") or "me")
        owner_label = _owner_name(owner_id, owners_map, lang_key)
        for idx, item in enumerate(items, start=1):
            cents = int(item["price_cents"]) if "price_cents" in item else _to_cents(item.get("price", 0))
            aliases = _item_aliases(item)
            writer.writerow([
                str(receipt.get("id") or ""),
                str(receipt.get("store") or ""),
                str(receipt.get("date") or ""),
                owner_id,
                owner_label,
                str(receipt.get("source") or "manual"),
                idx,
                str(item.get("name") or ""),
                aliases.get(lang_key, ""),
                aliases["en"],
                aliases["lv"],
                aliases["ru"],
                int(round(float(item.get("weight") or 0))),
                _money_str(cents),
                cents,
                _money_str(receipt_cents),
            ])

    return buf.getvalue().encode("utf-8")


def build_json(
    receipts: list[dict[str, Any]],
    owners: list[dict[str, str]] | None = None,
    owners_map: dict[str, str] | None = None,
    lang: str = "en",
) -> bytes:
    """Machine-readable JSON export with exact integer cents and schema version."""
    lang_key = lang if lang in {"ru", "en", "lv"} else "en"
    exported_receipts = []
    grand_cents = 0

    for receipt in receipts:
        items = receipt.get("items") or []
        owner_id = str(receipt.get("owner") or "me")
        owner_label = _owner_name(owner_id, owners_map, lang_key)

        out_items = []
        r_cents = 0
        r_weight = 0
        for idx, item in enumerate(items, start=1):
            cents = int(item["price_cents"]) if "price_cents" in item else _to_cents(item.get("price", 0))
            weight = int(round(float(item.get("weight") or 0)))
            aliases = _item_aliases(item)
            r_cents += cents
            r_weight += weight
            out_items.append({
                "index": idx,
                "name": str(item.get("name") or ""),
                "alias": aliases.get(lang_key, ""),
                "aliases": aliases,
                "weightGrams": weight,
                "priceCents": cents,
                "priceEur": _money_float(cents),
            })

        grand_cents += r_cents
        exported_receipts.append({
            "id": str(receipt.get("id") or ""),
            "store": str(receipt.get("store") or ""),
            "date": str(receipt.get("date") or ""),
            "owner": owner_id,
            "ownerName": owner_label,
            "source": str(receipt.get("source") or "manual"),
            "createdAt": str(receipt.get("createdAt") or ""),
            "updatedAt": str(receipt.get("updatedAt") or ""),
            "totalWeightGrams": r_weight,
            "totalCents": r_cents,
            "totalEur": _money_float(r_cents),
            "items": out_items,
        })

    out_owners = []
    if owners:
        for entry in owners:
            oid = str(entry.get("id") or "me")
            out_owners.append({
                "id": oid,
                "name": _owner_name(oid, owners_map, lang_key),
            })
    else:
        seen: list[str] = []
        for r in exported_receipts:
            if r["owner"] not in seen:
                seen.append(r["owner"])
        for oid in seen:
            out_owners.append({"id": oid, "name": _owner_name(oid, owners_map, lang_key)})

    payload = {
        "schema": "lvceks/export/v1",
        "exportedAt": datetime.now().replace(microsecond=0).isoformat(),
        "currency": "EUR",
        "language": lang_key,
        "count": len(exported_receipts),
        "totalCents": grand_cents,
        "totalEur": _money_float(grand_cents),
        "owners": out_owners,
        "receipts": exported_receipts,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
