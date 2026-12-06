"""Importer behaviour: retryable errors, mismatch handling, stable ids."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))

import importer  # noqa: E402


class QualityTests(unittest.TestCase):
    def test_large_mismatch_is_reported(self) -> None:
        note = importer.quality_problem({"items": [{"price": 19173.88}], "total": 7.46, "mismatch": 19166.42})
        self.assertIsNotNone(note)
        self.assertIn("итог", note)

    def test_small_rounding_is_ok(self) -> None:
        self.assertIsNone(importer.quality_problem({"items": [{"price": 7.45}], "total": 7.46, "mismatch": -0.01}))

    def test_stable_receipt_id(self) -> None:
        digest = "a" * 64
        first = importer.receipt_id(digest)
        self.assertEqual(first, importer.receipt_id(digest))
        self.assertTrue(first.startswith("r_"))
        self.assertEqual(len(first), 34)


class PostTests(unittest.TestCase):
    def test_receipt_id_and_owner_are_sent(self) -> None:
        captured = {}

        def fake_post(path, data, content_type, timeout, headers=None):
            captured.update(json.loads(data.decode("utf-8")))
            return json.dumps({"receipt": {"store": "Lidl", "date": "2026-11-05", "items": [1], "total": 1}}).encode()

        original = importer._post
        importer._post = fake_post
        try:
            receipt = importer.post_receipt(
                {"store": "Lidl", "date": "2026-11-05", "items": [{"name": "A", "price": 1}]},
                owner="u_partner",
                digest="b" * 64,
            )
        finally:
            importer._post = original
        self.assertEqual(captured["owner"], "u_partner")
        self.assertEqual(captured["id"], importer.receipt_id("b" * 64))
        self.assertEqual(receipt["store"], "Lidl")

    def test_read_error_is_temporary(self) -> None:
        from unittest import mock

        with mock.patch.object(Path, "read_bytes", side_effect=OSError("SMB down")):
            with self.assertRaises(importer.AppUnavailable):
                importer.local_ocr(Path("receipt.pdf"), "me", "d" * 64)

    def test_http_500_is_temporary_and_400_is_permanent(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                code = 500 if self.path == "/tmp" else 400
                body = b'{"error":"nope"}'
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        original = importer.API
        importer.API = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with self.assertRaises(importer.AppUnavailable):
                importer._post("/tmp", b"{}", "application/json", 5)
            with self.assertRaises(importer.ImportFailed):
                importer._post("/bad", b"{}", "application/json", 5)
        finally:
            importer.API = original
            server.shutdown()
            server.server_close()


class SidecarTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.saved = (importer.INBOX, importer.DONE_DIR, importer.FAIL_DIR, importer.RAW_DIR, importer.STATE_FILE)
        importer.INBOX = base / "inbox"
        importer.DONE_DIR = importer.INBOX / "Обработано"
        importer.FAIL_DIR = importer.INBOX / "Ошибки"
        importer.RAW_DIR = importer.INBOX / "_raw"
        importer.STATE_FILE = base / "state.json"
        for folder in (importer.INBOX, importer.RAW_DIR):
            folder.mkdir(parents=True, exist_ok=True)
        self.base = base

    def tearDown(self) -> None:
        (importer.INBOX, importer.DONE_DIR, importer.FAIL_DIR, importer.RAW_DIR, importer.STATE_FILE) = self.saved
        self.tmp.cleanup()

    def test_sidecar_for_another_content_is_ignored(self) -> None:
        source = importer.INBOX / "receipt.jpg"
        source.write_bytes(b"new file")
        sidecar = importer.sidecar_for(source)
        sidecar.write_text(
            json.dumps({"file": "receipt.jpg", "sha256": "f" * 64, "items": [{"name": "Old", "price": 9}]}),
            encoding="utf-8",
        )
        state = {"version": 1, "hashes": {}}
        handled = importer.handle_sidecar(source, "0" * 64, state, "me")
        self.assertFalse(handled)
        self.assertFalse(sidecar.exists())
        self.assertTrue(sidecar.with_name(sidecar.name + ".stale").exists())

    def test_failed_hash_is_retried_but_successful_hash_is_skipped(self) -> None:
        from unittest import mock

        source = importer.INBOX / "receipt.pdf"
        source.write_bytes(b"data")
        old = 1_600_000_000
        Path(source).touch()
        os.utime(source, (old, old))
        digest = "c" * 64

        state = {"version": 1, "hashes": {digest: {"status": "error", "file": source.name}}}
        importer._pending.clear()
        with mock.patch.object(importer, "app_ready", return_value=True), \
                mock.patch.object(importer, "file_hash", return_value=digest), \
                mock.patch.object(importer, "handle_file") as handle:
            importer.scan(state)
            importer.scan(state)
            handle.assert_called_once()

        # An "ok" hash is moved to Обработано without parsing again.
        source.write_bytes(b"data2")
        os.utime(source, (old, old))
        state = {"version": 1, "hashes": {digest: {"status": "ok", "file": source.name}}}
        importer._pending.clear()
        with mock.patch.object(importer, "app_ready", return_value=True), \
                mock.patch.object(importer, "file_hash", return_value=digest), \
                mock.patch.object(importer, "handle_file") as handle:
            importer.scan(state)
            importer.scan(state)
            handle.assert_not_called()
        self.assertFalse(source.exists())
        self.assertTrue((importer.DONE_DIR / source.name).exists())

    def test_owner_folders(self) -> None:
        partner_dir = importer.INBOX / "Partner"
        partner_dir.mkdir()
        saved = dict(importer.OWNER_FOLDERS)
        importer.OWNER_FOLDERS.clear()
        importer.OWNER_FOLDERS["partner"] = "u_partner"
        try:
            self.assertEqual(importer.owner_for(importer.INBOX / "a.pdf"), "me")
            self.assertEqual(importer.owner_for(partner_dir / "a.pdf"), "u_partner")
        finally:
            importer.OWNER_FOLDERS.clear()
            importer.OWNER_FOLDERS.update(saved)


if __name__ == "__main__":
    unittest.main()
