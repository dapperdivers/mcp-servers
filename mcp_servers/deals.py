"""deals: read-only hardware price lookups.

Two sources, both official JSON APIs, no page scraping:
  ebay_search          eBay Browse API (live US Buy It Now listings and auctions)
  ebay_item            eBay Browse API (one listing in full: shipping, seller, specifics, description)
  gsa_auctions_search  GSA Auctions API (all active federal surplus lots)

The server knows nothing about particular hardware: the caller passes keywords. All price
arithmetic (shipping, per-TB, medians) is done here so the model reports numbers instead of
deriving them. Every eBay figure is labelled "asking" or "current_bid"; a bid in progress is
not a price and never enters a total, a per-TB figure or the summary.

Nothing here bids, watches or buys: every eBay call is a read made with an application token.

Environment (all optional; a source without its key says so instead of failing):
  EBAY_CLIENT_ID, EBAY_CLIENT_SECRET  eBay production keyset (App ID, Cert ID).
  GSA_API_KEY                         api.data.gov key. Default: the shared DEMO_KEY,
                                      which allows only a few dozen calls a day.
"""

import base64
import datetime
import html
import os
import re
import statistics
import time
import urllib.parse

from mcp.server.mcpserver import MCPServer

from .httpjson import FetchError, get_json

EBAY_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_ITEM_URL = "https://api.ebay.com/buy/browse/v1/item"
EBAY_SCOPE = "https://api.ebay.com/oauth/api_scope"
GSA_URL = "https://api.gsa.gov/assets/gsaauctions/v2/auctions"
GSA_TTL = 3600  # the full active list is about 3 MB; fetch it at most hourly

# eBay condition ids (Browse API "conditionIds" filter). 7000, "for parts", is never included.
CONDITIONS = {
    "any": "1000|1500|1750|2000|2010|2020|2030|2500|2750|3000|4000|5000|6000",
    "new": "1000|1500|1750",
    "refurbished": "2000|2010|2020|2030|2500",
    "used": "2750|3000|4000|5000|6000",
}
# listing_type -> (Browse API "buyingOptions" filter value, "sort" value)
LISTING_TYPES = {"buy_it_now": ("FIXED_PRICE", "price"), "auction": ("AUCTION", "endingSoonest")}
CAPACITY = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d)?)\s?TB\b", re.I)
# Titles that sell several units at once: the listed price is not the per-unit price.
LOT = re.compile(r"\blot\s+of\b|\blots?\b|\bqty\b|\b\d+\s?(?:x|pcs?|pack)\b|\bx\s?\d+\b|\bbulk\b", re.I)
TAGS = re.compile(r"<[^>]+>")
# Parts of a seller's HTML description that are not text: scripts, style sheets, comments.
NOT_TEXT = re.compile(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->", re.I | re.S)
DESCRIPTION_LIMIT = 1500  # characters of description text ebay_item returns
ITEM_NUMBER = re.compile(r"\d{9,15}")  # the legacy item id, as in https://www.ebay.com/itm/<id>
ITEM_PATH = re.compile(r"/itm/(?:[^/?#]+/)?(\d{9,15})(?:/|$)")
REST_ITEM_ID = re.compile(r"v1\|\d+\|\d+")  # the Browse API's own item id
EBAY_HOST = re.compile(r"(?:^|\.)ebay\.[a-z.]+$")
EBAY_ERROR_ID = re.compile(r'"errorId"\s*:\s*(\d+)')
EBAY_NOT_FOUND = {11001, 11003}  # the item id / the legacy item id was not found
EBAY_UNAVAILABLE = 11004  # "The item is not available for purchase"
EBAY_HAS_VARIATIONS = 11006  # the legacy id is a multi-variation listing (an item group)
NOT_CONFIGURED = "eBay is not configured on this server (no API keys). Say eBay was not checked."
AUCTION_NOTE = (
    "current_bid is a bid in progress, not a price: auctions usually close higher. "
    "Never average it, compare it with asking prices or report it as what the item costs."
)

server = MCPServer("deals")
_token = {"value": "", "expires": 0.0}
_gsa = {"lots": [], "fetched": 0.0}


# ---------------------------------------------------------------- eBay


def _ebay_keys():
    return os.environ.get("EBAY_CLIENT_ID", ""), os.environ.get("EBAY_CLIENT_SECRET", "")


def _ebay_token():
    """An application token (client-credentials grant), reused until a minute before it expires."""
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    basic = base64.b64encode(":".join(_ebay_keys()).encode()).decode()
    body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": EBAY_SCOPE}).encode()
    got = get_json(
        EBAY_TOKEN_URL,
        data=body,
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    _token.update(value=got["access_token"], expires=time.time() + float(got.get("expires_in", 7200)))
    return _token["value"]


def _ebay_get(url, ship_to_zip=""):
    """GET a Browse API URL on the US marketplace. A ZIP code lets eBay price calculated shipping."""
    headers = {"Authorization": f"Bearer {_ebay_token()}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"}
    if ship_to_zip:
        where = urllib.parse.quote(f"country=US,zip={ship_to_zip}", safe="")
        headers["X-EBAY-C-ENDUSERCTX"] = f"contextualLocation={where}"
    return get_json(url, headers=headers)


def ebay_search_params(
    query, condition="any", min_price=0, max_price=0, limit=25, listing_type="buy_it_now", include_non_us=False
):
    """Query parameters for item_summary/search: Buy It Now cheapest first, or auctions ending soonest first."""
    option, sort = LISTING_TYPES[listing_type]
    filters = [f"buyingOptions:{{{option}}}"]
    if not include_non_us:
        filters.append("itemLocationCountry:US")
    filters += ["deliveryCountry:US", f"conditionIds:{{{CONDITIONS[condition]}}}"]
    if min_price or max_price:
        lo = f"{min_price:g}" if min_price else ""
        hi = f"{max_price:g}" if max_price else ""
        filters += [f"price:[{lo}..{hi}]", "priceCurrency:USD"]
    return {"q": query, "filter": ",".join(filters), "sort": sort, "limit": max(1, min(int(limit), 50))}


def _money(obj):
    try:
        return float(obj["value"])
    except (KeyError, TypeError, ValueError):
        return None


def _cheapest_shipping(it):
    ship = None
    for opt in it.get("shippingOptions") or []:
        cost = _money(opt.get("shippingCost"))
        if cost is not None and (ship is None or cost < ship):
            ship = cost
    return ship


def _location(it):
    """("City, State, US", whether that is outside the US: None when eBay names no country)."""
    loc = it.get("itemLocation") or {}
    country = loc.get("country")
    text = ", ".join(x for x in (loc.get("city"), loc.get("stateOrProvince"), country) if x)
    return text, (country != "US" if country else None)


def _when(text):
    """An eBay timestamp ("2026-12-05T18:30:00.000Z") as an aware UTC datetime, or None."""
    try:
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return when.astimezone(datetime.timezone.utc) if when.tzinfo else when.replace(tzinfo=datetime.timezone.utc)


def _utc(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ") if when else None


def _remaining(end, now=None):
    """Time left until `end`, as "2d 4h", "3h 12m" or "12m"; "ended" once it has passed."""
    if end is None:
        return None
    left = int((end - (now or datetime.datetime.now(datetime.timezone.utc))).total_seconds())
    if left <= 0:
        return "ended"
    days, hours, minutes = left // 86400, left % 86400 // 3600, left % 3600 // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m" if minutes else "under 1m"


def shape_ebay_item(it):
    """One Browse API item summary of a Buy It Now listing -> the flat record the tool returns."""
    title = it.get("title", "")
    price = _money(it.get("price"))
    ship = _cheapest_shipping(it)
    total = None if price is None else round(price + (ship or 0.0), 2)
    cap = CAPACITY.search(title)
    tb = float(cap.group(1)) if cap else None
    lot = bool(LOT.search(title))
    seller = it.get("seller") or {}
    location, outside_us = _location(it)
    return {
        "title": title,
        "price": price,
        "price_kind": "asking",
        "shipping": ship,  # None = not stated (calculated at checkout, or pickup only); total then excludes it
        "total": total,
        "currency": (it.get("price") or {}).get("currency"),
        "capacity_tb": tb,
        "usd_per_tb": round(total / tb, 2) if total and tb and not lot else None,
        "multi_unit_listing": lot,
        "condition": it.get("condition"),
        "buying_options": it.get("buyingOptions") or [],
        "seller": seller.get("username"),
        "seller_feedback_pct": seller.get("feedbackPercentage"),
        "seller_feedback_count": seller.get("feedbackScore"),
        "location": location,
        "outside_us": outside_us,
        "url": (it.get("itemWebUrl") or "").split("?")[0],
    }


def shape_ebay_auction(it, now=None):
    """One Browse API item summary of an auction -> the flat record the tool returns.

    The money figure is the current bid, never an asking price, so the record has no "price",
    "total" or "usd_per_tb" for anything downstream to average.
    """
    title = it.get("title", "")
    bid = _money(it.get("currentBidPrice"))
    ship = _cheapest_shipping(it)
    cap = CAPACITY.search(title)
    end = _when(it.get("itemEndDate"))
    options = it.get("buyingOptions") or []
    seller = it.get("seller") or {}
    location, outside_us = _location(it)
    return {
        "title": title,
        "current_bid": bid,
        "price_kind": "current_bid",
        "bid_count": it.get("bidCount"),
        "ends": _utc(end),  # UTC
        "time_remaining": _remaining(end, now),
        "shipping": ship,  # None = not stated, as for Buy It Now
        "current_bid_plus_shipping": None if bid is None else round(bid + (ship or 0.0), 2),
        # Set only while the auction can still be bought outright; that figure is an asking price.
        "buy_it_now_price": _money(it.get("price")) if "FIXED_PRICE" in options else None,
        "currency": (it.get("currentBidPrice") or {}).get("currency"),
        "capacity_tb": float(cap.group(1)) if cap else None,
        "multi_unit_listing": bool(LOT.search(title)),
        "condition": it.get("condition"),
        "buying_options": options,
        "seller": seller.get("username"),
        "seller_feedback_pct": seller.get("feedbackPercentage"),
        "seller_feedback_count": seller.get("feedbackScore"),
        "location": location,
        "outside_us": outside_us,
        "url": (it.get("itemWebUrl") or "").split("?")[0],
    }


def summarize_ebay(items):
    """Lowest total and the median of the five cheapest, over single-unit asking prices only.

    Auction records are skipped whatever they hold: a current bid is not a price.
    """
    singles = sorted(
        i["total"]
        for i in items
        if i.get("price_kind", "asking") == "asking" and i.get("total") is not None and not i["multi_unit_listing"]
    )
    return {
        "lowest_total": singles[0] if singles else None,
        "median_of_cheapest_5": round(statistics.median(singles[:5]), 2) if singles else None,
        "single_unit_listings": len(singles),
    }


@server.tool()
def ebay_search(
    query: str,
    condition: str = "any",
    min_price: float = 0,
    max_price: float = 0,
    limit: int = 25,
    listing_type: str = "buy_it_now",
    include_non_us: bool = False,
) -> dict:
    """Search live eBay US listings: Buy It Now cheapest first, and/or auctions ending soonest
    first. Items located in the US, "for parts / not working" excluded. Buy It Now prices are
    ASKING prices of active listings, not sold prices. An auction's current bid is NOT a price.

    query: eBay keywords. Be specific (model number, capacity, interface), e.g. "WUH721414AL5204",
      "12TB SAS 7200 enterprise", "Supermicro X12SPi-TF", "32GB DDR4 2666 RDIMM". Prefix a word
      with "-" to exclude it.
    condition: "any", "new", "refurbished" or "used".
    min_price / max_price: USD item price bounds, 0 = no bound. Set min_price to cut out
      accessories (caddies, cables) that match the same keywords. For auctions the bounds apply
      to the current bid, so a min_price also hides auctions that have not been bid up yet.
    limit: listings to return, 1-50 (of each kind when listing_type is "both").
    listing_type: "buy_it_now" (default), "auction" or "both".
    include_non_us: also return items located outside the US that ship to the US. Every item
      says outside_us true or false; expect slower delivery and possible import charges.

    Buy It Now listings are in "items", each with price_kind "asking": price, shipping and total
    in USD. usd_per_tb is set when the title states a capacity and the listing is a single unit;
    multi_unit_listing marks lots and bundles, whose price is not per unit. "summary" gives the
    lowest total and the median of the five cheapest single-unit totals: use that median as the
    comparable weekly figure. The summary is computed from Buy It Now asking prices only and
    never includes an auction's current bid.

    Auctions are kept apart in "auctions", each item with price_kind "current_bid": current_bid,
    bid_count, ends (UTC) and time_remaining. A current bid is a bid in progress and usually well
    below the closing price: report it as "current bid, N bids, ends in ...", never as what the
    item costs, and never average it or compare it with an asking price. buy_it_now_price is set
    only while the auction can still be bought outright.

    Always check that a title is really the item you searched for before quoting it. Use
    ebay_item on a listing's url for its shipping options, item specifics and description.
    """
    if not all(_ebay_keys()):
        return {"error": NOT_CONFIGURED}
    if condition not in CONDITIONS:
        return {"error": f"condition must be one of {sorted(CONDITIONS)}"}
    if listing_type not in (*LISTING_TYPES, "both"):
        return {"error": f"listing_type must be one of {[*LISTING_TYPES, 'both']}"}

    def search(kind):
        params = ebay_search_params(query, condition, min_price, max_price, limit, kind, include_non_us)
        return _ebay_get(f"{EBAY_SEARCH_URL}?{urllib.parse.urlencode(params)}")

    out = {"query": query, "listing_type": listing_type}
    try:
        if listing_type != "auction":
            got = search("buy_it_now")
            items = [shape_ebay_item(it) for it in got.get("itemSummaries") or []]
            out.update(
                matches_on_ebay=got.get("total", 0), returned=len(items), summary=summarize_ebay(items), items=items
            )
        if listing_type != "buy_it_now":
            got = search("auction")
            auctions = [shape_ebay_auction(it) for it in got.get("itemSummaries") or []]
            auctions.sort(key=lambda a: a["ends"] or "9999")  # soonest first; no end date last
            out["auctions"] = {
                "matches_on_ebay": got.get("total", 0),
                "returned": len(auctions),
                "note": AUCTION_NOTE,
                "items": auctions,
            }
    except FetchError as e:
        return {"error": str(e)}
    return out


def parse_ebay_item_ref(item):
    """What the caller gave -> the query that finds it, or None when it names no eBay item.

    {"legacy_item_id": "..."} for an item number or an item URL (plus "legacy_variation_id"
    when the URL carries ?var=), or {"item_id": "v1|...|..."} for a Browse API item id.
    """
    text = str(item).strip()
    if REST_ITEM_ID.fullmatch(text):
        return {"item_id": text}
    if ITEM_NUMBER.fullmatch(text):
        return {"legacy_item_id": text}
    url = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
    found = ITEM_PATH.search(url.path)
    if not found or not EBAY_HOST.search((url.hostname or "").lower()):
        return None
    ref = {"legacy_item_id": found.group(1)}
    variation = urllib.parse.parse_qs(url.query).get("var", [""])[0]
    if variation.isdigit() and int(variation):
        ref["legacy_variation_id"] = variation
    return ref


def _clean(text):
    return re.sub(r"\s+", " ", html.unescape(TAGS.sub(" ", text or ""))).strip()


def _aspects(it):
    return {a["name"]: a.get("value") for a in it.get("localizedAspects") or [] if a.get("name")}


def _shipping_option(opt):
    cost = _money(opt.get("shippingCost"))
    days = [d[:10] for d in (opt.get("minEstimatedDeliveryDate"), opt.get("maxEstimatedDeliveryDate")) if d]
    out = {
        "service": opt.get("shippingServiceCode"),
        "carrier": opt.get("shippingCarrierCode"),
        "speed": opt.get("type"),
        "cost": "not stated" if cost is None else cost,
        "cost_type": opt.get("shippingCostType"),  # FIXED or CALCULATED
        "estimated_delivery": " to ".join(days),
    }
    return {k: v for k, v in out.items() if v not in (None, "")}


def _return_period(period):
    """{"value": 30, "unit": "CALENDAR_DAY"} -> "30 calendar days"."""
    if not period or period.get("value") is None:
        return None
    unit = str(period.get("unit") or "").lower().replace("_", " ")
    return f"{period['value']} {unit}s" if unit else str(period["value"])


def shape_ebay_listing(it, now=None):
    """One Browse API item (getItem / getItemByLegacyId) -> the record ebay_item returns.

    A field eBay did not send is left out, except the ones a buyer always needs, which read
    "not stated". Nothing is filled in from anywhere else.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    options = it.get("buyingOptions") or []
    auction = "AUCTION" in options
    bid = _money(it.get("currentBidPrice"))
    # An auction that cannot be bought outright has no asking price: its figure is the bid.
    bid_only = auction and "FIXED_PRICE" not in options
    amount = bid if bid_only else _money(it.get("price"))
    ship = _cheapest_shipping(it)
    end = _when(it.get("itemEndDate"))
    stock = (it.get("estimatedAvailabilities") or [{}])[0]
    available = stock.get("estimatedAvailableQuantity")
    if available is None and stock.get("availabilityThresholdType") == "MORE_THAN":
        available = f"more than {stock.get('availabilityThreshold')}"
    seller = it.get("seller") or {}
    returns = it.get("returnTerms") or {}
    location, outside_us = _location(it)
    text = _clean(NOT_TEXT.sub(" ", it.get("description") or ""))
    out = {
        "title": it.get("title"),
        "item_id": it.get("itemId"),
        "legacy_item_id": it.get("legacyItemId"),
        "price": amount,
        "price_kind": "current_bid" if bid_only else "asking",
        "currency": (it.get("currentBidPrice" if bid_only else "price") or {}).get("currency"),
        "buying_options": options,
        "current_bid": None if bid_only else bid,  # an auction that also has a Buy It Now price
        "bid_count": it.get("bidCount") if auction else None,
        "minimum_next_bid": _money(it.get("minimumPriceToBid")),
        "reserve_met": it.get("reservePriceMet"),
        "ends": _utc(end),  # UTC
        "time_remaining": _remaining(end, now) if auction else None,
        "ended": True if end and end <= now else None,
        "condition": it.get("condition"),
        "condition_description": it.get("conditionDescription"),
        "quantity_available": available,
        "quantity_sold": stock.get("estimatedSoldQuantity"),
        "availability": stock.get("estimatedAvailabilityStatus"),
        "lot_size": it.get("lotSize"),
        "shipping": ship,  # the cheapest option
        "shipping_options": [_shipping_option(o) for o in it.get("shippingOptions") or []],
        "total": round(amount + ship, 2) if not bid_only and amount is not None and ship is not None else None,
        "location": location,
        "outside_us": outside_us,
        "seller": seller.get("username"),
        "seller_feedback_pct": seller.get("feedbackPercentage"),
        "seller_feedback_count": seller.get("feedbackScore"),
        "returns_accepted": returns.get("returnsAccepted"),
        "return_period": _return_period(returns.get("returnPeriod")),
        "return_shipping_paid_by": returns.get("returnShippingCostPayer"),
        "category": it.get("categoryPath"),
        "specifics": _aspects(it),
        "description": text[:DESCRIPTION_LIMIT].rstrip(),
        "description_truncated": len(text) > DESCRIPTION_LIMIT,
        "description_length": len(text) if len(text) > DESCRIPTION_LIMIT else None,
        "image_count": bool((it.get("image") or {}).get("imageUrl")) + len(it.get("additionalImages") or []),
        "url": (it.get("itemWebUrl") or "").split("?")[0],
    }
    always = ["title", "price", "condition", "shipping", "location", "seller", "seller_feedback_pct"]
    always += ["seller_feedback_count", "returns_accepted", "description", "url"]
    always += ["bid_count", "ends", "time_remaining"] if auction else []
    for key in always:
        if out[key] is None or out[key] == "":
            out[key] = "not stated"
    if out["price"] == "not stated":
        out["price_kind"] = "not stated"
    return {k: v for k, v in out.items() if v is not None and v != "" and v != [] and v != {}}


def _ebay_variations(listing, ship_to_zip=""):
    """The items of a multi-variation listing: each one's id, asking price and the item
    specifics that differ between them."""
    got = _ebay_get(f"{EBAY_ITEM_URL}/get_items_by_item_group?item_group_id={listing}", ship_to_zip)
    items = (got.get("items") or [])[:50]
    aspects = [_aspects(it) for it in items]
    differing = sorted(n for n in {n for a in aspects for n in a} if len({a.get(n) for a in aspects}) > 1)
    return [
        {
            "item_id": it.get("itemId"),
            "title": it.get("title"),
            "price": _money(it.get("price")),
            "price_kind": "asking",
            "specifics": {n: a[n] for n in differing if n in a},
        }
        for it, a in zip(items, aspects)
    ]


def _ebay_item_refusal(e, shown):
    """The tool's answer when eBay says a listing is gone, or None for any other failure."""
    errors = {int(n) for n in EBAY_ERROR_ID.findall(e.body)}
    if errors & EBAY_NOT_FOUND or (e.status == 404 and not errors):
        why = "the number is wrong, or the listing has ended and been removed"
    elif EBAY_UNAVAILABLE in errors:
        why = "it has ended or sold out, or the seller is revising it"
    else:
        return None
    return {
        "error": f"eBay has no available listing {shown}: {why}. "
        "Say the listing could not be opened; do not guess its details."
    }


@server.tool()
def ebay_item(item: str, ship_to_zip: str = "") -> dict:
    """Open one eBay listing and read what a search result does not show. Read-only.

    item: the eBay item number (the digits in https://www.ebay.com/itm/<number>), a full item
      URL (the "url" of an ebay_search result works), or an item_id this tool returned.
    ship_to_zip: optional 5-digit US ZIP code of the buyer. eBay returns the cost of calculated
      shipping only when it is given a destination; without one such a listing's shipping reads
      "not stated".

    Returns title; price with price_kind "asking" (Buy It Now) or "current_bid" (an auction: a
    bid in progress, NOT a price), and for auctions bid_count, minimum_next_bid, ends (UTC) and
    time_remaining; buying_options; condition and the seller's condition_description; quantity
    available and sold; shipping (the cheapest option) and every option in shipping_options;
    location; seller with feedback percentage and score; returns_accepted and the return period;
    specifics (the listing's item specifics as name: value); the seller's description as plain
    text, cut at 1500 characters with description_truncated saying so; image_count; and url.

    A field eBay did not send is left out or reads "not stated": report it that way and do not
    fill it in. These are asking prices or bids of a live listing, never sold prices. A listing
    with variations (several capacities, say) returns "variations" instead of one item: call
    again with the item_id of the one you mean.
    """
    if not all(_ebay_keys()):
        return {"error": NOT_CONFIGURED}
    ref = parse_ebay_item_ref(item)
    if ref is None:
        return {"error": "item must be an eBay item number (the digits in https://www.ebay.com/itm/<number>) or an item URL"}
    ship_to_zip = ship_to_zip.strip()
    if ship_to_zip and not re.fullmatch(r"\d{5}", ship_to_zip):
        return {"error": "ship_to_zip must be a 5-digit US ZIP code, or empty"}
    if "item_id" in ref:
        url = f"{EBAY_ITEM_URL}/{urllib.parse.quote(ref['item_id'], safe='')}"
    else:
        url = f"{EBAY_ITEM_URL}/get_item_by_legacy_id?{urllib.parse.urlencode(ref)}"
    shown = ref.get("item_id") or ref["legacy_item_id"]
    try:
        try:
            got = _ebay_get(url, ship_to_zip)
        except FetchError as e:
            refusal = _ebay_item_refusal(e, shown)
            if refusal:
                return refusal
            if "legacy_item_id" not in ref or str(EBAY_HAS_VARIATIONS) not in EBAY_ERROR_ID.findall(e.body):
                raise
            return {
                "listing": shown,
                "note": "This listing has variations and no single price. "
                "Call ebay_item again with the item_id of the variation you mean.",
                "variations": _ebay_variations(ref["legacy_item_id"], ship_to_zip),
            }
    except FetchError as e:
        return {"error": str(e)}
    out = shape_ebay_listing(got)
    if out["shipping"] == "not stated" and not ship_to_zip:
        out["shipping_note"] = "eBay prices calculated shipping only for a destination: call again with ship_to_zip."
    return out


# ---------------------------------------------------------------- GSA Auctions


def _gsa_lots():
    if _gsa["lots"] and time.time() - _gsa["fetched"] < GSA_TTL:
        return _gsa["lots"]
    key = os.environ.get("GSA_API_KEY") or "DEMO_KEY"
    got = get_json(f"{GSA_URL}?{urllib.parse.urlencode({'api_key': key, 'format': 'JSON'})}", timeout=90)
    _gsa.update(lots=got.get("Results") or [], fetched=time.time())
    return _gsa["lots"]


def match_gsa_lots(lots, keywords, state="", search_description=True, limit=25):
    """Lots whose name (or description) holds any keyword as a whole word or phrase.

    Returns (the first `limit` matches, the number of matches).
    """
    pats = [(k.strip(), re.compile(rf"(?<!\w){re.escape(k.strip())}(?!\w)", re.I)) for k in keywords if k.strip()]
    state = state.strip().upper()
    out = []
    for lot in lots:
        if state and (lot.get("propertyState") or "").strip().upper() != state:
            continue
        name = _clean(lot.get("itemName"))
        desc = _clean(lot.get("lotInfo"))
        in_name = [k for k, p in pats if p.search(name)]
        in_desc = [k for k, p in pats if p.search(desc)] if search_description else []
        if not (in_name or in_desc):
            continue
        out.append(
            {
                "name": name,
                "matched_in_name": in_name,
                "matched_in_description_only": [k for k in in_desc if k not in in_name],
                "closes": lot.get("aucEndDt"),
                "pickup": ", ".join(
                    x.strip() for x in (lot.get("propertyCity"), lot.get("propertyState")) if x and x.strip()
                ),
                "high_bid": lot.get("highBidAmount"),
                "bidders": lot.get("biddersCount"),
                "agency": lot.get("agencyName"),
                "sale_lot": f"{lot.get('saleNo')} / {lot.get('lotNo')}",
                "url": lot.get("itemDescURL"),
                "description": desc[:400],
            }
        )
    # Name matches first (a keyword in the description alone is often a passing mention), then soonest close.
    out.sort(key=lambda r: (not r["matched_in_name"], r["closes"] or ""))
    return out[:limit], len(out)


@server.tool()
def gsa_auctions_search(keywords: list[str], state: str = "", search_description: bool = True, limit: int = 25) -> dict:
    """Search every active lot on GSA Auctions (US federal surplus) for any of the keywords.

    keywords: words or phrases, matched whole and case-insensitively, e.g. ["Supermicro",
      "PowerEdge", "DDR4", "SAS", "100G", "Arista", "server rack"]. Prefer makes and model
      families over generic words: "server" and "switch" match a lot of unrelated equipment.
    state: two-letter state of the pickup location, "" = anywhere.
    search_description: also match the lot description, not only its name.
    limit: lots to return, 1-50.

    Each lot has its name, closing date, pickup city and state, current high bid, and a link.
    A lot matched only in its description is listed after name matches; read the description
    before reporting it. An empty result is a real "no matching lots today": the whole
    active list was checked.
    """
    if not [k for k in keywords if k.strip()]:
        return {"error": "give at least one keyword"}
    try:
        lots = _gsa_lots()
    except FetchError as e:
        return {"error": str(e)}
    found, total = match_gsa_lots(lots, keywords, state, search_description, max(1, min(int(limit), 50)))
    return {"active_lots_checked": len(lots), "matching": total, "returned": len(found), "lots": found}
