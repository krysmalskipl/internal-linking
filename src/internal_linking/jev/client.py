"""API client: typed decisions (TypeSafe, OpenRouter Decisions API v1, or Google AI Studio) and,
through post(), the OpenRouter embeddings / chat APIs.

Provider resolution for decisions:
- TypeSafe directly when DECISION_PROVIDER=typesafe or (no DECISION_PROVIDER and TYPESAFE_API_KEY is set),
- Google AI Studio directly when DECISION_PROVIDER=google or (no DECISION_PROVIDER, GEMINI_API_KEY is set,
  and either OPENROUTER_API_KEY is unset or DECISION_MODEL/JEV_MODEL names a Gemini decision model),
- OpenRouter otherwise (OPENROUTER_API_KEY, default endpoint /api/v1/decisions).

Embeddings and fan-out sub-queries always use OpenRouter. Raises exceptions instead of exiting and
retries on 429 / 5xx. Keys come from the environment or a .env file in the working directory.
"""
import json
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

API_URL_DEFAULT = "https://openrouter.ai/api/v1/decisions"
MODEL_DEFAULT = "typesafe/jev-1.13"
TYPESAFE_URL_DEFAULT = "https://api.typesafe.ai/v1/systemone"
TYPESAFE_MODEL_DEFAULT = "jev-1.13.0"  # the same Jev version as typesafe/jev-1.13 on OpenRouter
GEMINI_URL_DEFAULT = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_MODEL_DEFAULT = "gemini-decision-2"
RETRY_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 523, 524}  # 52x: Cloudflare edge errors
HINTS = {401: "missing or invalid key", 402: "no credits left on the account", 403: "the key may not use this model",
         404: "model or endpoint not found - check DECISION_MODEL / JEV_MODEL / EMBEDDING_MODEL and the API URL in .env",
         429: "rate limited"}
FATAL_STATUSES = {401, 402, 403, 404}  # every further call would fail the same way
MAX_WAIT = 60                         # longest Retry-After honoured, in seconds

_ORIG_POST = requests.post
_local = threading.local()
_dotenv_lock = threading.Lock()
_dotenv_cache: dict[Path, tuple[int, int]] = {}


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=64)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        _local.session = s
    return s


class JevError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def fatal(self) -> bool:
        """A key, credit or model problem: stop instead of paying for calls that will all fail."""
        return self.status in FATAL_STATUSES


class FatalApiError(JevError):
    """A key, credit or model problem: ends the whole run, not just the domain being processed."""


def load_dotenv(path: Path | None = None) -> None:
    """Reads KEY=value lines from .env; variables already set in the shell take precedence.
    Cached per (path, mtime, size) so repeated env() calls do not re-read disk."""
    target = (path or Path.cwd() / ".env").resolve()
    try:
        st = target.stat()
    except OSError:
        return
    sig = (st.st_mtime_ns, st.st_size)
    with _dotenv_lock:
        if _dotenv_cache.get(target) == sig:
            return
        for line in target.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
        _dotenv_cache[target] = sig


def env(name: str) -> str:
    load_dotenv()
    return os.environ.get(name, "").strip()


def api_key() -> str:
    """The OpenRouter key (embeddings, fan-out sub-queries, and decisions routed via OpenRouter)."""
    key = env("OPENROUTER_API_KEY")
    if not key:
        raise JevError("OPENROUTER_API_KEY is not set. Put it in .env in the working directory "
                       "(OPENROUTER_API_KEY=sk-or-...) or export it.")
    return key


def _requested_model(get: Callable[[str], str] = env) -> str:
    return get("DECISION_MODEL") or get("JEV_MODEL")


def jev_provider(get: Callable[[str], str] = env) -> str:
    explicit = get("DECISION_PROVIDER").lower()
    if explicit == "typesafe":
        return "TypeSafe"
    if explicit == "google":
        return "Google"
    if explicit == "openrouter":
        return "OpenRouter"
    if get("TYPESAFE_API_KEY"):
        return "TypeSafe"
    requested = _requested_model(get)
    if get("GEMINI_API_KEY") and (not get("OPENROUTER_API_KEY") or requested.startswith(("gemini-", "google/gemini-"))):
        return "Google"
    return "OpenRouter"


def jev_version(get: Callable[[str], str] = env) -> str:
    """Canonical decision model version shared across providers (typesafe/jev-1.13 and jev-1.13.0
    are both jev-1.13; google/gemini-decision-2 and gemini-decision-2 are both gemini-decision-2).
    Part of the answer cache key, and picks the default thresholds (config.py). `get` reads a
    setting; the panel passes its own, because env() copies .env into the process."""
    provider = jev_provider(get)
    if provider == "TypeSafe":
        model = get("TYPESAFE_MODEL") or TYPESAFE_MODEL_DEFAULT
    elif provider == "Google":
        model = get("GEMINI_MODEL") or _requested_model(get) or GEMINI_MODEL_DEFAULT
    else:
        model = _requested_model(get) or MODEL_DEFAULT
    model = model.removeprefix("typesafe/").removeprefix("google/")
    return re.sub(r"(\.0)+$", "", model)


def cost_per_pair(model: str | None = None) -> float:
    """Rough USD estimate per judged pair for --dry-run (~1,400-1,900 input tokens, 0 billed output tokens)."""
    m = (model or jev_version()).lower()
    if "gemini-decision" in m:
        return 0.00014
    if "jev-1.16" in m:
        return 0.00008  # regular post-promo $0.042/1M rate from Jan 1, 2027 (Dec 2026 promo is ~$0.00004)
    return 0.00008


def jev_endpoint() -> tuple[str, str, str]:
    """(url, model, key) for the decision model provider."""
    provider = jev_provider()
    if provider == "TypeSafe":
        key = env("TYPESAFE_API_KEY")
        if not key:
            raise JevError("DECISION_PROVIDER=typesafe requires TYPESAFE_API_KEY in .env or the environment.")
        return env("TYPESAFE_API_URL") or TYPESAFE_URL_DEFAULT, env("TYPESAFE_MODEL") or TYPESAFE_MODEL_DEFAULT, key
    if provider == "Google":
        key = env("GEMINI_API_KEY")
        if not key:
            raise JevError("DECISION_PROVIDER=google requires GEMINI_API_KEY in .env or the environment.")
        model = (env("GEMINI_MODEL") or _requested_model() or GEMINI_MODEL_DEFAULT).removeprefix("google/")
        return env("GEMINI_API_URL") or GEMINI_URL_DEFAULT, model, key
    if not env("OPENROUTER_API_KEY"):
        raise JevError("No key for the decision model. Put TYPESAFE_API_KEY (from console.typesafe.ai), "
                       "GEMINI_API_KEY (from aistudio.google.com/apikey), or OPENROUTER_API_KEY "
                       "in .env in the working directory, or export it.")
    url = env("DECISION_API_URL") or env("JEV_API_URL") or API_URL_DEFAULT
    model = _requested_model() or MODEL_DEFAULT
    return url, model, api_key()


def _google_questions(questions: dict) -> dict:
    """Translates noul criteria keys ('true'/'false') to Google's 'true_description'/'false_description'."""
    out = {}
    for qid, q in questions.items():
        if q.get("type") == "noul" and isinstance(q.get("criteria"), dict):
            crit = dict(q["criteria"])
            if "true" in crit and "true_description" not in crit:
                crit["true_description"] = crit.pop("true")
            if "false" in crit and "false_description" not in crit:
                crit["false_description"] = crit.pop("false")
            out[qid] = {**q, "criteria": crit}
        else:
            out[qid] = q
    return out


def post(url: str, body: dict, key: str | None = None, retries: int = 4, timeout: int = 60,
         headers: dict | None = None) -> dict:
    """POST with bearer auth (the OpenRouter key by default) or custom headers; retries on 429, 5xx and network errors."""
    req_headers = headers if headers is not None else {
        "Authorization": f"Bearer {key or api_key()}",
        "Content-Type": "application/json",
        "X-Title": "internal-linking",
    }
    poster = _session().post if requests.post is _ORIG_POST else requests.post
    for attempt in range(retries + 1):
        try:
            r = poster(url, json=body, headers=req_headers, timeout=timeout)
        except requests.RequestException as e:
            if attempt == retries:
                raise JevError(f"Cannot reach the API ({url}): {short_error(e)}") from e
            wait = 2 ** attempt
        else:
            if r.ok:
                try:
                    return r.json()
                except ValueError:
                    raise JevError(f"The API answered with something other than JSON: {r.text[:200]}") from None
            if r.status_code not in RETRY_STATUSES or attempt == retries:
                if r.status_code == 400 and ("API_KEY_INVALID" in r.text or "API key not valid" in r.text):
                    raise JevError(f"API error 400 (invalid API key)\n{r.text[:500]}", 401)
                raise JevError(f"API error {r.status_code} ({HINTS.get(r.status_code, 'see the details')})\n{r.text[:500]}",
                               r.status_code)
            wait = retry_after(r) or 2 ** attempt
        time.sleep(wait)
    raise JevError("unreachable")


def retry_after(r: requests.Response) -> float | None:
    """Seconds the API asks to wait before the next call (Retry-After on 429 / 503), at most MAX_WAIT."""
    try:
        return min(max(float(r.headers.get("Retry-After", "")), 0), MAX_WAIT)
    except ValueError:
        return None


def short_error(e: Exception) -> str:
    """A network error in a few words instead of urllib3's nested message."""
    text = str(e)
    for needle, plain in (("NameResolution", "the domain does not resolve (DNS)"),
                          ("Failed to resolve", "the domain does not resolve (DNS)"),
                          ("getaddrinfo", "the domain does not resolve (DNS)"),
                          ("CERTIFICATE_VERIFY_FAILED", "invalid TLS certificate"),
                          ("Connection refused", "connection refused"),
                          ("timed out", "timed out"), ("Read timed out", "timed out")):
        if needle in text:
            return plain
    if isinstance(e, requests.exceptions.SSLError):
        return "TLS/SSL error"
    if isinstance(e, requests.exceptions.ConnectionError):
        return "no connection"
    return type(e).__name__


def decide(state: dict | str, questions: dict, retries: int = 4, timeout: int = 60) -> dict:
    url, model, key = jev_endpoint()
    if jev_provider() == "Google":
        inp = state if isinstance(state, str) else json.dumps(state, ensure_ascii=False)
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        return post(url, {"model": model, "input": inp, "questions": _google_questions(questions)},
                    key=key, retries=retries, timeout=timeout, headers=headers)
    return post(url, {"model": model, "state": state, "questions": questions}, key, retries, timeout)
