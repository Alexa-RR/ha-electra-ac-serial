# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Config flow (serial port or network gateway, troubleshooting, unique ID), reconfigure and the options flow."""
import pytest
from homeassistant import config_entries
from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.data_entry_flow import FlowResultType
from modbus_connection import ModbusSerialParams
from pytest_homeassistant_custom_component.common import MockConfigEntry
from voluptuous.schema_builder import UNDEFINED

from custom_components.electra_ac_serial import config_flow
from custom_components.electra_ac_serial.const import DOMAIN
from custom_components.electra_ac_serial.registers import parse_identity
from simulator.ac_simulator import IDENTITY

BOARD_SERIAL = parse_identity([IDENTITY[a] for a in sorted(IDENTITY)]).board_serial


@pytest.fixture(autouse=True)
def _fast(fast_link, monkeypatch):
    monkeypatch.setattr(config_flow, "VALIDATE_RETRY_DELAY", 0.0)


@pytest.fixture(autouse=True)
def no_setup(monkeypatch):
    async def fake_setup(hass, entry):
        return True

    monkeypatch.setattr("custom_components.electra_ac_serial.async_setup_entry", fake_setup)


def network(sim, **extra):
    return {"host": "127.0.0.1", "port": sim.port, "framer": "socket", "name": "AC"} | extra


def serial(sim, **extra):
    """A transparent bridge given as a serial port URL (what the picker's "Enter manually" takes)."""
    sim.framing = "rtu"
    return {"device": f"socket://127.0.0.1:{sim.port}", "name": "AC", "line": {"baudrate": "9600"}} | extra


async def start(hass, kind: str, source=config_entries.SOURCE_USER, entry=None):
    context = {"source": source} | ({"entry_id": entry.entry_id} if entry else {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context=context)
    assert result["type"] is FlowResultType.MENU and result["menu_options"] == ["serial", "network"]
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": kind})


def keys(result) -> dict:
    return {str(k): k for k in result["data_schema"].schema}


# -- user setup --------------------------------------------------------------------------------------------------


async def test_network_form_has_no_prefilled_host_and_creates_entry(hass, sim):
    result = await start(hass, "network")
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "network"
    k = keys(result)
    assert k["host"].default is UNDEFINED  # no IP prefilled
    assert k["port"].default() == 8899 and k["framer"].default() == "socket" and k["name"].default() == "AC"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim, host=" 127.0.0.1 "))
    # the internal cells are usable: IFeel control can be switched on, then its room sensors are chosen
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "ifeel"
    assert keys(result)["ifeel_enabled"].default() is False
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"ifeel_enabled": True})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "sensors"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"ifeel_sensors": ["sensor.bedroom"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "AC"
    assert result["data"] == {"type": "network", "host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    assert result["options"] == {"ifeel_enabled": True, "ifeel_sensors": ["sensor.bedroom"]}
    assert result["result"].unique_id == BOARD_SERIAL
    assert sim.writes == []


async def test_network_rtu_over_tcp(hass, sim):
    sim.framing = "rtu"
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim, framer="rtu"))
    assert result["step_id"] == "ifeel"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["data"]["framer"] == "rtu"


async def test_serial_port_creates_entry(hass, sim):
    result = await start(hass, "serial")
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "serial"
    assert set(keys(result)) == {"device", "name", "line"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], serial(sim, name="Living Room AC"))
    assert result["step_id"] == "ifeel"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})  # left off: no sensors screen
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Living Room AC"
    assert result["data"] == {"type": "serial", "device": f"socket://127.0.0.1:{sim.port}", "baudrate": 9600}
    assert result["options"] == {"ifeel_enabled": False}
    assert result["result"].unique_id == BOARD_SERIAL


@pytest.mark.parametrize("fault", ["silent", "error", "layout", "ffff"])
async def test_unusable_internal_cells_give_a_warning_then_create_the_entry(hass, sim, monkeypatch, fault):
    if fault == "silent":
        sim.internal_silent = True
    elif fault == "error":
        sim.internal_error = 2
    elif fault == "layout":
        sim.internal_cells = {0x480B: 0x1400 | 99}  # room 99 in the cell, not the board's room temperature
    else:
        original = sim.read
        monkeypatch.setattr(sim, "read", lambda u, a, c: [0xFFFF] * c if u == 1 else original(u, a, c))
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim))
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "no_slave1"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["options"] == {"ifeel_enabled": False}
    assert result["result"].unique_id is None  # no identity block without unit 1
    assert sim.writes == []


async def test_one_all_ffff_status_reply_is_retried(hass, sim):
    sim.ffff_next = 1
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim))
    assert result["step_id"] == "ifeel"


async def test_only_ffff_is_an_invalid_response(hass, sim, monkeypatch):
    monkeypatch.setattr(sim, "read", lambda u, a, c: [0xFFFF] * c)
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim))
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_response"}


async def test_cannot_connect_keeps_the_answers(hass):
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "127.0.0.1", "port": 1})
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "cannot_connect"}
    assert keys(result)["port"].description["suggested_value"] == 1


async def test_missing_serial_port_is_cannot_connect(hass):
    result = await start(hass, "serial")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device": "/dev/serial/by-id/does-not-exist", "name": "AC", "line": {"baudrate": "9600"}}
    )
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize("kind", ["network", "serial"])
async def test_no_answer_shows_the_troubleshooting_screen_then_the_form_again(hass, sim, kind):
    answers = network(sim) if kind == "network" else serial(sim)
    sim.unit_control = 5  # the link opens, but nothing answers as unit 160
    result = await start(hass, kind)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], answers)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == f"troubleshoot_{kind}"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == kind
    field = "port" if kind == "network" else "device"
    assert keys(result)[field].description["suggested_value"] == answers[field]  # the answers are kept
    sim.unit_control = 160  # fixed (the wires): submitting again works
    result = await hass.config_entries.flow.async_configure(result["flow_id"], answers)
    assert result["step_id"] == "ifeel"


async def test_port_in_use_with_other_settings(hass, sim):
    url = f"socket://127.0.0.1:{sim.port}"
    async with async_get_temporary_unit(hass, ModbusSerialParams(device=url, baudrate=19200), 160):
        result = await start(hass, "serial")
        result = await hass.config_entries.flow.async_configure(result["flow_id"], serial(sim))
    assert result["errors"] == {"base": "port_in_use"}


async def test_unexpected_error_is_unknown(hass, sim, monkeypatch):
    async def boom(hass, data):
        raise RuntimeError("boom")

    monkeypatch.setattr(config_flow, "async_probe", boom)
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim))
    assert result["errors"] == {"base": "unknown"}


async def test_same_connection_is_aborted_before_probing(hass, sim):
    MockConfigEntry(domain=DOMAIN, data={"type": "network", "host": "127.0.0.1", "port": sim.port, "framer": "rtu"}).add_to_hass(hass)
    result = await start(hass, "network")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], network(sim))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert sim.requests == []


async def test_same_ac_on_a_new_connection_updates_the_entry(hass, sim):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=BOARD_SERIAL, data={"type": "network", "host": "10.9.9.9", "port": 8899, "framer": "socket"}
    )
    entry.add_to_hass(hass)
    result = await start(hass, "serial")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], serial(sim))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data == {"type": "serial", "device": f"socket://127.0.0.1:{sim.port}", "baudrate": 9600}


# -- reconfigure: the connection ---------------------------------------------------------------------------------


async def test_reconfigure_shows_the_connection_without_the_name(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={"type": "network", "host": "10.1.2.3", "port": 8899, "framer": "rtu"})
    entry.add_to_hass(hass)
    result = await start(hass, "network", config_entries.SOURCE_RECONFIGURE, entry)
    k = keys(result)
    assert set(k) == {"host", "port", "framer"}
    assert [k[f].description["suggested_value"] for f in ("host", "port", "framer")] == ["10.1.2.3", 8899, "rtu"]


async def test_reconfigure_changes_the_connection_after_checking_it(hass, sim):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BOARD_SERIAL,
        data={"type": "network", "host": "10.9.9.9", "port": 8899, "framer": "socket"},
        options={"scan_interval": 10},
    )
    entry.add_to_hass(hass)
    result = await start(hass, "network", config_entries.SOURCE_RECONFIGURE, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": 1, "framer": "socket"}
    )
    assert result["errors"] == {"base": "cannot_connect"} and entry.data["host"] == "10.9.9.9"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data == {"type": "network", "host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    assert entry.unique_id == BOARD_SERIAL and entry.options == {"scan_interval": 10}
    assert sim.writes == []


async def test_reconfigure_from_network_to_serial(hass, sim):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=BOARD_SERIAL, data={"type": "network", "host": "h", "port": 8899, "framer": "socket"})
    entry.add_to_hass(hass)
    result = await start(hass, "serial", config_entries.SOURCE_RECONFIGURE, entry)
    assert set(keys(result)) == {"device", "line"}
    answers = serial(sim)
    del answers["name"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], answers)
    assert result["reason"] == "reconfigure_successful" and entry.data["type"] == "serial"


async def test_reconfigure_refuses_a_different_ac(hass, sim):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="OTHER-BOARD", data={"type": "network", "host": "h", "port": 8899, "framer": "socket"})
    entry.add_to_hass(hass)
    result = await start(hass, "network", config_entries.SOURCE_RECONFIGURE, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_device"
    assert entry.data["host"] == "h"


async def test_reconfigure_refuses_a_connection_used_by_another_entry(hass, sim):
    sim.internal_silent = True  # no board serial: the connection fields decide
    MockConfigEntry(domain=DOMAIN, data={"type": "network", "host": "127.0.0.1", "port": sim.port, "framer": "socket"}).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={"type": "network", "host": "10.9.9.9", "port": 8899, "framer": "socket"})
    entry.add_to_hass(hass)
    result = await start(hass, "network", config_entries.SOURCE_RECONFIGURE, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data["host"] == "10.9.9.9"


async def test_reconfigure_with_nothing_changed_does_not_probe(hass, sim):
    entry = MockConfigEntry(domain=DOMAIN, data={"type": "network", "host": "127.0.0.1", "port": sim.port, "framer": "socket"})
    entry.add_to_hass(hass)
    result = await start(hass, "network", config_entries.SOURCE_RECONFIGURE, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": sim.port, "framer": "socket"}
    )
    assert result["reason"] == "reconfigure_successful" and sim.requests == []


# -- options -----------------------------------------------------------------------------------------------------

ENTRY_DATA = {"type": "network", "host": "h", "port": 8899, "framer": "socket"}


async def test_options_flow(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 20, "ifeel_enabled": True}
    )
    # IFeel control on: its settings are on a second page
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "ifeel"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "ifeel_sensors": ["sensor.bedroom"],
            "cold_tolerance": 0.3,
            "hot_tolerance": 0.7,
            "keepalive": 120,
            "min_off": "timer",
            "stale_minutes": 30,
            "coil_limit": 5,
            "max_run": 45,
            "remote_off_on_keeps": True,
            "shabbat_pauses": True,
            "unsafe": {"allow_without_coil_protection": False, "override_max_run": 10},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert "unsafe" not in data and data["ifeel_enabled"] is True
    assert data["scan_interval"] == 20 and data["ifeel_sensors"] == ["sensor.bedroom"]
    assert data["hot_tolerance"] == 0.7 and data["keepalive"] == 120 and data["allow_without_coil_protection"] is False
    assert data["remote_off_on_keeps"] is True and data["shabbat_pauses"] is True
    assert data["heat_min_off"] == "5" and data["heat_coil_limit"] == 65  # the Heat defaults (2026-10-03)


async def test_options_flow_refuses_values_out_of_range(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 10, "ifeel_enabled": True})
    ifeel = {"cold_tolerance": 0.5, "hot_tolerance": 0.5, "keepalive": 180, "min_off": "timer", "stale_minutes": 30,
             "coil_limit": 2, "max_run": 45}  # coil limit below the 3 °C floor
    with pytest.raises(Exception):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**ifeel, "unsafe": {"allow_without_coil_protection": False, "override_max_run": 10}}
        )


async def test_options_have_no_connection_fields(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert set(keys(result)) == {"scan_interval", "ifeel_enabled"}  # the IFeel settings only when it is switched on


async def test_options_with_ifeel_off_skip_its_settings_and_keep_them(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, minor_version=2,
        options={"ifeel_enabled": True, "ifeel_sensors": ["sensor.bedroom"], "hot_tolerance": 0.7},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert keys(result)["ifeel_enabled"].default() is True
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 15, "ifeel_enabled": False})
    assert result["type"] is FlowResultType.CREATE_ENTRY  # no IFeel page
    assert result["data"] == {
        "scan_interval": 15, "ifeel_enabled": False, "ifeel_sensors": ["sensor.bedroom"], "hot_tolerance": 0.7,
    }  # kept for when it is switched on again
