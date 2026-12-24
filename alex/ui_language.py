"""QoL-17: the language of the screens, per PC (docs/language-and-units.md#french).

Kept in the per-user ``config.json`` next to the athletes and the AI access mode (``ui_language``; omitted = ``auto``:
the browser's language decides, French for ``fr*``, else English). It is a personal display choice: it is never written
to ``workspace.json``, share files, the ``.ics`` or anything sent to Garmin.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from alex.store import check_config, config_dir, read_config, write_config

KEY = "ui_language"
LANGUAGES = ("en", "fr")
AUTO = "auto"


def _cfg(cfg_dir: Optional[Union[str, Path]]) -> Path:
    return Path(cfg_dir) if cfg_dir is not None else config_dir()


def get_language(cfg_dir: Optional[Union[str, Path]] = None) -> str:
    v = read_config(_cfg(cfg_dir)).get(KEY)
    return v if v in LANGUAGES else AUTO


def set_language(language: str, cfg_dir: Optional[Union[str, Path]] = None) -> str:
    """Write the choice into ``config.json`` (the other keys kept); ``auto`` removes it. ``ValueError`` if unknown."""
    if language not in LANGUAGES and language != AUTO:
        raise ValueError(f"the language is one of auto, {', '.join(LANGUAGES)}")
    cfg = _cfg(cfg_dir)
    check_config(cfg)
    data = read_config(cfg)
    if language == AUTO:
        data.pop(KEY, None)
    else:
        data[KEY] = language
    write_config(cfg, data)
    return language
