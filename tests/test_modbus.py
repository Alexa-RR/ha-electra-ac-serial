# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AC's Modbus client on a modbus-connection link to the simulator (real TCP, no Home Assistant), in both
framings: Modbus TCP to a gateway, and RTU frames through a transparent bridge (what a serial port carries too)."""
import asyncio

import pytest
from modbus_connection import ModbusSerialParams, ModbusTcpParams
from modbus_connection.tmodbus import ModbusConnection

from custom_components.electra_ac_serial.modbus import (
    FRAMER_RTU,
    FRAMER_TCP,
    ModbusClient,
    ModbusConnectionError,
    ModbusExceptionResponse,
    ModbusTimeout,
    link_params,
)


@pytest.fixture(params=[FRAMER_TCP, FRAMER_RTU])
def framer(request, sim):
    sim.framing = "rtu" if request.param == FRAMER_RTU else "tcp"
    return request.param


async def make_client(port: int, framer: str = FRAMER_TCP, *, timeout: float = 0.3):
    connection = ModbusConnection(link_params({"type": "network", "host": "127.0.0.1", "port": port, "framer": framer}))
    units = {unit: connection.for_unit(unit) for unit in (160, 1)}
    return connection, ModbusClient(units, write_unit=160, timeout=timeout)


@pytest.fixture
async def client(sim, framer):
    connection, c = await make_client(sim.port, framer)
    yield c
    await c.close()
    await connection.close()


def test_link_params():
    serial = link_params({"type": "serial", "device": "/dev/serial/by-id/usb-rs485", "baudrate": 19200})
    assert serial == ModbusSerialParams(device="/dev/serial/by-id/usb-rs485", baudrate=19200, framer="rtu")
    assert link_params({"type": "serial", "device": "esphome-hass://x"}).baudrate == 9600
    gateway = link_params({"type": "network", "host": " 192.168.4.114 ", "port": 8899, "framer": "socket"})
    assert gateway == ModbusTcpParams(host="192.168.4.114", port=8899)
    bridge = link_params({"type": "network", "host": "h", "port": 8899, "framer": "rtu"})
    assert bridge == ModbusSerialParams(device="socket://h:8899", baudrate=115200, framer="rtu")


async def test_read_status_block(client):
    regs = await client.read_holding_registers(160, 0x3300, 19)
    assert regs[:4] == [1, 1, 24, 24] and len(regs) == 19


async def test_read_internal_cells(client, sim):
    sim.compressor = "running"
    sim.coil_temp = 13
    regs = await client.read_holding_registers(1, 0x4805, 7)
    assert regs[0] == 0x9704 and regs[6] >> 8 == 13


async def test_22_registers_ok_and_more_refused_before_sending(client, sim):
    assert len(await client.read_holding_registers(1, 0x4800, 22)) == 22
    with pytest.raises(ValueError):
        await client.read_holding_registers(1, 0x4800, 23)
    assert all(count <= 22 for *_, count in sim.requests)


async def test_invalid_last_address_is_a_modbus_exception(client):
    with pytest.raises(ModbusExceptionResponse) as err:
        await client.read_holding_registers(160, 0x3300, 20)  # ends at 0x3313
    assert err.value.code == 2
    assert (await client.read_holding_registers(160, 0x3300, 1)) == [1]  # connection still usable


async def test_no_reply_times_out_and_the_next_request_works(client, sim):
    sim.drop_next = 1
    with pytest.raises(ModbusTimeout):
        await client.read_holding_registers(160, 0x3300, 1)
    assert await client.read_holding_registers(160, 0x3300, 1) == [1]


async def test_a_timed_out_request_is_not_sent_again(client, sim):
    sim.drop_next = 1
    with pytest.raises(ModbusTimeout):
        await client.write_register(160, 0x3302, 25)
    await asyncio.sleep(0.2)
    assert [(r[1], r[2]) for r in sim.requests].count((6, 0x3302)) <= 1  # no retry (no duplicate write)


async def test_late_reply_does_not_corrupt_the_next_exchange(client, sim):
    sim.late_reply_next = 0.5  # arrives after the timeout
    with pytest.raises(ModbusTimeout):
        await client.read_holding_registers(160, 0x3300, 3)
    await asyncio.sleep(0.6)
    assert await client.read_holding_registers(160, 0x3302, 1) == [24]


async def test_stale_reply_on_the_same_connection_is_discarded(sim):
    sim.framing = "tcp"  # MBAP only: a reply with an older transaction id
    connection, client = await make_client(sim.port, FRAMER_TCP)
    sim.inject_stale = True
    assert await client.read_holding_registers(160, 0x3302, 1) == [24]
    await connection.close()


async def test_unit_not_on_the_link_is_refused(client):
    with pytest.raises(ValueError):
        await client.read_holding_registers(77, 0x3300, 1)


async def test_write_single_and_block(client, sim):
    await client.write_register(160, 0x3302, 25)
    await client.write_registers(160, 0x3300, [4, 2, 23])
    assert [sim.regs[a] for a in (0x3300, 0x3301, 0x3302)] == [4, 2, 23]
    assert [(w.fc, w.address, w.values) for w in sim.writes] == [(6, 0x3302, [25]), (16, 0x3300, [4, 2, 23])]


async def test_flag_writes(client, sim):
    await client.write_register(160, 0x330B, 0x0A)
    await client.write_register(160, 0x3312, 0x0A)
    await client.write_register(160, 0x330B, 0)
    assert (sim.regs[0x330B], sim.regs[0x3312]) == (0, 0x0A)


async def test_write_exception_is_reported(client, sim):
    with pytest.raises(ModbusExceptionResponse) as err:
        await client.write_register(160, 0x3302, 31)
    assert err.value.code == 3
    assert sim.writes == []


@pytest.mark.parametrize(
    "unit, address, values",
    [
        (1, 0x3300, [1]),  # wrong unit
        (160, 0x3306, [2]),  # IFeel flag: 0 or 1 only
        (160, 0x3307, [9]),  # IFeel temperature: 10-40 only
        (160, 0x3307, [41]),
        (160, 0x3306, [0, 25]),  # the IFeel block must enable: [1, value]
        (160, 0x3306, [1, 50]),
        (160, 0x3306, [1, 25, 0]),
        (160, 0x3308, [0]),
        (160, 0x330A, [1]),  # slave id: never
        (160, 0x330E, [0x0A]),  # timer flag: read only
        (160, 0x3312, [1]),  # sleep flag: only 0 and 0x0A
        (160, 0x330B, [0x0A, 0]),  # flags: one register at a time
        (1, 0x330B, [0x0A]),  # flag on the wrong unit
        (160, 0x4005, [0]),  # internal area
        (160, 0x3302, [1, 2]),  # runs past 0x3302
        (160, 0x3300, [1, 1, 24, 0]),  # too many
    ],
)
async def test_writes_outside_the_control_registers_are_refused_client_side(client, sim, unit, address, values):
    with pytest.raises(ValueError):
        if len(values) == 1:
            await client.write_register(unit, address, values[0])
        else:
            await client.write_registers(unit, address, values)
    assert sim.writes == [] and sim.requests == []


async def test_connection_refused():
    connection, c = await make_client(1)
    with pytest.raises(ModbusConnectionError):
        await c.read_holding_registers(160, 0x3300, 1)
    await connection.close()


async def test_missing_serial_port_is_a_connection_error():
    connection = ModbusConnection(ModbusSerialParams(device="/dev/does-not-exist-electra"))
    c = ModbusClient({160: connection.for_unit(160)}, write_unit=160, timeout=0.3)
    with pytest.raises(ModbusConnectionError):
        await c.read_holding_registers(160, 0x3300, 1)
    await connection.close()


async def test_reconnects_after_the_server_drops_the_connection(sim, framer):
    connection, c = await make_client(sim.port, framer)
    events = []
    c.on_event = lambda kind, detail: events.append(kind)
    await c.read_holding_registers(160, 0x3300, 1)
    for writer in list(sim._writers):  # noqa: SLF001 - simulate a dropped link
        writer.transport.abort()
    await asyncio.sleep(0.1)
    try:
        await c.read_holding_registers(160, 0x3300, 1)
    except (ModbusConnectionError, ModbusTimeout):
        pass  # the request in flight may fail; the next one reconnects
    assert await c.read_holding_registers(160, 0x3300, 1) == [1]
    assert "connection_lost" in events
    await connection.close()


async def test_requests_never_interleave(client, sim):
    results = await asyncio.gather(*(client.read_holding_registers(160, 0x3300 + i, 1) for i in range(5)))
    assert results == [[1], [1], [24], [24], [0]]
