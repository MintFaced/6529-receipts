#!/usr/bin/env python3
"""
Networked Node · daily 6529 validator receipt
Any 80 mm ESC/POS thermal printer (tested on a Sewoo SLK-TE25 over USB), 512 dots at 180 dpi.
A template: set your node's name, place and map in config.json.

Asks the running 6529 validator for each day (`validator status --cycle N --json`)
and the day's certificate (`validator cert export`), renders a 1-bit receipt image
and sends it to the printer as ESC/POS raster graphics. It never cuts the paper,
so the days build up into one continuous roll.

It only READS through the validator's own commands. It never touches the
validator's keys or copies its data folder.

Usage
  python receipt.py --find                 list the recent days the validator reports
  python receipt.py --preview              render the latest signed day to output\\ (no printing)
  python receipt.py --print                print any new signed day (what the scheduled task runs)
  python receipt.py --print --force        reprint the latest signed day
  python receipt.py --cycle 20772 --preview   one day by its number
  python receipt.py --file day.json [--cert cert.ce] --preview   a saved day file
  python receipt.py --test                 print a short test strip
  python receipt.py --list-printers        Windows: list installed printer queues
"""

import argparse
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
ASSETS = HERE / "assets"

W = 512          # printable dots across 80 mm paper (Sewoo SLK-TE25: 72 mm, 512 dots)
M = 12           # side margin in dots
IW = W - 2 * M   # inner width

DEFAULT_CONFIG = {
    "data_dir": r"C:\ProgramData\6529-validator",
    "validator_exe": "",                 # full path to validator.exe; empty = find it on PATH
    "scan_days": 7,                      # how many recent days --print checks
    "first_day": 20765,                  # DAY 1. Default = the network's first signed day (8 Nov 2026); set your node's first signed cycle day to count your own days
    "timezone": "UTC",                   # your local time zone, e.g. "Europe/Berlin"
    "node_name": "NETWORKED NODE",       # printed as the title; the last word goes on its own line
    "place": [],                         # e.g. ["HAWKE'S BAY", "NEW ZEALAND"]; up to 3 lines
    "location": None,                    # {"lat": -39.6, "lon": 176.9}: puts your dot on the map (approximate is fine)
    "map": "world",                      # world | nz | none
    "coords": "",                        # optional text line, e.g. "39.6° S  176.9° E"
    "footer": "RECEIPT BY THE LINE · THELINE.WTF",
    "show_key": False,                   # print a short form of your node's key id
    "show_account": False,
    "profile_handle": "",
    "max_per_run": 3,
    "feed_after": 4,
    "printer": {
        "type": "win32raw",              # win32raw | serial | network | usb | file
        "name": "ValidatorReceipt",      # win32raw: Windows printer queue name
        "port": "COM3",                  # serial
        "baudrate": 9600,                # serial
        "host": "192.168.1.60",          # network (port 9100)
        "vendor_id": "0x04b8",           # usb (Epson)
        "product_id": "0x0202",          # usb
        "path": "output/print.bin",      # file: write raw ESC/POS bytes for testing
        "profile": "TM-T88III",
        "image_impl": "bitImageRaster",  # fall back to bitImageColumn if raster prints garbage
        "fragment_height": 256,
    },
}

LOGO = [
    "#################", "#................", "#################", "#...............#",
    "#################", ".................", "#################", "#...............#",
    "########.########", ".......#.#.......", "########.########", ".................",
    "#################", "#...............#", "#################", "................#",
    "#################",
]

# The strip backing behind the node, outer edge to centre, in mm (mirrored, red line at strip 16)
PALETTE = {
    "C": "#2C2E31", "N": "#1C2740", "U": "#2B3A8C", "S": "#56616E", "T": "#1D6A73",
    "G": "#93C4B8", "H": "#4F6B3B", "K": "#E7B62F", "O": "#B8742C", "B": "#EAE3D3",
    "P": "#D98C9E", "Q": "#C21E62", "R": "#D42A1F",
}
LEFT = [("B", 12), ("G", 6), ("K", 24), ("B", 6), ("K", 12), ("O", 6), ("H", 12), ("P", 6),
        ("S", 12), ("T", 24), ("G", 6), ("N", 12), ("T", 6), ("U", 12), ("Q", 6), ("N", 6),
        ("U", 12), ("N", 6), ("S", 6), ("N", 12), ("C", 24)]

log = logging.getLogger("receipt")


# ----------------------------------------------------------------------------- config

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = HERE / "config.json"
    if p.exists():
        user = json.loads(p.read_text(encoding="utf-8"))
        printer = user.pop("printer", {})
        cfg.update(user)
        cfg["printer"].update(printer)
    return cfg


def setup_logging():
    out = HERE / "output"
    out.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(out / "receipt.log", encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )


# ----------------------------------------------------------------------------- data

DAY_RE = re.compile(r"day-(\d{4}-\d{2}-\d{2})\.json$")


def find_day_files(data_dir):
    found = []
    root = Path(data_dir)
    if not root.exists():
        log.warning("data_dir not found: %s", root)
        return found

    def onerror(e):
        log.warning("cannot read %s (%s)", getattr(e, "filename", "?"), e.__class__.__name__)

    for dirpath, _dirs, files in os.walk(root, onerror=onerror):
        for fn in files:
            if DAY_RE.search(fn):
                found.append(Path(dirpath) / fn)
    found.sort(key=lambda p: DAY_RE.search(p.name).group(1))
    return found


def find_cert(day_path, data_dir):
    date = DAY_RE.search(day_path.name).group(1)
    name = f"certificate-{date}.ce"
    near = day_path.parent / name
    if near.exists():
        return near
    for dirpath, _dirs, files in os.walk(data_dir, onerror=lambda e: None):
        if name in files:
            return Path(dirpath) / name
    return None


def load_day(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def is_signed(day):
    keys = (day.get("record") or {}).get("keys") or []
    return any(k.get("outcome") == "SIGNED" for k in keys)


def ready_to_print(day, now=None):
    """Our key signed AND the day's certificate has formed (or the day is final)."""
    if not is_signed(day):
        return False
    r = day.get("record") or {}
    if (r.get("certificate") or {}).get("level"):
        return True
    final_at = (r.get("window") or {}).get("final_at")
    return bool(final_at) and (now or time.time()) >= final_at


def day_is_over(day, now=None):
    final_at = ((day.get("record") or {}).get("window") or {}).get("final_at")
    return bool(final_at) and (now or time.time()) >= final_at


# ----------------------------------------------------------------------------- the validator's commands

def cycle_date(n):
    return dt.date(1970, 1, 1) + dt.timedelta(days=int(n))


def current_cycle():
    return int(time.time() // 86400)


def find_validator(cfg, remember=False):
    exe = cfg.get("validator_exe") or shutil.which("validator")
    if not exe and os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     os.environ.get("ProgramData"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for sub in ("6529-validator", "6529 Validator", "6529", "validator"):
                for name in ("validator.exe", "bin/validator.exe"):
                    cand = Path(base) / sub / name
                    if cand.exists():
                        exe = str(cand)
                        break
    if exe and remember and not cfg.get("validator_exe"):
        # save the full path so the scheduled task (running as SYSTEM) finds it without PATH
        p = HERE / "config.json"
        try:
            user = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            user["validator_exe"] = exe
            p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding="utf-8")
            cfg["validator_exe"] = exe
            log.info("saved validator path to config.json: %s", exe)
        except OSError as e:
            log.warning("could not save validator path: %s", e)
    return exe


def run_validator(cfg, args, timeout=120):
    exe = find_validator(cfg)
    if not exe:
        raise RuntimeError("validator command not found: set validator_exe in config.json")
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no flashing console
    r = subprocess.run([exe, *args], capture_output=True, timeout=timeout, creationflags=flags)
    return r.returncode, r.stdout, r.stderr


def fetch_day(cfg, n):
    try:
        code, out, err = run_validator(cfg, ["status", "--cycle", str(n), "--json",
                                             "--data-dir", cfg["data_dir"]])
    except (OSError, subprocess.SubprocessError, RuntimeError) as e:
        log.warning("validator status --cycle %s failed: %s", n, e)
        return None
    try:
        day = json.loads(out.decode("utf-8-sig"))
    except ValueError:
        msg = err.decode("utf-8", "replace").strip().splitlines()
        log.info("no record for day %s yet (exit %s)%s", n, code, (": " + msg[-1]) if msg else "")
        return None
    if not isinstance(day, dict) or "record" not in day:
        return None
    return day


def fetch_cert(cfg, n):
    date = cycle_date(n).isoformat()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_validator(cfg, ["cert", "export", date, "--out-dir", tmp,
                                                 "--data-dir", cfg["data_dir"]])
            files = sorted(Path(tmp).glob("certificate-*.ce"))
            if files:
                return files[0].read_bytes()
            log.info("no certificate for %s yet (exit %s)", date, code)
    except (OSError, subprocess.SubprocessError, RuntimeError) as e:
        log.warning("validator cert export %s failed: %s", date, e)
    return None


def archive(day, cert, n):
    """Keep a local copy of what was printed (stays on this machine: it holds keys and wallets)."""
    d = HERE / "output" / "days"
    d.mkdir(parents=True, exist_ok=True)
    date = cycle_date(n).isoformat()
    (d / f"day-{date}.json").write_text(json.dumps(day, indent=1), encoding="utf-8")
    if cert:
        (d / f"certificate-{date}.ce").write_bytes(cert)


# ----------------------------------------------------------------------------- drawing helpers

_font_cache = {}


def font(name, size):
    key = (name, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(str(FONTS / f"{name}.ttf"), size)
    return _font_cache[key]


BLACK = "LibreFranklin-Black"
XBOLD = "LibreFranklin-ExtraBold"
SEMI = "LibreFranklin-SemiBold"
MONO = "IBMPlexMono-Medium"
MONO_SB = "IBMPlexMono-SemiBold"
MONO_B = "IBMPlexMono-Bold"


def text_w(s, f, tracking=0.0):
    if not s:
        return 0
    if tracking == 0:
        return f.getlength(s)
    return sum(f.getlength(c) for c in s) + tracking * f.size * (len(s) - 1)


def text(d, x, y, s, f, fill=0, tracking=0.0, align="left"):
    """Draw text with its baseline at y. Returns the drawn width."""
    w = text_w(s, f, tracking)
    if align == "right":
        x = x - w
    elif align == "center":
        x = x - w / 2
    if tracking == 0:
        d.text((x, y), s, font=f, fill=fill, anchor="ls")
    else:
        cx = x
        for c in s:
            d.text((cx, y), c, font=f, fill=fill, anchor="ls")
            cx += f.getlength(c) + tracking * f.size
    return w


def fit(s, name, max_size, max_w, tracking=0.0, min_size=10):
    size = max_size
    while size > min_size and text_w(s, font(name, size), tracking) > max_w:
        size -= 1
    return font(name, size)


def bayer(n=8):
    m = [[0]]
    while len(m) < n:
        k = len(m)
        m = [[4 * m[y % k][x % k] + [0, 2, 3, 1][(y // k) * 2 + (x // k)] for x in range(2 * k)]
             for y in range(2 * k)]
    return m


BAYER = bayer(8)


def tone_rect(img, x0, y0, x1, y1, tone):
    """Fill a rectangle with an ordered-dither tone (0 = white, 1 = black)."""
    px = img.load()
    for y in range(int(y0), int(y1)):
        row = BAYER[y % 8]
        for x in range(int(x0), int(x1)):
            px[x, y] = 0 if tone > (row[x % 8] + 0.5) / 64 else 255


def hex_tone(h):
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    Y = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    L = 116 * (Y ** (1 / 3)) - 16 if Y > 0.008856 else 903.3 * Y
    return 0.04 + 0.9 * (1 - L / 100)


def strips():
    s = [list(x) for x in LEFT] + [list(x) for x in reversed(LEFT)]
    s[15][0] = "R"
    s[0][1] += 1
    s[-1][1] += 1
    return s  # 458 mm


def draw_backing_band(img, y, h):
    s = strips()
    total = sum(w for _, w in s)
    acc = 0
    for code, w in s:
        x0 = round(acc * W / total)
        acc += w
        x1 = round(acc * W / total)
        if code == "R":
            ImageDraw.Draw(img).rectangle([x0, y, x1 - 1, y + h - 1], fill=0)
        else:
            tone_rect(img, x0, y, x1, y + h, hex_tone(PALETTE[code]))
    return y + h


def draw_logo(d, x, y, cell):
    for r, row in enumerate(LOGO):
        for c, ch in enumerate(row):
            if ch == "#":
                d.rectangle([x + c * cell, y + r * cell, x + (c + 1) * cell - 1, y + (r + 1) * cell - 1], fill=0)
    return len(LOGO) * cell


def rule(d, y, weight=2, x0=M, x1=W - M):
    d.rectangle([x0, y, x1 - 1, y + weight - 1], fill=0)


def dotted_rule(d, y, x0=M, x1=W - M, step=4):
    for x in range(x0, x1, step):
        d.point((x, y), fill=0)


def short_hex(h, a=6, b=4):
    h = h or ""
    if len(h) <= 2 + a + b:
        return h
    return f"{h[:2 + a]}…{h[-b:]}"


def n(v):
    return f"{int(v):,}" if v is not None else "-"


def local(ts, tz):
    t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    return t.astimezone(tz) if tz else t


# ----------------------------------------------------------------------------- the receipt

def render(day, cert_bytes, cfg):
    tz = ZoneInfo(cfg["timezone"]) if ZoneInfo else None
    r = day.get("record", {})
    hdr = r.get("header", {})
    c = r.get("certificate") or {}
    accounts = day.get("accounts") or []
    cycle_day = r.get("day") or hdr.get("cycle_day")
    day_no = cycle_day - cfg["first_day"] + 1
    boundary = hdr.get("boundary") or cycle_day * 86400
    date_utc = dt.datetime.fromtimestamp(boundary, dt.timezone.utc)

    own_key = next((k for k in (r.get("keys") or []) if k.get("outcome") == "SIGNED"), None)
    own_acc = next((a for a in accounts if a.get("own")), None)
    signed_ts = (own_key or {}).get("signed_unix")

    img = Image.new("L", (W, 4200), 255)
    d = ImageDraw.Draw(img)
    y = 0

    # -- strip band: the painting the node hangs on
    y = draw_backing_band(img, y, 76)
    y += 26

    # -- network header
    cell = 4
    lh = draw_logo(d, M, y, cell)
    tx = M + 17 * cell + 14
    f = font(MONO_SB, 17)
    text(d, tx, y + 18, "6529 NETWORK", f, tracking=0.06)
    text(d, tx, y + 42, "VALIDATOR NODE", f, tracking=0.06)
    text(d, tx, y + 66, "MINISTRY OF VALIDATION", font(MONO, 15), tracking=0.06)
    y += lh + 30

    # -- title
    words = str(cfg.get("node_name") or "NETWORKED NODE").upper().split()
    lines = [" ".join(words[:-1]), words[-1]] if len(words) > 1 else words
    longest = max(lines, key=len)
    ft = fit(longest, BLACK, 74, IW, tracking=-0.01)
    asc = ft.getmetrics()[0]
    y += int(asc * 0.78)
    for i, line in enumerate(lines):
        if i:
            y += int(ft.size * 0.92)
        text(d, M - 2, y, line, ft, tracking=-0.01)
    y += 22
    rule(d, y, 3)
    y += 3 + 20

    # -- day block
    right_w = 168
    num = str(day_no)
    fnum = fit(num, BLACK, 190, IW - right_w - 14)
    text(d, M, y + 18, "DAY", font(MONO_SB, 18), tracking=0.12)
    nb = y + 26 + int(fnum.getmetrics()[0] * 0.74)
    text(d, M - 4, nb, num, fnum)
    rx = W - M
    fd = font(XBOLD, 36)
    text(d, rx, y + 34, date_utc.strftime("%a").upper(), fd, align="right")
    text(d, rx, y + 74, date_utc.strftime("%d %b").upper().lstrip("0"), fd, align="right")
    text(d, rx, y + 114, date_utc.strftime("%Y"), fd, align="right")
    fm = font(MONO_SB, 15)
    text(d, rx, y + 142, f"CYCLE DAY {cycle_day}", fm, align="right", tracking=0.04)
    if day_no == 1:
        text(d, rx, y + 164, "FIRST SIGNATURE", fm, align="right", tracking=0.04)
    y = max(nb, y + 170) + 20

    # -- status bar
    bar_h = 50
    d.rectangle([M, y, W - M - 1, y + bar_h - 1], fill=0)
    status = "SIGNED" if is_signed(day) else str(r.get("state") or "NOT SIGNED").replace("_", " ")
    text(d, M + 14, y + 37, status, fit(status, BLACK, 34, IW - 190), fill=255, tracking=0.02)
    level = c.get("level")
    if level:
        text(d, W - M - 14, y + 23, "CERTIFICATE", font(MONO_SB, 14), fill=255, align="right", tracking=0.08)
        text(d, W - M - 14, y + 41, level, font(MONO_B, 17), fill=255, align="right", tracking=0.08)
    y += bar_h + 30

    if signed_ts:
        lt = local(signed_ts, tz)
        ut = local(signed_ts, None)
        zone = lt.tzname() or ""
        text(d, M, y, f"SIGNED AT {lt:%H:%M:%S} {zone}", font(MONO_SB, 19))
        text(d, W - M, y, f"{ut:%H:%M} UTC", font(MONO, 17), align="right")
        y += 30

    # -- the roster, one line per account by TDH
    y += 14
    text(d, M, y, "THE ROSTER", font(MONO_SB, 15), tracking=0.1)
    text(d, W - M, y, "ONE LINE PER ACCOUNT · BY TDH", font(MONO, 13), align="right", tracking=0.04)
    y += 22
    y = draw_roster(img, d, accounts, y, own_acc, cfg)

    # -- numbers
    y += 10
    rule(d, y, 2)
    y += 2 + 8
    signed_w = c.get("signed_weight")
    w_total = c.get("w")
    pct = (100 * signed_w / w_total) if signed_w and w_total else None
    rank = None
    if own_acc:
        order = sorted(accounts, key=lambda a: -a.get("tdh", 0))
        rank = order.index(own_acc) + 1
    src = r.get("source") or {}
    dual = r.get("dual_run") or {}
    comp = r.get("compare") or {}
    stats = [
        ("OUR TDH", n(own_acc["tdh"]) if own_acc else "-"),
        ("RANK", f"#{rank} OF {len(accounts)}" if rank else "-"),
        ("SIGNED WEIGHT", f"{pct:.1f}%" if pct is not None else "-"),
        ("SIGNING ACCOUNTS", f"{c.get('signing_accounts', '-')} OF {c.get('roster_accounts', len(accounts))}"),
        ("NETWORK TDH", n(hdr.get("total_tdh"))),
        ("IDENTITIES", n(hdr.get("identity_count"))),
        ("WALLETS", n(hdr.get("wallet_count"))),
        ("TOKENS", n(hdr.get("token_count"))),
        ("CUTOFF BLOCK", n(hdr.get("cutoff_number"))),
        ("SOURCES", f"{len(src.get('servers') or [])} · {src.get('class', '-')}"),
        ("DUAL RUN", f"{dual.get('implementations', '-')} · {dual.get('outcome', '-')}"),
        ("DIFFERENCES", f"{comp.get('identities_differing', 0) + comp.get('wallets_differing', 0)}"
                        if comp else str(len(dual.get("differences") or []))),
    ]
    col_w = IW // 2
    fl = font(MONO_SB, 13)
    for i, (label, value) in enumerate(stats):
        cx = M + (i % 2) * (col_w + 8)
        cy = y + (i // 2) * 52
        text(d, cx, cy + 18, label, fl, tracking=0.08)
        fvv = fit(value, MONO_SB, 21, col_w - 10)
        text(d, cx, cy + 43, value, fvv)
    y += ((len(stats) + 1) // 2) * 52 + 12
    rule(d, y, 2)
    y += 2 + 24

    # -- cycle root, as a seal and as hex
    root = (r.get("cycle_root") or c.get("cycle_root") or "").lower()
    text(d, M, y, "CYCLE ROOT", font(MONO_SB, 15), tracking=0.1)
    text(d, W - M, y, "THE DAY THE NETWORK AGREED ON", font(MONO, 13), align="right", tracking=0.04)
    y += 14
    y = draw_root(d, root, y)
    y += 44

    # -- the certificate, bit for bit
    if cert_bytes:
        sha = hashlib.sha256(cert_bytes).hexdigest()
        text(d, M, y, "CERTIFICATE", font(MONO_SB, 15), tracking=0.1)
        text(d, W - M, y, f"{len(cert_bytes)} BYTES · BIT FOR BIT", font(MONO, 13), align="right", tracking=0.04)
        y += 12
        y = draw_bits(d, cert_bytes, y)
        y += 26
    meta = []
    if cert_bytes:
        meta.append(("SHA-256", f"{sha[:14]}…{sha[-8:]}"))
    if own_key and cfg.get("show_key", True):
        meta.append(("KEY", short_hex(own_key.get("key_id"), 12, 8)))
    if cfg.get("profile_handle"):
        meta.append(("PROFILE", cfg["profile_handle"]))
    if own_acc and cfg.get("show_account", False):
        meta.append(("ACCOUNT", short_hex(own_acc.get("wallet"), 12, 8)))
    fmeta = font(MONO, 14)
    fmeta_l = font(MONO_SB, 13)
    for label, value in meta:
        text(d, M, y, label, fmeta_l, tracking=0.08)
        text(d, M + 96, y, value, fmeta)
        y += 22
    y += 8
    dotted_rule(d, y)
    y += 20

    # -- place
    y = draw_place(img, d, y, cfg)

    # -- end of day
    y += 18
    y = draw_backing_band(img, y, 10)
    y += 26
    text(d, W / 2, y, f"END OF DAY {day_no} · CYCLE DAY {cycle_day}", font(MONO_SB, 14), align="center", tracking=0.1)
    y += 30

    img = img.crop((0, 0, W, y))
    return img.point(lambda v: 0 if v < 128 else 255).convert("1")


def draw_roster(img, d, accounts, y, own_acc, cfg=None):
    cfg = cfg or {}
    n_acc = len(accounts)
    h = 104
    if n_acc == 0:
        return y + 10
    order = sorted(accounts, key=lambda a: -a.get("tdh", 0))
    gap = 1 if n_acc * 2 <= IW else 0
    base = 1
    extra = IW - n_acc * (base + gap) + gap
    weights = [math.sqrt(max(a.get("tdh", 0), 0)) for a in order]
    tw = sum(weights) or 1
    raw = [extra * wv / tw for wv in weights] if extra > 0 else [0] * n_acc
    ext = [int(v) for v in raw]
    rem = extra - sum(ext) if extra > 0 else 0
    for i in sorted(range(n_acc), key=lambda i: -(raw[i] - ext[i]))[:max(rem, 0)]:
        ext[i] += 1
    px = img.load()
    x = M
    own_x = None
    top = y + 6
    for a, e in zip(order, ext):
        wpx = base + e
        signed = bool(a.get("signed"))
        x1 = min(x + wpx, W - M)
        if signed:
            d.rectangle([x, top, x1 - 1, top + h - 1], fill=0)
        else:
            for yy in range(top, top + h):
                if yy % 3 == 0:
                    for xx in range(x, x1):
                        px[xx, yy] = 0
        if a is own_acc:
            own_x = (x, x1)
        x = x1 + gap
    bottom = top + h
    if own_x:
        cx = (own_x[0] + own_x[1] - 1) / 2
        d.rectangle([own_x[0], top - 6, own_x[1] - 1, bottom + 10], fill=0)
        d.polygon([(cx, bottom + 12), (cx - 7, bottom + 24), (cx + 7, bottom + 24)], fill=0)
        label = str(cfg.get("node_name") or "NETWORKED NODE").upper()
        fl = font(MONO_B, 13)
        lw = text_w(label, fl, 0.06)
        lx = min(max(cx - lw / 2, M), W - M - lw)
        text(d, lx, bottom + 42, label, fl, tracking=0.06)
    # legend
    ly = bottom + 66
    signed_n = sum(1 for a in accounts if a.get("signed"))
    d.rectangle([M, ly - 11, M + 13, ly], fill=0)
    text(d, M + 20, ly, f"SIGNED {signed_n}", font(MONO_SB, 14), tracking=0.04)
    lx = M + 20 + text_w(f"SIGNED {signed_n}", font(MONO_SB, 14), 0.04) + 22
    for yy in range(ly - 11, ly + 1):
        if yy % 3 == 0:
            d.line([(lx, yy), (lx + 13, yy)], fill=0)
    text(d, lx + 20, ly, f"DID NOT {n_acc - signed_n}", font(MONO_SB, 14), tracking=0.04)
    text(d, W - M, ly, f"{n_acc} ACCOUNTS", font(MONO_SB, 14), align="right", tracking=0.04)
    return ly + 14


def draw_root(d, root, y):
    h = root[2:] if root.startswith("0x") else root
    if len(h) != 64:
        text(d, M, y + 20, root or "-", font(MONO, 14))
        return y + 30
    bits = bin(int(h, 16))[2:].zfill(256)
    cell = 9
    size = 16 * cell
    x0, y0 = M, y + 4
    d.rectangle([x0 - 4, y0 - 4, x0 + size + 3, y0 + size + 3], outline=0, width=2)
    for i, b in enumerate(bits):
        if b == "1":
            cx, cy = x0 + (i % 16) * cell, y0 + (i // 16) * cell
            d.rectangle([cx, cy, cx + cell - 1, cy + cell - 1], fill=0)
    groups = [h[i:i + 4] for i in range(0, 64, 4)]
    fh = font(MONO_SB, 20)
    tx = x0 + size + 26
    lines = [" ".join(groups[i:i + 4]) for i in range(0, 16, 4)]
    line_h = 30
    ty = y0 + (size - line_h * 4) / 2 + 26
    text(d, tx, ty - 26, "0x", font(MONO_SB, 14), tracking=0.08)
    for k, ln in enumerate(lines):
        text(d, tx, ty + k * line_h + 6, ln, fh)
    return y0 + size + 4


def draw_bits(d, data, y):
    cell = 4
    cols = IW // cell
    bits = "".join(f"{b:08b}" for b in data)
    rows = math.ceil(len(bits) / cols)
    x0 = M + (IW - cols * cell) // 2
    y0 = y + 4
    for i, b in enumerate(bits):
        if b == "1":
            cx, cy = x0 + (i % cols) * cell, y0 + (i // cols) * cell
            d.rectangle([cx, cy, cx + cell - 1, cy + cell - 1], fill=0)
    return y0 + rows * cell


def draw_marker(d, x, y, halo=False):
    if halo:
        d.ellipse([x - 17, y - 17, x + 17, y + 17], fill=255)
    d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=0)
    d.ellipse([x - 13, y - 13, x + 13, y + 13], outline=0, width=2)


def place_text(d, tx, ty, cfg):
    fp = font(XBOLD, 30)
    for line in (cfg.get("place") or [])[:3]:
        text(d, tx, ty, str(line).upper(), fp, tracking=0.01)
        ty += 34
    if cfg.get("coords"):
        text(d, tx, ty + 6, cfg["coords"], font(MONO_SB, 16))
        ty += 28
    if cfg.get("footer"):
        text(d, tx, ty + 6, cfg["footer"], font(MONO, 14), tracking=0.04)
        ty += 24
    return ty


def draw_world(img, y, lat, lon):
    """Natural Earth land, centred on the node's longitude, dotted fill, node marked."""
    try:
        data = json.loads((ASSETS / "world.json").read_text())
    except OSError:
        return y
    top, bot = 84.0, -58.0
    mw = IW
    mh = round(mw * (top - bot) / 360)
    lon0 = lon if lon is not None else 0.0
    sx, sy = mw / 360, mh / (top - bot)
    mask = Image.new("1", (mw, mh), 0)
    edge = Image.new("1", (mw, mh), 0)
    md, ed = ImageDraw.Draw(mask), ImageDraw.Draw(edge)
    for ring in data["rings"]:
        pts, prev = [], None
        for rlon, rlat in ring:
            x = rlon - lon0
            if prev is None:
                x = ((x + 180) % 360) - 180
            else:
                while x - prev > 180:
                    x -= 360
                while x - prev < -180:
                    x += 360
            prev = x
            pts.append(((x + 180) * sx, (top - rlat) * sy))
        for off in (-mw, 0, mw):
            p = [(px + off, py) for px, py in pts]
            md.polygon(p, fill=1)
            ed.line(p + [p[0]], fill=1, width=1)
    px = img.load()
    mp, ep = mask.load(), edge.load()
    for yy in range(mh):
        for xx in range(mw):
            if ep[xx, yy] or (mp[xx, yy] and xx % 3 == 0 and yy % 3 == 0):
                px[M + xx, y + yy] = 0
    d = ImageDraw.Draw(img)
    if lat is not None and lon is not None:
        nx, ny = M + mw / 2, y + (top - lat) * sy
        for xx in range(M, M + mw, 4):           # dotted latitude line
            px[xx, int(ny)] = 0
        for yy in range(y, y + mh, 4):           # dotted longitude line
            px[int(nx), yy] = 0
        d.ellipse([nx - 3, ny - 3, nx + 3, ny + 3], fill=0)                      # small dot: the land still shows
        d.ellipse([nx - 12, ny - 12, nx + 12, ny + 12], outline=0, width=2)
    return y + mh


def draw_place(img, d, y, cfg):
    mode = str(cfg.get("map") or "world").lower()
    loc = cfg.get("location") or {}
    lat, lon = loc.get("lat"), loc.get("lon")

    if mode == "nz":
        try:
            nz = json.loads((ASSETS / "nz.json").read_text())
        except OSError:
            nz = None
        mh = 168
        if nz:
            s = mh / nz["h"]
            ox, oy = M + 2, y
            for ring in nz["rings"]:
                pts = [(ox + px * s, oy + py * s) for px, py in ring]
                d.line(pts + [pts[0], pts[1]], fill=0, width=3, joint="curve")
            a = nz.get("affine")
            if lat is not None and lon is not None and a:
                mx, my = a[0] * lon + a[1] * lat + a[2], a[3] * lon + a[4] * lat + a[5]
                draw_marker(d, ox + mx * s, oy + my * s)
        ty = place_text(d, M + 156, y + 48, cfg)
        return max(y + mh, ty) + 6

    if mode == "world":
        y = draw_world(img, y, lat, lon) + 16
    ty = place_text(d, M, y + (30 if cfg.get("place") else 14), cfg)
    return ty + 6


def render_test(cfg):
    img = Image.new("L", (W, 260), 255)
    d = ImageDraw.Draw(img)
    draw_backing_band(img, 0, 40)
    text(d, M, 90, str(cfg.get("node_name") or "NETWORKED NODE").upper(), fit(str(cfg.get("node_name") or "NETWORKED NODE").upper(), BLACK, 40, IW))
    text(d, M, 128, "PRINTER TEST", font(MONO_SB, 20), tracking=0.1)
    now = dt.datetime.now(ZoneInfo(cfg["timezone"]) if ZoneInfo else None)
    text(d, M, 160, now.strftime("%d %b %Y  %H:%M:%S %Z").upper(), font(MONO, 16))
    for i in range(0, IW, 8):
        d.rectangle([M + i, 190, M + i + 3, 230], fill=0)
    return img.point(lambda v: 0 if v < 128 else 255).convert("1")


# ----------------------------------------------------------------------------- printing

def make_printer(pcfg):
    from escpos import printer as P
    t = pcfg.get("type", "win32raw")
    profile = pcfg.get("profile") or None
    if t == "win32raw":
        p = P.Win32Raw(pcfg["name"], profile=profile)
        p.open(job_name="Validator receipt")
    elif t == "serial":
        p = P.Serial(devfile=pcfg["port"], baudrate=int(pcfg.get("baudrate", 9600)),
                     dsrdtr=bool(pcfg.get("dsrdtr", True)), xonxoff=bool(pcfg.get("xonxoff", False)),
                     timeout=int(pcfg.get("timeout", 5)), profile=profile)
        p.open()
    elif t == "network":
        p = P.Network(pcfg["host"], port=int(pcfg.get("port_tcp", 9100)), profile=profile)
        p.open()
    elif t == "usb":
        p = P.Usb(int(str(pcfg["vendor_id"]), 16), int(str(pcfg["product_id"]), 16), profile=profile)
        p.open()
    elif t == "file":
        path = HERE / pcfg.get("path", "output/print.bin")
        path.parent.mkdir(exist_ok=True)
        p = P.File(str(path), profile=profile)
        p.open()
    else:
        raise ValueError(f"unknown printer type {t}")
    return p


def send(img, cfg):
    pcfg = cfg["printer"]
    p = make_printer(pcfg)
    try:
        p._raw(b"\x1b@")  # initialise
        p.image(img, impl=pcfg.get("image_impl", "bitImageRaster"),
                fragment_height=int(pcfg.get("fragment_height", 256)), center=False)
        p._raw(b"\n" * int(cfg.get("feed_after", 4)))  # feed, never cut: the roll stays continuous
    finally:
        p.close()


# ----------------------------------------------------------------------------- state

STATE = HERE / "output" / "printed.json"


def load_state():
    try:
        data = json.loads(STATE.read_text())
        return set(data.get("printed", [])), set(data.get("skipped", []))
    except (OSError, ValueError):
        return set(), set()


def save_state(printed, skipped=()):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps({"printed": sorted(printed), "skipped": sorted(skipped)}, indent=1))


def save_images(img, cycle_day):
    out = HERE / "output"
    out.mkdir(exist_ok=True)
    raw = out / f"day-{cycle_day}.png"
    img.save(raw)
    # paper mock-up: 80 mm roll (567 dots) with 3.7 mm margins, shown at 2x
    paper = Image.new("RGB", (567, img.height + 40), (247, 245, 239))
    ink = Image.new("RGB", img.size, (28, 28, 30))
    paper.paste(ink, (27, 20), img.point(lambda v: 255 - v).convert("L"))
    paper = paper.resize((paper.width * 2, paper.height * 2), Image.NEAREST)
    prev = out / f"day-{cycle_day}-preview.png"
    paper.save(prev)
    return raw, prev


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Networked Node daily validator receipt")
    ap.add_argument("--find", action="store_true")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--print", dest="do_print", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--file")
    ap.add_argument("--cert")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--list-printers", action="store_true")
    ap.add_argument("--cycle", type=int, help="one day by its number, e.g. 20772")
    args = ap.parse_args()

    setup_logging()
    cfg = load_config()

    if args.list_printers:
        import win32print
        for flags, desc, name, comment in win32print.EnumPrinters(
                win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS):
            print(name)
        return

    if args.test:
        send(render_test(cfg), cfg)
        log.info("test strip sent")
        return

    now = time.time()

    # a saved day file (e.g. the Day 1 export from the Mac)
    if args.file:
        p = Path(args.file)
        day = load_day(p)
        cert_path = Path(args.cert) if args.cert else p.parent / p.name.replace("day-", "certificate-").replace(".json", ".ce")
        cert = cert_path.read_bytes() if cert_path.exists() else None
        jobs = [(day.get("record", {}).get("day"), day, cert)]
        return render_jobs(jobs, cfg, args, set(), set())

    today = current_cycle()
    scan = range(max(cfg["first_day"], today - int(cfg.get("scan_days", 7)) + 1), today + 1)

    if args.find:
        exe = find_validator(cfg, remember=True)
        print("validator:", exe or "NOT FOUND (set validator_exe in config.json)")
        if not exe:
            return
        for n in scan:
            day = fetch_day(cfg, n)
            if not day:
                print(f"{n}  {cycle_date(n)}  no record yet")
                continue
            r = day["record"]
            keys = ", ".join(f"{k.get('outcome')}" + (f" ({k.get('reason')})" if k.get("reason") else "")
                             for k in (r.get("keys") or [])) or "no key"
            level = (r.get("certificate") or {}).get("level") or "no certificate yet"
            mark = "READY TO PRINT" if ready_to_print(day, now) else ""
            print(f"{n}  {cycle_date(n)}  {r.get('state')}  our key: {keys}  certificate: {level}  {mark}")
        return

    printed, skipped = load_state()

    if args.cycle:
        day = fetch_day(cfg, args.cycle)
        if not day:
            log.info("no record for day %s", args.cycle)
            return
        return render_jobs([(args.cycle, day, fetch_cert(cfg, args.cycle))], cfg, args, printed, skipped)

    if args.do_print and not args.force:
        # every new day our key signed, oldest first
        jobs = []
        for n in scan:
            if n in printed or n in skipped:
                continue
            day = fetch_day(cfg, n)
            if not day:
                continue
            if ready_to_print(day, now):
                jobs.append((n, day, None))
            elif day_is_over(day, now) and not is_signed(day):
                skipped.add(n)  # the day closed without our signature: don't ask again
                log.info("day %s closed without our signature, skipping", n)
        save_state(printed, skipped)
        jobs = jobs[:int(cfg.get("max_per_run", 3))]
        jobs = [(n, day, fetch_cert(cfg, n)) for n, day, _ in jobs]
        if not jobs:
            log.info("nothing new to print")
        return render_jobs(jobs, cfg, args, printed, skipped)

    # --preview or --print --force: the latest signed day (else the latest day there is)
    latest = None
    for n in reversed(scan):
        day = fetch_day(cfg, n)
        if day and is_signed(day):
            latest = (n, day)
            break
        if day and latest is None:
            latest = (n, day)
    if not latest:
        log.info("the validator reported no days (is it running?)")
        return
    n, day = latest
    render_jobs([(n, day, fetch_cert(cfg, n))], cfg, args, printed, skipped)


def render_jobs(jobs, cfg, args, printed, skipped):
    for cd, day, cert in jobs:
        img = render(day, cert, cfg)
        raw, prev = save_images(img, cd)
        log.info("rendered day %s (%dx%d) -> %s", cd, img.width, img.height, prev)
        if args.do_print:
            send(img, cfg)
            if not args.file:
                archive(day, cert, cd)
                printed.add(cd)
                save_state(printed, skipped)
            log.info("printed day %s", cd)

if __name__ == "__main__":
    main()
