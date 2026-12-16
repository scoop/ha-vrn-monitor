"""Push blueprint: valid for HA and notifies once per escalation."""

from pathlib import Path

import pytest
from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.template import Template
from homeassistant.util.yaml import load_yaml

BLUEPRINT = Path(__file__).parent.parent / "blueprints/automation/vrn_monitor/delay_notification.yaml"


@pytest.fixture
def automation_config() -> dict:
    bp = Blueprint(load_yaml(BLUEPRINT), expected_domain="automation", schema=AUTOMATION_BLUEPRINT_SCHEMA)
    inputs = BlueprintInputs(
        bp,
        {
            "use_blueprint": {
                "path": "vrn_monitor/delay_notification.yaml",
                "input": {"trips": ["sensor.hinweg_status"], "notify_device": "abc123"},
            }
        },
    )
    inputs.validate()
    return inputs.async_substitute()


def test_push_breaks_through_focus_by_default(automation_config):
    # iOS: time-sensitive notifications are delivered during a Focus (e.g. Sleep); Android ignores it
    assert automation_config["actions"][0]["data"] == {"push": {"interruption-level": "time-sensitive"}}


def test_interruption_level_input():
    bp = Blueprint(load_yaml(BLUEPRINT), expected_domain="automation", schema=AUTOMATION_BLUEPRINT_SCHEMA)
    inputs = BlueprintInputs(
        bp,
        {
            "use_blueprint": {
                "path": "vrn_monitor/delay_notification.yaml",
                "input": {
                    "trips": ["sensor.hinweg_status"],
                    "notify_device": "abc123",
                    "interruption_level": "active",
                },
            }
        },
    )
    inputs.validate()
    assert inputs.async_substitute()["actions"][0]["data"]["push"]["interruption-level"] == "active"


def test_inputs_substituted(automation_config):
    assert automation_config["triggers"][0]["entity_id"] == ["sensor.hinweg_status"]
    assert automation_config["variables"]["threshold"] == 5  # default
    assert automation_config["actions"][0]["device_id"] == "abc123"


def s(state, delay=None):
    return State("sensor.hinweg_status", state, {"delay_min": delay})


@pytest.mark.parametrize(
    ("old", "new", "notify"),
    [
        (s("no_realtime"), s("delayed", 5), True),
        (s("delayed", 4), s("delayed", 5), True),
        (s("delayed", 5), s("delayed", 7), False),  # already notified
        (s("delayed", 6), s("cancelled"), True),  # escalation
        (s("cancelled"), s("cancelled"), False),  # only checked_at changed
        (s("on_time", 0), s("delayed", 4), False),  # below threshold
        (None, s("cancelled"), True),  # trip just added
        (s("unavailable"), s("delayed", 6), False),  # reload after a config change
        (s("unknown"), s("cancelled"), False),
        (s("delayed", 9), s("inactive"), False),
    ],
)
async def test_condition(hass: HomeAssistant, automation_config, old, new, notify):
    tpl = Template(automation_config["conditions"][0]["value_template"], hass)
    result = tpl.async_render({"trigger": {"from_state": old, "to_state": new}, "threshold": 5})
    assert result is notify


async def test_message_renders(hass: HomeAssistant, automation_config):
    action = automation_config["actions"][0]
    state = State(
        "sensor.hinweg_status",
        "delayed",
        {
            "delay_min": 6,
            "line": "RNV 5",
            "stop": "Mannheim, Paradeplatz",
            "planned": "2026-12-15T07:42:00+01:00",
            "estimated": "2026-12-15T07:48:00+01:00",
        },
    )
    variables = {"trigger": {"to_state": state}}
    title = Template(action["title"], hass).async_render(variables)
    message = Template(action["message"], hass).async_render(variables)
    assert title == "RNV 5 07:42 ab Mannheim, Paradeplatz"
    assert message == "+6 min, Abfahrt ca. 07:48"


async def test_message_with_exit(hass: HomeAssistant, automation_config):
    action = automation_config["actions"][0]
    state = State(
        "sensor.ride_status",
        "delayed",
        {
            "delay_min": 4,
            "line": "RNV 3",
            "stop": "Mannheim, Paradeplatz",
            "planned": "2026-12-15T10:45:00+01:00",
            "estimated": None,  # boarding stop no longer watched after the departure
            "exit_stop": "Mannheim, Hbf",
            "arrival_planned": "2026-12-15T10:55:00+01:00",
            "arrival_estimated": "2026-12-15T10:59:00+01:00",
        },
    )
    variables = {"trigger": {"to_state": state}}
    title = Template(action["title"], hass).async_render(variables)
    message = Template(action["message"], hass).async_render(variables)
    assert title == "RNV 3 10:45 ab Mannheim, Paradeplatz"
    assert message == "Ankunft Mannheim, Hbf ca. 10:59 (+4 min)"
