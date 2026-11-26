# 6529 Node Lights

An optional add-on to 6529 Receipts. A TP-Link Tapo light strip answers the 6529 network: it flashes when blocks are made, when your node signs, and when Memes cards move.

Tested on a Tapo L900-5 strip. It needs `receipt.py` and `config.json` from this folder, so set up 6529 Receipts first.

## What it does

**By day** the light is off. It only comes on for an event, then goes dark again.
**From sunset to sunrise** it is on, in the colour you last picked in the Tapo app. Events play over it, then it goes back.

The controller only switches the light at sunset and sunrise. Turn it on or off in the app in between and it is left alone. After an event the light goes back to how the app left it.

| Event | When | Light |
|---|---|---|
| `block` | any block on the 6529 chain, up to one every 30 s | heartbeat: a brightness bump at night, a dim blink by day |
| `own_block` | your node makes a block | 4 red flashes |
| `new_node` | a validator key the network has not shown before | 2 teal flashes |
| `node_signed` | your node signs the day's TDH result | mustard glow, 30 s |
| `day_final` | the day is final for everyone (19:30 UTC) | a sweep through ten colours, then mustard |
| `sale` | a Memes card sells | 2 magenta flashes |
| `transfer` | a Memes card moves | 1 ultramarine flash |
| `mint` | a Memes card is minted or airdropped | 2 ochre flashes |
| `burn` | a Memes card is burned | blackout, 1.5 s |

Several of the same at once play as one, with up to 2 extra flashes. When two events land together, your own block, signing and the final day play first, then a new node, then card events, then the heartbeat.

## Wiring

The strip has no data cable to the node.

- **Power:** wall power to the strip's own adapter, then its controller, then the strip.
- **Control:** the controller joins your Wi-Fi. The node reaches it over your local network.
- **Node:** nothing plugs into it for the light. It needs to be on the same network as the strip.

## Setup (admin PowerShell, in the 6529 Receipts folder, one line at a time)

1. In the Tapo app: Me > Third-Party Services > Third-Party Compatibility > On
2. Give the light a fixed address in your router (address reservation) and note it.
3. `.venv\Scripts\python.exe -m pip install -r requirements-lights.txt`
4. `.venv\Scripts\python.exe lights.py --login --ip 192.168.1.50` with your light's address. Type your Tapo email and password; the light says hello.
5. Set your `lat` and `lon` in `lights.json` (see below) so sunset and sunrise are right for you.
6. `.venv\Scripts\python.exe lights.py --probe` checks everything and changes nothing.
7. `.venv\Scripts\python.exe lights.py --test all` plays every effect, named as it goes.
8. `powershell -ExecutionPolicy Bypass -File .\install-lights.ps1`

Also try `--test night`, `--test day`, or a single event like `--test own_block`.
Add `--dry-run` to anything to print what the light would do.

## Settings: lights.json

Created on first run. Add only what you want to change, for example:

```json
{
  "ip": "192.168.1.50",
  "events": {
    "block": {"effect": "none"},
    "node_signed": {"effect": "glow", "color": "K", "hold": 60}
  },
  "night": {"from": "sunset", "to": "sunrise", "lat": 51.5, "lon": -0.1, "from_offset_min": 15},
  "quiet_hours": ["02:00", "05:00"]
}
```

- **Colours:** a palette letter (K mustard, O ochre, T teal, G sea green, U ultramarine, Q magenta, R red, P pink, H olive, B bone, N navy), a name (warm, white, gold), `"#RRGGBB"`, or `{"hue": 0-360, "sat": 1-100}`.
- **Effects:** `flash` (color, times, on, off), `glow` (color, hold), `pulse`, `sweep` (colors, step, then), `blackout` (hold), `none`.
- **night:** `"from"` and `"to"` can be sunset, sunrise, dusk, dawn or a clock time like "20:00". `"color": "app"` keeps the app's colour, or set for example `"color": "N", "bri": 30`. `"enabled": false` turns night mode off.
- **when_off:** `"show"` (default) plays events while the light is off; `"skip"` ignores them.
- **transactions:** `"enabled": false` to stop the card events; `"contracts": []` for every 6529 collection, not only The Memes.

After a change: `Stop-ScheduledTask -TaskName "6529 Node Lights"; Start-ScheduledTask -TaskName "6529 Node Lights"`

## Where it reads from

- The validator's command, and its API on 127.0.0.1 (found automatically, never exposed).
- api.6529.io/api/transactions (public, read only) for the card events.
- The light, on the local network.

Your Tapo login is stored encrypted for that computer in `secrets\tapo.bin`, readable by SYSTEM and Administrators only. It is never in `lights.json`, and both are kept out of git by `.gitignore`.

Log: `output\lights.log`.
