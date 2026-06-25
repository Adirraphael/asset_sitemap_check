"""
Usage:
    python check_assets_against_sitemap.py path/to/dan_assets.csv

Reads the 'full_url' column from the given CSV, crawls every page listed in
the site's sitemap looking for links to files, and reports for each URL in
the CSV whether it was found anywhere on the site -- and if so, which page(s)
it was found on.

Output: writes "<input_csv_name>_sitemap_check.csv" next to the input file,
with columns: full_url, found_in_sitemap, found_on_pages
"""

import re
import csv
import sys
import os
import time
from urllib.parse import urljoin, urlparse, urlunparse, unquote, parse_qsl, urlencode

import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor, as_completed

# ================= CONFIG =================
SITEMAP_INDEX_URL = "https://focusonenergy.com/sitemaps-2-sitemap.xml"

WORKERS = 8
TIMEOUT = 20
SLEEP_BETWEEN_REQUESTS = 0.03
USER_AGENT = "Mozilla/5.0 (compatible; FOE-AssetMapper/1.0)"

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid", "fbclid"
}


# ================= HELPERS (same normalization as original script) =================
def normalize_url(u: str) -> str:
    if not isinstance(u, str) or not u.strip():
        return ""

    u = re.sub(r"\s+", "", u.strip())

    try:
        parsed = urlparse(u)
    except Exception:
        return u

    parsed = parsed._replace(fragment="")

    if parsed.query:
        q = [(k, v) for (k, v) in parse_qsl(parsed.query, keep_blank_values=True)
             if k not in TRACKING_PARAMS]
        parsed = parsed._replace(query=urlencode(q, doseq=True))

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = unquote(parsed.path)

    if path.endswith("/") and path != "/":
        path = path[:-1]

    return urlunparse(parsed._replace(scheme=scheme, netloc=netloc, path=path))


def fetch_text(url: str, session: requests.Session) -> str:
    r = session.get(url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    return r.text


def parse_sitemap_locs(xml_text: str) -> list:
    return re.findall(r"<loc>(.*?)</loc>", xml_text)


def get_all_site_pages_from_sitemaps(sitemap_index_url: str) -> list:
    with requests.Session() as session:
        index_xml = fetch_text(sitemap_index_url, session)
        sitemap_urls = parse_sitemap_locs(index_xml)

        all_pages = []
        for sm in sitemap_urls:
            try:
                sm_xml = fetch_text(sm, session)
                all_pages.extend(parse_sitemap_locs(sm_xml))
            except Exception as e:
                print(f"[WARN] Failed to fetch sub-sitemap {sm}: {e}")

    pages, seen = [], set()
    for p in all_pages:
        np = normalize_url(p)
        if np and np not in seen:
            seen.add(np)
            pages.append(np)
    return pages


def extract_links_from_html(page_url: str, html: str) -> set:
    soup = BeautifulSoup(html, "html.parser")
    links = set()

    for tag in soup.find_all(["a", "link", "area"], href=True):
        href = tag.get("href")
        full = urljoin(page_url, href)
        links.add(normalize_url(full))

    return {u for u in links if u}


def scan_page_for_links(page_url: str):
    time.sleep(SLEEP_BETWEEN_REQUESTS)
    try:
        r = requests.get(page_url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
        if r.status_code >= 400:
            return page_url, set()
    except Exception:
        return page_url, set()

    return page_url, extract_links_from_html(page_url, r.text)


def build_link_to_pages_map(pages: list) -> dict:
    """Crawl every page and build a map of {found_url: set(of pages it appears on)}."""
    link_to_pages = {}

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = {executor.submit(scan_page_for_links, p): p for p in pages}

        for i, fut in enumerate(as_completed(futures), 1):
            page_url, links = fut.result()
            for link in links:
                link_to_pages.setdefault(link, set()).add(page_url)

            if i % 200 == 0:
                print(f"[INFO] Scanned {i:,}/{len(pages):,} pages")

    return link_to_pages


# ================= MAIN LOGIC =================
INPUT_CSV = "general.csv"


def main():
    input_csv = INPUT_CSV
    if not os.path.isfile(input_csv):
        print(f"[ERROR] File not found: {input_csv}")
        sys.exit(1)

    base, ext = os.path.splitext(input_csv)
    output_csv = f"{base}_sitemap_check.csv"

    print("[INFO] Fetching sitemap page list...")
    sitemap_pages = get_all_site_pages_from_sitemaps(SITEMAP_INDEX_URL)
    print(f"[INFO] Total sitemap pages found: {len(sitemap_pages):,}")

    print("[INFO] Crawling pages for links (this scans every page, may take a while)...")
    link_to_pages = build_link_to_pages_map(sitemap_pages)
    print(f"[INFO] Total distinct links found across site: {len(link_to_pages):,}")

    with open(input_csv, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if "full_url" not in (reader.fieldnames or []):
            print(f"[ERROR] No 'full_url' column found. Columns present: {reader.fieldnames}")
            sys.exit(1)
        rows = list(reader)

    results = []
    for row in rows:
        raw_url = (row.get("full_url") or "").strip()
        norm_url = normalize_url(raw_url)

        pages_found = link_to_pages.get(norm_url, set())
        found = "Yes" if pages_found else "No"

        results.append({
            "full_url": raw_url,
            "found_in_sitemap": found,
            "found_on_pages": "; ".join(sorted(pages_found))
        })

    with open(output_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["full_url", "found_in_sitemap", "found_on_pages"])
        writer.writeheader()
        writer.writerows(results)

    yes_count = sum(1 for r in results if r["found_in_sitemap"] == "Yes")
    print(f"[DONE] Wrote {output_csv} -- {yes_count}/{len(results)} found on the site")


if __name__ == "__main__":
    main()