# Filament price tracker

A self-hosted page that ranks 3D printer filament by **price per kg**, with prices fetched live from retailers on a schedule.

```
sources.json            ← the products to track (edit this)
scraper/fetch_prices.py ← fetches prices, writes site/data/prices.json + history.csv
site/index.html         ← the page; reads data/prices.json, refreshes every 10 min
deploy/                 ← systemd units for a Raspberry Pi
.github/workflows/      ← GitHub Actions: scrape every 6 h, publish to GitHub Pages
```

The only dependency is `requests`. Python 3.9+.

## Try it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python scraper/fetch_prices.py            # fetch everything
python -m http.server 8080 -d site        # open http://localhost:8080
```

Open the page over HTTP, not as a `file://` path. Browsers block `fetch()` of local files.

## Option A: Raspberry Pi (or any Linux box)

```bash
cd ~ && git clone https://github.com/<you>/filament-price-tracker.git
cd filament-price-tracker
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scraper/fetch_prices.py   # first run

sudo cp deploy/*.service deploy/*.timer /etc/systemd/system/
# if your user isn't "pi" or the folder lives elsewhere, edit User= and the paths first
sudo systemctl daemon-reload
sudo systemctl enable --now filament-scraper.timer filament-web.service
```

The page is at `http://<pi-address>:8080`. Useful commands:

```bash
systemctl list-timers filament-scraper.timer     # next run
sudo systemctl start filament-scraper.service    # run now
journalctl -u filament-scraper -n 50             # see which sources failed
```

If you'd rather use cron than systemd: `17 */6 * * * cd ~/filament-price-tracker && .venv/bin/python scraper/fetch_prices.py`

A home IP address tends to get blocked by store bot protection less often than cloud servers do. That makes the Pi the more reliable option.

## Option B: GitHub only (no hardware)

1. Push this folder to a new GitHub repo.
2. Go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**.
3. Go to **Actions → Update prices and publish → Run workflow**.

After that it runs every 6 hours. Each run commits the new `prices.json`/`history.csv`, so the git history doubles as a price log. The site is served at `https://<you>.github.io/filament-price-tracker/`. To change how often it runs, edit the `cron` line in the workflow. GitHub may delay scheduled runs, and it pauses them after 60 days with no repo activity.

## Adding products

Add an entry to `sources.json`:

```json
{"id": "sunlu-pla-plus-1kg", "brand": "Sunlu", "name": "PLA+ 1 kg", "material": "PLA+",
 "kg": 1, "retailer": "Sunlu", "type": "shopify",
 "url": "https://store.sunlu.com/products/<product-handle>"}
```

| field | meaning |
|---|---|
| `id` | unique, stable name (used for history) |
| `kg` | total filament in the listing (10 for a 10 × 1 kg bundle) |
| `type` | `shopify` or `jsonld` (see below) |
| `variant_filter` | optional regex; only Shopify variants whose title matches are considered, e.g. `"RFID"` or `"Black"` |

Test one source before you commit to it: `python scraper/fetch_prices.py --only sunlu-pla-plus-1kg --dry-run`

**`shopify`**: works for any store built on Shopify. Many filament makers and resellers use it, including Elegoo, Sunlu, Polymaker, Printed Solid and Overture. You can check a store by adding `.json` to the end of a product URL. If it returns product data, it's Shopify. The scraper picks the cheapest variant that's in stock.

**`jsonld`**: works for most other retailers. It reads the schema.org `Product` price that stores embed in the page for search engines.

**Not supported: Amazon.** Amazon blocks scrapers and its terms forbid scraping. Use the Amazon Product Advertising API or a price-history service such as Keepa if you need Amazon prices.

## How failures are handled

- A source that fails keeps its last good price. It's shown as *stale* on the page, with the time of its last successful check.
- When a price changes, the page shows the old price (↓ / ↑).
- The script exits with an error only when *every* source fails. That way a single broken product doesn't flood you with alerts, but a real outage still shows up as failed in Actions or journalctl.
- Requests are spaced 2 s apart (`--delay`). Keep the schedule modest, and check a store's terms if you plan to track a lot of its products.

## Adding a deal by hand (Amazon and others)

Amazon can't be tracked automatically for free, so deals from it (or any other site) are added by hand. You can do this from your phone:

1. Go to the repo's **Issues → New issue → Add a price**.
2. Paste the link and enter the brand, product, price and total weight, then submit.
3. A workflow saves the price to `manual_prices.json`, replies with the $/kg, closes the issue and republishes the page.

Each entry drops off the page after the number of days you chose (14 by default), so old deals don't linger. To change an entry, edit its issue and close and reopen it. To remove one early, delete it from `manual_prices.json`. Only the repo owner and collaborators can add prices this way; issues from anyone else are ignored.

Free price-drop email alerts from camelcamelcamel or a free Keepa account pair well with this: they watch Amazon, and you add the deals worth sharing.

The "Spotted a better price?" form on the page itself saves entries in your browser only.

## Disclaimer

I used Claude to build this for myself. You're free to use it, but know that it might contain errors or inconsistencies.
