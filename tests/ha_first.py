# SPDX-FileCopyrightText: 2026 Alexa-RR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loaded first (pytest.ini: -p tests.ha_first), so pytest-homeassistant-custom-component 0.13.375 (built for Home
Assistant 2026.10.4) also runs on 2026.11, the oldest version this fork supports:

* 2026.11 aliases httpx to httpx2 when homeassistant is imported, which must happen before the harness imports respx;
* _clear_logger_overwrites moved from logger/__init__.py to logger/helpers.py.

Remove once a harness release for 2026.11 is out."""
import homeassistant  # noqa: F401
from homeassistant.components import logger

if not hasattr(logger, "_clear_logger_overwrites"):
    from homeassistant.components.logger.helpers import _clear_logger_overwrites

    logger._clear_logger_overwrites = _clear_logger_overwrites  # noqa: SLF001
