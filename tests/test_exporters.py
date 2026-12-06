"""Tests for CSV and machine-readable JSON exporters and localized Excel."""
from __future__ import annotations

import csv
import io
import json
import sys
import unittest
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import excel  # noqa: E402
import exporters  # noqa: E402


SAMPLE_RECEIPTS = [
    {
        "id": "r_test_1",
        "store": "Rimi",
        "date": "2026-10-14",
        "owner": "me",
        "source": "pdf",
        "createdAt": "2026-10-14T12:30:42",
        "updatedAt": "2026-10-14T12:30:42",
        "items": [
            {"name": "Granulēti ķiploki Rimi Smart 30g", "weight": 30, "price": 0.55},
            {"name": "Baltmaize Rimi Beķera 300g", "weight": 300, "price": 0.31},
        ],
    },
    {
        "id": "r_test_2",
        "store": "Lidl",
        "date": "2026-11-01",
        "owner": "u_alex",
        "source": "photo",
        "createdAt": "2026-11-01T15:00:00",
        "updatedAt": "2026-11-01T15:00:00",
        "items": [
            {"name": "Piens 3,2% 1l", "weight": 1000, "price": 1.29},
        ],
    },
]


class ExporterTests(unittest.TestCase):
    def test_csv_export_is_machine_readable(self) -> None:
        raw = exporters.build_csv(
            SAMPLE_RECEIPTS,
            owners_map={"me": "", "u_alex": "Alex"},
            lang="en",
        )
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["receipt_id"], "r_test_1")
        self.assertEqual(rows[0]["store"], "Rimi")
        self.assertEqual(rows[0]["date"], "2026-10-14")
        self.assertEqual(rows[0]["owner_name"], "Me")
        self.assertEqual(rows[0]["alias_en"], "Garlic")
        self.assertEqual(rows[0]["alias_lv"], "Ķiploki")
        self.assertEqual(rows[0]["alias_ru"], "Чеснок")
        self.assertEqual(rows[0]["weight_g"], "30")
        self.assertEqual(rows[0]["price_eur"], "0.55")
        self.assertEqual(rows[0]["price_cents"], "55")
        self.assertEqual(rows[0]["receipt_total_eur"], "0.86")

        self.assertEqual(rows[2]["owner_id"], "u_alex")
        self.assertEqual(rows[2]["owner_name"], "Alex")
        self.assertEqual(rows[2]["alias"], "Milk")
        self.assertEqual(rows[2]["price_eur"], "1.29")

    def test_json_export_schema_and_exact_cents(self) -> None:
        raw = exporters.build_json(
            SAMPLE_RECEIPTS,
            owners=[{"id": "me", "name": ""}, {"id": "u_alex", "name": "Alex"}],
            owners_map={"me": "", "u_alex": "Alex"},
            lang="lv",
        )
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["schema"], "lvceks/export/v1")
        self.assertEqual(data["currency"], "EUR")
        self.assertEqual(data["language"], "lv")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["totalCents"], 215)
        self.assertEqual(data["totalEur"], 2.15)
        self.assertEqual(data["owners"][0], {"id": "me", "name": "Es"})
        self.assertEqual(data["owners"][1], {"id": "u_alex", "name": "Alex"})

        first_item = data["receipts"][0]["items"][0]
        self.assertEqual(first_item["alias"], "Ķiploki")
        self.assertEqual(first_item["aliases"]["en"], "Garlic")
        self.assertEqual(first_item["priceCents"], 55)
        self.assertEqual(first_item["priceEur"], 0.55)
        self.assertEqual(first_item["weightGrams"], 30)

    def test_excel_respects_lang_and_original_name_mode(self) -> None:
        raw = excel.build_xlsx(
            SAMPLE_RECEIPTS,
            lang="en",
            name_mode="original",
            owners_map={"me": "", "u_alex": "Alex"},
        )
        wb = load_workbook(io.BytesIO(raw))
        self.assertEqual(wb.sheetnames, ["Receipts", "Items"])
        self.assertEqual(wb["Receipts"]["D2"].value, "Granulēti ķiploki Rimi Smart 30g, Baltmaize Rimi Beķera 300g")
        self.assertEqual(wb["Items"]["E2"].value, "Granulēti ķiploki Rimi Smart 30g")
        self.assertEqual(wb["Items"]["C5"].value, "Alex")


if __name__ == "__main__":
    unittest.main()
