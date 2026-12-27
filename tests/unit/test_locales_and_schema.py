import re
from pathlib import Path

from dating_bot.domain.enums import CityMode, Gender, RelationshipGoal, SeekingGender
from dating_bot.domain.validation import GESTURES
from dating_bot.repositories.models import Base
from dating_bot.shared.locales import LocaleLoader

SRC = Path(__file__).resolve().parents[2] / "src" / "dating_bot"


def test_locale_key_parity(loader: LocaleLoader):
    assert loader.keys("fa") == loader.keys("en")


def test_all_static_locale_keys_referenced_in_code_exist(loader: LocaleLoader):
    pattern = re.compile(r"""\.t\(\s*["']([a-z][a-z0-9_.]*)["']""")
    referenced: set[str] = set()
    for path in SRC.rglob("*.py"):
        referenced.update(pattern.findall(path.read_text(encoding="utf-8")))
    missing = referenced - loader.keys("fa")
    assert not missing, f"missing fa keys: {sorted(missing)}"
    missing_en = referenced - loader.keys("en")
    assert not missing_en, f"missing en keys: {sorted(missing_en)}"


def test_dynamic_locale_keys_exist(loader: LocaleLoader):
    for gesture in GESTURES:
        loader.t(f"gesture.{gesture}", "fa")
        loader.t(f"gesture.{gesture}", "en")
    for value in list(Gender) + list(SeekingGender):
        if value.value != "any":
            loader.t(f"gender.{value.value}", "fa")
    for goal in RelationshipGoal:
        loader.t(f"goal.{goal.value}", "fa")
    for mode in CityMode:
        loader.t(f"pref.city_{mode.value}", "fa")
    for preset in ("18_25", "26_35", "36_50", "50_plus", "any"):
        loader.t(f"pref.age_{preset}", "fa")


def test_forbidden_columns_absent():
    forbidden = {
        "phone",
        "mobile",
        "phone_number",
        "national_id",
        "real_name",
        "latitude",
        "longitude",
        "exact_location",
        "telegram_id",
    }
    for table in Base.metadata.tables.values():
        names = {column.name for column in table.columns}
        assert not (names & forbidden), f"{table.name} contains forbidden columns {names & forbidden}"
        assert "telegram_id_enc" not in names or "telegram_id_hmac" in names
