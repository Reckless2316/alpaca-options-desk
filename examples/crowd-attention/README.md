# Crowd attention

This opt-in screen reads one local file for the selected underlying. It does not query a provider or change the ticket, risk rules, gates or orders. The collector runs separately. Only local author imports count distinct accounts. AssetFeed charts measure mentions. A mood of 0 is the bearish end of the scale and 100 is the bullish end. A missing mood stays unavailable.

## Try the offline example

Run from the repository root. Use the same `ALPACA_DESK_HOME` for the CLI and the desk. The default is `~/.alpaca-desk`. Use a temporary home for a demo if SPY already has real data.

```bash
python scripts/attention.py --install
python scripts/attention.py --demo SPY
```

1. In Options Desk, select **Plugins → Reload** and **Enable scanner**. Installation only copies a manifest to `scanners/crowd-attention/`. Installation alone leaves the scanner off on a fresh home.
2. Select **Trade**, enter **SPY**, press Enter and select **Scan selected ticker**. The example shows **DEMO**, 30 distinct authors, a median of 10, a 3× spike and a mood of 72. The sample is synthetic and dated relative to the current UTC day.
3. Select **Plugins → Disable scanner** to remove the panel and turn off its route. To uninstall, disable first, remove the installed manifest and reload. Delete only the snapshots you no longer need from the desk home's `attention/` folder.

## Import distinct authors

Run `python scripts/attention.py --authors /path/to/days.json AAPL`. Supply a JSON array of six complete UTC days, oldest first, ending yesterday. Each row has this form with its actual date.

```json
{"date":"2026-12-28","symbol":"AAPL","complete":true,"authors":["network:1","network:1","network:2"],"mood":62}
```

Use stable, pseudonymous, platform-qualified IDs. The example counts two. The importer strips surrounding whitespace and deduplicates case-sensitive IDs per day. It stores counts and optional mood only. Keep your input outside the repository. The tool cannot verify the source's coverage or link a person's accounts across networks.

## Collect AssetFeed mentions

In a separate terminal, use a secret manager to supply `ASSETFEED_API_KEY` to the collector alone. Keep this key out of desk settings and the desk's environment. Use a stock ticker supported by the provider.

```bash
python scripts/attention.py --assetfeed AAPL
```

The first collection can consume provider credits. One attempt makes at most two seven-day HTTPS chart requests, one for mentions and one for the sentiment index. No automatic retries, redirects, watchlist sync or background polling. A successful AssetFeed snapshot is reused for the same UTC day. New attempts are limited to one per minute per desk home. A crash can leave an `attention/.collecting` lock. Remove that empty directory only after checking the collector has stopped.

A successful collection or import replaces the last snapshot for that ticker. Failed updates preserve the last file. A stale file cannot produce a result. Check the source label and date on every result. Repeat after each new UTC day. If the API rejects the stock, returns the wrong asset, or has incomplete counts, the scanner cannot calculate a fresh reading.

The worker runs in isolated Python with an empty inherited environment, a key supplied on stdin, a fixed HTTPS host, a 4-second socket timeout, a 12-second process limit and a 64 KiB limit per chart. This reduces credential exposure. It is not an OS sandbox. For separate trust domains use a collector account without access to broker files and transfer validated snapshots only.

## Scoring and interface

- Yesterday must have at least 20 observations and at least twice the median of the previous five calendar days. This is an engineering default without performance validation. Zero median produces **No baseline**. Current-day values are ignored.
- `POST /api/scanners/crowd-attention/run` accepts only `{"symbol":"AAPL"}`. Use an uppercase ticker with one to five letters and an optional class suffix such as `.B`. The route returns 404 if disabled, 422 for invalid input, and 503 for unavailable or invalid snapshots. Valid output includes source, metric, symbol, UTC date, count, baseline, ratio, spike and mood.
- Python under `plugins/` remains trusted application code. Never install unreviewed Python there. The separate `scanners/` path ignores Python. Only built-in readers in `atrade/attention.py` can run via this API. Only an approved panel type renders. Plugin settings are public metadata and must never hold secrets.
- Data sources and provider schema references are [AssetFeed's market data API](https://assetfeed.com/market-data/api), its [stock chart example](https://github.com/assetfeed/mirador-assetfeed/blob/7a37f0901893d3817ac22ee51bbe77b49d63cca2/mirador_assetfeed/plugin.py) and [chart fixtures](https://github.com/assetfeed/circuit-framework/tree/d4c1a48c598f1fd598f75708a3c718a9bf54312c/tests/fixtures/assetfeed). Live authenticated responses remain unverified.

## Offline verification

Start with the normal project dependencies, then run the following. The browser test uses an isolated home and intercepted HTTP requests. No broker key is needed.

```bash
python -m pip install httpx playwright
python -m playwright install chromium
python -m unittest discover -s tests -v
python tests/browser_attention.py
node --check web/app.js
```

Set `CHROMIUM_PATH` if using an installed Chromium binary. The existing broker-connected self-test is separate and is not required for these checks.
