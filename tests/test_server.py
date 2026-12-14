"""Storage and HTTP security tests for server.py.

These cover the review's block 1 items 6-8 and the security block: corrupt data
must not be replaced by demo receipts, a failed save must not change memory,
prices are integer cents, duplicate ids are idempotent, and foreign
Host/Origin/Content-Type requests are rejected.
"""
from __future__ import annotations

import http.client
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import server  # noqa: E402


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.saved = (server.DATA_DIR, server.DATA_FILE, server.BACKUP_DIR, server.SEED_FILE, server._DB)
        server.DATA_DIR = self.dir
        server.DATA_FILE = self.dir / "receipts.json"
        server.BACKUP_DIR = self.dir / "backups"
        server.SEED_FILE = self.dir / "seed.json"
        server._DB = {"version": 1, "receipts": []}

    def tearDown(self) -> None:
        (server.DATA_DIR, server.DATA_FILE, server.BACKUP_DIR, server.SEED_FILE, server._DB) = self.saved
        self.tmp.cleanup()

    def test_prices_are_integer_cents_half_up(self) -> None:
        receipt = server.normalize_receipt({
            "store": "Lidl",
            "date": "2026-11-05",
            "items": [
                {"name": "A", "weight": 100, "price": 1.005},
                {"name": "B", "weight": 0, "price": "2,49"},
            ],
        })
        self.assertEqual([item["price_cents"] for item in receipt["items"]], [101, 249])
        self.assertEqual(server.public_receipt(receipt)["total"], 3.50)

    def test_duplicate_client_id_is_idempotent(self) -> None:
        payload = {
            "id": "r_same",
            "store": "Lidl",
            "date": "2026-11-05",
            "items": [{"name": "Milk", "weight": 1000, "price": 1.5}],
        }
        first, created = server.add_receipt(dict(payload))
        second, created_again = server.add_receipt(dict(payload))
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(server._DB["receipts"]), 1)

    def test_failed_save_does_not_change_memory(self) -> None:
        server.add_receipt({
            "id": "r_keep",
            "store": "Lidl",
            "items": [{"name": "A", "price": 1}],
        })
        before = len(server._DB["receipts"])
        original = server.save_db

        def fail(_data):
            raise OSError("disk full")

        server.save_db = fail
        try:
            with self.assertRaises(OSError):
                server.add_receipt({"store": "X", "items": [{"name": "B", "price": 2}]})
        finally:
            server.save_db = original
        self.assertEqual(len(server._DB["receipts"]), before)

    def test_strict_load_rejects_truncated_file(self) -> None:
        server.DATA_FILE.write_text('{"version": 1, "receipts": [', encoding="utf-8")
        before = server.DATA_FILE.read_bytes()
        with self.assertRaises(server.DBError):
            server.load_db()
        self.assertEqual(server.DATA_FILE.read_bytes(), before)

    def test_strict_load_rejects_wrong_top_level_key(self) -> None:
        server.DATA_FILE.write_text(json.dumps({"version": 1, "items": []}), encoding="utf-8")
        with self.assertRaises(server.DBError):
            server.load_db()

    def test_bom_is_accepted(self) -> None:
        server.DATA_FILE.write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"version": 1, "receipts": []}).encode("utf-8")
        )
        self.assertEqual(server.load_db()["receipts"], [])

    def test_seed_is_used_only_when_file_is_missing(self) -> None:
        server.SEED_FILE.write_text(
            json.dumps({"receipts": [{
                "id": "r_seed",
                "store": "Seed",
                "date": "2026-01-01",
                "items": [{"name": "A", "price": 1}],
            }]}),
            encoding="utf-8",
        )
        server.load_db()
        self.assertEqual(len(server._DB["receipts"]), 1)
        # A second start reads the file and must not duplicate the seed.
        server.load_db()
        self.assertEqual(len(server._DB["receipts"]), 1)

    def test_update_conflict(self) -> None:
        server.add_receipt({
            "id": "r_conflict",
            "store": "Lidl",
            "items": [{"name": "A", "price": 1}],
        })
        with self.assertRaises(server.ConflictError):
            server.update_receipt("r_conflict", {
                "store": "Lidl",
                "items": [{"name": "A", "price": 2}],
                "baseUpdatedAt": "2000-01-01T00:00:00",
            })

    def test_old_float_prices_are_migrated_without_losing_timestamps(self) -> None:
        old = {
            "version": 1,
            "receipts": [{
                "id": "r_old",
                "store": "Lidl",
                "date": "2026-01-01",
                "createdAt": "2026-01-01T10:00:00",
                "updatedAt": "2026-01-02T11:30:00",
                "items": [{"name": "Milk", "weight": 1000, "price": 1.5}],
            }],
        }
        server.DATA_FILE.write_text(json.dumps(old), encoding="utf-8")
        server.load_db()
        loaded = server._DB["receipts"][0]
        self.assertEqual(loaded["updatedAt"], "2026-01-02T11:30:00")
        self.assertEqual(loaded["items"][0]["price_cents"], 150)
        on_disk = json.loads(server.DATA_FILE.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["receipts"][0]["items"][0]["price_cents"], 150)
        self.assertTrue(list(server.BACKUP_DIR.glob("receipts-*.json")))

    def test_unpaired_surrogate_is_sanitized(self) -> None:
        receipt = server.normalize_receipt({
            "store": "X\ud800",
            "items": [{"name": "Bad\ud800Name", "price": 1}],
        })
        self.assertNotIn("\ud800", receipt["store"])
        self.assertNotIn("\ud800", receipt["items"][0]["name"])


class HttpSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.saved = (server.DATA_DIR, server.DATA_FILE, server.BACKUP_DIR, server.SEED_FILE, server._DB, server.LAN_IP)
        server.DATA_DIR = self.dir
        server.DATA_FILE = self.dir / "receipts.json"
        server.BACKUP_DIR = self.dir / "backups"
        server.SEED_FILE = self.dir / "seed.json"
        server._DB = {"version": 1, "receipts": []}
        server.LAN_IP = None
        self.receipt, _ = server.add_receipt({
            "id": "r_http1",
            "store": "Lidl",
            "date": "2026-11-05",
            "items": [{"name": "Milk", "price": 1.5}],
        })
        self.server = server.AppServer(("127.0.0.1", 0), server.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        (server.DATA_DIR, server.DATA_FILE, server.BACKUP_DIR, server.SEED_FILE, server._DB, server.LAN_IP) = self.saved
        self.tmp.cleanup()

    @property
    def host(self) -> dict[str, str]:
        return {"Host": f"127.0.0.1:{self.port}"}

    def request(self, method: str, path: str, body: bytes | None = None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data

    def test_foreign_host_is_rejected(self) -> None:
        status, _ = self.request("GET", "/api/health", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)

    def test_foreign_origin_is_rejected(self) -> None:
        status, _ = self.request(
            "POST", "/api/receipts", b"{}",
            headers={**self.host, "Origin": "http://evil.example", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 403)

    def test_text_plain_cannot_add_a_receipt(self) -> None:
        body = b'{"store":"X","items":[{"name":"Y","price":1}]}'
        status, _ = self.request(
            "POST", "/api/receipts", body,
            headers={**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "text/plain"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(len(server._DB["receipts"]), 1)

    def test_same_origin_json_post_works(self) -> None:
        body = json.dumps({
            "id": "r_http2",
            "store": "Lidl",
            "date": "2026-11-05",
            "items": [{"name": "Milk", "price": 1.5}],
        }).encode()
        status, _ = self.request(
            "POST", "/api/receipts", body,
            headers={**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)

    def test_hidden_delete_is_not_executed(self) -> None:
        # Old server kept the connection alive after 404 and parsed the body
        # as a second request, deleting a receipt.
        hidden = (
            f"DELETE /api/receipts/{self.receipt['id']} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n\r\n"
        ).encode()
        payload = (
            f"POST /nope HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
            f"Content-Type: text/plain\r\nContent-Length: {len(hidden)}\r\n\r\n"
        ).encode() + hidden
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(payload)
        while sock.recv(4096):
            pass
        sock.close()
        self.assertEqual(len(server._DB["receipts"]), 1)

    def test_surrogate_post_does_not_break_next_request(self) -> None:
        body = b'{"store":"X","items":[{"name":"bad\\ud800name","price":1}]}'
        status, _ = self.request(
            "POST", "/api/receipts", body,
            headers={**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)
        status, _ = self.request("GET", "/api/health", headers=self.host)
        self.assertEqual(status, 200)

    def test_default_owner_is_single_user_and_crud_works(self) -> None:
        status, raw = self.request("GET", "/api/state", headers=self.host)
        self.assertEqual(status, 200)
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(state["owners"], [{"id": "me", "name": ""}])

        hdrs = {**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        status, raw = self.request("POST", "/api/owners", json.dumps({"name": "Alex"}).encode(), headers=hdrs)
        self.assertEqual(status, 201)
        created = json.loads(raw.decode("utf-8"))
        alex_id = created["owner"]["id"]
        self.assertEqual(len(created["owners"]), 2)

        # Assign a receipt to Alex, then delete Alex and verify receipt moves to 'me'.
        receipt_body = json.dumps({
            "id": "r_alex",
            "store": "Rimi",
            "date": "2026-10-14",
            "owner": alex_id,
            "items": [{"name": "Piens", "weight": 1000, "price": 1.2}],
        }).encode()
        status, _ = self.request("POST", "/api/receipts", receipt_body, headers=hdrs)
        self.assertEqual(status, 201)

        status, raw = self.request("PUT", f"/api/owners/{alex_id}", json.dumps({"name": "Alexander"}).encode(), headers=hdrs)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["owner"]["name"], "Alexander")

        # Cannot delete default user 'me'.
        status, _ = self.request("DELETE", "/api/owners/me", headers=hdrs)
        self.assertEqual(status, 400)

        status, raw = self.request("DELETE", f"/api/owners/{alex_id}", headers=hdrs)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw.decode("utf-8"))["owners"]), 1)

        status, raw = self.request("GET", "/api/state", headers=self.host)
        reloaded = json.loads(raw.decode("utf-8"))
        moved = next(r for r in reloaded["receipts"] if r["id"] == "r_alex")
        self.assertEqual(moved["owner"], "me")

    def test_csv_and_json_export_endpoints(self) -> None:
        hdrs = {**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        status, csv_raw = self.request("POST", "/api/export/csv", b'{"lang":"en"}', headers=hdrs)
        self.assertEqual(status, 200)
        csv_text = csv_raw.decode("utf-8")
        self.assertIn("receipt_id,store,date", csv_text)
        self.assertIn("Milk", csv_text)

        status, json_raw = self.request("POST", "/api/export/json", b'{"lang":"lv"}', headers=hdrs)
        self.assertEqual(status, 200)
        payload = json.loads(json_raw.decode("utf-8"))
        self.assertEqual(payload["schema"], "lvceks/export/v1")
        self.assertEqual(payload["count"], 1)

    def test_browser_ocr_text_parse_and_pdf_images_endpoints(self) -> None:
        hdrs = {**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        rimi_text = (
            "SIA RIMI LATVIA\n"
            "Baltmaize 300g\n"
            "1 gab X 0,31 EUR 0,31 C\n"
            "LAIKS 2026-10-14 12:30:42\n"
            "KOPĀ: 0,31 EUR\n"
        )
        status, raw = self.request(
            "POST",
            "/api/parse/text",
            json.dumps({"text": rimi_text, "filename": "rimi.pdf", "source": "pdf"}).encode(),
            headers=hdrs,
        )
        self.assertEqual(status, 200)
        parsed = json.loads(raw.decode("utf-8"))
        self.assertEqual(parsed["store"], "Rimi")
        self.assertEqual(parsed["engine"], "browser-tesseract")
        self.assertEqual(parsed["total"], 0.31)

        # Rimi image-only PDF returns page PNGs for client-side browser OCR.
        rimi_pdf = (ROOT / "tests" / "fixtures" / "rimi_sample.pdf").read_bytes()
        pdf_hdrs = {**self.host, "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/pdf"}
        status, raw = self.request("POST", "/api/import/pdf-images", rimi_pdf, headers=pdf_hdrs)
        self.assertEqual(status, 200)
        img_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(img_resp["mode"], "images")
        self.assertEqual(len(img_resp["images"]), 1)
        self.assertTrue(img_resp["images"][0].startswith("data:image/png;base64,"))

        # Maxima text-layer PDF parses immediately without OCR.
        maxima_pdf = (ROOT / "tests" / "fixtures" / "maxima_769.pdf").read_bytes()
        status, raw = self.request("POST", "/api/import/pdf-images", maxima_pdf, headers=pdf_hdrs)
        self.assertEqual(status, 200)
        max_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(max_resp["mode"], "parsed")
        self.assertEqual(max_resp["result"]["total"], 7.69)

    def test_tessdata_endpoint_and_traversal_block(self) -> None:
        status, raw = self.request("GET", "/tessdata/lav.traineddata", headers=self.host)
        self.assertEqual(status, 200)
        self.assertGreater(len(raw), 100000)
        status, _ = self.request("GET", "/tessdata/../server.py", headers=self.host)
        self.assertEqual(status, 403)

    def test_background_import_queue_auto_saves_and_clears_warnings_on_edit(self) -> None:
        maxima_pdf = (ROOT / "tests" / "fixtures" / "maxima_769.pdf").read_bytes()
        hdrs = {
            **self.host,
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/pdf",
            "X-File-Name": "maxima_769.pdf",
            "X-Owner-Id": "me",
        }
        status, raw = self.request("POST", "/api/import/queue", maxima_pdf, headers=hdrs)
        self.assertEqual(status, 202)
        job = json.loads(raw.decode("utf-8"))["job"]
        self.assertIn(job["status"], {"queued", "processing", "done"})

        # Wait briefly for the background worker to finish and auto-save.
        server._IMPORT_QUEUE.join()

        status, raw = self.request("GET", "/api/state", headers=self.host)
        self.assertEqual(status, 200)
        state = json.loads(raw.decode("utf-8"))
        done_job = next(j for j in state["jobs"] if j["id"] == job["id"])
        self.assertEqual(done_job["status"], "done")
        self.assertIsNotNone(done_job["receiptId"])
        saved = next(r for r in state["receipts"] if r["id"] == done_job["receiptId"])
        self.assertEqual(saved["store"], "Maxima")
        self.assertEqual(saved["total"], 7.69)

        # Warnings saved on a receipt clear automatically once edited & saved.
        json_hdrs = {
            **self.host,
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }
        status, raw = self.request(
            "POST",
            "/api/receipts",
            json.dumps({
                "id": "r_warn",
                "store": "Lidl",
                "date": "2026-12-14",
                "items": [{"name": "Banāni", "weight": 1340, "price": 1.73}],
                "warnings": ["Сумма позиций отличается на 0,40 €"],
            }).encode(),
            headers=json_hdrs,
        )
        self.assertEqual(status, 201)
        self.assertEqual(len(json.loads(raw.decode("utf-8"))["receipt"]["warnings"]), 1)

        status, raw = self.request(
            "PUT",
            "/api/receipts/r_warn",
            json.dumps({
                "store": "Lidl",
                "date": "2026-12-14",
                "items": [{"name": "Banāni", "weight": 1340, "price": 1.33}],
            }).encode(),
            headers=json_hdrs,
        )
        self.assertEqual(status, 200)
        self.assertNotIn("warnings", json.loads(raw.decode("utf-8"))["receipt"])


if __name__ == "__main__":
    unittest.main()
