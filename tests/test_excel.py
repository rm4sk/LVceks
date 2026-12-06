"""Excel export safety: formulas, control characters, one-item receipts."""
from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import excel  # noqa: E402
from openpyxl import load_workbook  # noqa: E402


def receipt(items):
    return {
        "store": "=1+1",
        "date": "2026-11-05",
        "owner": "me",
        "items": items,
    }


class ExcelTests(unittest.TestCase):
    def test_formula_injection_is_written_as_text(self) -> None:
        data = excel.build_xlsx([
            receipt([
                {"name": "=SUM(A1:A9)", "short": "=SUM(A1:A9)", "weight": 100, "price": 1.0},
            ])
        ])
        wb = load_workbook(io.BytesIO(data))
        sheet = wb["Позиции"]
        self.assertEqual(sheet["E2"].value, "=SUM(A1:A9)")
        self.assertEqual(sheet["E2"].data_type, "s")
        self.assertEqual(wb["Чеки"]["A2"].value, "=1+1")

    def test_control_characters_do_not_break_export(self) -> None:
        name = "Молоко\x01\x02 3,2%"
        data = excel.build_xlsx([
            receipt([{"name": name, "short": name, "weight": 1000, "price": 1.49}])
        ])
        wb = load_workbook(io.BytesIO(data))
        self.assertEqual(wb["Позиции"]["E2"].value, "Молоко 3,2%")

    def test_single_item_receipt_has_no_one_cell_merge(self) -> None:
        data = excel.build_xlsx([
            receipt([{"name": "Хлеб", "short": "Хлеб", "weight": 500, "price": 0.89}])
        ])
        wb = load_workbook(io.BytesIO(data))
        sheet = wb["Позиции"]
        merges = {str(item) for item in sheet.merged_cells.ranges}
        self.assertNotIn("A2", merges)
        self.assertNotIn("B2", merges)
        self.assertNotIn("C2", merges)
        self.assertIn("D3:E3", merges)


if __name__ == "__main__":
    unittest.main()
