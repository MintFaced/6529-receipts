#!/usr/bin/env python3
"""
6529 Receipts · the node feed

Builds a public, read-only feed of the 6529 network as THIS node sees it, and serves it
so the live 6529 Receipts page can pull it straight from the node.

What goes out: each day's network numbers, the certificate, the cycle root, the roster as
weights only (TDH and whether each account signed), and every validator node this node
heard from, each under a short code (a one-way hash of its key) with what it did each day.
What never goes out: wallet addresses, key ids, grant hashes, peer ids, onion addresses. The validator's own API is
never exposed; this is a separate little server that only reads through `validator status`.

Usage
  python feed.py --build feed.json            write the feed once (from the running validator)
  python feed.py --from-dir export\\ out.json  build from exported cycle-*.json/status.json/awards.json
  python feed.py --serve                      serve the live page and the feed on http://127.0.0.1:8529
                                              (put Tailscale Funnel in front to share it)
"""

import argparse
import datetime as dt
import hashlib
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import receipt as R

SPEC = "6529-receipts/1"
FEED_DAYS = 30            # days carried in /receipts.json; older days at /day/<n>.json
CACHE_SECS = 300
log = logging.getLogger("feed")


# ----------------------------------------------------------------------------- shaping

def _iso(n):
    return (dt.date(1970, 1, 1) + dt.timedelta(days=int(n))).isoformat()


def sanitize_day(d, show_own=False):
    """One validator day (status --cycle N --json) -> public day. No addresses, no keys."""
    r = d.get("record") or {}
    cert = r.get("certificate") or None
    acc = sorted(d.get("accounts") or [], key=lambda a: -int(a.get("tdh") or 0))
    witnessed = bool(cert) or bool(d.get("votes_by_root"))
    roster = [[int(a.get("tdh") or 0), (1 if a.get("signed") else 0) if witnessed else None] for a in acc]
    own_idx = next((i for i, a in enumerate(acc) if a.get("own")), None)
    keys = r.get("keys") or []
    signed_at = [k.get("signed_unix") for k in keys if k.get("outcome") == "SIGNED" and k.get("signed_unix")]
    h = r.get("header") or {}
    dual = r.get("dual_run") or {}
    src = r.get("source") or {}
    cmp_ = r.get("compare") or {}
    out = {
        "day": r.get("day"),
        "date": _iso(r.get("day")),
        "state": r.get("state"),
        "header": {k: h.get(k) for k in ("total_tdh", "identity_count", "wallet_count", "token_count",
                                          "cutoff_number", "cutoff_timestamp")},
        "cycle_root": r.get("cycle_root"),
        "history_count": r.get("history_count"),
        "dual_run": {"implementations": dual.get("implementations"), "outcome": dual.get("outcome"),
                     "differences": len(dual.get("differences") or [])},
        "source": {"class": src.get("class"), "servers": len(src.get("servers") or [])},
        "compare": {"status": cmp_.get("status"),
                    "differing": int(cmp_.get("identities_differing") or 0) + int(cmp_.get("wallets_differing") or 0)},
        "certificate": None if not cert else {k: cert.get(k) for k in (
            "level", "signed_weight", "w", "signing_accounts", "roster_count", "signed_keys", "key_count",
            "strong_unix", "flags")},
        "witnessed": witnessed,
        "roster": roster,
        "here": {"signed": bool(signed_at), "signed_unix": min(signed_at) if signed_at else None,
                 "index": own_idx if show_own else None},
    }
    return out


def node_block(cfg, status):
    loc = (status or {}).get("location") or {}
    seen = {}
    if loc.get("continent_published") and loc.get("continent"):
        seen["continent"] = loc["continent"]
    if loc.get("country_published") and loc.get("country"):
        seen["country"] = loc["country"]
    net = (status or {}).get("network") or {}
    return {
        "name": str(cfg.get("node_name") or "NETWORKED NODE").upper(),
        "seen_from": seen or None,
        "location": cfg.get("location") if cfg.get("feed_share_location") else None,
        "release": (status or {}).get("release"),
        "role": (status or {}).get("role"),
        "network": {"kind": net.get("kind"), "chain_id": net.get("chain_id"),
                    "signed_tdh_from": net.get("signed_tdh_from")},
        "peers": ((status or {}).get("net") or {}).get("peers"),
        "today": (status or {}).get("today"),
    }


def chain_block(awards):
    ch = (awards or {}).get("chain") or {}
    if not ch:
        return None
    head, fin = ch.get("head") or {}, ch.get("finalized") or {}
    today = ((awards or {}).get("awards") or {}).get("today") or {}
    as_int = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None
    return {"state": ch.get("state"), "start_day": ch.get("start_day"), "height": head.get("height"),
            "finalized": fin.get("height"), "time": head.get("time"), "slot_ms": ch.get("slot_ms"),
            # this node's own work on the chain today: votes cast and blocks made (no earnings)
            "today": as_int(today.get("day")), "votes": as_int(today.get("votes")), "blocks": as_int(today.get("blocks"))}


CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def callsign(key_id):
    """Every node gets the same short code for a key, so views line up. It can't be turned back into the key."""
    h = hashlib.sha256((SPEC + ":" + str(key_id).strip().lower()).encode()).digest()
    v = int.from_bytes(h[:4], "big") >> 2                     # 30 bits
    return "".join(CROCKFORD[(v >> s) & 31] for s in (25, 20, 15, 10, 5, 0))


def certified_root(d):
    r = d.get("record") or {}
    c = r.get("certificate") or {}
    if c.get("cycle_root"):
        return str(c["cycle_root"]).lower()
    votes = sorted((v for v in (d.get("votes_by_root") or []) if isinstance(v, (list, tuple)) and v),
                   key=lambda v: -(v[2] if len(v) > 2 and isinstance(v[2], int) else 0))
    return str(votes[0][0] if votes else r.get("cycle_root") or "").lower()


def fleet(cfg, days):
    """Every validator node this node heard from. One letter per node per day:
    S signed the agreed root · X signed another root · R reported but did not sign · . not heard."""
    first, marks = {}, {}
    for d in days:
        day = (d.get("record") or {}).get("day")
        root, m = certified_root(d), {}
        for rep in d.get("reports") or []:
            if not isinstance(rep, (list, tuple)) or len(rep) < 2 or not rep[0]:
                continue
            cs = callsign(rep[0])
            signed = str(rep[1] or "").upper() == "SIGNED"
            other = len(rep) > 2 and rep[2] and root and str(rep[2]).lower() != root
            mark = "R" if not signed else "X" if other else "S"
            if m.get(cs) != "S":
                m[cs] = mark
            first.setdefault(cs, day)
        marks[day] = m
    names = sorted(first, key=lambda k: (first[k], k))
    here = None
    if cfg.get("feed_show_own"):
        own = [k.get("key_id") for d in days for k in ((d.get("record") or {}).get("keys") or []) if k.get("key_id")]
        here = callsign(own[-1]) if own else None
    rows = {day: ("".join(m.get(n, ".") for n in names) if m else "") for day, m in marks.items()}
    return {"names": names, "first": [first[n] for n in names], "here": here if here in first else None}, rows


def build_feed(cfg, days, status=None, awards=None):
    show_own = bool(cfg.get("feed_show_own"))
    raw = sorted((d for d in days if d and d.get("record")), key=lambda d: d["record"].get("day") or 0)
    pub = [sanitize_day(d, show_own) for d in raw]
    window = raw[-FEED_DAYS:]
    nodes, rows = fleet(cfg, window)
    shown = pub[-FEED_DAYS:]
    for x in shown:
        x["fleet"] = rows.get(x["day"], "")
    return {
        "spec": SPEC,
        "node": node_block(cfg, status),
        "chain": chain_block(awards),
        "peers": list(cfg.get("feed_peers") or []),
        "fleet": nodes,
        "updated_unix": int(time.time()),
        "days": shown,
        "older": [x["day"] for x in pub[:-FEED_DAYS]],
    }


# ----------------------------------------------------------------------------- sources

def _json_cmd(cfg, args):
    try:
        code, out, err = R.run_validator(cfg, args)
        return json.loads(out.decode("utf-8-sig")) if out.strip() else None
    except Exception as e:  # noqa: BLE001 - any failure just means "no data this time"
        log.info("validator %s: %s", " ".join(args[:2]), e)
        return None


def from_validator(cfg):
    dd = ["--data-dir", cfg["data_dir"]]
    status = _json_cmd(cfg, ["status", "--json", "--verbose", *dd])
    awards = _json_cmd(cfg, ["awards", "--json", *dd])
    start = ((status or {}).get("network") or {}).get("signed_tdh_from") or cfg.get("first_day")
    today = (status or {}).get("today") or R.current_cycle()
    days = []
    for n in range(max(int(start), int(today) - 400), int(today) + 1):
        d = R.fetch_day(cfg, n)
        if d:
            days.append(d)
    return build_feed(cfg, days, status, awards)


def from_dir(cfg, folder):
    folder = Path(folder)

    def load(p):
        try:
            raw = p.read_text(encoding="utf-8-sig").strip()
            return json.loads(raw) if raw else None
        except (OSError, ValueError):
            return None

    days = [load(p) for p in sorted(folder.glob("cycle-*.json"))]
    return build_feed(cfg, days, load(folder / "status.json"), load(folder / "awards.json"))


# ----------------------------------------------------------------------------- server

HERE = Path(__file__).resolve().parent
PAGE = HERE / "page.html"
KIT_FILES = ["README.md", "feed.py", "receipt.py", "page.html", "requirements.txt", "setup.ps1",
             "install-task.ps1", "install-serve.ps1"]
_kit = None


def kit_zip():
    """Every node hands out the kit. Your own config.json is never included: a clean one is."""
    global _kit
    if _kit is None:
        import io
        import zipfile
        buf = io.BytesIO()
        clean = dict(R.DEFAULT_CONFIG, validator_exe="", feed_port=8529, feed_peers=[],
                     feed_show_own=False, feed_share_location=False)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in KIT_FILES:
                p = HERE / name
                if p.exists():
                    z.write(p, f"6529-receipts/{name}")
            for sub in ("fonts", "assets"):
                for p in sorted((HERE / sub).glob("*")):
                    z.write(p, f"6529-receipts/{sub}/{p.name}")
            z.writestr("6529-receipts/config.json", json.dumps(clean, indent=2, ensure_ascii=False))
        _kit = buf.getvalue()
    return _kit


class Cache:
    def __init__(self, cfg, source=None):
        self.cfg, self.feed, self.at, self.lock = cfg, None, 0, threading.Lock()
        self.all_days = {}
        self.source = source or (lambda: from_validator(cfg))

    def get(self):
        with self.lock:
            if not self.feed or time.time() - self.at > CACHE_SECS:
                try:
                    self.feed = self.source()
                    self.at = time.time()
                    for x in self.feed["days"]:
                        self.all_days[x["day"]] = x
                except Exception as e:  # noqa: BLE001
                    log.warning("feed rebuild failed: %s", e)
            return self.feed


def make_handler(cache):
    class H(BaseHTTPRequestHandler):
        server_version = "6529-receipts"

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "public, max-age=60")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path in ("/", "/index.html") and PAGE.exists():
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if path in ("/", "/receipts.json"):
                feed = cache.get()
                return self._send(200 if feed else 503, feed or {"spec": SPEC, "error": "no data yet"})
            if path.startswith("/day/") and path.endswith(".json"):
                try:
                    n = int(path[5:-5])
                except ValueError:
                    return self._send(404, {"error": "not found"})
                cache.get()
                d = cache.all_days.get(n)
                if not d:
                    raw = R.fetch_day(cache.cfg, n)
                    d = sanitize_day(raw, bool(cache.cfg.get("feed_show_own"))) if raw else None
                return self._send(200 if d else 404, d or {"error": "no record"})
            if path == "/6529-receipts.zip":
                return self._send(200, kit_zip(), "application/zip")
            if path == "/health":
                return self._send(200, {"ok": True, "spec": SPEC})
            return self._send(404, {"error": "not found"})

        do_HEAD = do_GET

        def do_POST(self):
            self._send(405, {"error": "read only"})

        do_PUT = do_DELETE = do_PATCH = do_POST

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.end_headers()

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

    return H


def serve(cfg, port, source=None):
    cache = Cache(cfg, source)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cache))
    log.info("6529 Receipts feed on http://127.0.0.1:%d/receipts.json (read only)", port)
    httpd.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="6529 Receipts node feed")
    ap.add_argument("--build", metavar="OUT", help="write the feed once to OUT")
    ap.add_argument("--from-dir", nargs=2, metavar=("DIR", "OUT"), help="build from exported files")
    ap.add_argument("--serve", action="store_true", help="serve the feed (read only) on 127.0.0.1")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--serve-dir", metavar="DIR", help="serve a feed built from exported files (testing)")
    args = ap.parse_args()
    R.setup_logging()
    cfg = R.load_config()
    if args.from_dir:
        feed = from_dir(cfg, args.from_dir[0])
        Path(args.from_dir[1]).write_text(json.dumps(feed, separators=(",", ":")), encoding="utf-8")
        print(f"wrote {args.from_dir[1]}: {len(feed['days'])} days")
    elif args.build:
        feed = from_validator(cfg)
        Path(args.build).write_text(json.dumps(feed, separators=(",", ":")), encoding="utf-8")
        print(f"wrote {args.build}: {len(feed['days'])} days")
    elif args.serve or args.serve_dir:
        src = (lambda: from_dir(cfg, args.serve_dir)) if args.serve_dir else None
        serve(cfg, args.port or int(cfg.get("feed_port", 8529)), src)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
