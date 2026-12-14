"""Tiny local web server for LVceks (Latvian grocery receipt tracker).

Run:  python app/server.py
Then open http://127.0.0.1:8765 (the browser is opened automatically).

No framework is used on purpose: the app is a lightweight local/LAN tool with
a small, auditable set of endpoints.

Storage rules:
  * the in-memory database is replaced only after the new state is safely on
    disk, so a failed save never leaks into the next request;
  * a corrupt/truncated data file stops the server instead of silently
    replacing it with demo receipts;
  * prices are stored as integer cents;
  * one daily backup is kept, 30 days of history.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib import request as urlrequest
from urllib.parse import parse_qs, unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TESSDATA_DIR = BASE_DIR / "tessdata"
# LVCEKS_DATA_DIR / SHOPPING_DATA_DIR lets tests and a staging run use their own copy.
DATA_DIR = Path(
    os.environ.get("LVCEKS_DATA_DIR")
    or os.environ.get("SHOPPING_DATA_DIR")
    or (BASE_DIR / "data")
)
DATA_FILE = DATA_DIR / "receipts.json"
BACKUP_DIR = DATA_DIR / "backups"
SEED_FILE = BASE_DIR / "seed.json"

APP_VERSION = "2.1"
MAX_BODY = 40 * 1024 * 1024  # 40 MB
BACKUP_KEEP_DAYS = 30
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
LOCK = threading.RLock()
DEFAULT_OWNERS: list[dict[str, str]] = [{"id": "me", "name": ""}]
_DB: dict[str, Any] = {"version": 1, "owners": [dict(o) for o in DEFAULT_OWNERS], "receipts": []}
LAN_IP: str | None = None

sys.path.insert(0, str(BASE_DIR))
import excel  # noqa: E402
import exporters  # noqa: E402
import parser  # noqa: E402
from categories import short_aliases, short_ru  # noqa: E402


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _today() -> str:
    return date.today().isoformat()


def _money(cents: int) -> float:
    """Cents -> JSON price (two decimals, no binary rounding surprises)."""
    return float((Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.01")))


def to_cents(value: Any) -> int:
    """Money -> integer cents, half-up (0.005 rounds away from zero)."""
    try:
        amount = Decimal(str(value).replace(",", "."))
    except Exception:
        return 0
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def sanitize_text(value: Any, limit: int | None = None) -> str:
    """Remove lone surrogates and control characters that break JSON/XML.

    A single POST with an unpaired surrogate used to poison every later API
    response until the server was restarted.
    """
    text = str(value if value is not None else "")
    text = text.encode("utf-8", "replace").decode("utf-8")
    text = "".join(ch for ch in text if ch >= " " or ch in "\t\n\r")
    text = text.replace("\t", " ").replace("\n", " ").replace("\r", " ")
    if limit is not None:
        text = text[:limit]
    return text


def _valid_id(value: Any) -> str | None:
    text = str(value or "")
    return text if ID_RE.fullmatch(text) else None


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------

class DBError(RuntimeError):
    """The data file exists but cannot be trusted."""


class ConflictError(RuntimeError):
    """The receipt changed on another device."""


class ForbiddenError(RuntimeError):
    """Request came from an unexpected host/origin."""


def _normalize_item(item: dict[str, Any]) -> dict[str, Any] | None:
    name = parser.clean_spaces(sanitize_text(item.get("name", "")))[:300]
    if not name:
        return None
    try:
        weight = max(0, min(10_000_000, parser.to_int(item.get("weight", 0))))
    except Exception:
        weight = 0
    if "price_cents" in item:
        try:
            cents = int(item.get("price_cents") or 0)
        except Exception:
            cents = 0
    else:
        cents = to_cents(item.get("price", 0))
    cents = max(0, min(100_000_000, cents))  # at most 1 000 000 €
    return {
        "name": name,
        "short": short_ru(name),
        "weight": weight,
        "price_cents": cents,
    }


def normalize_receipt(
    payload: dict[str, Any],
    receipt_id: str | None = None,
    preserve_timestamps: bool = False,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Некорректный чек")
    store = parser.clean_spaces(sanitize_text(payload.get("store", ""), 60)) or "Другое"
    raw_date = sanitize_text(payload.get("date", ""), 10)
    try:
        iso_date = date.fromisoformat(raw_date).isoformat()
    except ValueError:
        iso_date = _today()

    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("В чеке должна быть хотя бы одна позиция")
    if len(raw_items) > 500:
        raise ValueError("Слишком много позиций в одном чеке")

    items = []
    for raw in raw_items:
        if isinstance(raw, dict):
            item = _normalize_item(raw)
            if item:
                items.append(item)
    if not items:
        raise ValueError("Не удалось прочитать ни одной позиции")

    source = str(payload.get("source", "manual"))
    if source not in {"manual", "pdf", "photo"}:
        source = "manual"

    owner_raw = str(payload.get("owner") or "me").strip()
    owner = owner_raw if _valid_id(owner_raw) else "me"

    now = _now()
    created = sanitize_text(payload.get("createdAt") or now, 40)
    try:
        datetime.fromisoformat(created)
    except ValueError:
        created = now
    updated = now
    if preserve_timestamps:
        candidate = sanitize_text(payload.get("updatedAt") or "", 40)
        try:
            datetime.fromisoformat(candidate)
            updated = candidate
        except ValueError:
            pass

    if receipt_id is None:
        payload_id = payload.get("id")
        if payload_id is not None:
            receipt_id = _valid_id(payload_id)
            if not receipt_id:
                raise ValueError("Некорректный id чека")
        else:
            receipt_id = f"r_{uuid.uuid4().hex[:12]}"

    raw_warnings = payload.get("warnings")
    warnings_list: list[str] = []
    if isinstance(raw_warnings, list):
        for w in raw_warnings[:5]:
            clean_w = parser.clean_spaces(sanitize_text(w, 240))
            if clean_w:
                warnings_list.append(clean_w)

    record: dict[str, Any] = {
        "id": receipt_id,
        "store": store,
        "date": iso_date,
        "owner": owner,
        "source": source,
        "createdAt": created,
        "updatedAt": updated,
        "items": items,
    }
    if warnings_list:
        record["warnings"] = warnings_list
    return record


def public_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    items = []
    for it in receipt.get("items", []):
        aliases = short_aliases(it["name"])
        items.append({
            "name": it["name"],
            "short": it.get("short") or aliases["ru"],
            "aliases": aliases,
            "weight": int(it["weight"]),
            "price": _money(int(it.get("price_cents", 0))),
        })
    data = {
        "id": receipt["id"],
        "store": receipt["store"],
        "date": receipt["date"],
        "owner": receipt.get("owner", "me"),
        "source": receipt.get("source", "manual"),
        "createdAt": receipt.get("createdAt", ""),
        "updatedAt": receipt.get("updatedAt", ""),
        "items": items,
    }
    if receipt.get("warnings"):
        data["warnings"] = list(receipt["warnings"])
    data["totalWeight"] = sum(int(it["weight"]) for it in items)
    data["total"] = _money(sum(int(it.get("price_cents", 0)) for it in receipt.get("items", [])))
    return data


def _normalize_owners(
    raw_owners: Any,
    receipts: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Return a clean list of users; 'me' is always first."""
    owners: list[dict[str, str]] = []
    seen: set[str] = set()

    if isinstance(raw_owners, list):
        for item in raw_owners:
            if not isinstance(item, dict):
                continue
            oid = _valid_id(item.get("id"))
            if not oid or oid in seen:
                continue
            name = parser.clean_spaces(sanitize_text(item.get("name", ""), 40))
            if oid != "me" and not name:
                name = oid
            owners.append({"id": oid, "name": name})
            seen.add(oid)

    if "me" not in seen:
        owners.insert(0, {"id": "me", "name": ""})
        seen.add("me")
    else:
        # Ensure 'me' stays first for predictable UI ordering.
        me_entry = next(o for o in owners if o["id"] == "me")
        owners = [me_entry] + [o for o in owners if o["id"] != "me"]

    # Preserve any legacy owner IDs referenced by existing receipts.
    for r in receipts or []:
        oid = _valid_id(r.get("owner"))
        if oid and oid not in seen:
            owners.append({"id": oid, "name": oid})
            seen.add(oid)
    return owners


def _db_owners() -> list[dict[str, str]]:
    return _normalize_owners(_DB.get("owners"), _DB.get("receipts"))


def _owners_map() -> dict[str, str]:
    return {o["id"]: o["name"] for o in _db_owners()}


def sorted_receipts(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        receipts,
        key=lambda r: (str(r.get("date", "")), str(r.get("createdAt", "")), str(r.get("id", ""))),
        reverse=True,
    )


def current_state() -> dict[str, Any]:
    with LOCK:
        return {
            "version": APP_VERSION,
            "owners": _db_owners(),
            "receipts": [public_receipt(r) for r in sorted_receipts(_DB["receipts"])],
            "jobs": list_jobs(),
        }


# --------------------------------------------------------------------------
# background import queue (upload & close tab; auto-saves receipt on finish)
# --------------------------------------------------------------------------

_IMPORT_QUEUE: queue.Queue[tuple[str, str, bytes, str, str]] = queue.Queue()
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_WORKER_THREAD: threading.Thread | None = None


def _log_ocr_summary(kind: str, elapsed: float, result: dict[str, Any]) -> None:
    engine = result.get("engine") or "text"
    store = result.get("store") or "?"
    items = len(result.get("items") or [])
    total = result.get("total")
    mism = result.get("mismatch")
    attempts = result.pop("_attempts", "")
    extra = f" attempts=[{attempts}]" if attempts else ""
    sys.stderr.write(
        f"[ocr] {kind} {elapsed:.1f}s engine={engine} store={store} "
        f"items={items} total={total} mismatch={mism}{extra}\n"
    )
    if mism is not None and abs(float(mism)) > 0.02 and result.get("raw_text"):
        snippet = " | ".join(
            ln.strip() for ln in str(result["raw_text"]).splitlines() if ln.strip()
        )[:700]
        sys.stderr.write(f"[ocr-mismatch] {snippet}\n")
    sys.stderr.flush()


def _prune_jobs_locked() -> None:
    if len(_JOBS) <= 30:
        return
    removable = [
        jid
        for jid, j in sorted(_JOBS.items(), key=lambda kv: kv[1].get("_ts", 0.0))
        if j.get("status") in {"done", "error"}
    ]
    for jid in removable[: max(0, len(_JOBS) - 20)]:
        _JOBS.pop(jid, None)


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in job.items() if not k.startswith("_")}


def list_jobs() -> list[dict[str, Any]]:
    now = time.monotonic()
    with _JOBS_LOCK:
        visible = []
        for job in _JOBS.values():
            status = job.get("status")
            if status == "done" and (now - float(job.get("_done_ts") or 0.0)) > 120.0:
                continue
            visible.append(_public_job(job))
        visible.sort(key=lambda j: str(j.get("createdAt") or ""), reverse=True)
        return visible[:20]


def dismiss_job(job_id: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        if job.get("status") in {"done", "error"}:
            _JOBS.pop(job_id, None)


def _run_import_worker() -> None:
    while True:
        job_id, kind, data, filename, owner = _IMPORT_QUEUE.get()
        t0 = time.monotonic()
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = "processing"
        try:
            if kind == "pdf":
                result = parser.parse_pdf(data, filename=filename)
            else:
                result = parser.parse_photo(data, filename=filename)
            result["totalWeight"] = sum(int(it["weight"]) for it in result["items"])
            _log_ocr_summary(f"queue-{kind}", time.monotonic() - t0, result)
            receipt_payload: dict[str, Any] = {
                "store": result.get("store") or "Магазин",
                "date": result.get("date") or date.today().isoformat(),
                "owner": owner,
                "source": result.get("source") or kind,
                "items": result.get("items") or [],
            }
            if result.get("warnings"):
                receipt_payload["warnings"] = list(result["warnings"])
            saved, _created = add_receipt(receipt_payload)
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job:
                    job["status"] = "done"
                    job["finishedAt"] = datetime.now().isoformat(timespec="seconds")
                    job["_done_ts"] = time.monotonic()
                    job["receiptId"] = saved["id"]
                    job["store"] = saved["store"]
                    job["total"] = saved["total"]
                    job["itemsCount"] = len(saved["items"])
                    job["mismatch"] = result.get("mismatch")
                    job["engine"] = result.get("engine") or kind
                    if saved.get("warnings"):
                        job["warnings"] = list(saved["warnings"])
        except Exception as exc:
            sys.stderr.write(f"[queue] {job_id} ({filename}) failed: {exc}\n")
            sys.stderr.flush()
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job:
                    job["status"] = "error"
                    job["finishedAt"] = datetime.now().isoformat(timespec="seconds")
                    job["_done_ts"] = time.monotonic()
                    job["error"] = sanitize_text(str(exc), 240) or "Не удалось распознать чек"
        finally:
            _IMPORT_QUEUE.task_done()


def _ensure_import_worker() -> None:
    global _WORKER_THREAD
    with _JOBS_LOCK:
        if _WORKER_THREAD is None or not _WORKER_THREAD.is_alive():
            _WORKER_THREAD = threading.Thread(
                target=_run_import_worker, name="lvceks-import-worker", daemon=True
            )
            _WORKER_THREAD.start()


def enqueue_import_job(kind: str, data: bytes, filename: str, owner: str) -> dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    clean_owner = _valid_id(owner) or "me"
    if clean_owner != "me":
        with LOCK:
            known = {o["id"] for o in _db_owners()}
        if clean_owner not in known:
            clean_owner = "me"
    job = {
        "id": job_id,
        "status": "queued",
        "kind": kind,
        "owner": clean_owner,
        "filename": sanitize_text(filename, 120) or ("receipt.pdf" if kind == "pdf" else "photo.jpg"),
        "createdAt": datetime.now().isoformat(timespec="seconds"),
        "finishedAt": None,
        "receiptId": None,
        "error": None,
        "_ts": time.monotonic(),
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        _prune_jobs_locked()
    _ensure_import_worker()
    _IMPORT_QUEUE.put((job_id, kind, data, filename, clean_owner))
    return _public_job(job)


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass


def ensure_daily_backup() -> None:
    """Keep one copy per day, 30 days. Called before overwriting the DB."""
    if not DATA_FILE.exists():
        return
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        target = BACKUP_DIR / f"receipts-{_today()}.json"
        if not target.exists():
            shutil.copy2(DATA_FILE, target)
            print(f"[backup] {target}")
        cutoff = date.today() - timedelta(days=BACKUP_KEEP_DAYS)
        for old in BACKUP_DIR.glob("receipts-????-??-??.json"):
            try:
                stamp = date.fromisoformat(old.stem[len("receipts-"):])
            except ValueError:
                continue
            if stamp < cutoff:
                old.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[warn] не удалось сделать резервную копию: {exc}")


def save_db(data: dict[str, Any]) -> None:
    """Write the whole database, then let the caller swap the in-memory copy."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ensure_daily_backup()
    _write_json_atomic(DATA_FILE, data)


def _load_seed() -> list[dict[str, Any]]:
    if not SEED_FILE.exists():
        return []
    try:
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        raise DBError(f"seed.json повреждён: {exc}") from exc
    raw_receipts = seed.get("receipts") if isinstance(seed, dict) else None
    if not isinstance(raw_receipts, list):
        raise DBError("seed.json: нет списка receipts")
    receipts = []
    for raw in raw_receipts:
        receipts.append(normalize_receipt(raw, preserve_timestamps=True))
    return receipts


def load_db() -> dict[str, Any]:
    """Load receipts.json strictly.

    Never falls back to demo data if the file exists. A truncated file, a BOM
    (accepted via utf-8-sig), a wrong top-level key or one broken receipt all
    stop the server: silently dropping data is worse than a loud failure.
    """
    global _DB
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if DATA_FILE.exists():
        try:
            text = DATA_FILE.read_text(encoding="utf-8-sig")
            raw = json.loads(text)
        except Exception as exc:
            raise DBError(f"не удалось прочитать {DATA_FILE}: {exc}") from exc
        if not isinstance(raw, dict):
            raise DBError("файл данных: ожидался объект JSON")
        if raw.get("version") != 1:
            raise DBError(f"файл данных: неизвестная версия {raw.get('version')!r}")
        raw_receipts = raw.get("receipts")
        if not isinstance(raw_receipts, list):
            raise DBError("файл данных: ключ receipts отсутствует или не список")

        receipts: list[dict[str, Any]] = []
        seen: set[str] = set()
        for index, receipt in enumerate(raw_receipts):
            if not isinstance(receipt, dict):
                raise DBError(f"файл данных: чек #{index + 1} — не объект")
            receipt_id = _valid_id(receipt.get("id"))
            if not receipt_id:
                raise DBError(f"файл данных: чек #{index + 1} — некорректный id")
            if receipt_id in seen:
                raise DBError(f"файл данных: повторяющийся id {receipt_id}")
            seen.add(receipt_id)
            try:
                receipts.append(normalize_receipt(receipt, receipt_id, preserve_timestamps=True))
            except Exception as exc:
                raise DBError(f"файл данных: чек {receipt_id}: {exc}") from exc
        owners = _normalize_owners(raw.get("owners"), receipts)
        _DB = {"version": 1, "owners": owners, "receipts": receipts}
        # One copy per day even if nothing is written today.
        ensure_daily_backup()
        # Migrate the old float-price format to integer cents once, after the
        # daily backup has been made. Timestamps are preserved.
        needs_migration = any(
            "price_cents" not in item
            for raw_receipt in raw_receipts
            for item in (raw_receipt.get("items") or [])
            if isinstance(item, dict)
        )
        if needs_migration:
            try:
                save_db(_DB)
                print("[info] база переведена на хранение цен в центах")
            except OSError as exc:
                print(f"[warn] не удалось сохранить миграцию цен: {exc}")
        return _DB

    # First run: demo receipts only when there is no data file at all.
    receipts = _load_seed()
    data = {
        "version": 1,
        "owners": [dict(o) for o in DEFAULT_OWNERS],
        "receipts": receipts,
    }
    save_db(data)
    _DB = data
    return _DB


def add_receipt(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Add a receipt. A client-supplied id makes the POST idempotent."""
    with LOCK:
        receipt = normalize_receipt(payload)
        for existing in _DB["receipts"]:
            if existing["id"] == receipt["id"]:
                return public_receipt(existing), False
        receipts = _DB["receipts"] + [receipt]
        owners = _normalize_owners(_DB.get("owners"), receipts)
        save_db({"version": 1, "owners": owners, "receipts": receipts})
        _DB["owners"] = owners
        _DB["receipts"] = receipts
        return public_receipt(receipt), True


def update_receipt(receipt_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with LOCK:
        for idx, existing in enumerate(_DB["receipts"]):
            if existing["id"] != receipt_id:
                continue
            base = payload.get("baseUpdatedAt")
            if base and existing.get("updatedAt") and str(base) != str(existing["updatedAt"]):
                raise ConflictError(
                    "Чек уже изменён на другом устройстве. Обновите страницу и повторите правку."
                )
            updated = normalize_receipt(payload, receipt_id)
            updated["createdAt"] = existing.get("createdAt", updated["createdAt"])
            receipts = list(_DB["receipts"])
            receipts[idx] = updated
            owners = _normalize_owners(_DB.get("owners"), receipts)
            save_db({"version": 1, "owners": owners, "receipts": receipts})
            _DB["owners"] = owners
            _DB["receipts"] = receipts
            return public_receipt(updated)
    raise ValueError("Чек не найден")


def delete_receipt(receipt_id: str) -> None:
    with LOCK:
        receipts = [r for r in _DB["receipts"] if r["id"] != receipt_id]
        if len(receipts) == len(_DB["receipts"]):
            raise ValueError("Чек не найден")
        owners = _db_owners()
        save_db({"version": 1, "owners": owners, "receipts": receipts})
        _DB["owners"] = owners
        _DB["receipts"] = receipts


def add_owner(name: Any) -> tuple[dict[str, str], list[dict[str, str]]]:
    clean = parser.clean_spaces(sanitize_text(name, 40))
    if not clean:
        raise ValueError("User name is required")
    with LOCK:
        owners = _db_owners()
        if len(owners) >= 20:
            raise ValueError("Too many users (max 20)")
        low = clean.lower()
        for existing in owners:
            if existing["name"] and existing["name"].lower() == low:
                raise ValueError("User with this name already exists")
        new_owner = {"id": f"u_{uuid.uuid4().hex[:8]}", "name": clean}
        next_owners = owners + [new_owner]
        save_db({"version": 1, "owners": next_owners, "receipts": _DB["receipts"]})
        _DB["owners"] = next_owners
        return new_owner, next_owners


def update_owner(owner_id: str, name: Any) -> tuple[dict[str, str], list[dict[str, str]]]:
    clean = parser.clean_spaces(sanitize_text(name, 40))
    if owner_id != "me" and not clean:
        raise ValueError("User name is required")
    with LOCK:
        owners = _db_owners()
        idx = next((i for i, o in enumerate(owners) if o["id"] == owner_id), None)
        if idx is None:
            raise ValueError("User not found")
        if clean:
            low = clean.lower()
            for existing in owners:
                if existing["id"] != owner_id and existing["name"].lower() == low:
                    raise ValueError("User with this name already exists")
        next_owners = [dict(o) for o in owners]
        next_owners[idx]["name"] = clean
        save_db({"version": 1, "owners": next_owners, "receipts": _DB["receipts"]})
        _DB["owners"] = next_owners
        return next_owners[idx], next_owners


def delete_owner(owner_id: str) -> list[dict[str, str]]:
    if owner_id == "me":
        raise ValueError("Cannot delete default user")
    with LOCK:
        owners = _db_owners()
        if not any(o["id"] == owner_id for o in owners):
            raise ValueError("User not found")
        next_owners = [o for o in owners if o["id"] != owner_id]
        next_receipts = []
        for r in _DB["receipts"]:
            if r.get("owner") == owner_id:
                copy_r = dict(r)
                copy_r["owner"] = "me"
                next_receipts.append(copy_r)
            else:
                next_receipts.append(r)
        save_db({"version": 1, "owners": next_owners, "receipts": next_receipts})
        _DB["owners"] = next_owners
        _DB["receipts"] = next_receipts
        return next_owners


# --------------------------------------------------------------------------
# request origin / content checks
# --------------------------------------------------------------------------

def _host_of(value: str) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit("//" + value)
        return (parsed.hostname or "").lower() or None
    except ValueError:
        return None


def allowed_hosts() -> set[str]:
    hosts = {"127.0.0.1", "localhost", "::1"}
    try:
        hosts.add(socket.gethostname().lower())
    except Exception:
        pass
    if LAN_IP:
        hosts.add(LAN_IP)
    # If the UDP probe above failed (no default route), still trust the
    # machine's own addresses so LAN access does not turn into 403.
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            hosts.add(str(info[4][0]))
    except Exception:
        pass
    extra = os.environ.get("LVCEKS_ALLOWED_HOSTS") or os.environ.get("SHOPPING_ALLOWED_HOSTS", "")
    for item in extra.split(","):
        item = item.strip().lower()
        if item:
            hosts.add(item)
    return hosts


def _same_origin(origin: str, host_header: str) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    origin_host = (parsed.hostname or "").lower()
    header_host = _host_of(host_header)
    if not origin_host or not header_host or origin_host != header_host:
        return False
    if origin_host not in allowed_hosts():
        return False
    host_port = urlsplit("//" + host_header).port
    default_port = 443 if parsed.scheme == "https" else 80
    origin_port = parsed.port or default_port
    return (host_port or 80) == origin_port


class Handler(BaseHTTPRequestHandler):
    server_version = "LVceks/2.1"
    protocol_version = "HTTP/1.1"
    # A stalled connection must not hold a worker thread forever.
    timeout = 60

    def handle(self) -> None:
        # Mobile browsers routinely drop idle HTTP/1.1 keep-alive sockets with
        # TCP RST; suppress noisy tracebacks on normal client disconnects.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    # ---- security --------------------------------------------------------
    def _check_request(self, state_changing: bool = False) -> None:
        host_header = self.headers.get("Host") or ""
        host = _host_of(host_header)
        if not host or host not in allowed_hosts():
            raise ForbiddenError("Неожиданный Host")
        origin = self.headers.get("Origin")
        if origin:
            if not _same_origin(origin, host_header):
                raise ForbiddenError("Запрос с чужой страницы отклонён")
        elif state_changing:
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
            if fetch_site in {"cross-site", "none"}:
                raise ForbiddenError("Запрос с чужой страницы отклонён")

    def _content_type(self) -> str:
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    def _require_json(self) -> None:
        if self._content_type() != "application/json":
            raise ForbiddenError("Ожидался Content-Type: application/json")

    def _require_binary(self) -> None:
        ctype = self._content_type()
        allowed = (
            ctype in {"application/octet-stream", "application/pdf", "application/x-pdf"}
            or ctype.startswith("image/")
        )
        if not allowed:
            raise ForbiddenError("Ожидался PDF или изображение")

    # ---- helpers ---------------------------------------------------------
    def _send_json(self, payload: Any, status: int = 200) -> None:
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = 400) -> None:
        # Closing on every error also kills HTTP request smuggling: an
        # unread body can no longer be parsed as the next request
        # (a hidden DELETE after POST to an unknown path).
        self.close_connection = True
        self._send_json({"error": message}, status)

    def _send_bytes(self, body: bytes, content_type: str, filename: str | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ValueError("Не указан Content-Length")
        try:
            length = int(raw_length)
        except ValueError:
            raise ValueError("Некорректный Content-Length")
        if length <= 0:
            raise ValueError("Пустой файл")
        if length > MAX_BODY:
            raise ValueError("Файл слишком большой (максимум 40 МБ)")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("Файл загрузился не полностью")
        return data

    def _read_json(self) -> dict[str, Any]:
        self._require_json()
        raw = self._read_body()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("Некорректный JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("Некорректный JSON")
        return payload

    def _upload_filename(self) -> str:
        """Original file name for date extraction (header or ?name= query)."""
        raw = self.headers.get("X-File-Name") or ""
        if not raw:
            raw = (parse_qs(urlsplit(self.path).query).get("name") or [""])[0]
        return sanitize_text(unquote(raw), 200)

    def _serve_file(self, path: Path, cache_control: str = "no-cache") -> None:
        try:
            body = path.read_bytes()
        except OSError:
            self._send_error_json("Файл не найден", 404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        elif path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif path.suffix == ".svg":
            ctype = "image/svg+xml"
        elif path.suffix == ".wasm":
            ctype = "application/wasm"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                # Allow same-origin assets + Tesseract.js WebAssembly & Web Workers
                # from jsDelivr for client-side browser OCR.
                "default-src 'self'; "
                "img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; "
                "script-src 'self' https://cdn.jsdelivr.net 'wasm-unsafe-eval' blob:; "
                "worker-src 'self' blob: https://cdn.jsdelivr.net; "
                "connect-src 'self' https://cdn.jsdelivr.net blob: data:",
            )
        self.end_headers()
        self.wfile.write(body)

    def _select_export_receipts(self, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]], dict[str, str]]:
        state = current_state()
        receipts = state["receipts"]
        ids = payload.get("ids")
        if isinstance(ids, list) and ids:
            wanted = {str(i) for i in ids}
            receipts = [r for r in receipts if r["id"] in wanted]
        if not receipts:
            raise ValueError("Нет чеков для экспорта")
        owners = state["owners"]
        owners_map = {o["id"]: o["name"] for o in owners}
        return receipts, owners, owners_map

    def _guard(self, fn) -> None:
        try:
            fn()
        except ForbiddenError as exc:
            self._send_error_json(str(exc), 403)
        except ConflictError as exc:
            self._send_error_json(str(exc), 409)
        except ValueError as exc:
            self._send_error_json(str(exc), 400)
        except RuntimeError as exc:
            self._send_error_json(str(exc), 422)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # pragma: no cover
            traceback.print_exc()
            self._send_error_json(f"Внутренняя ошибка: {exc}", 500)

    # ---- routes ----------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)

        def handle() -> None:
            self._check_request()
            if path == "/api/state":
                self._send_json(current_state())
                return
            if path == "/api/health":
                self._send_json({"ok": True, "app": "lvceks", "version": APP_VERSION})
                return
            if path in ("/", "/index.html"):
                self._serve_file(STATIC_DIR / "index.html")
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                if "\x00" in rel or "\\" in rel:
                    self._send_error_json("Запрещено", 403)
                    return
                target = (STATIC_DIR / rel).resolve()
                try:
                    target.relative_to(STATIC_DIR.resolve())
                except ValueError:
                    self._send_error_json("Запрещено", 403)
                    return
                self._serve_file(target)
                return
            if path.startswith("/tessdata/"):
                rel = path[len("/tessdata/"):]
                if "\x00" in rel or "\\" in rel or "/" in rel:
                    self._send_error_json("Запрещено", 403)
                    return
                if not rel.endswith((".traineddata", ".traineddata.gz")):
                    self._send_error_json("Запрещено", 403)
                    return
                target = (TESSDATA_DIR / rel).resolve()
                try:
                    target.relative_to(TESSDATA_DIR.resolve())
                except ValueError:
                    self._send_error_json("Запрещено", 403)
                    return
                self._serve_file(target, cache_control="public, max-age=86400")
                return
            self._send_error_json("Не найдено", 404)

        self._guard(handle)

    def do_POST(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)

        def handle() -> None:
            self._check_request(state_changing=True)
            if path == "/api/import/pdf":
                self._require_binary()
                data = self._read_body()
                t0 = time.monotonic()
                result = parser.parse_pdf(data, filename=self._upload_filename())
                result["totalWeight"] = sum(int(it["weight"]) for it in result["items"])
                self._log_ocr("pdf", time.monotonic() - t0, result)
                self._send_json(result)
                return
            if path == "/api/import/pdf-images":
                self._require_binary()
                data = self._read_body()
                filename = self._upload_filename()
                doc = parser._open_pdf(data)
                text = "\n".join(page.get_text("text") for page in doc)
                if text.strip():
                    result = parser.parse_pdf(data, filename=filename)
                    result["totalWeight"] = sum(int(it["weight"]) for it in result["items"])
                    self._send_json({"mode": "parsed", "result": result})
                    return
                page_pngs = parser.extract_pdf_images(data)
                if not page_pngs:
                    raise ValueError("В PDF нет ни текстового слоя, ни изображений.")
                encoded = [
                    "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                    for png in page_pngs
                ]
                self._send_json({"mode": "images", "images": encoded})
                return
            if path == "/api/import/queue":
                self._require_binary()
                data = self._read_body()
                filename = self._upload_filename()
                ctype = self._content_type()
                req_kind = (self.headers.get("X-File-Kind") or "").strip().lower()
                if req_kind in {"pdf", "photo"}:
                    kind = req_kind
                elif ctype in {"application/pdf", "application/x-pdf"} or filename.lower().endswith(".pdf"):
                    kind = "pdf"
                else:
                    kind = "photo"
                owner = sanitize_text(unquote(self.headers.get("X-Owner-Id") or "me"), 40) or "me"
                job = enqueue_import_job(kind, data, filename, owner)
                self._send_json({"job": job}, 202)
                return
            if path == "/api/import/photo":
                self._require_binary()
                data = self._read_body()
                t0 = time.monotonic()
                result = parser.parse_photo(data, filename=self._upload_filename())
                result["totalWeight"] = sum(int(it["weight"]) for it in result["items"])
                self._log_ocr("photo", time.monotonic() - t0, result)
                self._send_json(result)
                return
            if path == "/api/parse/text":
                payload = self._read_json()
                text = sanitize_text(payload.get("text") or "")
                # Preserve newlines for receipt line parsing.
                raw_text = str(payload.get("text") or "")
                raw_text = raw_text.encode("utf-8", "replace").decode("utf-8")
                if not raw_text.strip() and not text.strip():
                    raise ValueError("Пустой текст распознавания")
                filename = sanitize_text(payload.get("filename") or "", 200) or None
                source = str(payload.get("source") or "photo")
                if source not in {"photo", "pdf"}:
                    source = "photo"
                engine = sanitize_text(payload.get("engine") or "browser-tesseract", 60)
                result = parser.parse_ocr_text(
                    raw_text, filename=filename, source=source, engine=engine
                )
                self._send_json(result)
                return
            if path == "/api/export/xlsx":
                payload = self._read_json()
                receipts, _owners, owners_map = self._select_export_receipts(payload)
                lang = str(payload.get("lang") or "ru").lower()
                name_mode = str(payload.get("nameMode") or "alias").lower()
                body = excel.build_xlsx(
                    receipts, lang=lang, name_mode=name_mode, owners_map=owners_map
                )
                filename = f"lvceks_{datetime.now():%Y-%m-%d_%H%M}.xlsx"
                self._send_bytes(
                    body,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    filename,
                )
                return
            if path == "/api/export/csv":
                payload = self._read_json()
                receipts, _owners, owners_map = self._select_export_receipts(payload)
                lang = str(payload.get("lang") or "en").lower()
                body = exporters.build_csv(receipts, owners_map=owners_map, lang=lang)
                filename = f"lvceks_{datetime.now():%Y-%m-%d_%H%M}.csv"
                self._send_bytes(body, "text/csv; charset=utf-8", filename)
                return
            if path == "/api/export/json":
                payload = self._read_json()
                receipts, owners, owners_map = self._select_export_receipts(payload)
                lang = str(payload.get("lang") or "en").lower()
                body = exporters.build_json(
                    receipts, owners=owners, owners_map=owners_map, lang=lang
                )
                filename = f"lvceks_{datetime.now():%Y-%m-%d_%H%M}.json"
                self._send_bytes(body, "application/json; charset=utf-8", filename)
                return
            if path == "/api/owners":
                payload = self._read_json()
                owner, owners = add_owner(payload.get("name"))
                self._send_json({"owner": owner, "owners": owners}, 201)
                return
            if path == "/api/receipts":
                payload = self._read_json()
                receipt, created = add_receipt(payload)
                self._send_json({"receipt": receipt, "created": created}, 201 if created else 200)
                return
            self._send_error_json("Не найдено", 404)

        self._guard(handle)

    def do_PUT(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)

        def handle() -> None:
            self._check_request(state_changing=True)
            if path.startswith("/api/owners/"):
                owner_id = path[len("/api/owners/"):].strip("/")
                if not _valid_id(owner_id):
                    raise ValueError("Invalid user id")
                payload = self._read_json()
                owner, owners = update_owner(owner_id, payload.get("name", ""))
                self._send_json({"owner": owner, "owners": owners})
                return
            if path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                if not _valid_id(job_id):
                    raise ValueError("Invalid job id")
                dismiss_job(job_id)
                self._send_json({"ok": True})
                return
            if path.startswith("/api/receipts/"):
                receipt_id = path[len("/api/receipts/"):].strip("/")
                if not _valid_id(receipt_id):
                    raise ValueError("Не указан чек")
                payload = self._read_json()
                receipt = update_receipt(receipt_id, payload)
                self._send_json({"receipt": receipt})
                return
            self._send_error_json("Не найдено", 404)

        self._guard(handle)

    def do_DELETE(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)

        def handle() -> None:
            self._check_request(state_changing=True)
            if path.startswith("/api/owners/"):
                owner_id = path[len("/api/owners/"):].strip("/")
                if not _valid_id(owner_id):
                    raise ValueError("Invalid user id")
                owners = delete_owner(owner_id)
                self._send_json({"ok": True, "owners": owners})
                return
            if path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                if not _valid_id(job_id):
                    raise ValueError("Invalid job id")
                dismiss_job(job_id)
                self._send_json({"ok": True})
                return
            if path.startswith("/api/receipts/"):
                receipt_id = path[len("/api/receipts/"):].strip("/")
                if not _valid_id(receipt_id):
                    raise ValueError("Не указан чек")
                delete_receipt(receipt_id)
                self._send_json({"ok": True})
                return
            self._send_error_json("Не найдено", 404)

        self._guard(handle)

    def _log_ocr(self, kind: str, elapsed: float, result: dict[str, Any]) -> None:
        _log_ocr_summary(kind, elapsed, result)

    def log_message(self, fmt: str, *args: Any) -> None:
        # keep the console quiet for successful static requests, but show
        # API calls and errors
        message = fmt % args
        if " 200 " in message and ("/static/" in message or "/tessdata/" in message or "GET / HTTP" in message):
            return
        if any(code in message for code in (" 400 ", " 403 ", " 404 ", " 409 ", " 422 ", " 500 ", " 201 ")):
            sys.stderr.write(f"[http] {message}\n")
            sys.stderr.flush()


# --------------------------------------------------------------------------
# startup
# --------------------------------------------------------------------------

class AppServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind to a port that is
    # already in use, and the original process keeps receiving connections.
    # On Linux/macOS SO_REUSEADDR is safe and makes systemd restarts bind the
    # same port immediately instead of falling through to port+1.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 16


def pick_port(host: str, start: int) -> int:
    if start == 0:
        return 0
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise SystemExit(f"Не удалось найти свободный порт начиная с {start}")


def existing_instance(host: str, port: int) -> str | None:
    """Return the URL if this port already serves a copy of this app."""
    if port == 0:
        return None
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{probe_host}:{port}"
    try:
        with urlrequest.urlopen(f"{url}/api/health", timeout=0.7) as response:
            data = json.loads(response.read().decode("utf-8"))
        if data.get("ok") and data.get("app") in {"lvceks", "shopping"}:
            return url
    except Exception:
        return None
    return None


def find_running_app(host: str, start: int, limit: int = 20) -> str | None:
    """Look for an already running copy on the default port range.

    This matters when the default port (8765) is taken by an unrelated app:
    without the scan, every start.bat would launch another copy on 8766, 8767...
    and several processes would write to the same JSON file.
    """
    if start == 0:
        return None
    for port in range(start, start + limit):
        url = existing_instance(host, port)
        if url:
            return url
    return None


def lan_ip() -> str | None:
    """Best-effort local network address (no packets are sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except Exception:
        return None


def main() -> None:
    global LAN_IP
    ap = argparse.ArgumentParser(description="LVceks — local Latvian grocery receipt tracker")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open browser automatically")
    args = ap.parse_args()

    LAN_IP = lan_ip()

    running = find_running_app(args.host, args.port)
    if running:
        print(f"Приложение уже запущено: {running}")
        if not args.no_browser:
            webbrowser.open(running)
        return

    try:
        load_db()
    except DBError as exc:
        print(f"[fatal] {exc}", file=sys.stderr)
        print(
            "[fatal] файл данных не изменён. Исправьте его или восстановите из "
            f"{BACKUP_DIR}.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    host = args.host
    port = pick_port(host, args.port)
    server = AppServer((host, port), Handler)
    server.daemon_threads = True
    actual_port = server.server_address[1]
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{browser_host}:{actual_port}"

    print("=" * 56)
    print("  LVceks — local receipt tracker")
    print(f"  Version: {APP_VERSION}")
    print(f"  Open:    {url}")
    if host in ("0.0.0.0", "::"):
        ip = LAN_IP
        if ip:
            print(f"  LAN:     http://{ip}:{actual_port}")
    print(f"  Data:    {DATA_FILE}")
    print(f"  Backups: {BACKUP_DIR} (30 days)")
    print("  Stop:    Ctrl+C")
    print("=" * 56, flush=True)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
