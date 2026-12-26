<!-- BEGIN AUTO-GENERATED HEADER -->

[![Release](https://img.shields.io/github/v/release/natekspencer/ha-ghostbed?style=for-the-badge)](https://github.com/natekspencer/ha-ghostbed/releases)
[![Marketplace Badge](https://img.shields.io/badge/Marketplace-custom-41BDF5.svg?style=for-the-badge)](https://my.home-assistant.io/redirect/hacs_repository/?owner=natekspencer&repository=ha-ghostbed&category=integration)
[![Buy Me A Coffee/Beer](https://img.shields.io/badge/Buy_Me_A_☕/🍺-F16061?style=for-the-badge&logo=ko-fi&logoColor=white&labelColor=grey)](https://ko-fi.com/natekspencer)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor_💜-6f42c1?style=for-the-badge&logo=github&logoColor=white&labelColor=grey)](https://github.com/sponsors/natekspencer)
[![GitHub Stars](https://img.shields.io/github/stars/natekspencer/ha-ghostbed?style=for-the-badge&logo=github&label=Star&color=yellow)](https://github.com/natekspencer/ha-ghostbed)

![Downloads](https://img.shields.io/github/downloads/natekspencer/ha-ghostbed/total?style=flat-square)
![Latest Downloads](https://img.shields.io/github/downloads/natekspencer/ha-ghostbed/latest/total?style=flat-square)

<!-- END AUTO-GENERATED HEADER -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/ghostbed/brand/dark_logo.png">
  <img alt="GhostBed logo" src="custom_components/ghostbed/brand/logo.png">
</picture>

# GhostBed Climate Pro for Home Assistant

Home Assistant integration for the GhostBed Climate Pro mattress cover. It
connects over Bluetooth, which needs no account or internet connection, or over
Wi-Fi through GhostBed's servers.

It has been tested on a two-zone Climate Pro with firmware 4.1.87. Wi-Fi is newer
and less tested.

## Requirements

- Home Assistant 2026.10 or later.
- For Bluetooth, an adapter or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html)
  in range of the bed. A proxy needs active connections turned on.
- For Wi-Fi and sleep reports, a bed that is already on Wi-Fi in the GhostBed app, and
  a GhostBed account, preferably [one of its own](#a-separate-account).

<!-- BEGIN AUTO-GENERATED INSTALLATION -->

<!-- ha-marketplace:exclude-start -->

## ⬇️ Installation

### Marketplace (Recommended)

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=natekspencer&repository=ha-ghostbed&category=integration)

1. Use the **My Home Assistant** badge above and confirm adding `natekspencer/ha-ghostbed` as a custom repository
2. Search for `GhostBed Climate Pro` in **Settings** > **Marketplace** and select it
3. Select **Install**
4. Restart Home Assistant if prompted

> ℹ️ Requires Home Assistant 2026.10 or later. On versions before 2026.11, set up [HACS](https://hacs.xyz/docs/use/) first. The badge then opens HACS instead: add `natekspencer/ha-ghostbed` as a custom repository in HACS if it isn't offered, then search for `GhostBed Climate Pro`, select **Download**, and restart Home Assistant.

### Manual

If you prefer manual installation:

1. Download or clone this repository
2. Copy the `custom_components/ghostbed` folder to your Home Assistant `custom_components` directory
3. Restart Home Assistant

> ⚠️ Manual installation will not provide automatic update notifications. Marketplace installation is recommended unless you have a specific need.

<!-- ha-marketplace:exclude-end -->

## ➕ Setup

Home Assistant discovers the bed when it is in range of a Bluetooth adapter or
proxy. Go to [Settings > Devices & services](https://my.home-assistant.io/redirect/integrations/)
and select **Add** on the discovered **Climate Pro**.

If it isn't discovered, you can set up the integration by clicking on the following badge:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ghostbed)

Alternatively:

1. Go to [Settings > Devices & services](https://my.home-assistant.io/redirect/integrations/)
2. In the bottom-right corner, select **Add integration**
3. Type `GhostBed Climate Pro` and select the **GhostBed Climate Pro** integration
4. Follow the instructions to add the integration to your Home Assistant
<!-- END AUTO-GENERATED INSTALLATION -->

### Bluetooth or Wi-Fi

When you add the integration yourself, it asks how to connect:

- **Bluetooth** is recommended if the bed is in range. It is faster and keeps
  working without the internet. After connecting, you can also sign in to a
  GhostBed account to add [sleep reports](#sleep-reports) and Wi-Fi as a backup, or
  continue without it.
- **Wi-Fi** works from anywhere, but only while GhostBed's servers do. Sign in with
  a GhostBed account, then enter the code that GhostBed emails you.

The password is not saved. Home Assistant keeps the email address and a token that
stays signed in, and asks you to sign in again if GhostBed ends that. Diagnostics
include neither.

#### A separate account

We recommend a GhostBed account just for Home Assistant, which joins your bed. If it
shares yours, signing out in the app also signs out Home Assistant. GhostBed also ends
every sign-in of an account when a phone or Home Assistant tries one that has ended, so
they can keep signing each other out.

A second phone makes this easier. With only one, create the invitation code first and
write it down. Then sign out, create the new account and continue with step 3 on the same
phone, before the code expires.

1. On the second phone, create a new account in the GhostBed app, with another email
   address.
2. On your own phone, open **Your Beds** in the app and select **Create invitation
   code**. It works once, and only for a few minutes.
3. Next to the bed, add it in the app on the second phone, and enter the code when it
   says that the bed is linked to another account.
4. Sign out of the new account on that phone. Do this before the next step, as it would
   sign out Home Assistant too.
5. Sign in to the new account in Home Assistant. If the bed already uses yours, open the
   three-dot menu of its entry, select **Reconfigure** and then **Sign in to GhostBed
   again**.

The new account has the same sleep reports, sleep windows and control over Wi-Fi. Don't
sign in to it anywhere else.

Your own account works too. If you are then asked to sign in repeatedly, open the app on
every phone that has it, and any other Home Assistant with the account, so that each one
notices that it is signed out. Then sign in again on all of them.

#### Using both

A bed can use both, so that one takes over when the other fails:

- **Set up over Bluetooth:** sign in when the setup offers it. To do it later, open the
  three-dot menu of the bed's entry on the integration page and select
  **Reconfigure**. If Bluetooth keeps failing, Home Assistant also suggests this under
  **Settings** > **Repairs**.
- **Set up over Wi-Fi:** there is nothing to do. Home Assistant uses Bluetooth when
  the bed comes into range. This needs the bed's Bluetooth address, which GhostBed
  normally has. If yours stays on Wi-Fi, remove the bed and set it up over Bluetooth.

Bluetooth is preferred unless you change **Connection preference**, on the bed's
device page or in the options of its entry:

| Preference | What it does |
| --- | --- |
| Prefer Bluetooth | Uses Wi-Fi only while Bluetooth does not work |
| Prefer Wi-Fi | Uses Bluetooth only while Wi-Fi does not work |
| Bluetooth only | Never controls the bed over Wi-Fi, but still uses your account for sleep reports |
| Wi-Fi only | Never connects over Bluetooth |

After a connection fails, Home Assistant leaves it for 5 minutes before trying to
return to it, and for longer if it keeps failing. **Connection type** shows which one
is in use. To forget your account, select **Reconfigure** and then **Remove the
account**. GhostBed can only end all sign-ins of an account at once, so Home Assistant
does not do that then.

## 📸 Screenshots

### The bed

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/bed-sides-dark.png">
    <img alt="The devices within the bed: its left and right sides" src="docs/bed-sides-light.png" width="400" align="top">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/bed-sensors-dark.png">
    <img alt="The bed's sensors: ambient temperature and water level" src="docs/bed-sensors-light.png" width="400" align="top">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/bed-configuration-dark.png">
    <img alt="The bed's settings: connection preference, daily hygiene and its start time, and sounds" src="docs/bed-configuration-light.png" width="400" align="top">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/bed-diagnostic-dark.png">
    <img alt="The bed's diagnostics: connection type and error" src="docs/bed-diagnostic-light.png" width="400" align="top">
  </picture>
</p>

### Each side

The sleep sensors and the sleep window need a GhostBed account. **In bed** and the
measured values do not.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/side-controls-dark.png">
    <img alt="A side's climate control and timer" src="docs/side-controls-light.png" width="400" align="top">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/side-configuration-dark.png">
    <img alt="A side's settings: climate response, schedule, and the start and end of its sleep window" src="docs/side-configuration-light.png" width="400" align="top">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/side-sensors-dark.png">
    <img alt="A side's sensors: breathing and heart rates, whether somebody is in bed, the measured time in bed, and last night's sleep, such as its score, time asleep, bedtime, wake time and shares of deep, light and REM sleep" src="docs/side-sensors-light.png" width="400" align="top">
  </picture>
</p>

## 🧩 Entities

Beds with two zones have a device for each side, within that of the bed. Actions for
the bed, or for the area it is in, include both sides. Each side has these, as does
a bed with one zone:

| Entity | Notes |
| --- | --- |
| Climate | On and off, target temperature, and a boost preset (60 minutes) |
| Timer | Minutes until the side turns off, or 0 for no timer |
| Climate response | Gentle, standard or responsive |
| Schedule | Turns the schedule on or off. Set it up in the official app first |
| Heart rate, breathing rate | Unknown when there is no reading |
| In bed | On while the bed measures a heart or breathing rate |
| Measured time in bed, average heart rate and average breathing rate | See [below](#time-in-bed) |
| Boost remaining | Disabled by default |

With a GhostBed account, each side also has last night's sleep report, as in the
official app. See [below](#sleep-reports).

And these are for the whole bed:

| Entity | Notes |
| --- | --- |
| Water level | Reports a problem when the water is low, until it has been fine for 5 minutes |
| Error | E1 to E6, as in the official app |
| Ambient temperature | |
| Sounds | |
| Daily hygiene, daily hygiene start | The one-hour daily cycle |
| Hygiene cycle | The four-hour cycle. Disabled by default |
| Connection type | Bluetooth, Wi-Fi or disconnected |
| Connection preference | Only for beds that can use both. See [above](#using-both) |

The hygiene cycle makes the mattress hot for hours. Only start it when nobody is
in bed, and keep that in mind before exposing it to a voice assistant or using
it in an automation.

### Time in bed

The bed measures these without an account, whatever the sleep window is. They count
stays of at least three hours, so a nap does not replace last night:

- They change each time that somebody gets up, so getting up during the night shows the
  night so far. Coming back within an hour continues it.
- Time out of bed does not count, nor does time without a connection to the bed, except
  for up to ten minutes.
- They cannot tell whether somebody is asleep, and could count a pet. For the sleep
  score and stages, use the reports below. Those have a **Time in bed** and averages of
  their own, which differ as they only cover the sleep window.

### Sleep reports

GhostBed's servers make these from what the bed sends them over Wi-Fi, so the bed has
to be online and the entry needs your GhostBed account. The bed itself can still be
controlled over Bluetooth, also with **Bluetooth only**. If you set it up over
Bluetooth, [add the account](#using-both).

| Entity | Notes |
| --- | --- |
| Sleep score, sleep age, sleep efficiency | |
| Time asleep, time in bed, time awake, time to fall asleep | |
| Deep, light and REM sleep | Percentage of the night |
| Wake-ups | |
| Average heart rate, average breathing rate | |
| Bedtime, wake time | |

Each side also has a **Sleep window start** and **Sleep window end**, which are the same
as in the app. A report only covers that time, so what comes before or after it does
not count. If you change the window, GhostBed also makes new reports for nights that
have ended.

The reports change when the window ends, and are checked every half hour. If nobody
slept on that side, they are unknown from eight hours after that, as a report can take
that long. For a window in the day, it may only come after midnight. The weekly and
monthly reports and the timeline are only in the app.

## 💡 Good to know

- Over Bluetooth, Home Assistant stays connected to the bed, which is one of the
  four connections the official app says the bed supports.
- If the bed goes silent for a minute and then doesn't answer either, Home Assistant
  connects to it again. Otherwise, somebody could seem to be in bed for hours.
- Over Wi-Fi, changes take a few seconds to show. The bed sometimes goes silent for
  up to 20 seconds. Home Assistant then waits for it and sends the command once
  more, so it can take up to a minute to report that a command failed.
- The bed's clock is set from Home Assistant's time zone.
- Schedule times and temperatures, the temperature unit, and the self-test are
  only in the official app.

### If something is wrong

1. Look at **Connection type** on the bed's page, which says how the bed is connected.
2. Open the three-dot menu of the bed's entry on the integration page and select
   **Download diagnostics**. Under `recent_problems` it says when and why a
   connection failed. It has no heart or breathing rates, and nothing that
   identifies you or the bed.
3. To follow along, select **Enable debug logging** in the same menu. The log then says
   when the bed connects or changes to its other connection, why that failed, what
   changes on the bed, such as `left target temperature 66 → 68 °F`, and which night's
   sleep report is shown. Home Assistant offers the log for download when you turn it
   off again.

Please add the diagnostics when you [report an issue](https://github.com/natekspencer/ha-ghostbed/issues).

For development, the messages themselves have a logger of their own, as the bed repeats
them every 1.5 seconds. They include heart and breathing rates:

```yaml
logger:
  logs:
    pyghostbed.raw: debug
```

## Development

`custom_components/ghostbed/pyghostbed` holds the protocol, and the Bluetooth and Wi-Fi
clients.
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

To release, publish a GitHub release tagged with the version, such as `0.1.0`.
The release workflow writes that version into `manifest.json` and attaches
`ghostbed.zip`, which the Marketplace and HACS install. The version in the
repository stays `0.0.0`.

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

The simulator comes from the same reading of the app as the client, corrected
where a real bed behaved differently. Its module docstring lists which behavior
is still a guess.

## Trademarks

This project is not affiliated with or endorsed by GhostBed. The GhostBed and
Climate Pro names and logos belong to their owner, and are only used to identify
the product.

## License

The code is under the [MIT License](LICENSE). It does not cover the GhostBed
logos in `custom_components/ghostbed/brand/`.

<!-- BEGIN AUTO-GENERATED FOOTER -->

## ❤️ Support Me

I maintain this Home Assistant integration in my spare time. If you find it useful, consider supporting development:

- 💜 [Sponsor me on GitHub](https://github.com/sponsors/natekspencer)
- ☕ [Buy me a coffee / beer](https://ko-fi.com/natekspencer)
- 💸 [PayPal (direct support)](https://www.paypal.com/paypalme/natekspencer)
- ⭐ [Star this project](https://github.com/natekspencer/ha-ghostbed)
- 📦 If you’d like to support in other ways, such as donating hardware for testing, feel free to [reach out to me](https://github.com/natekspencer)

## 📈 Star History

[![Star History Chart](https://api.star-history.com/chart?repos=natekspencer/ha-ghostbed&type=date&legend=top-left)](https://www.star-history.com/?repos=natekspencer%2Fha-ghostbed)

<!-- END AUTO-GENERATED FOOTER -->
