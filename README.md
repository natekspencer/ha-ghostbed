# GhostBed Climate Pro for Home Assistant

A custom integration for the GhostBed Climate Pro. It connects over Bluetooth,
so it needs no account or internet connection.

> **Not yet tested on a real bed.** It was built from version 1.0 of the
> official Android app and tested against a simulated bed.

## Requirements

- Home Assistant 2026.10 or later.
- A Bluetooth adapter or an ESPHome Bluetooth proxy in range of the bed. A proxy
  needs active connections turned on.

## Setup

1. Copy `custom_components/ghostbed` into the `custom_components` folder of your
   Home Assistant configuration, and restart.
2. Home Assistant should discover the bed. Otherwise, go to **Settings** >
   **Devices & services** > **Add integration** and choose **GhostBed Climate Pro**.

## Entities

Beds with two zones have these for each side:

| Entity | Notes |
| --- | --- |
| Climate | On and off, target temperature, and a boost preset (60 minutes) |
| Timer | Minutes until the side turns off, or 0 for no timer |
| Climate response | Gentle, standard or responsive |
| Schedule | Turns the schedule on or off. Set it up in the official app first |
| Heart rate, breathing rate | Unknown when there is no reading |
| Boost remaining | Disabled by default |

And these for the whole bed:

| Entity | Notes |
| --- | --- |
| Water level | Reports a problem when the water is low |
| Error | E1 to E6, as in the official app |
| Ambient temperature | |
| Sounds | |
| Daily hygiene, daily hygiene start | The one-hour daily cycle |
| Hygiene cycle | The four-hour cycle. Disabled by default |

The hygiene cycle makes the mattress hot for hours. Only start it when nobody is
in bed, and keep that in mind before exposing it to a voice assistant or using
it in an automation.

## Good to know

- Home Assistant stays connected to the bed, which is one of the four Bluetooth
  connections the official app says the bed supports.
- The bed's clock is set from Home Assistant's time zone.
- Schedule times and temperatures, the temperature unit, the self-test and sleep
  reports are only in the official app.

## Development

`custom_components/ghostbed/pyghostbed` holds the Bluetooth protocol and client.
It does not depend on the rest of the integration, so that it can become a
separate library later, along with `tests/pyghostbed`. Its
[README](custom_components/ghostbed/pyghostbed/README.md) lists what still has to
be confirmed on a real bed.

To run the integration in VS Code, run `uv sync`, install the Python Debugger
extension and pick a launch configuration:

- **Home Assistant (simulated bed)** needs no hardware. The bed is discovered
  within a few seconds, and a minute passes in it every minute.
- **Home Assistant (real Bluetooth)** uses this computer's Bluetooth. macOS asks
  for permission the first time.

Then open <http://localhost:8123>. Both keep their data in `config`. Delete
everything in there except `configuration.yaml` to start again.

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

### Simulated bed

`tests/pyghostbed/simulator.py` stands in for a bed in the tests and the first
launch configuration:

```python
from custom_components.ghostbed.pyghostbed import GhostBedClient
from tests.pyghostbed.simulator import SimulatedBed

bed = SimulatedBed()
client = GhostBedClient(bed.device, connector=bed.connect)
await client.connect()

bed.left.heart_rate = 58
bed.report()  # Send the change to the client.
bed.advance(30)  # Let 30 minutes pass.
bed.drop_connection()
```

Set `available`, `fail_writes` or `chunk_size` to try failures and split
notifications, and read `received` to see what was sent.

The simulator comes from the same reading of the app as the client, so passing
against it does not show that a real bed will agree. Its module docstring lists
which behavior is a guess.

## Trademarks

This project is not affiliated with or endorsed by GhostBed. The GhostBed and
Climate Pro names and logos belong to their owner, and are only used to identify
the product.

## License

The code is under the [MIT License](LICENSE). It does not cover the GhostBed
logos in `custom_components/ghostbed/brand/`.
