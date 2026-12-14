# Electra AC over serial: a Home Assistant integration for Electra/Airwell GEMINI air conditioners
# Copyright (C) 2026 shaysudm
# Copyright (C) 2026 Alexa-RR
#
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General
# Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option)
# any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
#
# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Electra/Airwell GEMINI AC over Modbus: RTU through any serial port, or a Modbus TCP gateway."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.modbus import async_get_unit
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_IFEEL_ENABLED,
    CONF_IFEEL_SENSORS,
    CONF_SCAN_INTERVAL,
    CONTROL_UNIT_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    IFEEL_ENTITY_KEYS,
    INTERNAL_UNIT_ID,
)
from .coordinator import ElectraCoordinator, ifeel_enabled
from .modbus import ModbusClient, link_params

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.SELECT]

type ElectraConfigEntry = ConfigEntry[ElectraCoordinator]


def connection_key(data: Mapping[str, Any]) -> tuple:
    """What identifies the link, to tell a connection change from an options change on reload."""
    return (link_params(data).endpoint, tuple(sorted(data.items())))


async def async_migrate_entry(hass: HomeAssistant, entry: ElectraConfigEntry) -> bool:
    """1.1 -> 1.2: IFeel control became an on/off setting. Keep it on where it could be used (room sensors were
    offered for it); without any sensor it could not be switched on, so it is off and its entities go away."""
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        options = {**entry.options, CONF_IFEEL_ENABLED: bool(entry.options.get(CONF_IFEEL_SENSORS))}
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ElectraConfigEntry) -> bool:
    params = link_params(entry.data)
    try:
        # Shared with any other integration on the same port or gateway; released when this entry unloads.
        units = {unit: async_get_unit(hass, entry, params, unit) for unit in (CONTROL_UNIT_ID, INTERNAL_UNIT_ID)}
    except HomeAssistantError as err:  # the port is already in use with other line settings
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="port_in_use", translation_placeholders={"error": str(err)}
        ) from err
    client = ModbusClient(units, write_unit=CONTROL_UNIT_ID)
    coordinator = ElectraCoordinator(
        hass,
        entry,
        client,
        CONTROL_UNIT_ID,
        entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    coordinator.connection = connection_key(entry.data)
    # Raises ConfigEntryNotReady if the first poll fails; Home Assistant then retries with back-off.
    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_read_identity()  # for the device info: before the entities are added
    entry.runtime_data = coordinator
    if not coordinator.ifeel_enabled:
        _remove_ifeel_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_setup_ifeel()

    async def _on_stop(event: Event) -> None:
        await coordinator.async_handback()  # rule 10: hand back when Home Assistant stops cleanly

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop))
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ElectraConfigEntry) -> bool:
    coordinator = entry.runtime_data
    await coordinator.async_handback()  # skipped for a reload caused by an options change
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await coordinator.async_shutdown()
    return unloaded


async def _async_entry_updated(hass: HomeAssistant, entry: ElectraConfigEntry) -> None:
    """Options or connection changed (the options flow and reconfigure only save; this listener reloads).

    Rule 10: an options change reloads without handing IFeel back; the reloaded integration takes over. A changed
    connection (reconfigure) hands back first, through the old connection."""
    coordinator = entry.runtime_data
    coordinator.keep_ifeel_on_unload = coordinator.connection == connection_key(entry.data)
    if coordinator.ifeel_enabled and not ifeel_enabled(entry.options):
        # IFeel control switched off in the options: hand IFeel back to the unit now (switch off, saved)
        await coordinator.async_ifeel_disable()
    await hass.config_entries.async_reload(entry.entry_id)


def _remove_ifeel_entities(hass: HomeAssistant, entry: ElectraConfigEntry) -> None:
    """IFeel control is off: remove its entities left from when it was on (they are not created now)."""
    registry = er.async_get(hass)
    for key in IFEEL_ENTITY_KEYS:
        for platform in PLATFORMS:
            if entity_id := registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}"):
                registry.async_remove(entity_id)
