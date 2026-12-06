#!/usr/bin/env python3
"""Folder auto-importer for LVceks.

Watches an inbox folder (default: /srv/lvceks/inbox, override via LVCEKS_INBOX
or CHEKI_INBOX):

  * if a sidecar JSON exists in `_raw`, submits it directly without OCR;
  * otherwise calls the app's import API to parse PDF/photo receipts.

Successfully imported files move to `Обработано` (processed); failed ones move
to `Ошибки` (errors) with a `.txt` note.

Environment variables (all optional):
  LVCEKS_INBOX / CHEKI_INBOX        — watched folder
  LVCEKS_RAW / CHEKI_RAW            — sidecar folder (default <INBOX>/_raw)
  LVCEKS_OWNER_FOLDERS              — comma-separated `folder=owner_id` pairs
  CHEKI_FALLBACK_MIN                — wait N minutes for sidecar (default 0)
  LVCEKS_API / CHEKI_API            — app URL (default http://127.0.0.1:8765)
  LVCEKS_STATE / CHEKI_STATE        — state JSON path
  CHEKI_POLL                        — poll interval in seconds (default 15)

Uses only the Python 3.10+ standard library.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib import error, request
from urllib.parse import quote

INBOX = Path(os.environ.get("LVCEKS_INBOX") or os.environ.get("CHEKI_INBOX") or "/srv/lvceks/inbox")
DONE_DIR = INBOX / "Обработано"
FAIL_DIR = INBOX / "Ошибки"
RAW_DIR = Path(os.environ.get("LVCEKS_RAW") or os.environ.get("CHEKI_RAW") or (INBOX / "_raw"))
API = (os.environ.get("LVCEKS_API") or os.environ.get("CHEKI_API") or "http://127.0.0.1:8765").rstrip("/")
STATE_FILE = Path(os.environ.get("LVCEKS_STATE") or os.environ.get("CHEKI_STATE") or "/srv/lvceks/import-state.json")
POLL = max(3, int(os.environ.get("CHEKI_POLL") or "15"))
FALLBACK_MIN = float(os.environ.get("CHEKI_FALLBACK_MIN") or "0")

PDF_EXT = {".pdf"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
MAX_SIZE = 40 * 1024 * 1024  # столько же, сколько принимает сервер
OCR_TIMEOUT = 300.0          # фото на N100 распознаётся 10-120 секунд

# A receipt whose line sum differs from the printed total by more than this is
# moved to «Ошибки» instead of being saved silently.
MISMATCH_MIN = 1.0
MISMATCH_RATIO = 0.10
def _parse_owner_folders(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        folder, owner_id = pair.split("=", 1)
        folder = folder.strip().casefold()
        owner_id = owner_id.strip()
        if folder and owner_id:
            mapping[folder] = owner_id
    return mapping


# Optional subfolder -> owner_id mapping (empty by default: single user "me").
# Example: LVCEKS_OWNER_FOLDERS="Partner=u_partner"
OWNER_FOLDERS: dict[str, str] = _parse_owner_folders(os.environ.get("LVCEKS_OWNER_FOLDERS", ""))

# имя файла -> (размер, mtime_ns, сколько опросов подряд не менялся)
_pending: dict[str, tuple[int, int, int]] = {}
_ignored_logged: set[str] = set()
_last_missing_log = 0.0
_last_down_log = 0.0
_last_wait_log = 0.0
_app_down_since: float | None = None


class ImportFailed(RuntimeError):
    """Файл прочитан, но приложение его не приняло."""


class AppUnavailable(RuntimeError):
    """Приложение не отвечает — файл оставляем в папке и пробуем позже."""


def log(message: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}", flush=True)


# --------------------------------------------------------------------------
# HTTP к приложению
# --------------------------------------------------------------------------

def _post(
    url_path: str,
    data: bytes,
    content_type: str,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> bytes:
    req = request.Request(f"{API}{url_path}", data=data, method="POST")
    req.add_header("Content-Type", content_type)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with request.urlopen(req, timeout=timeout) as response:
            return response.read()
    except error.HTTPError as exc:
        raw = exc.read()
        try:
            message = json.loads(raw.decode("utf-8")).get("error")
        except Exception:
            message = None
        note = message or raw.decode("utf-8", "replace") or f"HTTP {exc.code}"
        # 4xx means the file itself is bad; 5xx/408/429 are temporary and the
        # file must stay in the inbox for the next poll.
        if exc.code >= 500 or exc.code in (408, 429):
            raise AppUnavailable(f"HTTP {exc.code}: {note}") from exc
        raise ImportFailed(note) from exc
    except error.URLError as exc:
        raise AppUnavailable(f"приложение недоступно: {exc.reason}") from exc
    except (TimeoutError, OSError) as exc:
        raise AppUnavailable("приложение не ответило вовремя") from exc


def app_ready() -> bool:
    try:
        with request.urlopen(f"{API}/api/health", timeout=3) as response:
            return json.loads(response.read().decode("utf-8")).get("ok") is True
    except Exception:
        return False


# --------------------------------------------------------------------------
# состояние (какие файлы уже обработаны)
# --------------------------------------------------------------------------

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("hashes"), dict):
                return raw
            log(f"[warn] {STATE_FILE.name}: неожиданный формат, начинаю с чистого листа")
        except Exception as exc:
            log(f"[warn] {STATE_FILE.name}: {exc}, начинаю с чистого листа")
    return {"version": 1, "hashes": {}}


def backup_state() -> None:
    """Daily copy of import-state.json, 30 days (it is not in the DB backup)."""
    if not STATE_FILE.exists():
        return
    folder = STATE_FILE.parent / "backups"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"import-state-{datetime.now():%Y-%m-%d}.json"
        if not target.exists():
            shutil.copy2(STATE_FILE, target)
        cutoff = datetime.now().date() - timedelta(days=30)
        for old in folder.glob("import-state-????-??-??.json"):
            try:
                stamp = datetime.strptime(old.stem[len("import-state-"):], "%Y-%m-%d").date()
            except ValueError:
                continue
            if stamp < cutoff:
                old.unlink(missing_ok=True)
    except OSError as exc:
        log(f"[warn] не удалось сохранить копию состояния: {exc}")


def save_state(state: dict) -> None:
    hashes = state.get("hashes") or {}
    if len(hashes) > 2000:
        keep = sorted(hashes.items(), key=lambda kv: str(kv[1].get("at", "")))[-1500:]
        state["hashes"] = dict(keep)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    backup_state()
    tmp = STATE_FILE.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, STATE_FILE)
    except OSError as exc:
        log(f"[warn] не удалось сохранить состояние: {exc}")


# --------------------------------------------------------------------------
# файлы
# --------------------------------------------------------------------------

def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def receipt_id(digest: str) -> str:
    """Stable id for a file: a retried POST returns the same receipt."""
    return f"r_{digest[:32]}"


def owner_for(path: Path) -> str:
    try:
        rel = path.relative_to(INBOX)
    except ValueError:
        return "me"
    if len(rel.parts) >= 2:
        folder = rel.parts[0].casefold()
        if folder in OWNER_FOLDERS:
            return OWNER_FOLDERS[folder]
    return "me"


def quality_problem(parsed: dict) -> str | None:
    """Return a note when prices clearly do not add up to the printed total."""
    items = parsed.get("items") or []
    total = parsed.get("total")
    mismatch = parsed.get("mismatch")
    if total is None:
        return None
    try:
        total_value = float(total)
    except (TypeError, ValueError):
        return None
    if mismatch is None:
        try:
            mismatch = round(sum(float(it.get("price", 0)) for it in items) - total_value, 2)
        except (TypeError, ValueError):
            return None
    try:
        mismatch_value = float(mismatch)
    except (TypeError, ValueError):
        return None
    limit = max(MISMATCH_MIN, abs(total_value) * MISMATCH_RATIO)
    if abs(mismatch_value) > limit:
        return (
            f"сумма позиций не совпадает с итогом чека на {mismatch_value:+.2f} € "
            f"(итог {total_value:.2f} €)"
        )
    return None


def log_warnings(path: Path, parsed: dict) -> None:
    for warning in parsed.get("warnings") or []:
        log(f"[warn] {path.name}: {warning}")


def ensure_dirs() -> bool:
    ok = True
    for folder in (DONE_DIR, FAIL_DIR, RAW_DIR):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log(f"[warn] не могу создать {folder}: {exc}")
            ok = False
    return ok


def unique_target(folder: Path, name: str) -> Path:
    target = folder / name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    index = 2
    while True:
        candidate = folder / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def move_to(folder: Path, path: Path) -> Path:
    target = unique_target(folder, path.name)
    shutil.move(str(path), str(target))
    return target


def sidecar_for(path: Path) -> Path:
    return RAW_DIR / (path.name + ".json")


def post_receipt(payload: dict, owner: str, digest: str) -> dict:
    body = dict(payload)
    body["owner"] = owner
    body["id"] = receipt_id(digest)
    raw = _post(
        "/api/receipts",
        json.dumps(body, ensure_ascii=False).encode("utf-8"),
        "application/json; charset=utf-8",
        60.0,
    )
    return json.loads(raw.decode("utf-8")).get("receipt") or {}


def local_ocr(path: Path, owner: str, digest: str) -> dict:
    """Распознать файл на месте (медленный путь). Возвращает сохранённый чек."""
    suffix = path.suffix.lower()
    if suffix in PDF_EXT:
        endpoint = "/api/import/pdf"
    elif suffix in PHOTO_EXT:
        endpoint = "/api/import/photo"
    else:
        raise ImportFailed(f"формат {suffix or '(без расширения)'} не поддерживается")

    try:
        data = path.read_bytes()
    except OSError as exc:
        # SMB hiccups are temporary: keep the file in the inbox and retry.
        raise AppUnavailable(f"не удалось прочитать файл: {exc}") from exc

    raw = _post(
        endpoint,
        data,
        "application/octet-stream",
        OCR_TIMEOUT,
        headers={"X-File-Name": quote(path.name)},
    )
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ImportFailed("приложение вернуло не JSON") from exc

    items = parsed.get("items") or []
    if not items:
        raise ImportFailed("в чеке не найдено ни одной позиции")

    log_warnings(path, parsed)
    problem = quality_problem(parsed)
    if problem:
        raise ImportFailed(problem)

    return post_receipt(
        {
            "store": parsed.get("store") or "Другое",
            "date": parsed.get("date") or "",
            "items": items,
            "source": parsed.get("source") or ("pdf" if suffix in PDF_EXT else "photo"),
        },
        owner=owner,
        digest=digest,
    )


def describe(receipt: dict) -> str:
    return (
        f"{receipt.get('store', '?')} {receipt.get('date', '?')} — "
        f"{len(receipt.get('items') or [])} поз., {receipt.get('total', '?')} €"
    )


def _move_with_note(path: Path, note: str) -> None:
    try:
        target = move_to(FAIL_DIR, path)
    except OSError as exc:
        log(f"[warn] не удалось перенести {path.name} в «Ошибки»: {exc}")
        return
    try:
        target.with_name(target.name + ".txt").write_text(
            f"{datetime.now():%Y-%m-%d %H:%M:%S}\n{note}\n", encoding="utf-8"
        )
    except OSError:
        pass


def _remember(state: dict, digest: str, name: str, status: str, **extra) -> None:
    entry = {"file": name, "at": datetime.now().isoformat(timespec="seconds"), "status": status}
    entry.update(extra)
    state["hashes"][digest] = entry
    save_state(state)


# --------------------------------------------------------------------------
# пути обработки
# --------------------------------------------------------------------------

def handle_sidecar(path: Path, digest: str, state: dict, owner: str) -> bool:
    """Чек уже распознан на ПК: остаётся сохранить его в приложение.

    Returns False when the sidecar belongs to an older version of the same
    file name; the caller then falls back to OCR on the N100.
    """
    sidecar = sidecar_for(path)
    try:
        draft = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception as exc:
        log(f"[warn] не читается {sidecar.name}: {exc} — подожду ПК")
        return True

    # The sidecar must describe this exact file.  Without this check an old
    # sidecar from a previous file with the same name replaced the new receipt.
    draft_hash = draft.get("sha256")
    if not draft_hash or str(draft_hash) != digest:
        stale = sidecar.with_name(sidecar.name + ".stale")
        try:
            os.replace(sidecar, stale)
        except OSError:
            pass
        log(f"[warn] {path.name}: JSON от ПК устарел — распознаю файл заново")
        return False

    if draft.get("error"):
        note = str(draft["error"])
        log(f"[fail] {path.name}: {note} (распознавал ПК)")
        _move_with_note(path, note)
        sidecar.unlink(missing_ok=True)
        _remember(state, digest, path.name, "error", error=note[:300])
        return True

    items = draft.get("items") or []
    if not items:
        note = "в JSON от ПК нет позиций"
        log(f"[fail] {path.name}: {note}")
        _move_with_note(path, note)
        sidecar.unlink(missing_ok=True)
        _remember(state, digest, path.name, "error", error=note)
        return True

    log_warnings(path, draft)
    problem = quality_problem(draft)
    if problem:
        log(f"[fail] {path.name}: {problem} (распознавал ПК)")
        _move_with_note(path, problem)
        sidecar.unlink(missing_ok=True)
        _remember(state, digest, path.name, "error", error=problem[:300])
        return True

    payload = {
        "store": draft.get("store") or "Другое",
        "date": draft.get("date") or "",
        "items": items,
        "source": draft.get("source") or "photo",
    }
    try:
        receipt = post_receipt(payload, owner=owner, digest=digest)
    except AppUnavailable as exc:
        log(f"[wait] {path.name}: {exc}")
        return True
    except ImportFailed as exc:
        log(f"[fail] {path.name}: {exc}")
        _move_with_note(path, str(exc))
        sidecar.unlink(missing_ok=True)
        _remember(state, digest, path.name, "error", error=str(exc)[:300])
        return True

    # Remember the hash immediately after POST: if the SMB move fails, the
    # next poll must not create a duplicate receipt.
    _remember(state, digest, path.name, "ok", moved="", via="pc")
    try:
        target = move_to(DONE_DIR, path)
    except OSError as exc:
        log(f"[warn] чек добавлен, но файл не перенесён ({path.name}): {exc}")
        target = path
    if target != path:
        state["hashes"][digest]["moved"] = str(target)
        save_state(state)
    sidecar.unlink(missing_ok=True)
    _pending.pop(str(path), None)
    log(f"[ok] {path.name}: {describe(receipt)}  ->  {target.name}  (распознан на ПК)")
    return True


def handle_file(path: Path, digest: str, state: dict, owner: str) -> None:
    """Файл, для которого ПК не оставил JSON: распознаём на месте."""
    try:
        size = path.stat().st_size
    except OSError:
        _pending.pop(str(path), None)
        return

    if size > MAX_SIZE:
        note = f"файл больше 40 МБ ({size / 1024 / 1024:.1f} МБ) — приложение такой не примет"
        log(f"[skip] {path.name}: {note}")
        _move_with_note(path, note)
        _pending.pop(str(path), None)
        return

    try:
        receipt = local_ocr(path, owner=owner, digest=digest)
    except AppUnavailable as exc:
        log(f"[wait] {path.name}: {exc} — попробую на следующем опросе")
        return
    except ImportFailed as exc:
        log(f"[fail] {path.name}: {exc}")
        _move_with_note(path, str(exc))
        _remember(state, digest, path.name, "error", error=str(exc)[:300])
        _pending.pop(str(path), None)
        return
    except Exception as exc:  # неожиданная ошибка — файл не трогаем
        log(f"[error] {path.name}: {exc}")
        return

    _remember(state, digest, path.name, "ok", moved="", via="n100")
    try:
        target = move_to(DONE_DIR, path)
    except OSError as exc:
        log(f"[warn] чек добавлен, но файл не перенесён ({path.name}): {exc}")
        target = path
    if target != path:
        state["hashes"][digest]["moved"] = str(target)
        save_state(state)
    _pending.pop(str(path), None)
    log(f"[ok] {path.name}: {describe(receipt)}  ->  {target.name}")


# --------------------------------------------------------------------------
# основной цикл
# --------------------------------------------------------------------------

def cleanup_orphans() -> None:
    """JSON, для которых файла уже нет (его обработали на N100) — удаляем."""
    if not RAW_DIR.is_dir():
        return
    cutoff = time.time() - 3600
    for sidecar in RAW_DIR.glob("*.json"):
        try:
            if sidecar.stat().st_mtime > cutoff:
                continue
            name = sidecar.name[: -len(".json")]
            exists_anywhere = (INBOX / name).exists() or any(
                (child / name).exists()
                for child in INBOX.iterdir()
                if child.is_dir() and child.name.casefold() in OWNER_FOLDERS
            )
            if not exists_anywhere:
                sidecar.unlink(missing_ok=True)
        except OSError:
            continue


def scan(state: dict) -> None:
    global _last_missing_log, _last_down_log, _last_wait_log, _app_down_since

    if not INBOX.is_dir():
        now = time.time()
        if now - _last_missing_log > 300:
            log(f"[warn] папка не найдена: {INBOX}")
            _last_missing_log = now
        return

    # Root files belong to default user "me"; configured subfolders map via OWNER_FOLDERS.
    entries: list[tuple[Path, str]] = []
    try:
        for child in INBOX.iterdir():
            if child.is_file():
                entries.append((child, owner_for(child)))
            elif child.is_dir() and child.name.casefold() in OWNER_FOLDERS:
                entries.extend((p, owner_for(p)) for p in child.iterdir() if p.is_file())
    except OSError as exc:
        log(f"[warn] не читается {INBOX}: {exc}")
        return
    entries.sort(key=lambda item: str(item[0]))

    if not app_ready():
        now = time.time()
        if _app_down_since is None:
            _app_down_since = now
        # The service starts at the same moment as shopping.service; a
        # one-second gap is normal and must not produce a scary warning.
        if now - _app_down_since > 60 and now - _last_down_log > 120:
            log(f"[warn] приложение не отвечает на {API} — жду")
            _last_down_log = now
        return
    _app_down_since = None

    ensure_dirs()
    cleanup_orphans()
    now = time.time()
    waiting = 0

    for path, owner in entries:
        if path.name in {"Обработано", "Ошибки", "_raw"} or path.name.casefold() in OWNER_FOLDERS or path.name.startswith("."):
            continue
        if not path.is_file():
            continue

        suffix = path.suffix.lower()
        if suffix not in PDF_EXT and suffix not in PHOTO_EXT:
            if str(path) not in _ignored_logged:
                _ignored_logged.add(str(path))
                log(f"[skip] {path.name}: не PDF и не фото")
            continue

        try:
            stat = path.stat()
        except OSError:
            continue
        signature = (stat.st_size, stat.st_mtime_ns)
        key = str(path)
        previous = _pending.get(key)
        if previous is None or previous[0] != signature[0] or previous[1] != signature[1]:
            _pending[key] = (signature[0], signature[1], 0)
            continue
        count = previous[2] + 1
        _pending[key] = (signature[0], signature[1], count)
        if count < 1 or now - stat.st_mtime < 3:
            continue

        digest = file_hash(path)
        entry = state["hashes"].get(digest)
        if entry and entry.get("status") == "ok":
            log(f"[skip] {path.name}: уже обработан ранее")
            try:
                move_to(DONE_DIR, path)
            except OSError as exc:
                log(f"[warn] не удалось перенести {path.name}: {exc}")
            sidecar_for(path).unlink(missing_ok=True)
            _pending.pop(key, None)
            continue
        if entry and entry.get("status") == "error":
            # A file that returned from «Ошибки» must be retried, not skipped:
            # the old code remembered hashes for failed imports too.
            log(f"[retry] {path.name}: предыдущая ошибка — пробую снова")

        if sidecar_for(path).exists():
            if handle_sidecar(path, digest, state, owner):
                continue

        age = now - stat.st_mtime
        if age < FALLBACK_MIN * 60:
            waiting += 1
            continue

        who = owner
        log(f"[new] {path.name} ({stat.st_size / 1024:.0f} КБ, {who}) — ПК не распознал, делаю сам")
        handle_file(path, digest, state, owner)

    if waiting and time.time() - _last_wait_log > 300:
        log(f"[info] жду распознавания на ПК: файлов {waiting}")
        _last_wait_log = time.time()


def main() -> None:
    log("Автоимпорт чеков запущен")
    log(f"  папка:   {INBOX}")
    log(f"  JSON ПК: {RAW_DIR}")
    log(f"  API:     {API}")
    fallback = "сразу" if FALLBACK_MIN <= 0 else f"через {FALLBACK_MIN:g} мин"
    log(f"  опрос:   {POLL} с, своё распознавание {fallback}")
    state = load_state()
    try:
        while True:
            try:
                scan(state)
            except Exception as exc:  # цикл не должен падать
                log(f"[error] {exc}")
            time.sleep(POLL)
    except KeyboardInterrupt:
        log("Остановлено.")


if __name__ == "__main__":
    main()
