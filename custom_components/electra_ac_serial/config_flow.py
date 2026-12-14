# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Config flow (serial port or network gateway, with a connection test), reconfigure, and the options flow."""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    SerialPortSelector,
    TextSelector,
)

from . import ElectraConfigEntry
from .const import (
    BAUDRATES,
    CONF_ALLOW_NO_COIL,
    CONF_BAUDRATE,
    CONF_COIL_LIMIT,
    CONF_COLD_TOLERANCE,
    CONF_DEVICE,
    CONF_FRAMER,
    CONF_HEAT_COIL_LIMIT,
    CONF_HEAT_MIN_OFF,
    CONF_HOT_TOLERANCE,
    CONF_IFEEL_ENABLED,
    CONF_IFEEL_SENSORS,
    CONF_KEEPALIVE,
    CONF_MAX_RUN,
    CONF_MIN_OFF,
    CONF_OVERRIDE_MAX_RUN,
    CONF_REMOTE_OFF_ON_KEEPS,
    CONF_SCAN_INTERVAL,
    CONF_SHABBAT_PAUSES,
    CONF_STALE_MINUTES,
    CONF_TYPE,
    CONTROL_UNIT_ID,
    DEFAULT_BAUDRATE,
    DEFAULT_NAME,
    DEFAULT_NETWORK_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    IFEEL_DEFAULTS,
    INTERNAL_UNIT_ID,
    MAX_SCAN_INTERVAL,
    MIN_OFF_TIMER,
    MIN_SCAN_INTERVAL,
    SECTION_UNSAFE,
)
from .modbus import (
    FRAMER_RTU,
    FRAMER_TCP,
    TYPE_NETWORK,
    TYPE_SERIAL,
    ModbusClient,
    ModbusConnectionError,
    ModbusError,
    ModbusTimeout,
    link_params,
)
from .registers import (
    IDENTITY_ADDRESS,
    IDENTITY_COUNT,
    INTERNAL_ADDRESS,
    INTERNAL_COUNT,
    STATUS_ADDRESS,
    STATUS_COUNT,
    parse_identity,
    parse_internal,
    parse_status,
)

_LOGGER = logging.getLogger(__name__)

# A read can come back as all 0xFFFF while another client is connected to an EW11 gateway: try a few times.
VALIDATE_TRIES = 3
VALIDATE_RETRY_DELAY = 1.0  # seconds

SECTION_LINE = "line"  # the serial step's collapsed "Line settings" section

@dataclass
class Probe:
    """What the connection test found."""

    slave1_usable: bool  # the internal cells (unit 1) answer and look right: IFeel control is available
    board_serial: str | None  # the controller board's barcode (unit 1 identity block), the entry's unique ID


def _number(lo: float, hi: float, step: float, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(min=lo, max=hi, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX)
    )


def _sensors_selector() -> EntitySelector:
    return EntitySelector(EntitySelectorConfig(domain="sensor", device_class="temperature", multiple=True))


async def _read_valid(client: ModbusClient, unit: int, address: int, count: int) -> list[int]:
    regs = await client.read_holding_registers(unit, address, count)
    if all(value == 0xFFFF for value in regs):
        raise ValueError("all 0xFFFF (a failed read)")
    return regs


async def async_probe(hass: HomeAssistant, data: dict[str, Any]) -> Probe:
    """Read the status block, then (optionally) the internal cells and the identity block. Read only.

    Raises HomeAssistantError (the port is in use with other line settings), ModbusConnectionError (the port or
    gateway cannot be opened), ModbusTimeout (it opens, but the AC does not answer) or ValueError (an answer that does
    not look like a GEMINI board)."""
    params = link_params(data)
    async with AsyncExitStack() as stack:
        units = {
            unit: await stack.enter_async_context(async_get_temporary_unit(hass, params, unit))
            for unit in (CONTROL_UNIT_ID, INTERNAL_UNIT_ID)
        }
        client = ModbusClient(units, write_unit=CONTROL_UNIT_ID)
        stack.push_async_callback(client.close)
        for attempt in range(VALIDATE_TRIES):
            try:
                status = parse_status(await _read_valid(client, CONTROL_UNIT_ID, STATUS_ADDRESS, STATUS_COUNT))
                break
            except ValueError:
                if attempt == VALIDATE_TRIES - 1:
                    raise
                await asyncio.sleep(VALIDATE_RETRY_DELAY)
        for attempt in range(VALIDATE_TRIES):
            try:
                regs = await _read_valid(client, INTERNAL_UNIT_ID, INTERNAL_ADDRESS, INTERNAL_COUNT)
                parse_internal(regs, status.room_temp, status.mode)
                break
            except (ModbusError, ValueError):
                if attempt == VALIDATE_TRIES - 1:
                    return Probe(slave1_usable=False, board_serial=None)
                await asyncio.sleep(VALIDATE_RETRY_DELAY)
        half = IDENTITY_COUNT // 2
        try:
            regs = await _read_valid(client, INTERNAL_UNIT_ID, IDENTITY_ADDRESS, half)
            regs += await _read_valid(client, INTERNAL_UNIT_ID, IDENTITY_ADDRESS + half, half)
            serial = parse_identity(regs).board_serial
        except (ModbusError, ValueError) as err:
            _LOGGER.debug("Identity block not read: %s", err)
            serial = None
        return Probe(slave1_usable=True, board_serial=serial)


def _serial_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_DEVICE): SerialPortSelector(),
            vol.Required(CONF_NAME, default=DEFAULT_NAME): TextSelector(),
            vol.Required(SECTION_LINE): section(
                vol.Schema(
                    {
                        vol.Required(CONF_BAUDRATE, default=str(DEFAULT_BAUDRATE)): SelectSelector(
                            SelectSelectorConfig(options=list(BAUDRATES), mode=SelectSelectorMode.DROPDOWN)
                        ),
                    }
                ),
                {"collapsed": True},
            ),
        }
    )


def _network_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST): TextSelector(),  # deliberately no default
            vol.Required(CONF_PORT, default=DEFAULT_NETWORK_PORT): NumberSelector(
                NumberSelectorConfig(min=1, max=65535, mode=NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_FRAMER, default=FRAMER_TCP): SelectSelector(
                SelectSelectorConfig(
                    options=[FRAMER_TCP, FRAMER_RTU], translation_key="framer", mode=SelectSelectorMode.LIST
                )
            ),
            vol.Required(CONF_NAME, default=DEFAULT_NAME): TextSelector(),
        }
    )


def _without_name(schema: vol.Schema) -> vol.Schema:
    """Reconfigure changes the connection only: the name is the entry's title, renamed in the UI."""
    return vol.Schema({key: value for key, value in schema.schema.items() if str(key) != CONF_NAME})


class ElectraConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2  # 1.2: options[ifeel_enabled]

    def __init__(self) -> None:
        self._title = DEFAULT_NAME
        self._data: dict[str, Any] = {}
        self._probe: Probe | None = None
        self._failed_input: dict[str, Any] = {}

    # -- user setup ---------------------------------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """How the AC is reached."""
        return self.async_show_menu(step_id="user", menu_options=[TYPE_SERIAL, TYPE_NETWORK])

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the connection (another port, gateway address or protocol). The new connection is checked first;
        the integration then reconnects (IFeel is handed back through the old connection first)."""
        return self.async_show_menu(step_id="reconfigure", menu_options=[TYPE_SERIAL, TYPE_NETWORK])

    async def async_step_serial(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A serial port: USB RS-485 adapter, ESPHome serial proxy, or a socket:// URL (Enter manually)."""
        schema = self._schema(TYPE_SERIAL)
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_TYPE: TYPE_SERIAL,
                CONF_DEVICE: user_input[CONF_DEVICE].strip(),
                CONF_BAUDRATE: int(user_input.get(SECTION_LINE, {}).get(CONF_BAUDRATE, DEFAULT_BAUDRATE)),
            }
            result = await self._async_try(TYPE_SERIAL, user_input, data, errors)
            if result is not None:
                return result
        suggested = user_input or self._suggested(TYPE_SERIAL)
        return self.async_show_form(
            step_id=TYPE_SERIAL, data_schema=self.add_suggested_values_to_schema(schema, suggested), errors=errors
        )

    async def async_step_network(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A gateway or bridge on the network: Modbus TCP (gateway converts), or RTU over TCP (transparent bridge)."""
        schema = self._schema(TYPE_NETWORK)
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_TYPE: TYPE_NETWORK,
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_PORT: int(user_input[CONF_PORT]),
                CONF_FRAMER: user_input[CONF_FRAMER],
            }
            result = await self._async_try(TYPE_NETWORK, user_input, data, errors)
            if result is not None:
                return result
        suggested = user_input or self._suggested(TYPE_NETWORK)
        return self.async_show_form(
            step_id=TYPE_NETWORK, data_schema=self.add_suggested_values_to_schema(schema, suggested), errors=errors
        )

    async def async_step_troubleshoot_serial(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The port opens, but the AC does not answer: what to check (wiring, speed). Submit goes back to the form."""
        return self._troubleshoot(TYPE_SERIAL, user_input)

    async def async_step_troubleshoot_network(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The gateway accepts the connection, but the AC does not answer: what to check (protocol, wiring)."""
        return self._troubleshoot(TYPE_NETWORK, user_input)

    def _troubleshoot(self, kind: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        if user_input is not None:  # "Try again": back to the form, with the answers kept
            return self.async_show_form(
                step_id=kind, data_schema=self.add_suggested_values_to_schema(self._schema(kind), self._failed_input)
            )
        return self.async_show_form(step_id=f"troubleshoot_{kind}", data_schema=vol.Schema({}))

    async def async_step_ifeel(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The internal cells are usable, so IFeel control is available: switch it on (then choose its sensors)."""
        if user_input is not None:
            if user_input.get(CONF_IFEEL_ENABLED):
                return await self.async_step_sensors()
            return self.async_create_entry(title=self._title, data=self._data, options={CONF_IFEEL_ENABLED: False})
        schema = vol.Schema({vol.Required(CONF_IFEEL_ENABLED, default=False): BooleanSelector()})
        return self.async_show_form(step_id="ifeel", data_schema=schema)

    async def async_step_sensors(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """IFeel control switched on: choose the room sensors offered for it (can be left empty)."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._title,
                data=self._data,
                options={CONF_IFEEL_ENABLED: True, CONF_IFEEL_SENSORS: user_input.get(CONF_IFEEL_SENSORS, [])},
            )
        schema = vol.Schema({vol.Optional(CONF_IFEEL_SENSORS, default=[]): _sensors_selector()})
        return self.async_show_form(step_id="sensors", data_schema=schema)

    async def async_step_no_slave1(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The internal cells cannot be read: a warning (IFeel control not available), then create the entry."""
        if user_input is not None:
            return self.async_create_entry(title=self._title, data=self._data, options={CONF_IFEEL_ENABLED: False})
        return self.async_show_form(step_id="no_slave1", data_schema=vol.Schema({}))

    # -- internals ----------------------------------------------------------------------------------------------

    def _schema(self, step: str) -> vol.Schema:
        schema = _serial_schema() if step == TYPE_SERIAL else _network_schema()
        return _without_name(schema) if self.source == SOURCE_RECONFIGURE else schema

    def _suggested(self, kind: str) -> dict[str, Any]:
        """Reconfigure: the current connection, when it is of this kind."""
        if self.source != SOURCE_RECONFIGURE:
            return {}
        data = self._get_reconfigure_entry().data
        if data.get(CONF_TYPE) != kind:
            return {}
        if kind == TYPE_SERIAL:
            return {
                CONF_DEVICE: data[CONF_DEVICE],
                SECTION_LINE: {CONF_BAUDRATE: str(data.get(CONF_BAUDRATE, DEFAULT_BAUDRATE))},
            }
        return {CONF_HOST: data[CONF_HOST], CONF_PORT: data[CONF_PORT], CONF_FRAMER: data[CONF_FRAMER]}

    async def _async_try(
        self, step: str, user_input: dict[str, Any], data: dict[str, Any], errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Test the connection; on success go on (or finish a reconfigure), else fill errors or troubleshoot."""
        reconfigure = self.source == SOURCE_RECONFIGURE
        if reconfigure and data == dict(self._get_reconfigure_entry().data):
            return self.async_abort(reason="reconfigure_successful", translation_domain=HOMEASSISTANT_DOMAIN)
        if not reconfigure:
            self._async_abort_entries_match(_match_keys(data))
        try:
            probe = await async_probe(self.hass, data)
        except HomeAssistantError:
            errors["base"] = "port_in_use"
            return None
        except ModbusTimeout:
            self._failed_input = user_input
            return self._troubleshoot(step, None)
        except ModbusConnectionError:
            errors["base"] = "cannot_connect"
            return None
        except (ModbusError, ValueError):
            errors["base"] = "invalid_response"
            return None
        except Exception:  # noqa: BLE001 - shown as "unknown", logged with its traceback
            _LOGGER.exception("Unexpected error testing the connection")
            errors["base"] = "unknown"
            return None

        if reconfigure:
            entry = self._get_reconfigure_entry()
            if probe.board_serial and entry.unique_id:
                await self.async_set_unique_id(probe.board_serial)
                self._abort_if_unique_id_mismatch(reason="wrong_device")
            elif any(
                e.entry_id != entry.entry_id and _match_keys(e.data) == _match_keys(data)
                for e in self._async_current_entries()
            ):
                return self.async_abort(reason="already_configured")
            # Only save: the entry's update listener hands IFeel back through the old connection, then reloads.
            return self.async_update_and_abort(entry, data=data)

        if probe.board_serial:
            await self.async_set_unique_id(probe.board_serial, raise_on_progress=False)
            for existing in self._async_current_entries(include_ignore=False):
                if existing.unique_id == probe.board_serial:
                    # The same AC on a new port or address: replace its connection (a merge would keep the old kind's
                    # fields). No reload here: the entry's update listener reloads.
                    return self.async_update_and_abort(existing, data=data, reason="already_configured")
        self._title = user_input.get(CONF_NAME, DEFAULT_NAME).strip() or DEFAULT_NAME
        self._data = data
        self._probe = probe
        return await (self.async_step_ifeel() if probe.slave1_usable else self.async_step_no_slave1())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ElectraConfigEntry) -> OptionsFlow:
        return ElectraOptionsFlow()


def _match_keys(data: Any) -> dict[str, Any]:
    """The connection fields that make two entries the same link (for ACs whose board serial cannot be read)."""
    keys = (CONF_TYPE, CONF_DEVICE) if data.get(CONF_TYPE) == TYPE_SERIAL else (CONF_TYPE, CONF_HOST, CONF_PORT)
    return {key: data.get(key) for key in keys}


class ElectraOptionsFlow(OptionsFlow):
    """Polling interval and the IFeel control switch; when IFeel control is on, a second step with its settings
    (docs/IFEEL_DESIGN.md). Stored flat in the entry's options; the IFeel settings are kept while it is off. The
    connection is changed with "Reconfigure" (async_step_reconfigure)."""

    def __init__(self) -> None:
        self._general: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            self._general = {
                CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                CONF_IFEEL_ENABLED: bool(user_input[CONF_IFEEL_ENABLED]),
            }
            if self._general[CONF_IFEEL_ENABLED]:
                return await self.async_step_ifeel()
            return self.async_create_entry(data={**options, **self._general})

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL, default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                ): _number(MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL, 1, "s"),
                vol.Required(CONF_IFEEL_ENABLED, default=bool(options.get(CONF_IFEEL_ENABLED))): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_ifeel(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            data = {**options, **self._general, **user_input}
            data.update(data.pop(SECTION_UNSAFE, {}))
            for key in (
                CONF_KEEPALIVE, CONF_STALE_MINUTES, CONF_COIL_LIMIT, CONF_HEAT_COIL_LIMIT, CONF_MAX_RUN,
                CONF_OVERRIDE_MAX_RUN,
            ):  # fmt: skip
                data[key] = int(data[key])
            return self.async_create_entry(data=data)

        o = {key: options.get(key, default) for key, default in IFEEL_DEFAULTS.items()}
        schema = vol.Schema(
            {
                vol.Optional(CONF_IFEEL_SENSORS, default=o[CONF_IFEEL_SENSORS]): _sensors_selector(),
                vol.Required(CONF_COLD_TOLERANCE, default=o[CONF_COLD_TOLERANCE]): _number(0.1, 3, 0.1, "°C"),
                vol.Required(CONF_HOT_TOLERANCE, default=o[CONF_HOT_TOLERANCE]): _number(0.1, 3, 0.1, "°C"),
                vol.Required(CONF_KEEPALIVE, default=o[CONF_KEEPALIVE]): _number(60, 300, 10, "s"),
                vol.Required(CONF_MIN_OFF, default=str(o[CONF_MIN_OFF])): SelectSelector(
                    SelectSelectorConfig(
                        options=[MIN_OFF_TIMER, "3", "4", "5", "6", "7", "8"],
                        translation_key="min_off",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_HEAT_MIN_OFF, default=str(o[CONF_HEAT_MIN_OFF])): SelectSelector(
                    SelectSelectorConfig(
                        options=["3", "4", "5", "6", "7", "8"],
                        translation_key="min_off",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_STALE_MINUTES, default=o[CONF_STALE_MINUTES]): _number(5, 120, 1, "min"),
                vol.Required(CONF_COIL_LIMIT, default=o[CONF_COIL_LIMIT]): _number(3, 10, 1, "°C"),
                vol.Required(CONF_HEAT_COIL_LIMIT, default=o[CONF_HEAT_COIL_LIMIT]): _number(60, 75, 1, "°C"),
                vol.Required(CONF_MAX_RUN, default=o[CONF_MAX_RUN]): _number(15, 120, 1, "min"),
                vol.Required(CONF_REMOTE_OFF_ON_KEEPS, default=o[CONF_REMOTE_OFF_ON_KEEPS]): BooleanSelector(),
                vol.Required(CONF_SHABBAT_PAUSES, default=o[CONF_SHABBAT_PAUSES]): BooleanSelector(),
                vol.Required(SECTION_UNSAFE): section(
                    vol.Schema(
                        {
                            vol.Required(CONF_ALLOW_NO_COIL, default=o[CONF_ALLOW_NO_COIL]): BooleanSelector(),
                            vol.Required(CONF_OVERRIDE_MAX_RUN, default=o[CONF_OVERRIDE_MAX_RUN]): _number(
                                5, 30, 1, "min"
                            ),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )
        return self.async_show_form(step_id="ifeel", data_schema=schema)
