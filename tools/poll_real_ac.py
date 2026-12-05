# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""READ-ONLY poll of the real AC through the integration's own client (function code 3 only, nothing is written).

Usage: python tools/poll_real_ac.py TARGET [--polls N] [--interval S] [--baudrate B]

TARGET is where the AC's Modbus line is, as in the integration's setup:

* a serial port, framed as Modbus RTU: /dev/serial/by-id/..., or a URL such as socket://192.168.4.114:8899 for a
  transparent bridge (an Elfin EW11/EW41B on its factory "None" protocol) or esphome://host:6053/?port_name=...;
* tcp://HOST:PORT for a Modbus TCP gateway (an Elfin set to its "Modbus" protocol).

Needs modbus-connection[tmodbus] (Home Assistant's Modbus library), not Home Assistant itself. Stop Home Assistant's
use of the same serial port first; an Elfin accepts a few TCP clients at once.
"""
import argparse
import asyncio
import importlib.util
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from modbus_connection.tmodbus import ModbusConnection

PKG = Path(__file__).resolve().parents[1] / "custom_components" / "electra_ac_serial"


def load(name):
    """Load a module of the component without importing Home Assistant."""
    spec = importlib.util.spec_from_file_location(f"eg_{name}", PKG / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"eg_{name}"] = module
    spec.loader.exec_module(module)
    return module


def entry_data(target: str, baudrate: int) -> dict:
    """The config entry data the integration would store for this target."""
    if target.startswith("tcp://"):
        url = urlsplit(target)
        return {"type": "network", "host": url.hostname, "port": url.port or 502, "framer": "socket"}
    return {"type": "serial", "device": target, "baudrate": baudrate}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target")
    parser.add_argument("--polls", type=int, default=3)
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--baudrate", type=int, default=9600)
    args = parser.parse_args()

    modbus, regs = load("modbus"), load("registers")
    connection = ModbusConnection(modbus.link_params(entry_data(args.target, args.baudrate)))
    client = modbus.ModbusClient({unit: connection.for_unit(unit) for unit in (160, 1)}, write_unit=160)
    try:
        for i in range(args.polls):
            t = time.monotonic()
            status = regs.parse_status(await client.read_holding_registers(160, regs.STATUS_ADDRESS, regs.STATUS_COUNT))
            try:
                cells = await client.read_holding_registers(1, regs.INTERNAL_ADDRESS, regs.INTERNAL_COUNT)
                internal = regs.parse_internal(cells, status.room_temp, status.mode)
            except (modbus.ModbusError, ValueError) as err:
                internal = f"unit 1 unavailable: {err}"
            print(f"poll {i + 1} ({time.monotonic() - t:.2f} s): {status}\n         {internal}")
            if i + 1 < args.polls:
                await asyncio.sleep(args.interval)
    finally:
        await client.close()
        await connection.close()


asyncio.run(main())
