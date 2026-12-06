# LVceks

Lightweight, self-hosted web app for tracking grocery receipts from Latvian supermarkets (**Maxima**, **Rimi**, and **Lidl**). Sheet-like UI, local JSON storage with daily backups, client-side browser OCR, multilingual interface (**EN / LV / RU**), and clean exports (**Excel, CSV, machine-readable JSON**).

## Features

- **Maxima, Rimi & Lidl receipt parsing**
  - **Maxima PDF** — reads the PDF text layer directly, extracts items, weights, discounts (`Atlaide`), dates, and totals.
  - **Rimi PDF & photos** — handles Rimi's image-only e-receipt PDFs (narrow raster bitmaps wrapped in PDF without a text layer) as well as paper receipt photos, parsing `qty unit X price EUR` lines and `Atl. ... Gala cena ...` discounts.
  - **Lidl photos** — parses paper receipts with Latvian OCR repair, discount matching (`Lidl Plus atlaide`), and total verification against `Kopā apmaksai` / VAT table.
- **Browser OCR (runs on your own device)**
  - By default, photo and scanned-PDF OCR runs directly in your browser via **Tesseract.js (WebAssembly + Web Worker)** using the CPU of the computer/phone opening the page — keeping a low-power home server (e.g. Raspberry Pi / N100 miniPC) completely idle.
  - Latvian (`lav`) and English (`eng`) traineddata models are served directly from `/tessdata/`.
  - Switchable anytime in **Settings** between **Browser (this device)** and **Server** OCR (EasyOCR / local Tesseract).
- **Aliases vs. Original names toggle**
  - Toggle in **Settings** (or right in the table toolbar) between compact category aliases (`Milk` / `Piens` / `Молоко`) and the exact original receipt lines (`Skābais krējums 20% 400g`).
- **Multilingual UI & aliases (`EN / LV / RU`)**
  - Full English, Latvian, and Russian interface, localized category aliases, and localized Excel exports.
- **Exports: Excel, CSV, Machine-Readable JSON, and Google Sheets**
  - **Excel (`.xlsx`)** — two styled sheets (receipts summary + itemized breakdown), formula-injection safe.
  - **CSV (`.csv`)** — RFC 4180 UTF-8 flat table with ISO-8601 dates, dot-decimal EUR amounts, integer gram weights, original names, and EN/LV/RU aliases.
  - **JSON (`.json`)** — versioned machine-readable schema (`lvceks/export/v1`) with exact integer `priceCents` and decimal `priceEur`.
  - **Copy for Sheets** — one-click TSV copy to paste straight into Google Sheets or Excel.
- **Single user by default, multi-user on demand**
  - Starts cleanly with a single default user (**Me** / **Es** / **Я**).
  - Add, rename, or remove additional users anytime in **Settings → Users** to separate receipts and per-user totals.
- **Safe local storage**
  - Atomic JSON writes to `app/data/receipts.json`, integer-cent pricing, automatic daily backups (`app/data/backups/`, 30-day retention), and strict host/origin CSRF checks.

## Quick Start

Requires **Python 3.10+**.

```bash
pip install -r requirements.txt
python app/server.py
```

On Windows you can also double-click `start.bat`. The app opens at `http://127.0.0.1:8765`.

### LAN / Home Server Access

To access LVceks from other devices on your local network (e.g. phone or desktop while running on a miniPC):

```bash
python app/server.py --host 0.0.0.0 --port 8765 --no-browser
```

- Keep **OCR Mode → Browser (this device)** enabled in Settings so your desktop/phone browser performs OCR locally without loading the server CPU.
- If you access the server via a custom hostname or reverse proxy, add it to `LVCEKS_ALLOWED_HOSTS` (comma-separated).
- A sample systemd unit is provided in `deploy/shopping.service`.

### Optional Dependencies

- **Core** (`requirements.txt`): `openpyxl`, `PyMuPDF`, `Pillow`, `numpy`.
- **Server-side OCR** (optional if you use Browser OCR): `easyocr` (with PyTorch) and/or system `tesseract` CLI (the `lav` and `eng` models are already included in `app/tessdata/`).

## Data & Backups

- Receipts and users are stored locally in `app/data/receipts.json` (git-ignored).
- On first start, two sample receipts from `app/seed.json` are loaded so you can explore the UI immediately; delete them anytime.
- Daily backups are written automatically to `app/data/backups/receipts-YYYY-MM-DD.json` (kept for 30 days).
- You can point storage to another directory with `LVCEKS_DATA_DIR`.

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## Project Structure

```text
app/
  server.py          HTTP server, REST API, dynamic users, atomic storage & backups
  parser.py          Maxima PDF, Rimi image-PDF/photo, Lidl photo, and browser-OCR text parser
  categories.py      EN / LV / RU product alias dictionary
  excel.py           Localized, formula-safe .xlsx exporter
  exporters.py       RFC 4180 CSV & machine-readable JSON exporters
  seed.json          Sample receipts for first launch
  tessdata/          Latvian & English Tesseract models (served to browser & CLI)
  static/            Zero-build frontend (index.html, styles.css, i18n.js, ocr.js, app.js)
deploy/
  importer.py        Optional watched-folder auto-importer
  shopping.service   Example systemd service unit
tests/               Unit & integration tests with anonymized fixtures
```

## License

[MIT](LICENSE)
