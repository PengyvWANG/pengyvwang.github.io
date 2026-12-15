"""Fetch Google Scholar citation stats for the homepage badge.

Data source priority:

1. SerpAPI ``google_scholar_author`` engine, when ``SERPAPI_KEY`` is set.
   SerpAPI does the scraping on its own infrastructure, so this path works from
   GitHub Actions runners, whose egress IPs Google Scholar blocks.
2. ``scholarly`` direct scrape, used only when no key is configured. This works
   from a residential IP (e.g. a laptop) but hangs from CI.

Both paths write the same two files into ``results/``:

* ``gs_data.json``            full author payload
* ``gs_data_shieldsio.json``  shields.io endpoint payload (the badge)

On any failure the script exits non-zero *before* writing, so the previously
published data on the ``google-scholar-stats`` branch is left untouched.
"""

import json
import os
import sys
from datetime import datetime

AUTHOR_ID = os.environ.get("GOOGLE_SCHOLAR_ID", "j4EqUL8AAAAJ")
SERPAPI_KEY = os.environ.get("SERPAPI_KEY", "").strip()
SERPAPI_ENDPOINT = "https://serpapi.com/search"
SERPAPI_TIMEOUT = 60

# scholarly hangs indefinitely when Google Scholar blocks the IP; cap it so a
# scheduled run fails fast instead of burning the whole job timeout.
SCHOLARLY_TIMEOUT = 60
SCHOLARLY_RETRIES = 2


class CrawlError(RuntimeError):
    """Raised when no data source could produce a usable citation count."""


# --------------------------------------------------------------------------
# SerpAPI
# --------------------------------------------------------------------------

def _serpapi_metrics(cited_by):
    """Pull all-time / recent metrics out of SerpAPI's ``cited_by.table``.

    The table is a list of single-key dicts, e.g.::

        [{"citations": {"all": 277, "since_2020": 271}},
         {"h_index":   {"all": 10,  "since_2020": 9}},
         {"i10_index": {"all": 10,  "since_2020": 9}}]

    Keys are matched by name rather than by position, and the "since_<year>"
    bucket is detected dynamically, so a layout change does not silently
    produce zeros.
    """
    table = (cited_by or {}).get("table") or []
    metrics = {}
    for row in table:
        if not isinstance(row, dict):
            continue
        for key, values in row.items():
            if not isinstance(values, dict):
                continue
            all_time = values.get("all")
            since = next(
                (v for k, v in values.items() if k.startswith("since_")),
                None,
            )
            metrics[key] = {"all": all_time, "since": since}
    return metrics


def fetch_via_serpapi():
    import httpx

    params = {
        "engine": "google_scholar_author",
        "author_id": AUTHOR_ID,
        "api_key": SERPAPI_KEY,
        "hl": "en",
        # Citation counts drift slowly; a cached hit is fine and saves quota.
        "no_cache": "false",
    }
    try:
        resp = httpx.get(SERPAPI_ENDPOINT, params=params, timeout=SERPAPI_TIMEOUT)
    except Exception as exc:
        raise CrawlError(f"SerpAPI request failed: {exc}") from exc

    if resp.status_code != 200:
        raise CrawlError(
            f"SerpAPI returned HTTP {resp.status_code}: {resp.text[:300]}"
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise CrawlError(f"SerpAPI response is not JSON: {exc}") from exc

    if "error" in payload:
        raise CrawlError(f"SerpAPI error: {payload['error']}")

    metrics = _serpapi_metrics(payload.get("cited_by"))
    citedby = (metrics.get("citations") or {}).get("all")
    if citedby is None:
        raise CrawlError(
            "SerpAPI response has no citations.all — "
            f"cited_by={json.dumps(payload.get('cited_by'))[:300]}"
        )

    author_info = payload.get("author") or {}
    publications = {}
    for art in payload.get("articles") or []:
        pub_id = art.get("citation_id") or art.get("title")
        if not pub_id:
            continue
        publications[pub_id] = {
            "author_pub_id": pub_id,
            "bib": {
                "title": art.get("title"),
                "author": art.get("authors"),
                "pub_year": art.get("year"),
                "venue": art.get("publication"),
            },
            "num_citations": (art.get("cited_by") or {}).get("value"),
            "citedby_url": art.get("link"),
        }

    return {
        "source": "serpapi",
        "scholar_id": AUTHOR_ID,
        "name": author_info.get("name"),
        "affiliations": author_info.get("affiliations"),
        "interests": [i.get("title") for i in (author_info.get("interests") or [])],
        "citedby": citedby,
        "citedby5y": (metrics.get("citations") or {}).get("since"),
        "hindex": (metrics.get("h_index") or {}).get("all"),
        "hindex5y": (metrics.get("h_index") or {}).get("since"),
        "i10index": (metrics.get("i10_index") or {}).get("all"),
        "i10index5y": (metrics.get("i10_index") or {}).get("since"),
        "publications": publications,
        "citedby_graph": (payload.get("cited_by") or {}).get("graph") or [],
    }


# --------------------------------------------------------------------------
# scholarly fallback
# --------------------------------------------------------------------------

def fetch_via_scholarly():
    from scholarly import scholarly

    scholarly.set_timeout(SCHOLARLY_TIMEOUT)
    scholarly.set_retries(SCHOLARLY_RETRIES)

    try:
        author = scholarly.search_author_id(AUTHOR_ID)
        scholarly.fill(
            author, sections=["basics", "indices", "counts", "publications"]
        )
    except Exception as exc:
        raise CrawlError(f"scholarly failed: {exc}") from exc

    if author.get("citedby") is None:
        raise CrawlError("scholarly returned no citedby count")

    author["source"] = "scholarly"
    author["scholar_id"] = AUTHOR_ID
    author["publications"] = {
        v["author_pub_id"]: v for v in author.get("publications", [])
    }
    return author


# --------------------------------------------------------------------------

def main():
    if SERPAPI_KEY:
        source_name = "SerpAPI"
        author = fetch_via_serpapi()
    else:
        source_name = "scholarly (no SERPAPI_KEY set)"
        author = fetch_via_scholarly()

    author["updated"] = str(datetime.now())

    print(f"source      : {source_name}")
    print(f"name        : {author.get('name')}")
    print(f"citations   : {author.get('citedby')} (5y: {author.get('citedby5y')})")
    print(f"h-index     : {author.get('hindex')} (5y: {author.get('hindex5y')})")
    print(f"i10-index   : {author.get('i10index')} (5y: {author.get('i10index5y')})")
    print(f"publications: {len(author.get('publications') or {})}")

    os.makedirs("results", exist_ok=True)
    with open("results/gs_data.json", "w") as outfile:
        json.dump(author, outfile, ensure_ascii=False, indent=2)

    shieldio_data = {
        "schemaVersion": 1,
        "label": "citations",
        "message": f"{author['citedby']}",
    }
    with open("results/gs_data_shieldsio.json", "w") as outfile:
        json.dump(shieldio_data, outfile, ensure_ascii=False)

    print("wrote results/gs_data.json and results/gs_data_shieldsio.json")


if __name__ == "__main__":
    try:
        main()
    except CrawlError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        sys.exit(1)
