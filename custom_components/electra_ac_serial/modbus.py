# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AC's two Modbus units on one link, with the write allow-list.

The link itself is Home Assistant's: in the integration the units come from ``modbus.async_get_unit`` (a connection
shared with any other integration using the same port or gateway), built on the ``modbus-connection`` library. It
reaches the AC through:

* a serial port, framed as Modbus RTU: a USB RS-485 adapter, an ESPHome serial proxy, or any URL Home Assistant's
  serial port picker offers (``socket://host:port`` for a transparent Wi-Fi/Ethernet bridge, e.g. an Elfin
  EW11/EW41B on its factory settings);
* a Modbus TCP gateway (an Elfin set to its "Modbus" protocol), or a transparent bridge given by host and port.

This module only adds what the AC needs on top (docs/REGISTER_MAP.md, "Read block behaviour"):

* at most 22 registers per read (more gets no reply at all, i.e. a timeout), refused before sending;
* writes restricted to an allow-list (check_write): mode, fan, setpoint, the Shabbat and sleep flags and the IFeel
  registers (safety: nothing else is ever written);
* the library's errors mapped to this module's, which the coordinator and IFeel control are written against.

The library does not retry a request (no duplicate writes), serialises requests on the link and keeps late replies
from being matched to the next request.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, Literal

from modbus_connection import (
    ModbusConnectionError as LinkConnectionError,
    ModbusError as LinkError,
    ModbusExceptionError as LinkExceptionError,
    ModbusSerialParams,
    ModbusTcpParams,
    ModbusTimeoutError as LinkTimeoutError,
    ModbusUnit,
)

_LOGGER = logging.getLogger(__name__)

MAX_READ_COUNT = 22
MAX_WRITE_COUNT = 3

REQUEST_TIMEOUT = 3.0  # seconds; IFeel control reads the status block every second and needs one at least every 2 s

TYPE_SERIAL = "serial"  # a serial port (any URL the serial port picker offers), Modbus RTU
TYPE_NETWORK = "network"  # host and port: a Modbus TCP gateway or a transparent bridge
FRAMER_TCP = "socket"  # Modbus TCP (MBAP): the gateway converts to RTU itself
FRAMER_RTU = "rtu"  # RTU frames carried over TCP by a transparent bridge
type Framer = Literal["socket", "rtu"]

# Writes are only ever allowed to the control unit, and only to: mode, fan and setpoint (0x3300-0x3302, one or several
# in one request), the Shabbat (0x330B) and sleep (0x3312) flags (one register, value 0 or 0x0A only), the IFeel flag
# (0x3306, 0 or 1), the IFeel temperature (0x3307, 10-40) and the IFeel enable block [1, value] at 0x3306
# (docs/IFEEL_DESIGN.md, rule 13).
WRITE_ADDRESS_MIN = 0x3300
WRITE_ADDRESS_MAX = 0x3302
FLAG_WRITE_ADDRESSES = (0x330B, 0x3312)
FLAG_WRITE_VALUES = (0, 0x0A)
IFEEL_FLAG_ADDRESS = 0x3306
IFEEL_TEMP_ADDRESS = 0x3307
IFEEL_TEMP_MIN = 10
IFEEL_TEMP_MAX = 40


def check_write(write_unit: int, unit: int, address: int, values: list[int]) -> None:
    """Raise ValueError unless the write is on the allow-list."""
    count = len(values)
    control = 1 <= count <= MAX_WRITE_COUNT and address >= WRITE_ADDRESS_MIN and address + count - 1 <= WRITE_ADDRESS_MAX
    flag = count == 1 and address in FLAG_WRITE_ADDRESSES and values[0] in FLAG_WRITE_VALUES
    ifeel_flag = count == 1 and address == IFEEL_FLAG_ADDRESS and values[0] in (0, 1)
    ifeel_temp = count == 1 and address == IFEEL_TEMP_ADDRESS and IFEEL_TEMP_MIN <= values[0] <= IFEEL_TEMP_MAX
    ifeel_block = (
        count == 2 and address == IFEEL_FLAG_ADDRESS and values[0] == 1 and IFEEL_TEMP_MIN <= values[1] <= IFEEL_TEMP_MAX
    )
    if unit != write_unit or not (control or flag or ifeel_flag or ifeel_temp or ifeel_block):
        raise ValueError(f"write of {values} to unit {unit} 0x{address:04X} is not allowed")


def link_params(data: Mapping[str, Any]) -> ModbusSerialParams | ModbusTcpParams:
    """The modbus-connection parameters for a config entry's connection data (or a config flow's answers).

    The AC's Modbus port runs at 8 data bits, no parity, 1 stop bit; only the speed is configurable."""
    if data["type"] == TYPE_SERIAL:
        return ModbusSerialParams(device=data["device"], baudrate=int(data.get("baudrate", 9600)), framer="rtu")
    host, port = data["host"].strip(), int(data["port"])
    if data.get("framer", FRAMER_TCP) == FRAMER_RTU:
        # RTU frames over a socket are a serial line to the library (a transparent bridge); the speed is the bridge's.
        return ModbusSerialParams(device=f"socket://{host}:{port}", baudrate=115200, framer="rtu")
    return ModbusTcpParams(host=host, port=port)


class ModbusError(Exception):
    """Base class of all client errors."""


class ModbusConnectionError(ModbusError):
    """The connection could not be opened or was lost."""


class ModbusTimeout(ModbusError):
    """No reply within the timeout."""


class ModbusProtocolError(ModbusError):
    """A reply that does not make sense."""


class ModbusExceptionResponse(ModbusError):
    """The unit answered with a Modbus exception."""

    def __init__(self, code: int) -> None:
        super().__init__(f"Modbus exception {code}")
        self.code = code


class ModbusClient:
    """The AC's units on one link: unit 160 (control and status) and unit 1 (internal cells, read only)."""

    def __init__(
        self,
        units: Mapping[int, ModbusUnit],
        *,
        write_unit: int,
        timeout: float = REQUEST_TIMEOUT,
        on_event: Callable[[str, str], None] | None = None,
    ) -> None:
        self._units = dict(units)
        self._write_unit = write_unit
        self.on_event = on_event  # connection events (timeout, drop) for the debug log
        self._unsubscribe: list[Callable[[], None]] = []
        for unit in self._units.values():
            unit.require_timeout(timeout)
        if write_unit in self._units:
            self._unsubscribe.append(
                self._units[write_unit].on_connection_lost(lambda: self._event("connection_lost", "link closed"))
            )

    @property
    def connected(self) -> bool:
        return any(unit.connected for unit in self._units.values())

    async def close(self) -> None:
        """Stop listening to the link. The link itself belongs to Home Assistant: it is closed when the last holder
        releases it (the config entry unloads)."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        for unit in self._units.values():
            unit.require_timeout(None)

    # -- public requests ----------------------------------------------------------------------------------------

    async def read_holding_registers(self, unit: int, address: int, count: int) -> list[int]:
        if not 1 <= count <= MAX_READ_COUNT:
            raise ValueError(f"count must be 1..{MAX_READ_COUNT}")
        regs = await self._call(unit, "read_holding_registers", address, count)
        if len(regs) != count:
            raise ModbusProtocolError(f"read of {count} registers returned {len(regs)}")
        return list(regs)

    async def write_register(self, unit: int, address: int, value: int) -> None:
        check_write(self._write_unit, unit, address, [value])
        await self._call(unit, "write_register", address, value)

    async def write_registers(self, unit: int, address: int, values: list[int]) -> None:
        check_write(self._write_unit, unit, address, values)
        await self._call(unit, "write_registers", address, list(values))

    # -- internals ----------------------------------------------------------------------------------------------

    async def _call(self, unit_id: int, method: str, *args: Any) -> Any:
        try:
            unit = self._units[unit_id]
        except KeyError:
            raise ValueError(f"unit {unit_id} is not on this link") from None
        try:
            return await getattr(unit, method)(*args)
        except LinkExceptionError as err:
            code = getattr(err, "exception_code", None) or getattr(err, "code", None) or 0
            raise ModbusExceptionResponse(int(code)) from err
        except LinkTimeoutError as err:  # before OSError: it is a TimeoutError too
            self._event("timeout", f"unit {unit_id} {method}")
            raise ModbusTimeout(f"no reply from unit {unit_id}") from err
        except (LinkConnectionError, OSError) as err:
            self._event("connection_lost", repr(err))
            raise ModbusConnectionError(f"connection: {err!r}") from err
        except LinkError as err:  # protocol errors, a desynchronised link
            self._event("protocol_error", repr(err))
            raise ModbusProtocolError(str(err)) from err

    def _event(self, kind: str, detail: str) -> None:
        if self.on_event is not None:
            self.on_event(kind, detail)
