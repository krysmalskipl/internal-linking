"""Page embeddings: how close in meaning two pages are, for every link and for the link graph.

Every crawled page is turned into one vector - its title, H1, meta description and the start of
its content - by an embedding model on OpenRouter (qwen/qwen3-embedding-8b, 768 dimensions;
EMBEDDING_MODEL / EMBEDDING_DIMENSIONS override). Vectors are L2-normalised, so the dot product of
two pages is their cosine similarity: about 1 for pages on the same subject, lower the further
apart they are. They are cached in a compact SQLite binary store (data/<domain>/embeddings.db,
automatically migrating any existing embeddings.jsonl), keyed by model, dimensions and the embedded
text, so re-runs only pay for new or changed pages.

The vectors give:
- `similarity` on every suggestion (source page ↔ target page), an optional threshold
  (`similarity_min` in config.json) and a filter in the report,
- the report's link graph: a topic map (t-SNE of the vectors, or PCA on very small / very large
  sites - pages close on the map are close in meaning), the similarity of every link today and
  every new link, and per page the closest pages it is not linked with yet.
"""
import argparse
import hashlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np

from .common import Progress, data_dir, parallel, read_jsonl
from .jev.client import JevError, api_key, load_dotenv, post

API_URL_DEFAULT = "https://openrouter.ai/api/v1/embeddings"
MODEL_DEFAULT = "qwen/qwen3-embedding-8b"  # 4096 dimensions natively, Matryoshka-trained
DIMENSIONS_DEFAULT = 768
BATCH = 20           # texts per request - the per-request limit of Qwen embedding providers
MAX_CHARS = 8000     # title, H1, description and the start of the content (~2000 tokens) set the topic
NEAREST = 5          # closest pages per page kept for the report
TSNE_MAX_PAGES = 2000
_SQL_CHUNK = 900     # below SQLite's default 999 variable limit
CACHE_DB = "embeddings.db"


def settings() -> tuple[str, int]:
    load_dotenv()
    return (os.environ.get("EMBEDDING_MODEL", MODEL_DEFAULT),
            int(os.environ.get("EMBEDDING_DIMENSIONS", DIMENSIONS_DEFAULT)))


def page_text(page: dict) -> str:
    """What is embedded for a page: what it is called and what it says, template blocks excluded."""
    parts = (page.get("title", ""), page.get("h1", ""), page.get("meta", ""), page.get("text", ""))
    return "\n".join(p for p in parts if p)[:MAX_CHARS]


def cache_key(text: str, model: str, dims: int) -> str:
    return hashlib.sha1(f"{model}\n{dims}\n{text}".encode()).hexdigest()


def unit(vector: list[float], dims: int) -> np.ndarray:
    """The first `dims` values, L2-normalised. Qwen embeddings are trained Matryoshka-style, so a
    prefix is itself a valid smaller embedding - this keeps the size right when a provider ignores
    the `dimensions` parameter."""
    v = np.asarray(vector[:dims], dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n else v


def request(texts: list[str], model: str, dims: int) -> tuple[list[list[float]], float]:
    """One API call for up to BATCH texts → (vectors in input order, cost in USD)."""
    url = os.environ.get("EMBEDDING_API_URL", API_URL_DEFAULT)
    resp = post(url, {"model": model, "input": texts, "dimensions": dims})
    data = sorted(resp.get("data") or [], key=lambda d: d.get("index", 0))
    if len(data) != len(texts):
        raise JevError(f"embeddings: {len(data)} vectors for {len(texts)} texts - {str(resp)[:300]}")
    return [d["embedding"] for d in data], float((resp.get("usage") or {}).get("cost") or 0)


def _db_path(cache_path: Path) -> Path:
    return cache_path.with_suffix(".db") if cache_path.suffix == ".jsonl" else cache_path


def _legacy_jsonl(cache_path: Path) -> Path:
    return cache_path.with_suffix(".jsonl")


def _open_store(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS vectors ("
        "key TEXT PRIMARY KEY, url TEXT NOT NULL, model TEXT NOT NULL, dims INTEGER NOT NULL, vec BLOB NOT NULL)"
    )
    return conn


def _migrate_legacy(conn: sqlite3.Connection, jsonl_path: Path) -> None:
    """Imports any vectors from a legacy .jsonl cache once per file (mtime, size)."""
    if not jsonl_path.exists():
        return
    st = jsonl_path.stat()
    sig = f"{st.st_mtime_ns}:{st.st_size}"
    row = conn.execute("SELECT v FROM meta WHERE k = 'legacy_sig'").fetchone()
    if row and row[0] == sig:
        return
    rows = []
    for r in read_jsonl(jsonl_path):
        k, v = r.get("key"), r.get("vector")
        if isinstance(k, str) and isinstance(v, list) and v:
            arr = np.asarray(v, dtype=np.float32)
            rows.append((k, str(r.get("url", "")), str(r.get("model", "")), len(arr), arr.tobytes()))
    with conn:
        if rows:
            conn.executemany(
                "INSERT OR IGNORE INTO vectors (key, url, model, dims, vec) VALUES (?, ?, ?, ?, ?)", rows
            )
        conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('legacy_sig', ?)", (sig,))


def _fetch_cached(conn: sqlite3.Connection, keys: list[str], dims: int) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    for i in range(0, len(keys), _SQL_CHUNK):
        chunk = keys[i:i + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        for k, blob in conn.execute(f"SELECT key, vec FROM vectors WHERE key IN ({placeholders})", chunk):
            out[k] = unit(np.frombuffer(blob, dtype=np.float32), dims)
    return out


def _cached_key_set(conn: sqlite3.Connection, keys: list[str]) -> set[str]:
    found: set[str] = set()
    for i in range(0, len(keys), _SQL_CHUNK):
        chunk = keys[i:i + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        for (k,) in conn.execute(f"SELECT key FROM vectors WHERE key IN ({placeholders})", chunk):
            found.add(k)
    return found


def cached_count(cache_path: Path) -> int:
    """Number of vectors stored in a domain's SQLite vector cache (including any legacy JSONL)."""
    db = _db_path(cache_path)
    legacy = _legacy_jsonl(cache_path)
    if not db.exists() and not legacy.exists():
        return 0
    with closing(_open_store(db)) as conn:
        _migrate_legacy(conn, legacy)
        return int(conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0])


def embed_texts(texts: dict[str, str], cache_path: Path, workers: int = 4, compute: bool = True,
                unit_name: str = "pages") -> tuple[dict[str, np.ndarray], float]:
    """name → unit vector for every text, and the cost of the new ones. Only texts not in the cache
    are sent; with compute=False nothing is sent and only cached vectors are returned."""
    model, dims = settings()
    keys, todo_texts = {}, {}
    for name, text in texts.items():
        keys[name] = k = cache_key(text, model, dims)
        todo_texts.setdefault(k, (text, name))
    db, legacy = _db_path(cache_path), _legacy_jsonl(cache_path)
    if not compute and not db.exists() and not legacy.exists():
        return {}, 0.0
    if not todo_texts:
        return {}, 0.0

    with closing(_open_store(db)) as conn:
        _migrate_legacy(conn, legacy)
        cache = _fetch_cached(conn, list(todo_texts), dims)
        todo = [k for k in todo_texts if k not in cache] if compute else []
        cost = 0.0
        if todo:
            api_key()  # fail fast with a clear message when the key is missing
            print(f"embedding {len(todo)} {unit_name} with {model} ({dims} dimensions, {len(todo_texts) - len(todo)} cached)...")
            batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
            progress = Progress("embedded", len(todo), unit_name)
            with closing(parallel(lambda b: request([todo_texts[k][0] for k in b], model, dims), batches, workers)) as results:
                for batch, result, err in results:
                    if err is not None:
                        raise err  # the batches not sent yet are cancelled; the ones done stay cached
                    vectors, batch_cost = result
                    rows = []
                    for k, v in zip(batch, vectors):
                        vec = unit(v, dims)
                        cache[k] = vec
                        rows.append((k, todo_texts[k][1], model, len(vec), vec.astype(np.float32).tobytes()))
                    with conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO vectors (key, url, model, dims, vec) VALUES (?, ?, ?, ?, ?)", rows
                        )
                    cost += batch_cost
                    progress.step(len(batch))
            print(f"embeddings: {len(todo)} new {unit_name}, {len(todo_texts) - len(todo)} cached, cost ${cost:.4f}")
        return {name: cache[k] for name, k in keys.items() if k in cache}, cost


def count_new_texts(texts: list[str], cache_path: Path) -> int:
    """Texts a run would send to the embeddings API (for --dry-run)."""
    model, dims = settings()
    wanted = list({cache_key(t, model, dims) for t in texts})
    if not wanted:
        return 0
    db, legacy = _db_path(cache_path), _legacy_jsonl(cache_path)
    if not db.exists() and not legacy.exists():
        return len(wanted)
    with closing(_open_store(db)) as conn:
        _migrate_legacy(conn, legacy)
        return len(wanted) - len(_cached_key_set(conn, wanted))


def embed_pages(pages: list[dict], ddir: Path, workers: int = 4,
                compute: bool = True) -> tuple[dict[str, np.ndarray], float]:
    """URL → unit vector for every page, and the cost of the new ones (cached in embeddings.db)."""
    return embed_texts({p["url"]: page_text(p) for p in pages}, ddir / CACHE_DB, workers, compute)


def count_new(pages: list[dict], ddir: Path) -> int:
    """Pages a run would send to the embeddings API (for --dry-run)."""
    return count_new_texts([page_text(p) for p in pages], ddir / CACHE_DB)


def similarity(vectors: dict[str, np.ndarray], a: str, b: str) -> float | None:
    va, vb = vectors.get(a), vectors.get(b)
    return None if va is None or vb is None else round(float(va @ vb), 3)


def add_similarity(rows: list[dict], vectors: dict[str, np.ndarray]) -> None:
    """`similarity` (cosine of the source and target pages) on every row both pages have a vector for."""
    for r in rows:
        s = similarity(vectors, r["source_url"], r["target_url"])
        if s is not None:
            r["similarity"] = s


def topic_map(m: np.ndarray, seed: int = 0) -> np.ndarray:
    """2D positions in [-1, 1] where pages close in meaning sit close together: t-SNE (on the
    first 50 principal components) for typical sites, fast PCA for very small (<12) or very large
    (>TSNE_MAX_PAGES) sites."""
    from sklearn.decomposition import PCA
    from sklearn.manifold import TSNE

    n = len(m)
    if n < 3:
        return np.array([[-0.5, 0.0], [0.5, 0.0]][:n])
    if n < 12 or n > TSNE_MAX_PAGES:  # t-SNE needs more points than perplexity and gets slow at 2k+ pages
        xy = PCA(2, random_state=seed).fit_transform(m)
    else:
        x = PCA(min(50, n - 1, m.shape[1]), random_state=seed).fit_transform(m)
        iters = 500 if n > 800 else 1000
        xy = TSNE(2, perplexity=min(30.0, (n - 1) / 3), init="pca", max_iter=iters, random_state=seed).fit_transform(x)
    xy = xy - xy.mean(axis=0)
    return xy / (np.abs(xy).max() or 1)


def nearest(m: np.ndarray, k: int, skip: list[set[int]], group: list[str]) -> list[list[tuple[int, float]]]:
    """For every page, the k most similar pages in the same group (language version) that are not
    in skip[i] (pages it is already linked with): [(index, similarity), ...], best first."""
    n, out = len(m), []
    groups = np.asarray(group)
    for start in range(0, n, 512):  # in blocks, so large sites never hold an n × n matrix
        sims = m[start:start + 512] @ m.T
        for r, row in enumerate(sims):
            i = start + r
            row[i] = -np.inf
            row[np.fromiter(skip[i], dtype=int, count=len(skip[i]))] = -np.inf
            row[groups != groups[i]] = -np.inf
            top = np.argpartition(-row, k)[:k] if n > k else np.arange(n)
            top = sorted(top, key=lambda j: -row[j])
            out.append([(int(j), round(float(row[j]), 3)) for j in top if np.isfinite(row[j])])
    return out


def embed_command(args) -> None:
    """`embed`: vectors for the saved pages, then the report rebuilt - no crawl, no Jev calls."""
    from . import report  # report uses this module for the graph

    ready = []
    for domain in args.domain:
        ddir = data_dir(domain)
        pages = read_jsonl(ddir / "pages.jsonl")
        if not pages:
            print(f"! {domain}: no pages.jsonl - run `internal-linking run --domain {domain}` first")
            continue
        vectors, _ = embed_pages(pages, ddir, args.workers)
        print(f"{domain}: {len(vectors)} of {len(pages)} pages have a vector → {ddir / CACHE_DB}")
        ready.append(domain)
    if ready:
        report.rebuild(argparse.Namespace(**{**vars(args), "domain": ready}))
    if len(ready) < len(args.domain):
        raise SystemExit(1)


def add_parser(sub) -> None:
    p = sub.add_parser("embed", help="embed the saved pages (similarity, link graph) and rebuild the report")
    p.add_argument("--domain", action="append", required=True, help="domain (repeatable)")
    p.add_argument("--max-links", type=int, help="default links-per-page filter in the report")
    p.add_argument("--workers", type=int, default=4, help="parallel embedding requests")
    p.set_defaults(func=embed_command)
