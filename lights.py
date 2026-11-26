#!/usr/bin/env python3
"""6529 Node Lights: a Tapo light strip answers the 6529 network.

Events and what the light does by default (colours from the strip painting behind the node):
  block        any block made on the 6529 chain (one every ~30 s)   a soft heartbeat
  own_block    a block made by this node (or this node's account)  red flashes (the red line)
  new_node     a validator key the network has never shown before  teal flashes
  node_signed  this node signed today's TDH result                 mustard glow
  day_final    the day is final for the whole network (19:30 UTC)  sweep through the strip, then mustard
  sale         a Memes card sold                                   magenta flashes
  transfer     a Memes card moved                                  ultramarine flash
  mint         a Memes card minted or airdropped                   ochre flashes
  burn         a Memes card burned                                 blackout

Day and night: by day the light is off and only comes on for an event, then goes dark again. From
sunset to sunrise (worked out on this computer from the lat and lon in lights.json) it is on, in the colour last set in the
Tapo app, and events play over it. The controller only acts at sunset and sunrise, so switching the
light on or off in the app in between is left alone; after an event it goes back to how the app left it.

Everything runs on this computer. It reads the validator (its command, and its API on 127.0.0.1,
which is never exposed), the public api.6529.io transactions list, and talks to the light on the
local network.

  python lights.py --login              save the Tapo account (typed here, stored encrypted)
  python lights.py --probe              check every source and the light; changes nothing
  python lights.py --test node_signed   play one effect (or: hello, all, night, day)
  python lights.py --run                watch and light up (what the scheduled task runs)
  add --dry-run to print what the light would do instead of driving it

Settings live in lights.json next to this file (created on first run). Logs: output/lights.log.
"""
import argparse
import asyncio
import colorsys
import csv
import datetime as dt
import getpass
import json
import logging
import logging.handlers
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import receipt as R  # noqa: E402  (config, the validator command, day records)

UA = "6529-node-lights/1"
SETTINGS = HERE / "lights.json"
STATE = HERE / "output" / "lights-state.json"
SECRET = HERE / "secrets" / "tapo.bin"
MEMES = "0x33fd426905f149f8376e227d0c9d3340aad17af1"
ZERO = "0x" + "0" * 40
BURN_TO = {ZERO, "0x000000000000000000000000000000000000dead"}
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
GAP = 40  # more new blocks than this (~20 min) at once: the node was off, start counting again quietly

EVENTS = ("block", "own_block", "new_node", "node_signed", "day_final", "sale", "transfer", "mint", "burn")
PRIORITY = {"own_block": 0, "day_final": 0, "node_signed": 0, "new_node": 1,
            "sale": 2, "mint": 2, "burn": 2, "transfer": 2, "block": 3, "hello": 0}

DEFAULTS = {
    "ip": "192.168.1.50",           # your light's address: set it with --login --ip, or in lights.json
    "when_off": "show",            # light off (daytime): "show" the event then go dark again, or "skip" it
    "quiet_hours": None,           # e.g. ["02:00", "05:00"] (this computer's clock): no effects then
    # Day: off, lit only by events. Night (sunset to sunrise): on. The controller only acts at the
    # change-over, so turning the light on or off in the Tapo app is never undone mid-day or mid-night.
    "night": {"enabled": True, "from": "sunset", "to": "sunrise",   # or "dusk"/"dawn", or "20:00"/"06:00"
              "from_offset_min": 0, "to_offset_min": 0,
              "lat": 0.0, "lon": 0.0,                              # set to your own, for sunset and sunrise
              "color": "app", "bri": None},                        # "app" = the colour last set in the Tapo app
    "fallback": {"color": "warm", "bri": 40},   # used only when the light's own state can't be read
    "events": {
        "block":       {"effect": "pulse", "hold": 0.6},
        "own_block":   {"effect": "flash", "color": "R", "times": 4, "on": 0.6, "off": 0.35},
        "new_node":    {"effect": "flash", "color": "T", "times": 2, "on": 0.8, "off": 0.4},
        "node_signed": {"effect": "glow",  "color": "K", "hold": 30},
        "day_final":   {"effect": "sweep", "colors": ["B", "G", "K", "O", "H", "P", "T", "U", "Q", "R"],
                        "step": 0.7, "then": {"color": "K", "hold": 12}},
        "sale":        {"effect": "flash", "color": "Q", "times": 2, "on": 0.6, "off": 0.35},
        "transfer":    {"effect": "flash", "color": "U", "times": 1, "on": 0.7, "off": 0.35},
        "mint":        {"effect": "flash", "color": "O", "times": 2, "on": 0.6, "off": 0.35},
        "burn":        {"effect": "blackout", "hold": 1.5},
        "hello":       {"effect": "flash", "color": "K", "times": 2, "on": 0.6, "off": 0.4},
    },
    "transactions": {"enabled": True, "contracts": [MEMES], "max_age_min": 30,
                     "url": "https://api.6529.io/api/transactions"},
    "every": {"chain": 10, "chain_cli": 30, "day": 60, "network": 300, "transactions": 60},
    "api": "",                     # the validator's API, e.g. http://127.0.0.1:12345/api/v1 (empty = find it)
}

NAMED = {"warm": {"ct": 2700}, "white": {"ct": 4500}, "daylight": {"ct": 6500},
         "gold": "K", "mustard": "K", "ochre": "O", "teal": "T", "sea": "G", "blue": "U",
         "magenta": "Q", "red": "R", "pink": "P", "olive": "H", "bone": "B", "navy": "N"}

# the strip painting behind the node (same as receipt.py), outer edge to centre
PALETTE = getattr(R, "PALETTE", None) or {
    "C": "#2C2E31", "N": "#1C2740", "U": "#2B3A8C", "S": "#56616E", "T": "#1D6A73",
    "G": "#93C4B8", "H": "#4F6B3B", "K": "#E7B62F", "O": "#B8742C", "B": "#EAE3D3",
    "P": "#D98C9E", "Q": "#C21E62", "R": "#D42A1F",
}

log = logging.getLogger("lights")


# ----------------------------------------------------------------------------- settings and state

def _merge(base, over):
    out = json.loads(json.dumps(base))
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings():
    user = {}
    if SETTINGS.exists():
        user = json.loads(SETTINGS.read_text(encoding="utf-8"))
    else:
        save_settings({"ip": DEFAULTS["ip"]})
    return _merge(DEFAULTS, user)


def save_settings(changes):
    user = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
    user.update(changes)
    SETTINGS.write_text(json.dumps(user, indent=2), encoding="utf-8")


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(st):
    STATE.parent.mkdir(exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    snap = dict(st)  # a copy taken in one step: the watchers run in threads and replace values whole
    tmp.write_text(json.dumps(snap, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, STATE)


def setup_logging(verbose=False):
    out = HERE / "output"
    out.mkdir(exist_ok=True)
    fh = logging.handlers.RotatingFileHandler(out / "lights.log", maxBytes=1_000_000, backupCount=3,
                                              encoding="utf-8")
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[fh, logging.StreamHandler(sys.stdout)])


# ----------------------------------------------------------------------------- colours

def _clamp(v, lo, hi):
    return max(lo, min(hi, int(round(float(v)))))


def parse_color(c):
    """A strip letter (K, T, Q...), a name (gold, warm...), "#RRGGBB" or {"hue", "sat"} / {"ct"}."""
    if isinstance(c, dict):
        if c.get("ct"):
            return {"ct": _clamp(c["ct"], 2500, 6500)}
        return {"hue": _clamp(c.get("hue", 0), 0, 360) % 360, "sat": _clamp(c.get("sat", 100), 1, 100)}
    s = str(c or "").strip()
    if s.lower() in NAMED:
        v = NAMED[s.lower()]
        return parse_color(v) if isinstance(v, (str, dict)) else v
    if s.upper() in PALETTE:
        s = PALETTE[s.upper()]
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", s)
    if not m:
        raise ValueError("unknown colour %r" % c)
    r, g, b = (int(m.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, sat, _v = colorsys.rgb_to_hsv(r, g, b)
    return {"hue": int(round(h * 360)) % 360, "sat": _clamp(max(sat * 100, 20), 1, 100)}


def describe(st):
    if st.get("on") is False:
        return "off"
    parts = []
    if st.get("ct"):
        parts.append("white %dK" % st["ct"])
    elif st.get("hue") is not None:
        parts.append("hue %s sat %s" % (st["hue"], st.get("sat")))
    if st.get("bri"):
        parts.append("bri %s" % st["bri"])
    return ", ".join(parts) or "on"


# ----------------------------------------------------------------------------- the light

class TapoL900:
    """The Tapo L900 strip on the local network (the `tapo` library, KLAP protocol)."""

    def __init__(self, ip, username, password, timeout=10):
        self.ip, self.username, self.password, self.timeout = ip, username, password, timeout
        self.dev = None

    async def _device(self):
        if self.dev is None:
            from tapo import ApiClient
            try:
                client = ApiClient(self.username, self.password, timeout_s=self.timeout)
            except TypeError:  # an older tapo release
                client = ApiClient(self.username, self.password)
            self.dev = await client.l900(self.ip)
        return self.dev

    async def _do(self, fn):
        for attempt in (1, 2):
            try:
                return await fn(await self._device())
            except Exception:  # noqa: BLE001 - a lapsed session: log in again once, then give up
                self.dev = None
                if attempt == 2:
                    raise
                await asyncio.sleep(1)

    async def read(self):
        info = await self._do(lambda d: d.get_device_info())
        ct = getattr(info, "color_temp", 0) or 0
        return {"on": bool(info.device_on), "hue": info.hue, "sat": info.saturation,
                "bri": info.brightness, "ct": ct or None}

    async def details(self):
        info = await self._do(lambda d: d.get_device_info())
        d = info.to_dict() if hasattr(info, "to_dict") else {}
        keep = ("model", "nickname", "fw_ver", "hw_ver", "device_on", "brightness", "hue", "saturation",
                "color_temp", "overheated", "signal_level", "rssi")
        return {k: d.get(k) for k in keep if k in d}

    async def show(self, st):
        async def go(dev):
            if st.get("on") is False:
                if st.get("hue") is None and not st.get("ct"):
                    return await dev.off()
                try:  # off, keeping the colour the app last set (so tonight comes back in that colour)
                    b = dev.set().off()
                    if st.get("ct"):
                        b = b.color_temperature(_clamp(st["ct"], 2500, 6500))
                    else:
                        b = b.hue_saturation(_clamp(st["hue"], 0, 360) % 360, _clamp(st.get("sat") or 100, 1, 100))
                    if st.get("bri"):
                        b = b.brightness(_clamp(st["bri"], 1, 100))
                    return await b.send(dev)
                except Exception:  # noqa: BLE001 - firmware that won't take a colour while off
                    return await dev.off()
            b = dev.set().on()
            if st.get("ct"):
                b = b.color_temperature(_clamp(st["ct"], 2500, 6500))
            elif st.get("hue") is not None:
                b = b.hue_saturation(_clamp(st["hue"], 0, 360) % 360, _clamp(st.get("sat") or 100, 1, 100))
            if st.get("bri"):
                b = b.brightness(_clamp(st["bri"], 1, 100))
            return await b.send(dev)
        await self._do(go)


class DryLight:
    """Prints what the light would do."""

    def __init__(self, start=None):
        self.state = dict(start or {"on": False, "ct": 2700, "bri": 40})
        self.shown = []

    async def read(self):
        return dict(self.state)

    async def details(self):
        return {"model": "dry run", **self.state}

    async def show(self, st):
        self.shown.append(dict(st))
        if st.get("on") is False:
            self.state.update({k: v for k, v in st.items() if v is not None})
            self.state["on"] = False
        else:
            self.state.update({k: v for k, v in st.items() if v is not None})
            self.state["on"] = True
            if st.get("ct"):
                self.state["hue"] = None
            elif st.get("hue") is not None:
                self.state["ct"] = None
        print("  light ->", describe(st), flush=True)


# ----------------------------------------------------------------------------- effects

def colour_of(st):
    """The colour part of a light state (white or hue), falling back to warm white."""
    if st.get("ct"):
        return {"ct": st["ct"]}
    if st.get("hue") is not None:
        return {"hue": st["hue"], "sat": st.get("sat") or 100}
    return {"ct": 2700}


class Player:
    """Plays effects, and switches the light for night and day. One thing at a time."""

    def __init__(self, light, settings):
        self.light, self.s, self.lock = light, settings, asyncio.Lock()
        self.app = None  # the colour and brightness last seen with the light on (the app's or tonight's)

    def _remember(self, st):
        """Keep the app's colour; while off, use the one remembered (some firmware forgets it)."""
        if st.get("on"):
            self.app = dict(colour_of(st), bri=st.get("bri"))
        elif self.app:
            st = dict(st, **self.app)
        return st

    async def _read(self):
        try:
            return self._remember(await self.light.read())
        except Exception as e:  # noqa: BLE001
            log.warning("light: could not read its state (%s); using the fallback", type(e).__name__)
            fb = self.s.get("fallback") or {}
            return dict(parse_color(fb.get("color", "warm")), on=False, bri=fb.get("bri", 40))

    def steps(self, spec, prev, count=1):
        """[(state, seconds)] for one effect, starting from `prev` (the light as it was)."""
        fx = spec.get("effect", "none")
        bright = _clamp(spec.get("bri", 100), 1, 100)
        lit = bool(prev.get("on"))
        b0 = prev.get("bri") or 50
        gap = dict(colour_of(prev), on=True, bri=b0) if lit else {"on": False}
        if fx == "pulse":
            if lit:
                up = b0 + 35 if b0 <= 65 else b0 - 40
                return [(dict(colour_of(prev), on=True, bri=_clamp(up, 1, 100)), float(spec.get("hold", 0.6)))]
            return [(dict(colour_of(prev), on=True, bri=_clamp(spec.get("dark_bri", 30), 1, 100)),
                     float(spec.get("hold", 0.6)))]
        if fx == "flash":
            c = parse_color(spec.get("color", "K"))
            times = int(spec.get("times", 1)) + min(max(count, 1) - 1, 2)
            out = []
            for i in range(times):
                out.append((dict(c, on=True, bri=bright), float(spec.get("on", 0.6))))
                if i < times - 1:
                    out.append((gap, float(spec.get("off", 0.35))))
            return out
        if fx == "glow":
            c = parse_color(spec.get("color", "K"))
            ramp = [(dict(c, on=True, bri=_clamp(bright * f, 1, 100)), 0.25) for f in (0.25, 0.55)]
            return ramp + [(dict(c, on=True, bri=bright), float(spec.get("hold", 20)))]
        if fx == "sweep":
            out = [(dict(parse_color(c), on=True, bri=bright), float(spec.get("step", 0.7)))
                   for c in spec.get("colors", [])]
            then = spec.get("then")
            if then:
                out.append((dict(parse_color(then.get("color", "K")), on=True, bri=bright),
                            float(then.get("hold", 10))))
            return out
        if fx == "blackout":
            if not lit:  # already dark: a single dim blink so it still registers
                return [(dict(colour_of(prev), on=True, bri=15), 0.5), ({"on": False}, 1.0)]
            return [({"on": False}, float(spec.get("hold", 1.5)))]
        return []

    async def play(self, name, count=1, detail=""):
        spec = (self.s.get("events") or {}).get(name)
        if not spec or spec.get("effect", "none") == "none":
            return False
        async with self.lock:
            prev = await self._read()
            if not prev.get("on") and self.s.get("when_off", "show") == "skip":
                log.info("%s%s: light is off, skipped", name, " x%d" % count if count > 1 else "")
                return False
            log.info("%s%s%s", name, " x%d" % count if count > 1 else "", " (%s)" % detail if detail else "")
            for st, hold in self.steps(spec, prev, count):
                await self.light.show(st)
                await asyncio.sleep(hold)
            # back exactly as it was: on in its colour, or off (keeping the colour the app last set)
            await self.light.show(dict(colour_of(prev), on=bool(prev.get("on")), bri=prev.get("bri")))
            return True

    async def base(self, night, why=""):
        """Night: switch on if it is off (if it's already on, the app's choice stays). Day: switch off."""
        n = self.s.get("night") or {}
        async with self.lock:
            st = self._remember(await self.light.read())
            if night:
                if st.get("on"):
                    log.info("night%s: light already on, left as it is", why)
                    return
                c = colour_of(st) if str(n.get("color", "app")).lower() == "app" else parse_color(n["color"])
                bri = n.get("bri") or st.get("bri") or 40
                await self.light.show(dict(c, on=True, bri=bri))
                log.info("night%s: light on", why)
            else:
                if not st.get("on"):
                    return
                await self.light.show(dict(colour_of(st), on=False, bri=st.get("bri")))
                log.info("day%s: light off", why)


def in_quiet(settings, now=None):
    q = settings.get("quiet_hours")
    if not q or len(q) != 2:
        return False
    now = now or dt.datetime.now()
    t = now.hour * 60 + now.minute
    a, b = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in q)
    return a <= t < b if a <= b else (t >= a or t < b)


# ----------------------------------------------------------------------------- night and day

def sun_event(day, lat, lon, rising, zenith=90.833):
    """Sunrise/sunset (zenith 90.833) or dawn/dusk (96) on local date `day`, as an aware local time.
    The almanac method: good to a minute or two, no internet needed."""
    import math
    rad, deg = math.radians, math.degrees
    n = day.timetuple().tm_yday
    lng_hour = lon / 15.0
    t = n + ((6 if rising else 18) - lng_hour) / 24.0
    m = 0.9856 * t - 3.289
    l = (m + 1.916 * math.sin(rad(m)) + 0.020 * math.sin(rad(2 * m)) + 282.634) % 360
    ra = deg(math.atan(0.91764 * math.tan(rad(l)))) % 360
    ra = (ra + (math.floor(l / 90) * 90 - math.floor(ra / 90) * 90)) / 15.0
    sin_dec = 0.39782 * math.sin(rad(l))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = (math.cos(rad(zenith)) - sin_dec * math.sin(rad(lat))) / (cos_dec * math.cos(rad(lat)))
    if not -1 <= cos_h <= 1:
        return None
    h = (360 - deg(math.acos(cos_h)) if rising else deg(math.acos(cos_h))) / 15.0
    ut = (h + ra - 0.06571 * t - 6.622 - lng_hour) % 24
    when = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc) + dt.timedelta(hours=ut)
    local = when.astimezone()
    if local.date() > day:
        local -= dt.timedelta(days=1)
    elif local.date() < day:
        local += dt.timedelta(days=1)
    return local


SUN = {"sunrise": (True, 90.833), "sunset": (False, 90.833), "dawn": (True, 96.0), "dusk": (False, 96.0)}


def night_window(n, now):
    """(start, end) of night as local times on today's date: night is from start, until end."""
    def at(spec, offset, fallback):
        spec = str(spec or fallback).strip().lower()
        if spec in SUN:
            t = sun_event(now.date(), float(n.get("lat", 0.0)), float(n.get("lon", 0.0)), *SUN[spec])
            if t is None:
                spec = fallback
            else:
                return t + dt.timedelta(minutes=float(offset or 0))
        if spec in SUN:
            spec = "20:00" if fallback == "sunset" else "06:00"
        hh, mm = (int(x) for x in spec.split(":"))
        return now.replace(hour=hh, minute=mm, second=0, microsecond=0) + dt.timedelta(minutes=float(offset or 0))
    return at(n.get("from"), n.get("from_offset_min"), "sunset"), at(n.get("to"), n.get("to_offset_min"), "sunrise")


def is_night(n, now=None):
    now = now or dt.datetime.now().astimezone()
    start, end = night_window(n, now)
    s, e, t = (x.hour * 60 + x.minute for x in (start, end, now))
    return (t >= s or t < e) if s > e else (s <= t < e)


async def night_worker(player, settings, stop):
    n = settings.get("night") or {}
    if not n.get("enabled", True):
        return
    period = None
    while not stop.is_set():
        try:
            night = is_night(n)
            if period is None:
                if night:  # starting up at night: on, unless the app already has it on
                    await player.base(True, " (starting up)")
                period = night  # starting up by day: leave the light exactly as it is
            elif night != period:
                start, end = night_window(n, dt.datetime.now().astimezone())
                await player.base(night, " (%s %s)" % (("from", start.strftime("%H:%M")) if night
                                                         else ("until", end.strftime("%H:%M"))))
                period = night
        except Exception as e:  # noqa: BLE001 - try again next minute
            log.warning("night/day switch: %s %s", type(e).__name__, str(e)[:120])
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


# ----------------------------------------------------------------------------- reading the validator

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def local_get(api, path, timeout=5):
    """GET from the validator's API. Only ever 127.0.0.1, no proxy, no redirects."""
    if not re.match(r"^http://127\.0\.0\.1:\d{2,5}/", api + "/"):
        raise ValueError("the validator API must be on 127.0.0.1")
    req = urllib.request.Request(api.rstrip("/") + "/" + path.lstrip("/"), headers={"Accept": "application/json"})
    with LOCAL.open(req, timeout=timeout) as r:
        return json.loads(r.read(8 * 1024 * 1024).decode("utf-8"))


def public_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(4 * 1024 * 1024).decode("utf-8"))


def json_cmd(cfg, args):
    try:
        code, out, err = R.run_validator(cfg, args, timeout=60)
        return json.loads(out.decode("utf-8-sig")) if out.strip() else None
    except Exception as e:  # noqa: BLE001 - no data this time
        log.debug("validator %s: %s", " ".join(args[:2]), e)
        return None


def is_validator(api):
    try:
        s = local_get(api, "status", timeout=3)
        return isinstance(s, dict) and "release" in s and "today" in s
    except Exception:  # noqa: BLE001
        return False


def validator_ports():
    """127.0.0.1 ports the validator process listens on (Windows: tasklist + netstat)."""
    if os.name != "nt":
        return []
    try:
        tl = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                            timeout=15, creationflags=NO_WINDOW).stdout
        pids = {row[1] for row in csv.reader(tl.splitlines()) if len(row) > 1 and "validator" in row[0].lower()}
        ns = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                            timeout=15, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    ports = []
    for line in ns.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0].upper() == "TCP" and f[1].startswith("127.0.0.1:") \
                and f[2] in ("0.0.0.0:0", "*:*") and f[-1] in pids:
            ports.append(f[1].rsplit(":", 1)[1])
    return ports


def detect_api(cfg, settings):
    if settings.get("api"):
        return settings["api"] if is_validator(settings["api"]) else None
    cands = []
    st = json_cmd(cfg, ["status", "--json", "--verbose", "--data-dir", cfg["data_dir"]])
    if st:
        cands += re.findall(r"127\.0\.0\.1:(\d{2,5})", json.dumps(st))
    cands += validator_ports() + ["6529"]
    for p in dict.fromkeys(cands):
        api = "http://127.0.0.1:%s/api/v1" % p
        if is_validator(api):
            return api
    return None


def _code(key_id):
    k = str(key_id or "").lower()
    k = k[2:] if k.startswith("0x") else k
    return k[:8] if re.fullmatch(r"[0-9a-f]{8,}", k) else None


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class Watcher:
    """Turns what the validator and the public API say into events. Methods run in a thread."""

    def __init__(self, cfg, settings, state):
        self.cfg, self.s, self.st = cfg, settings, state
        self.api, self.api_checked, self.own_wallet, self.wallet_at, self.cli_at = None, 0, None, 0, 0
        self.st.setdefault("own_codes", [])

    # --- the API, found once and found again if it goes away
    def get_api(self):
        if self.api:
            return self.api
        if time.time() - self.api_checked < 120:
            return None
        self.api_checked = time.time()
        self.api = detect_api(self.cfg, self.s)
        if self.api:
            log.info("validator API found on this computer (port %s)", self.api.split(":")[2].split("/")[0])
        return self.api

    def lost_api(self, e):
        log.info("validator API not answering (%s); falling back to the validator command", type(e).__name__)
        self.api = None

    def own_codes(self):
        return set(self.st.get("own_codes") or [])

    def add_own(self, codes):
        cur = self.own_codes()
        new = {c for c in codes if c} - cur
        if new:
            self.st["own_codes"] = sorted(cur | new)

    # --- blocks: any block, and this node's blocks
    def poll_chain(self):
        api = self.get_api()
        if api:
            try:
                return self._chain_api(api)
            except (urllib.error.URLError, OSError, ValueError) as e:
                self.lost_api(e)
        if time.time() - self.cli_at < float((self.s.get("every") or {}).get("chain_cli", 30)):  # heavier: 30 s
            return []
        self.cli_at = time.time()
        return self._chain_cli()

    def _chain_api(self, api):
        ch = local_get(api, "chain")
        head = (ch or {}).get("head") or {}
        h, slot = head.get("height"), head.get("slot")
        start, slot_ms = ch.get("start_time"), ch.get("slot_ms")
        if not all(_int(v) for v in (h, slot, start, slot_ms)) or slot_ms <= 0:
            return []
        if time.time() - self.wallet_at > 600:
            self.wallet_at = time.time()
            try:
                me = local_get(api, "chain/me")
                w = (me or {}).get("wallet")
                self.own_wallet = w.lower() if isinstance(w, str) else None
            except Exception:  # noqa: BLE001 - older node: key codes only
                self.own_wallet = None
        last_h, last_s = self.st.get("height"), self.st.get("slot")
        self.st["height"], self.st["slot"] = h, slot
        if not _int(last_h) or not _int(last_s) or h <= last_h or h - last_h > GAP:
            return []  # first look, a reorganisation, or a long gap: start counting from here
        day_of = lambda s: (start + s * slot_ms) // 86_400_000
        day_start = lambda d: max(0, -(-(d * 86_400_000 - start) // slot_ms))
        rows = []
        for d in range(day_of(last_s + 1), day_of(slot) + 1):
            rows += self._day_rows(api, d, last_s if last_s >= day_start(d) else None)
        new = sorted((r for r in rows if isinstance(r, dict) and _int(r.get("slot"))
                      and last_s < r["slot"] <= slot), key=lambda r: r["slot"])
        if not new:
            return [("block", h - last_h, "height %d" % h)]
        mine, others = [], 0
        codes = self.own_codes()
        for r in new:
            p = r.get("proposer") or {}
            acct = str(p.get("account") or "").lower()
            if (p.get("key_code") and p["key_code"] in codes) or (self.own_wallet and acct == self.own_wallet):
                mine.append(r)
            else:
                others += 1
        ev = []
        if mine:
            ev.append(("own_block", len(mine), "height %s" % mine[-1].get("height")))
        if others:
            ev.append(("block", others, "height %d" % h))
        return ev

    def _day_rows(self, api, day, after):
        rows = []
        for _ in range(6):
            q = "awards/network/day/%d/blocks?limit=240%s" % (day, "" if after is None else "&after_slot=%d" % after)
            try:
                page = local_get(api, q)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return rows
                raise
            got = (page or {}).get("rows") or []
            rows += got
            nxt = (page or {}).get("next_after_slot")
            if nxt is None or not got or not _int(nxt) or (after is not None and nxt <= after):
                break
            after = nxt
        return rows

    def _chain_cli(self):
        aw = json_cmd(self.cfg, ["awards", "--json", "--data-dir", self.cfg["data_dir"]])
        if not aw:
            return []
        h = ((aw.get("chain") or {}).get("head") or {}).get("height")
        today = (aw.get("awards") or {}).get("today") or {}
        day, mine = today.get("day"), today.get("blocks")
        if not _int(h):
            return []
        last_h, last_day, last_mine = self.st.get("cli_height"), self.st.get("cli_day"), self.st.get("cli_mine")
        self.st.update(cli_height=h, cli_day=day, cli_mine=mine)
        if not _int(last_h) or h <= last_h or h - last_h > GAP:
            return []
        own = (mine - (last_mine if day == last_day and _int(last_mine) else 0)) if _int(mine) else 0
        own = max(0, min(own, h - last_h))
        ev = []
        if own:
            ev.append(("own_block", own, "height %d" % h))
        if h - last_h - own > 0:
            ev.append(("block", h - last_h - own, "height %d" % h))
        return ev

    # --- new validator keys
    def poll_network(self):
        api = self.get_api()
        if api:
            try:
                return self._network_api(api)
            except (urllib.error.URLError, OSError, ValueError) as e:
                self.lost_api(e)
        return self._network_cli()

    def _seen_diff(self, key, codes, what):
        seen = set(self.st.get(key) or [])
        if not codes:
            return []
        self.st[key] = sorted(seen | codes)
        if not seen:
            log.info("network: %d %s known (counting new ones from now)", len(codes), what)
            return []
        new = codes - seen
        return [("new_node", len(new), "%d new, %d in all" % (len(new), len(seen | codes)))] if new else []

    def _network_api(self, api):
        net = local_get(api, "network")
        members = (net or {}).get("members") or {}
        codes, own = set(), set()
        for a in members.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            for m in a.get("machines") or []:
                c = m.get("code") if isinstance(m, dict) else None
                if isinstance(c, str) and re.fullmatch(r"[0-9a-f]{8}", c):
                    codes.add(c)
                    if m.get("own") or a.get("own"):
                        own.add(c)
        self.add_own(own)
        return self._seen_diff("seen_codes", codes, "validator keys")

    def _network_cli(self):
        d = R.fetch_day(self.cfg, R.current_cycle())
        keys = {_code(r[0]) for r in ((d or {}).get("reports") or []) if isinstance(r, (list, tuple)) and r}
        return self._seen_diff("seen_reporters", {k for k in keys if k}, "reporting keys")

    # --- this node's day: signed, then final
    def poll_day(self):
        ev = []
        today = R.current_cycle()
        signed_days, final_days = set(self.st.get("signed_days") or []), set(self.st.get("final_days") or [])
        first = "signed_days" not in self.st
        for n in (today - 1, today):
            if n < today and n in final_days:
                continue
            d = R.fetch_day(self.cfg, n)
            if not d:
                continue
            self.add_own(_code(k.get("key_id")) for k in ((d.get("record") or {}).get("keys") or []))
            if R.is_signed(d) and n not in signed_days:
                signed_days.add(n)
                if not first and n == today:
                    ev.append(("node_signed", 1, "day %d" % n))
            if R.day_is_over(d) and n not in final_days:
                final_days.add(n)
                if not first:
                    ev.append(("day_final", 1, "day %d" % n))
        self.st["signed_days"] = sorted(signed_days)[-14:]
        self.st["final_days"] = sorted(final_days)[-14:]
        return ev

    # --- Memes transactions, from the public 6529 API
    def poll_tx(self):
        t = self.s.get("transactions") or {}
        if not t.get("enabled", True):
            return []
        rows = []
        for c in (t.get("contracts") or [None]):
            q = {"page_size": 25}
            if c:
                q["contract"] = c
            page = public_get((t.get("url") or DEFAULTS["transactions"]["url"]) + "?" + urllib.parse.urlencode(q))
            rows += (page or {}).get("data") or []
        seen = list(self.st.get("seen_tx") or [])
        seen_set, first = set(seen), "seen_tx" not in self.st
        counts, last = {}, {}
        max_age = float(t.get("max_age_min", 30)) * 60
        now = time.time()
        for r in sorted(rows, key=lambda r: str(r.get("created_at") or "")):
            if not isinstance(r, dict):
                continue
            key = "%s:%s:%s:%s" % (r.get("transaction"), r.get("token_id"), r.get("from_address"), r.get("to_address"))
            if key in seen_set:
                continue
            seen.append(key)
            seen_set.add(key)
            if first or now - _when(r.get("created_at")) > max_age:
                continue
            kind = tx_kind(r)
            counts[kind] = counts.get(kind, 0) + 1
            last[kind] = r
        self.st["seen_tx"] = seen[-400:]
        ev = []
        for kind in ("mint", "sale", "transfer", "burn"):
            if counts.get(kind):
                r = last[kind]
                detail = "card #%s" % r.get("token_id")
                if kind == "sale" and r.get("value"):
                    detail += ", %s ETH" % r["value"]
                ev.append((kind, counts[kind], detail))
        return ev


def _when(iso):
    try:
        return dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def tx_kind(r):
    frm, to = str(r.get("from_address") or "").lower(), str(r.get("to_address") or "").lower()
    if frm == ZERO:
        return "mint"
    if to in BURN_TO:
        return "burn"
    try:
        if float(r.get("value") or 0) > 0:
            return "sale"
    except (TypeError, ValueError):
        pass
    return "transfer"


# ----------------------------------------------------------------------------- the event queue

class Events:
    def __init__(self):
        self.q, self.seq, self.pending_block = asyncio.PriorityQueue(), 0, None

    def put(self, name, count=1, detail=""):
        if name == "block" and self.pending_block is not None:
            self.pending_block["count"] += count
            self.pending_block["detail"] = detail
            return
        ev = {"name": name, "count": count, "detail": detail}
        if name == "block":
            self.pending_block = ev
        self.seq += 1
        self.q.put_nowait((PRIORITY.get(name, 2), self.seq, ev))

    async def get(self):
        _p, _s, ev = await self.q.get()
        if ev is self.pending_block:
            self.pending_block = None
        return ev


async def poller(name, fn, every, events, state, stop):
    fails = 0
    while not stop.is_set():
        try:
            for ev in await asyncio.to_thread(fn):
                events.put(*ev)
            save_state(state)
            fails = 0
        except Exception as e:  # noqa: BLE001 - keep watching whatever happens
            fails += 1
            if fails in (1, 10) or fails % 100 == 0:
                log.warning("%s: %s %s", name, type(e).__name__, str(e)[:120])
        try:
            await asyncio.wait_for(stop.wait(), timeout=every)
        except asyncio.TimeoutError:
            pass


async def light_worker(events, player, settings, stop):
    backoff = 0
    while not stop.is_set():
        ev = await events.get()
        if in_quiet(settings):
            log.debug("%s: quiet hours", ev["name"])
            continue
        if ev["name"] == "block" and events.q.qsize() > 0:
            continue  # a heartbeat never holds up a real event
        try:
            await player.play(ev["name"], ev["count"], ev["detail"])
            backoff = 0
        except Exception as e:  # noqa: BLE001
            backoff = min(60, backoff * 2 or 5)
            log.warning("light: %s %s (next try in %ds)", type(e).__name__, str(e)[:120], backoff)
            await asyncio.sleep(backoff)
        await asyncio.sleep(0.4)


async def run(cfg, settings, light):
    state = load_state()
    w = Watcher(cfg, settings, state)
    events, stop = Events(), asyncio.Event()
    every = settings.get("every") or {}
    await asyncio.to_thread(w.get_api)
    n = settings.get("night") or {}
    night_note = "off"
    if n.get("enabled", True):
        start, end = night_window(n, dt.datetime.now().astimezone())
        night_note = "on from %s to %s" % (start.strftime("%H:%M"), end.strftime("%H:%M"))
    log.info("watching: validator API %s, transactions %s, light %s, night %s",
             "found" if w.api else "not found (using the validator command)",
             "on" if (settings.get("transactions") or {}).get("enabled", True) else "off",
             settings.get("ip"), night_note)
    player = Player(light, settings)
    tasks = [
        asyncio.create_task(poller("chain", w.poll_chain, every.get("chain", 10), events, state, stop)),
        asyncio.create_task(poller("day", w.poll_day, every.get("day", 60), events, state, stop)),
        asyncio.create_task(poller("network", w.poll_network, every.get("network", 300), events, state, stop)),
        asyncio.create_task(light_worker(events, player, settings, stop)),
        asyncio.create_task(night_worker(player, settings, stop)),
    ]
    if (settings.get("transactions") or {}).get("enabled", True):
        tasks.append(asyncio.create_task(
            poller("transactions", w.poll_tx, every.get("transactions", 60), events, state, stop)))
    try:
        await asyncio.gather(*tasks)
    finally:
        stop.set()
        save_state(state)


# ----------------------------------------------------------------------------- the Tapo account, kept encrypted

def _dpapi(data, protect):
    """Windows DPAPI, machine scope: only programs on this computer can decrypt it."""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    flags = 0x1 | 0x4  # CRYPTPROTECT_UI_FORBIDDEN | CRYPTPROTECT_LOCAL_MACHINE
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), ctypes.c_wchar_p("6529 node lights"),
                                      None, None, None, flags, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x1,
                                        ctypes.byref(blob_out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def save_account(username, password):
    SECRET.parent.mkdir(exist_ok=True)
    raw = json.dumps({"u": username, "p": password}).encode("utf-8")
    SECRET.write_bytes(_dpapi(raw, True) if os.name == "nt" else raw)
    if os.name == "nt":
        # readable by SYSTEM (the scheduled task) and Administrators only
        subprocess.run(["icacls", str(SECRET), "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        os.chmod(SECRET, 0o600)


def load_account():
    if os.environ.get("TAPO_USERNAME") and os.environ.get("TAPO_PASSWORD"):
        return os.environ["TAPO_USERNAME"], os.environ["TAPO_PASSWORD"]
    if not SECRET.exists():
        return None
    data = SECRET.read_bytes()
    d = json.loads((_dpapi(data, False) if os.name == "nt" else data).decode("utf-8"))
    return d["u"], d["p"]


def make_light(settings, dry):
    if dry:
        return DryLight()
    acct = load_account()
    if not acct:
        raise SystemExit("No Tapo account saved yet. Run:  .venv\\Scripts\\python.exe lights.py --login")
    return TapoL900(settings["ip"], *acct)


# ----------------------------------------------------------------------------- probe, test, main

def probe(cfg, settings, dry):
    print("6529 node lights: probe (changes nothing)\n")
    exe = R.find_validator(cfg)
    print("validator command :", "found" if exe else "NOT FOUND (set validator_exe in config.json)")
    st = json_cmd(cfg, ["status", "--json", "--verbose", "--data-dir", cfg["data_dir"]]) if exe else None
    if st:
        print("  release / today  :", st.get("release"), "/", st.get("today"))
    api = detect_api(cfg, settings)
    print("validator API     :", ("found on 127.0.0.1, port %s" % api.split(":")[2].split("/")[0]) if api
          else "not found (lights still work from the validator command, a little slower)")
    if api:
        try:
            ch = local_get(api, "chain")
            head = ch.get("head") or {}
            print("  6529 chain       :", ch.get("state"), "| head height", head.get("height"),
                  "| block every %ss" % ((ch.get("slot_ms") or 0) // 1000))
            print("  this node makes blocks:", ch.get("proposes"), ("(%s)" % ch.get("proposes_why")) if ch.get("proposes_why") else "")
        except Exception as e:  # noqa: BLE001
            print("  /chain           :", type(e).__name__)
        try:
            net = local_get(api, "network")
            accts = ((net.get("members") or {}).get("accounts")) or []
            n = sum(len(a.get("machines") or []) for a in accts if isinstance(a, dict))
            own = sum(1 for a in accts if isinstance(a, dict) for m in (a.get("machines") or [])
                      if isinstance(m, dict) and (m.get("own") or a.get("own")))
            print("  network          : %d accounts, %d validator keys, %d marked as this node" % (len(accts), n, own))
        except Exception as e:  # noqa: BLE001
            print("  /network         :", type(e).__name__)
    d = R.fetch_day(cfg, R.current_cycle()) if exe else None
    if d:
        r = d.get("record") or {}
        print("today's record    : signed =", R.is_signed(d), "| final =", R.day_is_over(d),
              "| this node's keys: %d" % len(r.get("keys") or []))
    try:
        t = settings.get("transactions") or {}
        q = {"page_size": 1, **({"contract": t["contracts"][0]} if t.get("contracts") else {})}
        page = public_get((t.get("url") or DEFAULTS["transactions"]["url"]) + "?" + urllib.parse.urlencode(q))
        row = (page.get("data") or [{}])[0]
        age = (time.time() - _when(row.get("created_at"))) / 60
        print("transactions      : api.6529.io OK, latest card #%s (%s) %.0f min ago" % (row.get("token_id"), tx_kind(row), age))
    except Exception as e:  # noqa: BLE001
        print("transactions      :", type(e).__name__, str(e)[:80])
    n = settings.get("night") or {}
    if n.get("enabled", True):
        now = dt.datetime.now().astimezone()
        start, end = night_window(n, now)
        print("night             : on from %s (%s) until %s (%s) | right now: %s" % (
            start.strftime("%H:%M"), n.get("from"), end.strftime("%H:%M"), n.get("to"),
            "night" if is_night(n, now) else "day"))
    else:
        print("night             : switched off in lights.json")
    print("light             :", settings.get("ip"), "| account saved:", "yes" if (load_account() if not dry else True) else "NO (run --login)")
    try:
        light = make_light(settings, dry)
        info = asyncio.run(light.details())
        print("  answers          :", ", ".join("%s=%s" % kv for kv in info.items()))
    except SystemExit as e:
        print(" ", e)
    except Exception as e:  # noqa: BLE001
        print("  NOT REACHED      :", type(e).__name__, str(e)[:120])
        print("  check: same network, the IP, Tapo app > Me > Third-Party Services > Third-Party Compatibility ON")


async def test(settings, light, which):
    p = Player(light, settings)
    if which in ("night", "day"):
        print("▶", which, flush=True)
        return await p.base(which == "night", " (test)")
    names = list(EVENTS) if which == "all" else [which]
    for i, n in enumerate(names):
        if n not in (settings.get("events") or {}):
            raise SystemExit("unknown event %r. Try: hello, all, night, day, %s" % (n, ", ".join(EVENTS)))
        print("▶", n, flush=True)
        await p.play(n, 1, "test")
        if i < len(names) - 1:
            await asyncio.sleep(2)


def main():
    ap = argparse.ArgumentParser(description="6529 Node Lights")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--login", action="store_true", help="save the Tapo account (typed here, stored encrypted)")
    g.add_argument("--probe", action="store_true", help="check every source and the light; changes nothing")
    g.add_argument("--test", metavar="EVENT", help="play one effect: hello, all, night, day, " + ", ".join(EVENTS))
    g.add_argument("--run", action="store_true", help="watch and light up")
    ap.add_argument("--ip", help="the light's IP address (saved to lights.json)")
    ap.add_argument("--dry-run", action="store_true", help="print what the light would do")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    setup_logging(a.verbose)
    if a.ip:
        save_settings({"ip": a.ip.strip()})
    cfg, settings = R.load_config(), load_settings()

    if a.login:
        print("Tapo account (the email and password you use in the Tapo app).")
        print("It is stored encrypted on this computer only, in secrets\\tapo.bin.\n")
        user = input("Tapo email: ").strip()
        pw = getpass.getpass("Tapo password (hidden as you type): ")
        if not user or not pw:
            raise SystemExit("Nothing saved.")
        save_account(user, pw)
        print("\nSaved. Saying hello to the light at %s ..." % settings["ip"])
        try:
            asyncio.run(test(settings, make_light(settings, False), "hello"))
            print("It answered. Next:  .venv\\Scripts\\python.exe lights.py --test all")
        except Exception as e:  # noqa: BLE001
            print("The light did not answer: %s %s" % (type(e).__name__, str(e)[:160]))
            print("Check the IP, that the node and light are on the same network, and in the Tapo app:")
            print("Me > Third-Party Services > Third-Party Compatibility > On. Then run --login again.")
        return
    if a.probe:
        return probe(cfg, settings, a.dry_run)
    light = make_light(settings, a.dry_run)
    if a.test:
        return asyncio.run(test(settings, light, a.test))
    try:
        asyncio.run(run(cfg, settings, light))
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
