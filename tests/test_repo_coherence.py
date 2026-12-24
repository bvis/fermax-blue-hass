"""Guards that keep version, Python and translation declarations in sync."""

import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml
from homeassistant.components.homeassistant.triggers import state as state_trigger
from homeassistant.core import HomeAssistant

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "fermax_blue"
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())
PYTHON_FLOOR = PYPROJECT["project"]["requires-python"].removeprefix(">=")


def _keys(data: dict, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in data.items():
        keys.add(prefix + key)
        if isinstance(value, dict):
            keys |= _keys(value, f"{prefix}{key}.")
    return keys


def test_manifest_is_the_only_place_with_the_version() -> None:
    """A second copy in pyproject.toml sat at 0.9.0 for seventeen releases."""
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    assert re.fullmatch(r"\d+\.\d+\.\d+(-beta\.\d+)?", manifest["version"])
    assert "version" not in PYPROJECT["project"]
    assert PYPROJECT["project"]["dynamic"] == ["version"]


def test_python_floor_is_the_same_everywhere() -> None:
    ruff = tomllib.loads((ROOT / "ruff.toml").read_text())
    assert ruff["target-version"] == "py" + PYTHON_FLOOR.replace(".", "")
    # mypy takes the interpreter of the image it runs in (3.13 and 3.14 in CI),
    # so a pinned version here would check one of them as if it were the other
    assert "python_version" not in PYPROJECT["tool"]["mypy"]


def test_changelog_has_a_section_for_the_manifest_version() -> None:
    """One section per release, betas included: `## [X.Y.Z] - unreleased` until stable."""
    base = json.loads((COMPONENT / "manifest.json").read_text())["version"].split("-")[0]
    assert f"\n## [{base}] - " in (ROOT / "CHANGELOG.md").read_text()


def test_readme_states_the_hacs_minimum() -> None:
    year, month, _ = json.loads((ROOT / "hacs.json").read_text())["homeassistant"].split(".")
    assert f"Home Assistant **{year}.{month} or newer**" in (ROOT / "README.md").read_text()


@pytest.mark.parametrize(
    "locale", sorted(p.stem for p in (COMPONENT / "translations").glob("*.json"))
)
def test_translation_keys_match_strings(locale: str) -> None:
    source = _keys(json.loads((COMPONENT / "strings.json").read_text()))
    target = _keys(json.loads((COMPONENT / "translations" / f"{locale}.json").read_text()))
    assert source == target


def test_every_named_entity_has_an_icon() -> None:
    names = json.loads((COMPONENT / "strings.json").read_text())["entity"]
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    assert {(p, key) for p in names for key in names[p]} == {
        (p, key) for p in icons for key in icons[p]
    }


class _Loader(yaml.SafeLoader):
    """Reads a blueprint, each `!input x` as the entity the test drives."""


_Loader.add_constructor("!input", lambda _loader, _node: "event.doorbell")


def _doorbell_triggers() -> dict[str, dict]:
    triggers = {}
    for source in sorted((ROOT / "blueprints").glob("*.yaml")):
        for document in yaml.load_all(source.read_text(), _Loader):
            for trigger in document.get("trigger") or document.get("triggers") or []:
                if trigger.get("entity_id") == "event.doorbell":
                    triggers[source.stem] = trigger
    readme = (ROOT / "README.md").read_text()
    example = readme.split("### Flash lights when doorbell rings")[1].split("```")[1]
    triggers["README"] = yaml.safe_load(example.removeprefix("yaml"))["automation"][0]["trigger"][0]
    return triggers


@pytest.mark.parametrize(("name", "trigger"), _doorbell_triggers().items())
async def test_doorbell_automations_hear_every_ring_and_no_restart(
    name: str, trigger: dict, tmp_path: Path
) -> None:
    config = {k: v for k, v in trigger.items() if k not in ("trigger", "platform")}
    config |= {"platform": "state", "entity_id": "event.doorbell"}
    hass = HomeAssistant(str(tmp_path))
    rings = []

    async def _ring(variables: dict, _context: object = None) -> None:
        rings.append(variables["trigger"]["to_state"].state)

    async def _bell(*states: str) -> None:
        for state in states:
            hass.states.async_set("event.doorbell", state)
            await hass.async_block_till_done()

    config = await state_trigger.async_validate_trigger_config(
        hass, state_trigger.TRIGGER_STATE_SCHEMA(config)
    )
    info = {"trigger_data": {"id": "0", "idx": "0", "alias": None}, "variables": {}, "name": name}
    detach = await state_trigger.async_attach_trigger(
        hass, config, _ring, {**info, "domain": "automation", "home_assistant_start": False}
    )
    try:
        await _bell("unavailable", "unknown", "2026-01-01T10:00:00")
        assert rings == ["2026-01-01T10:00:00"]  # the first ring ever
        await _bell("unavailable", "2026-01-01T10:00:00")
        assert len(rings) == 1  # a restart restores the last ring
        await _bell("2026-01-01T11:00:00")
        assert len(rings) == 2
    finally:
        detach()
        await hass.async_stop(force=True)
