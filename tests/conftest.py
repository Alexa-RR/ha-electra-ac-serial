# SPDX-FileCopyrightText: 2026 shaysudm
# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixtures: the simulator as a real TCP server, and the custom component on the path."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# The Home Assistant test plugin blocks sockets, but the simulator is a real TCP server on localhost (and on Windows the
# event loop itself needs a loopback socket pair), so switch the blocking off.
import pytest_socket

pytest_socket.disable_socket = lambda *args, **kwargs: None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "simulator"))

from ac_simulator import AcSimulator  # noqa: E402


@pytest.fixture
async def sim():
    simulator = AcSimulator()
    simulator.port = await simulator.start()
    yield simulator
    await simulator.stop()


def entry_data(sim, host: str = "127.0.0.1") -> dict:
    """Config entry data reaching the simulator over the network, in the simulator's framing (a Modbus TCP gateway,
    or RTU frames through a transparent bridge)."""
    return {"type": "network", "host": host, "port": sim.port, "framer": "rtu" if sim.framing == "rtu" else "socket"}


@pytest.fixture
def fast_link(monkeypatch):
    """A 0.3 s request timeout instead of 3 s, so the timeout paths run quickly."""
    from custom_components.electra_ac_serial import modbus

    original = modbus.ModbusClient.__init__

    def init(self, *a, **k):
        k["timeout"] = 0.3
        original(self, *a, **k)

    monkeypatch.setattr(modbus.ModbusClient, "__init__", init)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(request):
    # Only the Home Assistant tests need this (and the hass fixture); the plain tests run without it.
    if "hass" in request.fixturenames:
        request.getfixturevalue("enable_custom_integrations")
