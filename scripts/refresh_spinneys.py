#!/usr/bin/env python3
"""Refresh the Spinneys snapshot (data/latest.json) from the PriceLens partner API.

Runs inside the refresh-spinneys GitHub Action.

Rules this script keeps:
  * merge by product id: an item already in the snapshot is never dropped;
  * a run that harvests nothing says so in the log and in the job summary;
  * a run where every search failed exits non-zero, so a broken run is red
    instead of green;
  * the wall clock stays inside RUN_BUDGET_SECONDS, so the commit step always
    gets to run even when the API answers slowly.
"""

import datetime
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://pricelens.store/api/v1/partner"
DATA = "data/latest.json"
KEY = os.environ.get("PRICELENS_KEY", "").strip()
BUDGET_SECONDS = int(os.environ.get("RUN_BUDGET_SECONDS", "780"))
REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT_SECONDS", "45"))

# Brand names are the productive queries: a supermarket carries brands, so a
# brand search surfaces products that Spinneys also lists.
TERMS = [
    "Juhayna", "Domty", "Edita", "Chipsy", "Persil", "Ariel", "Fine", "Coca-Cola",
    "Pepsi", "Lipton", "Nestle", "Cadbury", "Galaxy", "Americana", "Farm Frites",
    "Dreem", "Savola", "Crystal", "Safi", "Atyab", "El Malika", "Kandil", "Puck",
    "Kraft", "Nido", "Cerelac", "Pampers", "Johnson", "Sunny", "Vitrac",
    "Biscomisr", "Molto", "Tiger", "Doritos", "Lays", "Twinkies", "Heinz",
    "Kelloggs", "Al Doha", "Rasheed",
    "لبن", "جبنة", "زبادي", "بيض", "أرز", "مكرونة", "دقيق", "سكر", "زيت",
    "سمنة", "عسل", "شاي", "قهوة", "مياه", "عصير", "صابون", "منظف", "مسحوق",
    "مناديل", "فراخ", "لحمة", "تونة", "سمك", "بطاطس", "بسكويت", "شوكولاتة",
    "صلصة", "توابل", "شامبو", "معجون", "حفاضات", "مربي",
]

BATCH = 8
PER_TERM = 10
USER_AGENT = "pricelens-spinneys-demo/2.0 (+https://github.com/nujumsafar/pricelens-spinneys-demo)"

deadline = time.monotonic() + BUDGET_SECONDS
quota = {"remaining": None, "limit": None}


def say(message):
    print(message, flush=True)


def summary(line):
    """Print to the log and add the line to the run's job summary."""
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        pass


def annotate(kind, message):
    """Emit a GitHub annotation so a problem shows up on the run page."""
    print("::%s::%s" % (kind, message.replace("\n", " ")), flush=True)


def get(path, tries=2, timeout=REQUEST_TIMEOUT):
    """GET one PriceLens endpoint, raising RuntimeError with the API's own message."""
    last = "no attempt was made"
    for attempt in range(tries):
        try:
            request = urllib.request.Request(
                BASE + path,
                headers={
                    "Authorization": "Bearer " + KEY,
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                for header, key in (
                    ("x-ratelimit-remaining", "remaining"),
                    ("x-ratelimit-limit", "limit"),
                ):
                    value = response.headers.get(header)
                    if value is not None:
                        quota[key] = value
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            body = ""
            try:
                body = error.read().decode("utf-8", "replace").strip()[:300]
            except Exception:
                pass
            last = "HTTP %s %s" % (error.code, body or error.reason)
            if error.code in (400, 401, 403, 404):
                break
        except Exception as error:
            last = "%s: %s" % (type(error).__name__, error)
        if attempt + 1 < tries and time.monotonic() < deadline:
            time.sleep(2 + 2 * attempt + random.uniform(0, 1))
    raise RuntimeError(last)


def load_items():
    """Read the current snapshot.

    Never fall back to an empty snapshot when the file exists: a run that
    started from nothing would write a snapshot holding only its own batch and
    quietly drop every product collected so far.
    """
    if not os.path.exists(DATA):
        return {}
    try:
        with open(DATA, encoding="utf-8") as handle:
            snapshot = json.load(handle)
        items = {item["id"]: item for item in snapshot.get("items") or []}
    except Exception as error:
        sys.exit(
            "refusing to run: %s exists but cannot be read as a snapshot (%s); "
            "fix the file instead of overwriting it" % (DATA, error)
        )
    if not items:
        sys.exit("refusing to run: %s exists but lists no items; fix the file instead of overwriting it" % DATA)
    return items


def pick_batch():
    slot = int(os.environ.get("GITHUB_RUN_NUMBER", "0") or 0)
    if slot <= 0:
        slot = datetime.datetime.now(datetime.timezone.utc).hour // 3 + 1
    start = (slot * BATCH) % len(TERMS)
    return [TERMS[(start + i) % len(TERMS)] for i in range(BATCH)]


def main():
    if not KEY:
        sys.exit("PRICELENS_KEY secret is missing")

    items = load_items()
    before = len(items)
    batch = pick_batch()
    say("batch: %s" % batch)
    say("existing items: %d" % before)

    ok_terms, failed_terms, not_attempted = [], [], []
    results_seen = 0
    market_failed = 0

    for index, term in enumerate(batch):
        if time.monotonic() >= deadline:
            not_attempted = batch[index:]
            say("time budget reached before '%s'; stopping early" % term)
            break

        try:
            payload = get("/search?q=" + urllib.parse.quote(term)).get("data") or {}
        except Exception as error:
            failed_terms.append(term)
            say("search failed: %s -> %s" % (term, error))
            continue

        ok_terms.append(term)
        results = (payload.get("results") or [])[:PER_TERM]
        results_seen += len(results)
        new_here = 0

        for product in results:
            pid = product.get("id")
            if not pid or pid in items:
                continue
            if time.monotonic() >= deadline:
                say("time budget reached inside '%s'; keeping what we have" % term)
                break
            try:
                market = get("/products/%s/market?days=90" % pid)
            except Exception as error:
                market_failed += 1
                say("market failed: %s -> %s" % (pid, error))
                continue

            offer = None
            for competitor in (market.get("data") or {}).get("competitors") or []:
                if str(competitor.get("retailer_slug", "")).lower() == "spinneys":
                    offer = competitor
                    break
            if not offer:
                continue

            items[pid] = {
                "id": pid,
                "title": product.get("title") or "",
                "title_ar": product.get("title_ar") or "",
                "brand": product.get("brand") or "",
                "image_url": product.get("image_url") or "",
                "price": offer.get("price"),
                "advertised_price": offer.get("advertised_price"),
                "in_stock": offer.get("in_stock"),
                "stock_qty": offer.get("stock_qty"),
                "last_seen": offer.get("last_seen"),
                "link": offer.get("link"),
            }
            new_here += 1

        say("term '%s': %d results, %d new" % (term, len(results), new_here))
        time.sleep(1)

    added = len(items) - before
    elapsed = int(time.monotonic() - (deadline - BUDGET_SECONDS))

    say("")
    say(
        "run report: %d searches ok, %d failed, %d not attempted; "
        "%d search results seen; %d market lookups failed; %ds elapsed"
        % (len(ok_terms), len(failed_terms), len(not_attempted), results_seen, market_failed, elapsed)
    )
    say("items before %d -> after %d (added %d)" % (before, len(items), added))
    if quota["remaining"] is not None:
        say(
            "PriceLens quota remaining after this run: %s of %s"
            % (quota["remaining"], quota["limit"] or "?")
        )
    else:
        say("PriceLens did not report a quota header on these responses")

    if not ok_terms:
        summary(
            "**Refresh FAILED: 0 of %d searches succeeded.** Nothing was harvested; "
            "the snapshot still has %d items." % (len(batch), before)
        )
        annotate("error", "all %d PriceLens searches failed; snapshot unchanged" % len(batch))
        sys.exit(1)

    if results_seen == 0:
        summary(
            "**Refresh FAILED: the API answered but every search returned 0 results.** "
            "The response shape may have changed; the snapshot still has %d items." % before
        )
        annotate("error", "searches succeeded but returned no results at all")
        sys.exit(1)

    if failed_terms:
        annotate("warning", "search failed for: %s" % ", ".join(failed_terms))
    if not_attempted:
        annotate("warning", "not attempted (time budget): %s" % ", ".join(not_attempted))

    if added == 0:
        summary(
            "**Refresh ran but added nothing.** %d searches ok, %d failed; "
            "the snapshot is unchanged at %d items." % (len(ok_terms), len(failed_terms), before)
        )
        say("nothing new - leaving the snapshot untouched")
        return

    snapshot = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "store": "Spinneys",
        "terms": sorted(set(ok_terms)),
        "items": sorted(items.values(), key=lambda item: (item["title_ar"] or item["title"])),
    }
    os.makedirs("data", exist_ok=True)
    with open(DATA, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, indent=1)

    summary(
        "**Refresh OK: added %d items (%d -> %d).** %d searches ok, %d failed."
        % (added, before, len(items), len(ok_terms), len(failed_terms))
    )


if __name__ == "__main__":
    main()
