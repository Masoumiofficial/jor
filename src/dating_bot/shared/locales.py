"""Translation files loader.

UI strings live in ``locales/<locale>.json`` at the repository root — never
hard-coded in handlers.  English is structurally ready; Persian is the
default locale for MVP.
"""

from __future__ import annotations

import json
from pathlib import Path


def _locales_root() -> Path:
    here = Path(__file__).resolve()
    # src/dating_bot/shared/ -> project root is three levels up from src/
    candidates = [
        Path.cwd() / "locales",
        here.parents[2] / "locales",  # src/locales (if ever packaged so)
        here.parents[3] / "locales",  # repo root
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[-1]


class LocaleLoader:
    def __init__(self, locales_dir: Path | None = None, default_locale: str = "fa") -> None:
        self._dir = locales_dir or _locales_root()
        self.default_locale = default_locale
        self._cache: dict[str, dict[str, str]] = {}

    def _load(self, locale: str) -> dict[str, str]:
        if locale not in self._cache:
            path = self._dir / f"{locale}.json"
            if not path.is_file():
                # Fall back to the default locale rather than crashing a handler.
                if locale != self.default_locale:
                    return self._load(self.default_locale)
                raise FileNotFoundError(f"locale file missing: {path}")
            self._cache[locale] = json.loads(path.read_text(encoding="utf-8"))
        return self._cache[locale]

    def t(self, key: str, locale: str | None = None, **params: object) -> str:
        messages = self._load(locale or self.default_locale)
        template = messages.get(key)
        if template is None:
            if (locale or self.default_locale) != self.default_locale:
                return self.t(key, self.default_locale, **params)
            raise KeyError(f"missing locale key: {key}")
        return template.format(**params) if params else template

    def available_locales(self) -> list[str]:
        if not self._dir.is_dir():
            return []
        return sorted(p.stem for p in self._dir.glob("*.json"))

    def keys(self, locale: str) -> set[str]:
        return set(self._load(locale))
