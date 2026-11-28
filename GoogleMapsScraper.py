# -*- coding: utf-8 -*-
"""
Google Maps scraper: the photos of one business and of its competitors.

GoogleImageScraper.py in this repo searches Google Images by keyword. This file is its sibling for Google Maps
(Google Business Profiles). It drives a real Chromium with Playwright, no paid API:

1. Opens the business's Google Maps link and reads its name, category and address.
2. Opens the business's photo gallery and collects the photo addresses.
3. For each country, searches Google Maps for "<category> in <country>", takes the businesses listed and
   reads each one's photos the same way. The wanted number of competitors is shared evenly over the countries.

Nothing is downloaded here. The result is one JSON file with photo addresses (without their size suffix; add
"=w1200" to fetch one 1200 px wide):
    {"own": place, "competitors": [place, ...], "notes": ["GB: 12 competitors with photos found, 15 wanted"]}
    place = {"name", "category", "address", "country", "url", "place_id", "photos": [address, ...]}

Usage:
    pip install playwright && playwright install chromium
    python GoogleMapsScraper.py --link https://maps.app.goo.gl/... --countries "GB=United Kingdom;IE=Ireland" \
        --quantity 30 --per 40 --out result.json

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


def read_place(page, url, per):
    """One business: its details and photo addresses. None when the page is not a business."""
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
    out = {"name": name[:120], "category": text_of(page, CATEGORY)[:80], "address": address[:200], "country": "",
           "url": page.url[:500], "place_id": place_id(page.url)}
    out["photos"] = gallery_photos(page, per)
    return out


def search(page, category, country_code, country_name, want):
    """Google Maps links of businesses listed for "<category> in <country>", in Google's order."""
    query = urllib.parse.quote(f"{category} in {country_name}")
    goto(page, f"https://www.google.com/maps/search/{query}?hl=en&gl={country_code.lower()}")
    try:
        page.wait_for_selector(f"{RESULT_LIST} {RESULT_LINK}, {NAME}", timeout=25000)
    except PlaywrightTimeout:
        return []
    if not page.locator(RESULT_LIST).count():  # one match: Google opened the business itself
        return [page.url] if "/maps/place/" in page.url else []
    links, still = [], 0
    while len(links) < want and still < 5:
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
    return links[:want]


def scrape(link, countries, quantity, per, headed=False):
    notes = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, executable_path=os.environ.get("CHROME_PATH") or None)
        ctx = browser.new_context(locale="en-GB", viewport={"width": 1400, "height": 1000})
        # Says "cookies already answered", so most visits skip Google's consent page. goto() handles it when shown.
        ctx.add_cookies([{"name": "SOCS", "value": "CAI", "domain": ".google.com", "path": "/"},
                         {"name": "CONSENT", "value": "YES+", "domain": ".google.com", "path": "/"}])
        page = ctx.new_page()
        try:
            stage("Reading the business on Google Maps")
            own = read_place(page, link, per)
            if not own:
                raise RuntimeError("Google Maps showed no business at that link. Use Share, Copy link on the business in Google Maps.")
            if not own["category"]:
                raise RuntimeError(f"Could not read the Google category of {own['name']}, so its competitors cannot be found")
            competitors, seen = [], {own["place_id"]}
            share = math.ceil(quantity / len(countries))
            for n, (code, name) in enumerate(countries):
                want = min(share, quantity - len(competitors))
                if want <= 0:
                    break
                stage(f"Finding {own['category']} competitors in {name} (country {n + 1} of {len(countries)})")
                got = 0
                try:
                    links = search(page, own["category"], code, name, want + max(4, want // 3))
                    for i, href in enumerate(links):
                        if got >= want:
                            break
                        stage(f"Reading competitors in {name}: {got} of {want} (business {len(competitors) + 1} of {quantity})")
                        place = read_place(page, href, per)
                        if not place or not place["photos"] or place["place_id"] in seen:
                            continue
                        seen.add(place["place_id"])
                        place["country"] = code
                        competitors.append(place)
                        got += 1
                except Blocked:
                    notes.append(f"{code}: Google stopped answering (captcha) after {got} competitors")
                    break
                except Exception as e:
                    notes.append(f"{code}: stopped after {got} competitors ({type(e).__name__})")
                if got < want:
                    notes.append(f"{code}: {got} competitors with photos found, {want} wanted")
            return {"own": own, "competitors": competitors, "notes": notes}
        finally:
            browser.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Photos of a Google Maps business and of its competitors")
    ap.add_argument("--link", required=True, help="Google Maps link of the business")
    ap.add_argument("--countries", required=True, help='e.g. "GB=United Kingdom;IE=Ireland"')
    ap.add_argument("--quantity", type=int, default=30, help="how many competitors in total")
    ap.add_argument("--per", type=int, default=40, help="most photos taken from one business")
    ap.add_argument("--out", required=True, help="where to write the result JSON")
    ap.add_argument("--headed", action="store_true", help="show the browser")
    a = ap.parse_args()
    pairs = [c.split("=", 1) for c in a.countries.split(";") if "=" in c]
    try:
        if not pairs:
            raise RuntimeError("No countries given")
        result = scrape(a.link, [(c.strip().upper(), n.strip()) for c, n in pairs], a.quantity, a.per, a.headed)
    except Exception as e:
        print("ERROR: " + (str(e) if isinstance(e, (RuntimeError, Blocked)) else f"{type(e).__name__}: {str(e)[:200]}"), flush=True)
        sys.exit(1)
    with open(a.out + ".tmp", "w") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False)
    os.replace(a.out + ".tmp", a.out)
    stage(f"Done: {len(result['competitors'])} competitors")
