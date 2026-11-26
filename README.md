# 6529 Receipts

A live receipt of the 6529 network, pulled straight from the validator nodes that sign it. You can also print it on a roll.

Each node running 6529 Receipts does three things:
- **Publishes its view of the network**: every day's numbers, the certificate, the cycle root, and the roster as weights only.
- **Serves the live page** that draws that view as a receipt. It redraws when the network moves on.
- **Optionally prints** its own signed days on an 80 mm thermal printer, one receipt a day, never cut.

The page reads straight from the nodes, with no central server in between. Pick any node and you see the network from where that node stands.

**Every validator is in the list from day one.** Each node already hears every other validator's report each day, so one node running 6529 Receipts is enough to list them all. New validators appear the day they're first heard, with nothing to sign up for. A validator that runs 6529 Receipts itself shows its own name and its own view. The rest show a short code and their record as heard by a live node.

**Find your node:** press **+ NODE** and paste your validator key ID (from `validator status`). Your browser works out your code and jumps to it. The key ID is never sent anywhere.

Template by The Line · theline.wtf

## The receipt

<img src="docs/receipt.png" alt="A printed 6529 receipt for one day" width="320">

One receipt per day your key signs, top to bottom:
- **Header:** the network, your node's name, the day number and the date.
- **Signed band:** signed or not, the time, and the strength of the certificate.
- **The roster:** one line per account, ordered by TDH. Solid lines signed, hatched lines did not. A marker shows where your node sits.
- **The numbers:** your TDH and rank, signed weight, network TDH, identities, wallets, tokens, cutoff block, sources and dual run.
- **Cycle root:** the value the network agreed on that day, as a block of squares and as hex.
- **Certificate:** every byte of it, printed bit for bit, with its SHA-256.
- **Map:** the world with one dot for your node.

No wallet address and no key ID are printed unless you turn them on.

## What leaves your node, and what never does

**Shared:**
- each day's network totals, the certificate's numbers and the cycle root
- how many keys and accounts signed, and the roster as `[TDH, signed]` pairs
- every validator node your node heard from that day, each under a six-letter code made from its key by a one-way hash, with what it did: signed, signed another root, didn't sign, or not heard. Anyone can follow a code's record over time, but it can't be turned back into the key.
- your node's name, plus the continent and country your validator already publishes

**Never shared:**
- wallet addresses, yours or anyone else's
- key ids, grant hashes, peer ids, onion addresses

The validator's own API is never exposed. The feed is a separate, read-only server that only reads through `validator status`.

Want your own account marked on the roster? Set `"feed_show_own": true`. It's off by default.

## Make it yours (`config.json`)

| key | what it does |
| --- | --- |
| `node_name` | Your node's name on the page and the printed roll. Default `NETWORKED NODE`. |
| `feed_peers` | Addresses of other 6529 Receipts nodes you know, e.g. `["https://kauri.tail1234.ts.net"]`. The page follows them. |
| `feed_show_own` | Mark your account on the roster. Default off. |
| `feed_share_location` | Share your rough `location` (lat/lon) so your dot lands exactly. Off by default: the country centre is used instead. |
| `feed_port` | Local port for the feed and page. Default 8529. |
| `place`, `location`, `map`, `timezone`, `first_day`, `footer`, `show_key` | Settings for the printed roll (see below). |

## 1. Install (Windows)

1. **Python.** In an admin PowerShell: `winget install -e --id Python.Python.3.12 --scope machine`
2. **This folder.** Unzip it to `C:\6529Receipts` and edit `config.json`.
3. **Setup.** In an admin PowerShell in that folder: `powershell -ExecutionPolicy Bypass -File .\setup.ps1`

## 2. Publish your node and see the live page

1. **Start the feed.** It keeps running and restarts at boot:

       powershell -ExecutionPolicy Bypass -File .\install-serve.ps1

   Open http://127.0.0.1:8529 on that computer and you'll see your live receipt.
2. **Share it with the world through Tailscale Funnel.** Your IP address stays hidden and there are no router ports to open.

       tailscale funnel --bg 8529

   The first time, Tailscale asks you to approve Funnel in a web page. You then get an address like `https://your-node.your-tailnet.ts.net`. That address is your node's live receipt, and its feed is at `/receipts.json`.
3. **Join the constellation.** Tell another node your address so they can add it to their `feed_peers`, and add theirs to yours. Anyone can also add a node from the page with **+ NODE**.

If you'd rather use your own domain, Cloudflare Tunnel does the same job. Point it at `http://127.0.0.1:8529`.

## 3. Print your days (optional)

Any 80 mm ESC/POS thermal printer works. This kit was tested on a Sewoo SLK-TE25 over USB.

1. **Printer.** Load the paper with the coated side facing the head.
2. **Windows printer queue.** Name the printer **ValidatorReceipt** in Windows.
   - If it's already listed, rename it.
   - If not, add it manually on port **USB001** with the **Generic / Text Only** driver.
3. **Test.** `.\.venv\Scripts\python receipt.py --test` prints a test strip, then `--print` prints the days that are ready.
4. **Automatic printing.** `powershell -ExecutionPolicy Bypass -File .\install-task.ps1`

   It prints each day once, after your key has signed and the certificate has formed.

## Lights (optional)

A Tapo light strip can answer the network: red when your node makes a block, mustard when it signs, magenta when a Memes card sells. See `LIGHTS.md`.

## 4. The page on Ethereum

`page.html` is one self-contained file, about 105 KB. It holds its own fonts, the world outline, and a snapshot of the network to show when no node can be reached.

Because it's one file, it can be stored on Ethereum, so the page outlives any website. Every node then serves the same code, and anyone can check it against the on-chain copy.

The plan:
- Store `page.html` in a contract using chunked storage. It needs about four transactions, because contracts are limited to 24 KB each.
- Or mint a token whose `animation_url` is the on-chain page.
- Drop the baked-in snapshot to save about a quarter of the size. The live data comes from nodes anyway.
- Test it in the viewer you plan to use. Some marketplaces sandbox pages in a way that blocks fetching from nodes.

Nothing is deployed yet. The size estimate is roughly 20 million gas. Check the gas price on the day before you budget.

When the 6529 chain opens to transactions, the same page can move there.

## Commands

    python feed.py --serve                 # live page + feed on 127.0.0.1:8529
    python feed.py --build feed.json       # write the feed once
    python feed.py --from-dir DIR out.json # build from exported validator files
    python receipt.py --find               # the last 7 days, and which are ready to print
    python receipt.py --print              # print new signed days

## Troubleshooting

- **The page says SNAPSHOT:** no node answered from that browser. Check that the feed is running (http://127.0.0.1:8529/health) and that `tailscale funnel status` shows 8529.
- **A node shows OFFLINE:** it's switched off or its Funnel is down. The page keeps its last receipt.
- **"validator command not found":** set `"validator_exe"` in config.json to the full path of the validator program.
- **Faint print:** raise the print density, clean the head, and use long-life paper.

## Files

- `feed.py`: the node feed and live page server (read only).
- `page.html`: the live 6529 Receipts page.
- `receipt.py`: the printed roll.
- `config.json`: your settings.
- `install-serve.ps1`, `install-task.ps1`, `setup.ps1`: Windows background tasks and setup.
- `lights.py`, `install-lights.ps1`, `requirements-lights.txt`, `LIGHTS.md`: the optional light controller.
- `fonts/`: Libre Franklin and IBM Plex Mono (SIL Open Font License).
- `assets/`: land outlines from Natural Earth (public domain).

## Licence

MIT. See `LICENSE`. Fonts are under the SIL Open Font License, and the land outlines are public domain from Natural Earth.
