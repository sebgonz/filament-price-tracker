#!/usr/bin/env python3
"""Fetch current filament prices and write site/data/prices.json.

Two source types are supported (see sources.json):
  shopify  - any Shopify store product page; reads <product-url>.json
  jsonld   - any page that embeds schema.org Product data (most retailers)

Failures never wipe data: a source that can't be fetched keeps its last
known price and is marked stale. Every successful run also appends to
site/data/history.csv so you can chart prices over time.
"""
import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "sources.json"
MANUAL = ROOT / "manual_prices.json"
OUT = ROOT / "site" / "data" / "prices.json"
HISTORY = ROOT / "site" / "data" / "history.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux aarch64) filament-price-tracker/1.0 (personal use)",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 20


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------- Shopify ----------
def _shopify_variants(base, session):
    """Return variants with prices in dollars, trying .json then .js."""
    r = session.get(base + ".json", timeout=TIMEOUT)
    if r.ok:
        try:
            return [{"title": v.get("title", ""), "price": float(v["price"]), "available": v.get("available", True)}
                    for v in r.json()["product"]["variants"]]
        except (ValueError, KeyError):
            pass
    r2 = session.get(base + ".js", timeout=TIMEOUT)  # some stores disable .json but keep .js
    if r2.ok:
        try:
            return [{"title": v.get("title", ""), "price": v["price"] / 100, "available": v.get("available", True)}
                    for v in r2.json()["variants"]]
        except (ValueError, KeyError, TypeError):
            pass
    raise requests.HTTPError(f"{r.status_code} for {base}.json and {r2.status_code} for .js")


def fetch_shopify(src, session):
    base = src["url"].split("?")[0].rstrip("/")
    base = re.sub(r"\.(json|js)$", "", base)
    try:
        variants = _shopify_variants(base, session)
    except requests.HTTPError as e:
        if src.get("variant_filter"):
            raise
        try:  # not Shopify after all? read the page's schema.org price
            return fetch_jsonld(src, session)
        except Exception as e2:
            raise ValueError(f"{e}; page fallback: {e2}") from None
    pattern = re.compile(src["variant_filter"], re.I) if src.get("variant_filter") else None
    matched = [v for v in variants if not pattern or pattern.search(v["title"])]
    if not matched:
        parts = [v["title"].split(" / ") for v in variants]
        cols = [sorted({p[i] for p in parts if len(p) > i}) for i in range(max(map(len, parts)))]
        sample = "; ".join(f"option {i + 1}: " + ", ".join(c[:12]) for i, c in reversed(list(enumerate(cols))))
        raise ValueError(f"no variants matched variant_filter. {sample}"[:950])
    in_stock = [v for v in matched if v["available"]]
    best = min(in_stock or matched, key=lambda v: v["price"])
    return {
        "price": best["price"],
        "variant": best["title"],
        "in_stock": bool(in_stock),
        "currency": src.get("currency", "USD"),
    }


# ---------- JSON-LD (schema.org Product) ----------
LD_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _is_product(n):
    t = n.get("@type")
    return t == "Product" or (isinstance(t, list) and "Product" in t)


def fetch_jsonld(src, session):
    r = session.get(src["url"], timeout=TIMEOUT)
    r.raise_for_status()
    prices = []
    for block in LD_RE.findall(r.text):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            if not _is_product(node):
                continue
            offers = node.get("offers") or []
            offers = offers if isinstance(offers, list) else [offers]
            for o in offers:
                p = o.get("lowPrice") or o.get("price")
                if p is None:
                    continue
                try:
                    price = float(str(p).replace(",", ""))
                except ValueError:
                    continue
                avail = str(o.get("availability", "InStock"))
                prices.append((price, "InStock" in avail or "LimitedAvailability" in avail, o.get("priceCurrency", "USD")))
    if not prices:
        raise ValueError("no schema.org Product price found on page")
    stocked = [p for p in prices if p[1]] or prices
    price, ok, cur = min(stocked, key=lambda p: p[0])
    return {"price": price, "variant": "", "in_stock": ok, "currency": cur}


FETCHERS = {"shopify": fetch_shopify, "jsonld": fetch_jsonld}


def manual_items():
    """Prices added by hand (e.g. Amazon deals) that haven't expired yet."""
    if not MANUAL.exists():
        return []
    today = datetime.now(timezone.utc).date().isoformat()
    out = []
    for m in json.loads(MANUAL.read_text()):
        if m.get("expires", "9999") < today:
            continue
        out.append({
            "id": m["id"], "brand": m["brand"], "name": m["name"], "material": m["material"],
            "kg": m["kg"], "retailer": m.get("retailer", ""), "url": m.get("url", ""),
            "price": round(m["price"] + m.get("shipping", 0), 2), "variant": "", "in_stock": True,
            "currency": "USD", "checked": m["added"], "last_ok": m["added"], "stale": False,
            "error": None, "manual": True, "expires": m.get("expires"),
        })
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="fetch just this source id (for testing)")
    ap.add_argument("--dry-run", action="store_true", help="print results, write nothing")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests (be polite)")
    args = ap.parse_args()

    sources = json.loads(SOURCES.read_text())
    if args.only:
        sources = [s for s in sources if s["id"] == args.only]
        if not sources:
            sys.exit(f"no source with id {args.only!r}")

    old = {}
    if OUT.exists():
        try:
            old = {i["id"]: i for i in json.loads(OUT.read_text()).get("items", [])}
        except (json.JSONDecodeError, KeyError):
            pass

    session = requests.Session()
    session.headers.update(HEADERS)
    stamp = now_iso()
    items, history_rows, failures = [], [], 0

    for n, src in enumerate(sources):
        if n:
            time.sleep(args.delay)
        base = {k: src[k] for k in ("id", "brand", "name", "material", "kg", "retailer", "url")}
        prev = old.get(src["id"], {})
        try:
            res = FETCHERS[src["type"]](src, session)
            item = {**base, **res, "checked": stamp, "last_ok": stamp, "stale": False, "error": None}
            # remember the previous different price so the page can show a change
            if prev.get("price") is not None and abs(prev["price"] - res["price"]) > 0.005:
                item["prev_price"], item["changed"] = prev["price"], stamp
            else:
                item["prev_price"], item["changed"] = prev.get("prev_price"), prev.get("changed")
            history_rows.append([stamp, src["id"], res["price"], src["kg"], int(res["in_stock"])])
            print(f"  ok   {src['id']:<22} ${res['price']:>7.2f}  {src['brand']} {src['name']}")
        except Exception as e:  # keep going; one bad source shouldn't stop the run
            failures += 1
            msg = f"{type(e).__name__}: {e}"[:1000]
            item = {**base, **{k: prev.get(k) for k in ("price", "variant", "in_stock", "currency", "last_ok", "prev_price", "changed")},
                    "checked": stamp, "stale": True, "error": msg}
            print(f"  FAIL {src['id']:<22} {msg}", file=sys.stderr)
        items.append(item)

    print(f"{len(sources) - failures}/{len(sources)} sources fetched")
    items = [i for i in items if not i.get("manual")] + manual_items()
    if args.dry_run:
        return
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if args.only:  # merge a single-source test run into the existing file
        merged = {**old, **{i["id"]: i for i in items}}
        items = list(merged.values())
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps({"updated": stamp, "items": items}, indent=1))
    tmp.replace(OUT)  # atomic, so the page never reads a half-written file
    new_file = not HISTORY.exists()
    with HISTORY.open("a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["time", "id", "price", "kg", "in_stock"])
        w.writerows(history_rows)
    # exit non-zero only if everything failed, so cron/Actions flag real outages
    sys.exit(1 if sources and failures == len(sources) else 0)


if __name__ == "__main__":
    main()
