"""Shared helpers: data directories, URL normalisation, page titles, JSONL and CSV I/O, progress messages."""
import csv
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

_data_root = Path("data")


def set_data_root(path: str | Path) -> None:
    global _data_root
    _data_root = Path(path)


def data_root() -> Path:
    return _data_root


def now() -> str:
    """Local date and time with its UTC offset, e.g. 2026-10-11T13:05+02:00 - when a run, a report
    or an export was made."""
    return datetime.now().astimezone().isoformat(timespec="minutes")


def shown(stamp: str) -> str:
    """2026-10-11T13:05+02:00 → 2026-10-11 13:05 (the local time it was made)."""
    return stamp[:16].replace("T", " ")


def bare_host(host: str) -> str:
    host = host.strip().lower().split(":")[0]
    if any(ord(c) > 127 for c in host):
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            pass
    return host[4:] if host.startswith("www.") else host


def data_dir(domain: str) -> Path:
    d = _data_root / bare_host(domain.removeprefix("https://").removeprefix("http://").strip("/"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def norm_url(url: str) -> str:
    """Comparison key: no www, query or fragment, consistent trailing slash."""
    p = urlsplit(url)
    path = p.path or "/"
    if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path += "/"
    return f"{bare_host(p.netloc)}{path}"


def is_internal(url: str, domain: str) -> bool:
    return bare_host(urlsplit(url).netloc) == bare_host(domain)


def is_archive(url: str, cfg: dict) -> bool:
    """Tag, author, date and paged archives (archive_patterns in config.json) - never link targets;
    categories are not archives."""
    return any(re.search(pattern, urlsplit(url).path) for pattern in cfg.get("archive_patterns", []))


def site_suffixes(pages: list[dict]) -> set[str]:
    """Title endings repeated across many pages (e.g. ' - Site name')."""
    c = Counter()
    for p in pages:
        m = re.search(r"\s[-–|]\s[^-–|]+$", p["title"])
        if m:
            c[m.group(0)] += 1
    return {s for s, n in c.items() if n >= max(3, 0.1 * len(pages))}


def clean_title(title: str, suffixes: set[str]) -> str:
    for s in suffixes:
        if title.endswith(s):
            return title[: -len(s)].strip()
    return title


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8", mode: int | None = None) -> None:
    """Writes text via a sibling temporary file + os.replace so an interrupted write never truncates
    or corrupts the target file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if mode is not None and os.name == "posix":
            os.chmod(fd, mode)
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
            f.flush()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows, bad = [], 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(row, dict):
                rows.append(row)
            else:
                bad += 1
    if bad:
        print(f"  ! {path}: skipped {bad} malformed line{'s' if bad != 1 else ''}", file=sys.stderr)
    return rows


def append_jsonl(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


def write_jsonl(path: Path, rows: list[dict]) -> None:
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    atomic_write_text(path, body, encoding="utf-8")


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    # utf-8-sig so Excel and Numbers show non-ASCII characters correctly
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
            f.flush()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def parallel(fn, items: list, workers: int):
    """(item, result, error) for each item as its call finishes. Leaving the loop early - Ctrl+C,
    or the caller stopping on a bad key - cancels the calls not started yet instead of waiting for
    the whole queue: every call to a paid API costs money."""
    ex = ThreadPoolExecutor(max_workers=workers)
    futures = {ex.submit(fn, item): item for item in items}
    try:
        for fut in as_completed(futures):
            try:
                yield futures[fut], fut.result(), None
            except Exception as e:  # noqa: BLE001 - handed to the caller, which decides
                yield futures[fut], None, e
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


class Progress:
    """Prints "label: done/total unit" every 10%, at least every 5 seconds and at the end, so long
    steps never look stuck."""

    def __init__(self, label: str, total: int, unit: str):
        self.label, self.total, self.unit, self.done = label, total, unit, 0
        self.every = max(1, total // 10)
        self.last = time.monotonic()

    def step(self, n: int = 1) -> None:
        before, self.done = self.done, self.done + n
        now = time.monotonic()
        if self.done // self.every > before // self.every or self.done == self.total or now - self.last >= 5:
            print(f"  {self.label}: {self.done}/{self.total} {self.unit}")
            self.last = now
