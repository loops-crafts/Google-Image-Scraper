# -*- coding: utf-8 -*-
"""
Google Maps scraper: the photos of one business and of its competitors.

GoogleImageScraper.py in this repo searches Google Images by keyword. This file is its sibling for Google Maps
(Google Business Profiles). It drives a real Chromium with Playwright, no paid API:

1. Opens the business's Google Maps link and reads its name, category and address.
2. Opens the business's photo gallery and collects the photo addresses.
3. For each country, searches Google Maps for "<topic or category> in <country>" and goes down the list. A listed
   business is kept as a competitor only when
     - it is the same kind of business: its Google category is the same as the business's, or its category or name
       contains a word of the topic (so a search for drainage does not bring in plumbers), and
     - it has at least --min-photos photos.
   The wanted number of competitors is shared evenly over the countries.

Nothing is downloaded here. The result is one JSON file with photo addresses (without their size suffix; add
"=w1200" to fetch one 1200 px wide):
    {"own": place, "competitors": [place, ...], "notes": ["GB: 12 of 15 competitors found. 80 listed: ..."]}
    place = {"name", "category", "address", "country", "url", "place_id", "photos": [address, ...]}

Usage:
    pip install playwright && playwright install chromium
    python GoogleMapsScraper.py --link https://maps.app.goo.gl/... --countries "GB=United Kingdom;IE=Ireland" \
        --quantity 30 --per 40 --min-photos 30 --topic drainage --out result.json

Fetching more later: --skip FILE names businesses already read (a JSON list of their Google Maps addresses, as
given in "url" above). They are passed over, so every run brings new competitors. With --competitors-only the
business's own photos are not collected again.

Progress is printed as "STAGE: ..." lines, a failure as one "ERROR: ..." line with exit code 1.
Set CHROME_PATH to use a Chromium that Playwright did not install itself. --headed shows the browser.

Google changes its pages often. Everything that depends on the page is in the SELECTORS block below.
"""
import argparse
import json
import math
import os
import random
import re
import sys
import urllib.parse

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

# ---- SELECTORS: the only parts tied to how Google Maps is built today
NAME = "h1"                                             # business name on a place page
CATEGORY = 'button[jsaction*="category"]'               # the category under the name
ADDRESS = 'button[data-item-id="address"]'              # the address row
PHOTO_BUTTON = ['button[aria-label^="Photo of"]', 'button[jsaction*="heroHeaderImage"]', 'button[aria-label*="photos" i]']
GALLERY_TILE = "[data-photo-index]"                     # one photo in the open gallery
RESULT_LINK = 'a[href*="/maps/place/"]'                 # one business in a search result list
RESULT_LIST = 'div[role="feed"]'                        # the scrolling result list
CONSENT_BUTTON = ['button[aria-label^="Accept all"]', 'button[aria-label^="Reject all"]',
                  'form[action*="consent.google"] button', 'button:has-text("Accept all")']
# Photo addresses anywhere in an element: profile photos live under /p/ or /gps-cs-s/ on lhN.googleusercontent.com.
# /a/ and /a-/ are reviewers' profile pictures, so they are left out.
PHOTO = re.compile(r"https://lh\d\.googleusercontent\.com/(?!a/|a-/)[A-Za-z0-9_\-/]+")
COLLECT = """(sel) => {
  const out = [];
  for (const root of document.querySelectorAll(sel)) for (const el of [root, ...root.querySelectorAll('*')]) {
    const bg = el.style && el.style.backgroundImage; if (bg) out.push(bg);
    if (el.tagName === 'IMG') out.push(el.currentSrc || el.src || '');
  }
  return out;
}"""


# Words that say nothing about the trade, left out when matching a competitor to the topic or category.
PLAIN = {"service", "services", "company", "contractor", "contractors", "shop", "store", "agency", "supplier", "specialist",
         "specialists", "consultant", "local", "business", "with", "from", "near", "best", "limited"}
MAX_LISTED = 120  # Google Maps lists about this many businesses for one search


def stems(text):
    """The telling words of a topic or category, cut to 5 letters so drain, drains and drainage all match."""
    return list(dict.fromkeys(w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in PLAIN))


def same_trade(place, own_category, wanted):
    """True when a listed business is the same kind of business as the one we started from."""
    category = place["category"].strip().lower()
    if not wanted:
        return category == own_category.strip().lower()
    words = re.findall(r"[a-z]{4,}", f"{category} {place['name'].lower()}")
    return any(w.startswith(st) for w in words for st in wanted)


class Blocked(Exception):
    pass


def stage(text):
    print("STAGE: " + text, flush=True)


def pause(page, low=700, high=1500):
    page.wait_for_timeout(random.randint(low, high))


def photo_addresses(texts):
    out = []
    for t in texts:
        for m in PHOTO.findall(t or ""):
            if m not in out:
                out.append(m)
    return out


def first(page, selectors, timeout=0):
    """The first of these selectors that is on the page, or None."""
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if timeout:
                loc.wait_for(state="visible", timeout=timeout)
            if loc.count() and loc.is_visible():
                return loc
        except PlaywrightTimeout:
            continue
    return None


def goto(page, url):
    """Open a Google page, stepping past the cookie consent page, and stop if Google asks for a captcha."""
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if "consent." in urllib.parse.urlsplit(page.url).netloc:
        button = first(page, CONSENT_BUTTON, timeout=8000)
        if button:
            button.click()
            page.wait_for_load_state("domcontentloaded", timeout=30000)
    if "/sorry/" in page.url or page.locator("text=unusual traffic").count():
        raise Blocked("Google is asking for a captcha from this server (too many requests). Try again later.")


def text_of(page, selector):
    loc = page.locator(selector)
    for i in range(min(loc.count(), 4)):
        try:
            t = (loc.nth(i).inner_text(timeout=2000) or "").strip()
        except Exception:
            t = ""
        if t:
            return t
    return ""


def place_id(url):
    m = re.search(r"!1s(0x[0-9a-f]+:0x[0-9a-f]+)", url) or re.search(r"[?&]cid=(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/maps/place/([^/]+)/", url)
    return urllib.parse.unquote(m.group(1)) if m else url


def gallery_photos(page, per):
    """Open the place's photo gallery and scroll it until `per` photos are loaded or no more come."""
    button = first(page, PHOTO_BUTTON, timeout=6000)
    if not button:
        return []
    hero = photo_addresses(page.evaluate(COLLECT, PHOTO_BUTTON[0]))
    try:
        button.click()
        page.locator(GALLERY_TILE).first.wait_for(state="attached", timeout=8000)
    except Exception:
        return hero[:1]  # no gallery opened: keep the cover photo only
    photos, still = [], 0
    while len(photos) < per and still < 4:
        before = len(photos)
        for p in photo_addresses(page.evaluate(COLLECT, GALLERY_TILE)):
            if p not in photos:
                photos.append(p)
        still = still + 1 if len(photos) == before else 0
        try:
            page.locator(GALLERY_TILE).last.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        page.mouse.wheel(0, 2500)
        pause(page, 600, 1100)
    return (photos or hero[:1])[:per]


def open_place(page, url):
    """One business's details, without its photos. None when the page is not a business."""
    goto(page, url)
    try:
        page.locator(NAME).first.wait_for(state="visible", timeout=20000)
    except PlaywrightTimeout:
        return None
    pause(page)
    name = text_of(page, NAME) or re.sub(r"\s*-\s*Google Maps$", "", page.title())
    if not name:
        return None
    address = ""
    if page.locator(ADDRESS).count():
        address = (page.locator(ADDRESS).first.get_attribute("aria-label") or text_of(page, ADDRESS)).replace("Address:", "").strip()
    return {"name": name[:120], "category": text_of(page, CATEGORY)[:80], "address": address[:200], "country": "",
            "url": page.url[:500], "place_id": place_id(page.url), "photos": []}


def listed(page, query, country_code, limit=MAX_LISTED):
    """Google Maps links of the businesses listed for one search, in Google's order."""
    goto(page, f"https://www.google.com/maps/search/{urllib.parse.quote(query)}?hl=en&gl={country_code.lower()}")
    try:
        page.wait_for_selector(f"{RESULT_LIST} {RESULT_LINK}, {NAME}", timeout=25000)
    except PlaywrightTimeout:
        return []
    if not page.locator(RESULT_LIST).count():  # one match: Google opened the business itself
        return [page.url] if "/maps/place/" in page.url else []
    links, still = [], 0
    while len(links) < limit and still < 5:
        before = len(links)
        for href in page.eval_on_selector_all(f"{RESULT_LIST} {RESULT_LINK}", "els => els.map(a => a.href)"):
            if href not in links:
                links.append(href)
        still = still + 1 if len(links) == before else 0
        if page.locator("text=You've reached the end of the list").count():
            break
        page.locator(RESULT_LIST).first.hover()
        page.mouse.wheel(0, 4000)
        pause(page, 900, 1600)
    return links[:limit]


def scrape(link, countries, quantity, per, min_photos=0, topic="", headed=False, skip=(), competitors_only=False):
    notes = []
    done = {place_id(u) for u in skip if u}
    per = max(per, min_photos)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, executable_path=os.environ.get("CHROME_PATH") or None)
        ctx = browser.new_context(locale="en-GB", viewport={"width": 1400, "height": 1000})
        # Says "cookies already answered", so most visits skip Google's consent page. goto() handles it when shown.
        ctx.add_cookies([{"name": "SOCS", "value": "CAI", "domain": ".google.com", "path": "/"},
                         {"name": "CONSENT", "value": "YES+", "domain": ".google.com", "path": "/"}])
        page = ctx.new_page()
        try:
            stage("Reading the business on Google Maps")
            own = open_place(page, link)
            if not own:
                raise RuntimeError("Google Maps showed no business at that link. Use Share, Copy link on the business in Google Maps.")
            if not competitors_only:
                own["photos"] = gallery_photos(page, per)
            what = topic.strip() or own["category"]
            if not what:
                raise RuntimeError(f"Could not read the Google category of {own['name']}. Add the business again with a service keyword.")
            wanted = stems(what)
            competitors, seen, seen_links = [], {own["place_id"]} | done, set()
            share = math.ceil(quantity / len(countries))
            for n, (code, name) in enumerate(countries):
                want = min(share, quantity - len(competitors))
                if want <= 0:
                    break
                got, looked, other, few, had = 0, 0, 0, 0, 0
                try:
                    # More searches are only run while the first one has not given enough competitors.
                    for query in (f"{what} in {name}", f"{what} company {name}", f"best {what} {name}", f"{what} services {name}"):
                        if got >= want:
                            break
                        stage(f"Searching Google Maps for \"{query}\" (country {n + 1} of {len(countries)})")
                        for href in listed(page, query, code):
                            if got >= want:
                                break
                            key = href.split("?")[0]
                            if key in seen_links:
                                continue
                            seen_links.add(key)
                            if place_id(href) in done:  # read in an earlier run: not opened again
                                had += 1
                                continue
                            looked += 1
                            stage(f"{name}: {got} of {want} competitors found, checking listed business {looked}")
                            place = open_place(page, href)
                            if not place:
                                continue
                            if place["place_id"] in seen:
                                had += place["place_id"] in done
                                continue
                            seen.add(place["place_id"])
                            if not same_trade(place, own["category"], wanted):
                                other += 1
                                continue
                            place["photos"] = gallery_photos(page, per)
                            if len(place["photos"]) < max(1, min_photos):
                                few += 1
                                continue
                            place["country"] = code
                            competitors.append(place)
                            got += 1
                except Blocked:
                    notes.append(f"{code}: Google stopped answering (captcha) after {got} competitors")
                    break
                except Exception as e:
                    notes.append(f"{code}: stopped after {got} competitors ({type(e).__name__})")
                if got < want:
                    notes.append(f"{code}: {got} of {want} competitors found. {looked} listed businesses checked: "
                                 f"{other} were another kind of business, {few} had fewer than {max(1, min_photos)} photos."
                                 + (f" {had} were already read before." if had else ""))
            return {"own": own, "competitors": competitors, "notes": notes}
        finally:
            browser.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Photos of a Google Maps business and of its competitors")
    ap.add_argument("--link", required=True, help="Google Maps link of the business")
    ap.add_argument("--countries", required=True, help='e.g. "GB=United Kingdom;IE=Ireland"')
    ap.add_argument("--quantity", type=int, default=30, help="how many competitors in total")
    ap.add_argument("--per", type=int, default=40, help="most photos taken from one business")
    ap.add_argument("--min-photos", type=int, default=0, help="skip competitors with fewer photos than this")
    ap.add_argument("--topic", default="", help='what to search for instead of the Google category, e.g. "drainage"')
    ap.add_argument("--skip", default="", help="JSON file: list of Google Maps addresses of businesses already read")
    ap.add_argument("--competitors-only", action="store_true", help="do not collect the business's own photos")
    ap.add_argument("--out", required=True, help="where to write the result JSON")
    ap.add_argument("--headed", action="store_true", help="show the browser")
    a = ap.parse_args()
    pairs = [c.split("=", 1) for c in a.countries.split(";") if "=" in c]
    try:
        if not pairs:
            raise RuntimeError("No countries given")
        result = scrape(a.link, [(c.strip().upper(), n.strip()) for c, n in pairs], a.quantity, a.per, a.min_photos, a.topic, a.headed,
                        json.load(open(a.skip)) if a.skip else (), a.competitors_only)
    except Exception as e:
        print("ERROR: " + (str(e) if isinstance(e, (RuntimeError, Blocked)) else f"{type(e).__name__}: {str(e)[:200]}"), flush=True)
        sys.exit(1)
    with open(a.out + ".tmp", "w") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False)
    os.replace(a.out + ".tmp", a.out)
    stage(f"Done: {len(result['competitors'])} competitors")
