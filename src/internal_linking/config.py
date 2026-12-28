"""Thresholds and limits. Defaults ship with the package (config.json next to this file);
a config.json in the working directory, or one passed with --config, overrides them.

Decision models score the same pair differently (Gemini Decision 2 rarely goes above 0.95, Jev
often does), so the packaged file also holds, under "models", the defaults that differ for a model."""
import json
import re
from pathlib import Path

from .common import atomic_write_text

DEFAULT_PATH = Path(__file__).with_name("config.json")


def config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    local = Path.cwd() / "config.json"
    return local if local.exists() else DEFAULT_PATH


def default_config(model: str | None = None) -> dict:
    """The packaged defaults, with those of the given decision model (jev_version()) on top."""
    cfg = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    by_model = cfg.pop("models", {})
    cfg.update(by_model.get(re.sub(r"-\d{8}$", "", model or ""), {}))  # a dated snapshot is the same model
    return cfg


def run_model(ddir: Path) -> str:
    """The decision model behind the saved results of a domain ("" when run.json does not say)."""
    path = ddir / "run.json"
    return json.loads(path.read_text(encoding="utf-8")).get("model", "") if path.exists() else ""


def load_config(explicit: str | None = None, model: str | None = None) -> dict:
    cfg = default_config(model)
    path = config_path(explicit)
    if explicit and not path.exists():
        print(f"  ! {path} does not exist yet - using the default thresholds")
    if path != DEFAULT_PATH and path.exists():
        try:
            own = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise RuntimeError(f"{path} is not valid JSON ({e}) - fix it or delete it to use the defaults") from None
        if not isinstance(own, dict):
            raise RuntimeError(f"{path} must hold an object like {{\"score_min\": 0.9}}")
        cfg.update(own)
    return cfg


def save_config(cfg: dict, explicit: str | None = None) -> Path:
    """Writes to --config or ./config.json - never over the packaged defaults."""
    path = Path(explicit) if explicit else Path.cwd() / "config.json"
    atomic_write_text(path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
