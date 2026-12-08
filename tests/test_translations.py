"""Every translation carries exactly the strings strings.json defines.

Home Assistant shows a key that a translation lacks as the raw key, and a
placeholder a translation drops or misspells either vanishes from the text or
fails to format. Neither shows up until someone opens that dialog in that
language, so the shape is checked here instead.
"""

import json
import re
from pathlib import Path

import pytest

COMPONENT = Path(__file__).parent.parent / "custom_components" / "dashboard_assistant"
TRANSLATIONS = COMPONENT / "translations"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _leaves(tree: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_leaves(value, path))
        else:
            out[path] = value
    return out


SOURCE = _leaves(json.loads((COMPONENT / "strings.json").read_text()))


def test_german_is_offered() -> None:
    assert (TRANSLATIONS / "de.json").is_file()


@pytest.mark.parametrize(
    "path", sorted(TRANSLATIONS.glob("*.json")), ids=lambda p: p.name
)
def test_a_translation_has_every_string_and_no_other(path: Path) -> None:
    leaves = _leaves(json.loads(path.read_text()))
    assert sorted(leaves) == sorted(SOURCE)


@pytest.mark.parametrize(
    "path", sorted(TRANSLATIONS.glob("*.json")), ids=lambda p: p.name
)
def test_a_translation_keeps_every_placeholder(path: Path) -> None:
    leaves = _leaves(json.loads(path.read_text()))
    for key, text in SOURCE.items():
        assert set(PLACEHOLDER.findall(leaves[key])) == set(
            PLACEHOLDER.findall(text)
        ), key
