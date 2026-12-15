#!/usr/bin/env python3
"""Add a hand-entered price (e.g. an Amazon deal) from a GitHub issue form.

Reads the issue body from the ISSUE_BODY environment variable and the issue
number from ISSUE_NUMBER, validates it, and appends it to manual_prices.json.
Writes a short message to the file named by RESULT_FILE for the issue comment.
Exits 1 with an explanation if the entry is invalid.
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
MANUAL = ROOT / "manual_prices.json"
MATERIALS = {"PLA", "PLA+", "PETG", "ABS", "ASA", "TPU", "Other"}

# issue-form label -> key
LABELS = {
    "link": "url", "brand": "brand", "product": "name", "material": "material",
    "price (usd)": "price", "shipping (usd)": "shipping", "total weight (kg)": "kg",
    "show it for (days)": "days",
}


def parse(body):
    fields = {}
    for block in re.split(r"^###\s+", body or "", flags=re.M)[1:]:
        label, _, value = block.partition("\n")
        key = LABELS.get(label.strip().lower())
        value = value.strip().split("\n\n")[0].strip()  # ignore anything after the first paragraph
        if key and value and value != "_No response_":
            fields[key] = value
    return fields


def number(fields, key, default=None, lo=0.0, hi=1e6):
    raw = fields.get(key)
    if raw is None:
        if default is None:
            raise ValueError(f"'{key}' is required")
        return default
    try:
        n = float(raw.replace("$", "").replace(",", "").strip())
    except ValueError:
        raise ValueError(f"'{raw}' isn't a number (field: {key})")
    if not lo <= n <= hi:
        raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
    return n


def retailer_for(url):
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if re.match(r"(smile\.)?amazon\.|amzn\.", host):
        return "Amazon"
    return host


def main():
    result_file = Path(os.environ.get("RESULT_FILE", "/dev/stdout"))
    try:
        f = parse(os.environ.get("ISSUE_BODY", ""))
        url = f.get("url", "")
        if not re.match(r"^https?://\S+$", url):
            raise ValueError("the link must start with http:// or https://")
        for k in ("brand", "name"):
            if not f.get(k):
                raise ValueError(f"'{k}' is required")
        material = f.get("material", "PLA")
        if material not in MATERIALS:
            raise ValueError(f"material must be one of {', '.join(sorted(MATERIALS))}")
        price = number(f, "price", lo=0.5, hi=5000)
        shipping = number(f, "shipping", 0.0, hi=500)
        kg = number(f, "kg", 1.0, lo=0.1, hi=100)
        days = int(number(f, "days", 14, lo=1, hi=90))
    except ValueError as e:
        result_file.write_text(f"Couldn't add this price: {e}. Edit the issue to fix it, then close and reopen it.")
        sys.exit(1)

    now = datetime.now(timezone.utc)
    entry = {
        "id": f"manual-{os.environ.get('ISSUE_NUMBER', int(now.timestamp()))}",
        "brand": f["brand"][:60], "name": f["name"][:100], "material": material,
        "price": round(price, 2), "shipping": round(shipping, 2), "kg": kg,
        "retailer": retailer_for(url), "url": url[:500],
        "added": now.replace(microsecond=0).isoformat(),
        "expires": (now + timedelta(days=days)).date().isoformat(),
    }
    entries = json.loads(MANUAL.read_text()) if MANUAL.exists() else []
    entries = [e for e in entries if e["id"] != entry["id"]]  # reopening an issue updates it
    entries.append(entry)
    MANUAL.write_text(json.dumps(entries, indent=1) + "\n")
    per_kg = (price + shipping) / kg
    result_file.write_text(
        f"Added **{entry['brand']} {entry['name']}** ({material}) from {entry['retailer']}: "
        f"${price + shipping:.2f} for {kg:g} kg = **${per_kg:.2f}/kg**. "
        f"It shows on the page until {entry['expires']}. The page is updating now."
    )


if __name__ == "__main__":
    main()
