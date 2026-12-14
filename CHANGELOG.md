# Changelog

## 1.0.2

* No default fan speed or setpoint is written anymore. When the unit reports a fan speed or setpoint outside the known
  range, turning on, a mode change or a fan change (which send mode, fan and setpoint together) is refused with an
  error asking to choose the missing value first, instead of writing Medium or 24 °C. A setpoint change alone is still
  sent (it does not touch the fan). In Standby, such a value is shown as unknown instead of the default.
* IFeel control is now an option, off by default for new setups. The setup asks whether to use it (and only then for
  its room sensors); the options show its settings on a second page only while it is on. While it is off, the
  "IFeel control" switch, "IFeel room sensor" select and "IFeel control status" sensor are not created (left-over ones
  are removed), and switching it off hands IFeel back to the unit. Its settings are kept for when it is switched on
  again. Existing entries are migrated (config entry 1.2): IFeel control stays on if room sensors were offered for it.
* README: install through the HACS catalog search first.

## 1.0.1

* Manifest category `climate.heat_pumps_air_conditioning`.
* HACS and hassfest validation on every push, for the Home Assistant Marketplace catalog.
* New README screenshots of the fork (thermostat dialog and device page).

## 1.0.0 (Electra AC over serial, the fork)

First release of the fork of [shaysudm/ha-electra-gemini-modbus](https://github.com/shaysudm/ha-electra-gemini-modbus)
0.6.4. The AC logic (registers, coordinator, IFeel control) is unchanged; the connection and setup are new.

* New domain `electra_ac_serial` and name "Electra AC over serial"; installs next to the original. Needs Home Assistant
  2026.11.
* The AC is reached through Home Assistant's shared Modbus link (the `modbus` integration's `modbus-connection`
  layer) instead of the integration's own Modbus TCP client.
* Serial ports: USB RS-485 adapters, ESPHome serial proxies and `socket://` bridges, chosen with the serial port picker.
* Network gateways in Modbus TCP or RTU over TCP (an Elfin EW11/EW41B can stay on its factory "None" protocol).
* Setup menu (serial port / network gateway), a troubleshooting screen when the AC does not answer, `port_in_use` and
  `unknown` errors.
* The controller board's serial number is the unique ID: the same AC added on another port updates its entry, and
  reconfigure refuses a different AC.
* Climate uses the native temperature properties; entities opt in to in-place entity ID changes; explicit
  `PARALLEL_UPDATES`.
* `tools/poll_real_ac.py` takes a serial port, URL or `tcp://host:port`.

## 0.6.4

* **Boards that do not take IFeel over Modbus:** when the AC switches IFeel on but keeps using another temperature
  right after IFeel control is switched on (seen on board 1A0040), IFeel control now stops with the status "Stopped:
  IFeel over Modbus not supported" and a notification, instead of "Stopped: the remote's IFeel".
* The device page also shows the part number and revision of boards that store them in another layout (board 1A0040).
* Diagnostics: the copy of the board's serial number in the live cells (`0x4813`-`0x481A`) is now masked too. Before,
  the unit-1 snapshot showed it there.
* README: a "Compatibility" section, and "Download diagnostics" can take up to a minute.

## 0.6.3

* **Diagnostics for problem reports:** "Download diagnostics" now includes the last 30 minutes of what the integration
  saw and did, and a snapshot of every register of the board's unit 1 (read when downloading, read only), so a problem
  can be analysed from one file. The 30 minutes hold: every poll with its raw registers, the once-a-second reads where
  something changed, every write with its reason, every request with where it came from (a user, an automation or a
  script by name, no user names), refusals with their reason, IFeel control's on / off decisions with the room
  temperature, its events with the registers behind them, and connection events. Serial numbers and the gateway
  address are left out.
* A "Problem report" form for GitHub issues, and a "Reporting a problem" section in the README.

## 0.6.2

* The integration has its own icon in Home Assistant (shown on the integrations and device pages after a restart; Home
  Assistant 2026.3 or later). The README has "Open in HACS" and "Add integration" buttons.

## 0.6.1

* The device page shows the controller board: its part number as the model ID, its barcode as the serial number, and
  its hardware revision together with the indoor unit's product and serial numbers as the hardware version (read once
  at startup; left out when the internal cells cannot be read).

## 0.6.0

* **Auto mode removed.** On this unit Auto keeps the direction it picks at its start, and once froze the indoor coil
  (see the README, "Why there is no Auto mode"). Home Assistant refuses Auto with a clear error. If the AC is put in Auto
  at the remote, it is shown as Auto (with the direction it chose), setpoint and fan changes are refused until another
  mode is chosen, and a warning is logged.
* IFeel control is refused in Auto (`refused_auto`).
* The coil temperature is read as a signed value, so a frozen coil (below 0 °C) is shown and acted on instead of being
  taken for a sensor fault (plausible range -30 to 80 °C).
* The coil freeze guard now also works in Heat. The two coil limits are now called "Coil freeze protection limit" and
  "Coil overheat protection limit in Heat".

## 0.5.0

* **No IFeel in Dry:** setting Dry from Home Assistant suspends IFeel control (`suspended_dry`), like Fan.
* **Heat:** a new option, "Minimum time between compressor stop and start in Heat" (default 5 minutes; the unit has no
  8-minute timer in Heat), and a coil overheat guard (default 65 °C). In Heat, one failed recovery of a lost value stops
  IFeel control (a lost value means "heat" there).
* No keep-alive is sent while a lost value is being checked.
* The internal cells' mode check now covers Heat; normal Heat coil readings (up to about 62 °C) are no longer taken for a
  sensor fault.
* Clearer notes on the compressor-state and board-temperature entities.

## 0.4.1

* Setup checks the internal cells: if they can be read, a second screen chooses the room sensors for IFeel control; if
  not, a warning explains that IFeel control is not available.
* The gateway's address and port can be changed with "Reconfigure".

## 0.4.0

* Two new options (both off by default): "Keep IFeel control when the remote turns the AC off and on" and "Keep IFeel
  control through Shabbat mode" (pause instead of stop; new status `suspended_shabbat`).

## 0.3.0

* While IFeel control is on, the status block is read every second: the unit keeps an IFeel value only while it is read
  at least about every 2 s. A lost value is noticed within about 2 s and re-sent; if the AC does not keep the values,
  IFeel control stops with a notification. A debug log is recorded only for a loss the read rate does not explain.

## Earlier versions

Not published.
