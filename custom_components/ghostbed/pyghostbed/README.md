# pyghostbed

Library for the GhostBed Climate Pro. It connects to the bed over Bluetooth, or
over Wi-Fi through GhostBed's cloud, sends commands and tracks its state.

It is part of the GhostBed integration for now, but does not depend on Home
Assistant or the rest of the integration. To use it by itself, copy this folder
somewhere and install `bleak`, `bleak-retry-connector` and `cryptography`.

It was worked out from versions 1.0 and 1.0.1 of the official Android app, then
tested on a two-zone bed with firmware 4.1.87. See
[Seen on a real bed](#seen-on-a-real-bed) for what that showed.

## Usage

```python
import asyncio

from bleak import BleakScanner

from pyghostbed import LOCAL_NAME_PREFIX, GhostBedClient, Side, commands


async def main() -> None:
    device = await BleakScanner.find_device_by_filter(
        lambda _, advertisement: (advertisement.local_name or "").startswith(
            LOCAL_NAME_PREFIX
        )
    )
    if device is None:
        raise SystemExit("No bed found")

    client = GhostBedClient(device)
    client.subscribe(lambda: print(client.connected, client.state))
    await client.connect()
    await asyncio.sleep(2)  # The status arrives shortly after connecting.

    await client.send(commands.set_power(left=True))
    await client.set_temperature(Side.LEFT, 68)
    await client.disconnect()


asyncio.run(main())
```

- Use `client.send()` with anything in `commands`. The client has its own
  methods for temperature, schedule, boost, climate response and daily hygiene,
  because those depend on values the bed has reported.
- Single-zone models only use the left side. `is_single_zone(device.name)` tells
  you which kind a bed is.
- `connect()` sets the bed's clock. Pass `now` to `GhostBedClient` if the
  computer's time zone is not the bed's.
- The client does not reconnect by itself. Listeners are called when the
  connection is lost, and `connect()` can then be called again. It starts with
  an empty state, so old values are not mistaken for current ones.
- Failures to connect or send raise `GhostBedConnectionError`.

## Frame format

| Bytes | Content |
| --- | --- |
| 2 | `AA 10` |
| 1 | Length of the whole frame |
| 16 × n | Body, encrypted with AES-128-ECB and PKCS#7 padding |
| 2 | CRC-16/MODBUS of everything before it, low byte first |

The decrypted body is a length, then one or more messages of length, code and
payload. Each length includes its own byte. The key is the same for every bed.

Frames are written whole, and a schedule takes 69 bytes. If the bed only
supports writing without a response, that needs an MTU of at least 72.

## Over Wi-Fi

`GhostBedCloudClient` works like `GhostBedClient`, with the same state and
commands, but goes through GhostBed's servers. It also needs `aiohttp` and
`paho-mqtt`.

```python
import aiohttp

from pyghostbed.cloud import GhostBedCloud
from pyghostbed.cloud_client import GhostBedCloudClient


def save(refresh_token: str | None) -> None:
    """Keep this somewhere private, replacing the last one."""


async def main(email: str, password: str) -> None:
    async with aiohttp.ClientSession() as session:
        cloud = GhostBedCloud(session, on_refresh_token=save)
        await cloud.request_code(email)
        await cloud.sign_in(email, password, input("Emailed code: "))
        [bed, *_] = await cloud.beds()
        client = GhostBedCloudClient(cloud, bed.id)
        await client.connect()
        print(client.state)
        await client.disconnect()
```

Next time, pass the last token that was saved as `refresh_token` instead of
signing in. Each one works only once, so always keep the newest. `save` gets `None`
when it is refused: forget it then, as trying it again signs out the app too.

Power, targets, climate response, timers, boost and sounds have been tested on the
left side of a real bed this way, with `scripts/cloud_check.py`. Schedules, hygiene
cycles, the unit and self-tests have not, and use the fields that the app sends.

A command that the cloud accepts may still not take effect. In one of three runs,
the bed sent nothing for 11 and then 20 seconds, then several messages at once. In
that time the cloud accepted four commands, of which one was acknowledged. A silence
like that may also be why a new target never showed in the first run.

So the client waits five seconds for each command to be acknowledged. If the bed has
gone silent, it waits up to 25 more for it to be heard from. Then it sends the
command again once, and raises `GhostBedConnectionError` if that fails too. The
command could still arrive after that. Self-tests are never sent twice. Waiting for
a silent bed has only been tested with a fake one.

This is how the app uses Wi-Fi. It was worked out from version 1.0.1 of the app
and tested with `scripts/cloud_probe.py` on 2026-12-23. The app has no command
that changes the broker the bed uses.

Calls are JSON sent with `POST` to `https://climate-pro-api.ghostbed.technology/`.
Replies are `{"code", "message", "data"}`, where code 200 is success whatever the
HTTP status. The token goes in `Authorization` as it is, without `Bearer`.

| Path | Body | Returns |
| --- | --- | --- |
| `ghost/login/sendVerifyCode` | `email`, `isNewUser` | Nothing, but emails a code |
| `ghost/login/login` | `emailName`, `password`, `verifyCode` | `token`, `refreshToken`, `mqttCredentials` |
| `ghost/login/refresh` | `refreshToken`, without `Authorization` | The same, all new |
| `ghost/deviceBinding/getBinding` | None | The account's beds, with their `devId` |
| `ghost/mqtt/credentials` | None | A broker login |
| `ghost/macReport/getMacReport` | `macId`, `type`, `reportTime`, `lang` | A night's sleep report |
| `ghost/ghostBedParameters/setParameters` | `devId`, `deviceTime` and the fields to set | Nothing |

- Signing in without a code failed with code 400, `Invalid parameters`, both
  times. Tokens last an hour, and broker logins 24 hours.
- The broker uses TLS on port 8883. A bed's status is on `device/ghost/<devId>`,
  and arrives about every 2.3 seconds without asking for it.
- In a status, `params` has named fields such as `L_Temp`, and `Ble` with a whole
  frame in hex. That frame had every message seen over Bluetooth except `50`.
- `L_Curr_Temp` and other named temperatures have tenths of a degree.
- `lTemp` sets the left target and `lEnable` its power, as strings. The bed
  reported a new target after about 1.6 seconds. As over Bluetooth, setting a
  target turned the side on.
- The fields of the other commands are in `cloud_commands.py`.
- After a command, a message with `"cmd": "setting"` arrives on the status topic,
  mostly within two seconds. The next report can still have the old value. It does
  not say which command it is for.
- `deviceTime` is what the app sends: local time in seconds, less eight hours.
- `setParameters` also has a `factory` field, which probably resets the bed.

The status also has the bed's own readings, which suggest what two messages mean.
The first two bytes of `EA` look like each side's fan speed in percent, and bytes
6 and 7 of `E9` like a fan's speed in RPM.

The cloud also makes sleep reports, which are not available over Bluetooth. They were
read with `scripts/sleep_probe.py` on 2026-12-24:

- `macId` is the `devId`. `type` is 1 for the left side and 2 for the right.
- `reportTime` is the date of the evening, such as `2027-01-05`. The report covers
  the user's sleep window, which it has as `2027-01-05 22:00~2027-01-06 07:00`.
- Durations are text such as `7h 30m`, stages are percentages, and times are local.
  If nobody slept, the values are zero.
- `getMacWeekReport`, with `beginTime` and `endTime`, and `getMacMoonReport`, with
  `moonTime`, have averages. `ghost/sleepWindow/getSleepWindow` has the window.
- `ghost/sleepWindow/updateSleepWindow` sets it. It takes `macId` and both sides'
  times, such as `22:00`: `lInBed`, `lUpBed`, `rInBed` and `rUpBed`. Reports only
  cover the window, and changing it in the app also changed that of a past night.
- The bed's topic also has `lz_sleep_…` messages, which the app does not use. The
  reports are probably made from them.

Several sign-ins on one account work at the same time, and a new one does not end the
others. Two things do end all of them:

- `ghost/login/logout`, so the client does not use it. Other calls then fail with 401.
- Renewing with a `refreshToken` that was already used. One from a sign-in that has
  ended seems to do the same. Other sign-ins then work until they have to be renewed,
  which can be an hour later. So anything that keeps trying an old one, even the app,
  keeps signing out the rest.

Renewing an ended sign-in fails with code 401 or 500, `Refresh token is invalid,
expired, or already used`. Not known: how long an unused `refreshToken` lasts.

## Seen on a real bed

A two-zone bed (`GB_B2_…`) with firmware 4.1.87, on 2026-12-23:

- It accepts a connection from something other than the official app.
- Its write characteristic supports writing with a response.
- It answers the all-`FF` settings message at once, then sends its full status
  every 1.5 seconds in one 245-byte frame, split into 20-byte notifications.
- It reports mode `FE` when no hygiene cycle is running, a schedule of zeros
  when none has been set up, and zero heart and breathing rates when nobody is
  in bed.
- It also sends messages `22`, `B6`, `EA` and `50`, which the app ignores.
  Message `50` holds the bed's MQTT server and login.
- Its advertisement has the local name, a 16-bit service UUID `000A` and
  manufacturer data for company `0x0543`, but not the GATT service UUID.

Commands work without the app: `E1 00 42` set the left target from 65 to 66 °F,
and the next `E7`, 1.3 seconds later, showed it. The bed took the value in the
unit it was set to.

Switching the unit with `93 FF 00 FF FF` converts everything the bed reports
within 1.4 seconds: targets of 80 °F came back as 26 °C, the room's 75 °F as
23 °C, and an unset schedule's 0 °F as `0xEF` (-17 °C). Switching back to
Fahrenheit gave 80 °F again, so the bed keeps its targets in Fahrenheit. The
first byte of `EF` stayed 1 in both units, so the library takes the unit only
from `93`.

The app's "Whole bed" and "Split sides" tabs send `EB 01` and `EB 00`, and
also keep the choice on the phone. In whole-bed mode the app sends each target
to both sides itself. On the bed, `EB 01` did not link the sides: a new left
target left the right one as it was. The bed never sent `EB`, even after a
status request.

Setting a target turns that side on. After `EB 00`, the right side, which had
been off, turned on too, perhaps taking the left side's power.

## To confirm on a real bed

- Whether it drops idle connections. No keepalive was found in the app.
- What `current_temperature` measures, and what the last two bytes of `E7`
  mean. The right side reported 1 while warmer than its target.
- What the first byte of `EF` means. It was 1 in both units, where the app
  suggests 0 for Celsius and 2 for Fahrenheit.
- Whether double-bed mode does anything on the bed, why the right side turned
  on when it was turned off, and whether 3 and 4 are the single-zone models.
- Whether Home Assistant finds the bed by name with passive scanning, as the
  name may only be in the scan response.
