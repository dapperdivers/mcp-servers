import datetime
import os
import unittest
from unittest import mock

from mcp_servers import deals
from mcp_servers.httpjson import FetchError

DRIVE = {
    "title": "HGST Ultrastar He12 12TB SAS 12Gb/s 7.2K HUH721212AL5200",
    "price": {"value": "139.99", "currency": "USD"},
    "shippingOptions": [{"shippingCost": {"value": "19.00"}}, {"shippingCost": {"value": "12.50"}}],
    "condition": "Used",
    "seller": {"username": "x", "feedbackPercentage": "99.8", "feedbackScore": 5123},
    "itemLocation": {"city": "Austin", "stateOrProvince": "Texas", "country": "US"},
    "itemWebUrl": "https://www.ebay.com/itm/123?hash=abc",
}

NOW = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=datetime.timezone.utc)

AUCTION = {
    "title": "Supermicro X10DRi-T dual LGA2011-3 motherboard",
    "price": {"value": "41.00", "currency": "USD"},
    "currentBidPrice": {"value": "41.00", "currency": "USD"},
    "bidCount": 7,
    "buyingOptions": ["AUCTION"],
    "itemEndDate": "2026-12-04T16:30:00.000Z",
    "shippingOptions": [{"shippingCostType": "FIXED", "shippingCost": {"value": "18.40", "currency": "USD"}}],
    "condition": "Used",
    "seller": {"username": "boardhouse", "feedbackPercentage": "99.1", "feedbackScore": 812},
    "itemLocation": {"postalCode": "303**", "country": "US"},
    "itemWebUrl": "https://www.ebay.com/itm/326012345678?hash=item4be",
}

# What getItemByLegacyId returns for a Buy It Now listing (field names from eBay's Browse API contract).
LISTING = {
    "itemId": "v1|126012345678|0",
    "legacyItemId": "126012345678",
    "title": "Supermicro X10DRi Dual Xeon E5-2600 v3/v4 ATX Motherboard w/ IO Shield",
    "price": {"value": "129.95", "currency": "USD"},
    "categoryPath": "Computers/Tablets & Networking|Computer Components & Parts|Motherboards",
    "condition": "Used",
    "conditionDescription": "Pulled from a working server. Tested, BIOS 3.4. No bent pins.",
    "buyingOptions": ["FIXED_PRICE", "BEST_OFFER"],
    "itemLocation": {"city": "Chattanooga", "stateOrProvince": "Tennessee", "postalCode": "374**", "country": "US"},
    "image": {"imageUrl": "https://i.ebayimg.com/images/g/a/s-l1600.jpg"},
    "additionalImages": [{"imageUrl": "https://i.ebayimg.com/images/g/b/s-l1600.jpg"},
                         {"imageUrl": "https://i.ebayimg.com/images/g/c/s-l1600.jpg"}],
    "seller": {"username": "serverpartsdepot", "feedbackPercentage": "99.6", "feedbackScore": 48213},
    "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK", "estimatedAvailableQuantity": 4,
                                 "estimatedSoldQuantity": 23, "deliveryOptions": ["SHIP_TO_HOME"]}],
    "shippingOptions": [
        {"shippingServiceCode": "UPS Ground", "shippingCarrierCode": "UPS", "type": "Standard Shipping",
         "shippingCost": {"value": "14.85", "currency": "USD"}, "shippingCostType": "CALCULATED",
         "minEstimatedDeliveryDate": "2026-12-05T08:00:00.000Z", "maxEstimatedDeliveryDate": "2026-12-09T08:00:00.000Z"},
        {"shippingServiceCode": "USPS Priority Mail", "shippingCarrierCode": "USPS", "type": "Expedited Shipping",
         "shippingCost": {"value": "22.10", "currency": "USD"}, "shippingCostType": "CALCULATED"},
    ],
    "returnTerms": {"returnsAccepted": True, "refundMethod": "MONEY_BACK", "returnShippingCostPayer": "BUYER",
                    "returnPeriod": {"value": 30, "unit": "CALENDAR_DAY"}},
    "localizedAspects": [
        {"type": "STRING", "name": "Brand", "value": "Supermicro"},
        {"type": "STRING", "name": "Socket Type", "value": "LGA 2011-3"},
        {"type": "STRING", "name": "Form Factor", "value": "ATX"},
        {"type": "STRING", "name": "Memory Type", "value": "DDR4 ECC"},
    ],
    "description": "<style>p{color:red}</style><div><h2>Supermicro X10DRi</h2><p>Board only &amp; IO shield."
                   "<br>No CPU, no RAM.</p><script>track()</script><!-- template v2 --></div>",
    "itemWebUrl": "https://www.ebay.com/itm/126012345678?hash=item1d5",
}

LOTS = [
    {"itemName": "DELL R740 SERVER", "lotInfo": "<p>Dell R740 Server, various sizes</p>", "aucEndDt": "2026-11-27",
     "propertyCity": "CORVALLIS ", "propertyState": "OR", "saleNo": "S1", "lotNo": "008", "itemDescURL": "https://x/1"},
    {"itemName": "2012 Flat Rack Trailer", "lotInfo": "trailer", "aucEndDt": "2026-12-01",
     "propertyCity": "Roswell", "propertyState": "NM", "saleNo": "S2", "lotNo": "001", "itemDescURL": "https://x/2"},
    {"itemName": "2019 Ford F-150", "lotInfo": "pickup with ladder rack &amp; toolbox", "aucEndDt": "2026-11-25",
     "propertyCity": "Denver", "propertyState": "CO", "saleNo": "S3", "lotNo": "002", "itemDescURL": "https://x/3"},
    {"itemName": "Cisco switches", "lotInfo": None, "aucEndDt": "2026-11-26",
     "propertyCity": "Perry Point", "propertyState": "MD", "saleNo": "S4", "lotNo": "003", "itemDescURL": "https://x/4"},
]


class ShapeEbayItem(unittest.TestCase):
    def test_single_drive(self):
        o = deals.shape_ebay_item(DRIVE)
        self.assertEqual(o["shipping"], 12.5)  # the cheapest shipping option
        self.assertEqual(o["total"], 152.49)
        self.assertEqual(o["capacity_tb"], 12.0)
        self.assertEqual(o["usd_per_tb"], 12.71)
        self.assertFalse(o["multi_unit_listing"])
        self.assertEqual(o["url"], "https://www.ebay.com/itm/123")  # tracking query dropped
        self.assertEqual(o["location"], "Austin, Texas, US")

    def test_lots_get_no_per_tb_price(self):
        for title in ("Lot of 10 WD 14TB SAS drives", "4x 16TB Seagate Exos", "16TB Exos x4", "14TB HDD qty 5", "5 pcs 12TB"):
            o = deals.shape_ebay_item({"title": title, "price": {"value": "800"}})
            self.assertTrue(o["multi_unit_listing"], title)
            self.assertIsNone(o["usd_per_tb"], title)

    def test_no_capacity_no_shipping(self):
        o = deals.shape_ebay_item({"title": "Supermicro X12SPi-TF motherboard", "price": {"value": "610.00"}})
        self.assertIsNone(o["capacity_tb"])
        self.assertIsNone(o["shipping"])
        self.assertEqual(o["total"], 610.0)

    def test_decimal_capacity_is_not_misread(self):
        self.assertEqual(deals.shape_ebay_item({"title": "1.2TB SAS 10K", "price": {"value": "20"}})["capacity_tb"], 1.2)

    def test_missing_price(self):
        o = deals.shape_ebay_item({"title": "12TB drive"})
        self.assertIsNone(o["total"])
        self.assertIsNone(o["usd_per_tb"])


class EbaySearch(unittest.TestCase):
    def setUp(self):
        deals._token.update(value="", expires=0.0)

    def test_params(self):
        p = deals.ebay_search_params("12TB SAS", "used", min_price=50, max_price=0, limit=500)
        self.assertEqual(p["limit"], 50)
        self.assertEqual(p["sort"], "price")
        self.assertIn("buyingOptions:{FIXED_PRICE}", p["filter"])
        self.assertIn("itemLocationCountry:US", p["filter"])
        self.assertIn("price:[50..],priceCurrency:USD", p["filter"])
        self.assertNotIn("7000", p["filter"])  # "for parts" is never searched
        self.assertNotIn("price:", deals.ebay_search_params("x")["filter"])

    def test_summary_ignores_lots(self):
        items = [{"total": t, "multi_unit_listing": m} for t, m in ((10, True), (100, False), (120, False), (None, False))]
        self.assertEqual(
            deals.summarize_ebay(items), {"lowest_total": 100, "median_of_cheapest_5": 110.0, "single_unit_listings": 2}
        )
        self.assertIsNone(deals.summarize_ebay([])["lowest_total"])

    def test_not_configured(self):
        with mock.patch.dict(os.environ, {"EBAY_CLIENT_ID": "", "EBAY_CLIENT_SECRET": ""}):
            self.assertIn("not configured", deals.ebay_search("12TB SAS")["error"])

    def test_search_gets_a_token_once_and_shapes_results(self):
        calls = []

        def fake(url, **kw):
            calls.append((url, kw))
            if url == deals.EBAY_TOKEN_URL:
                return {"access_token": "tok", "expires_in": 7200}
            return {"total": 321, "itemSummaries": [DRIVE]}

        env = {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "secret"}
        with mock.patch.dict(os.environ, env), mock.patch.object(deals, "get_json", fake):
            first = deals.ebay_search("12TB SAS")
            deals.ebay_search("14TB SAS")
        self.assertEqual([u == deals.EBAY_TOKEN_URL for u, _ in calls], [True, False, False])
        self.assertEqual(calls[0][1]["headers"]["Authorization"], "Basic aWQ6c2VjcmV0")  # base64("id:secret")
        self.assertEqual(calls[1][1]["headers"]["Authorization"], "Bearer tok")
        self.assertEqual(calls[1][1]["headers"]["X-EBAY-C-MARKETPLACE-ID"], "EBAY_US")
        self.assertEqual(first["matches_on_ebay"], 321)
        self.assertEqual(first["summary"]["lowest_total"], 152.49)

    def test_auction_params(self):
        p = deals.ebay_search_params("X10DRi", "used", max_price=80, listing_type="auction")
        self.assertIn("buyingOptions:{AUCTION}", p["filter"])
        self.assertNotIn("FIXED_PRICE", p["filter"])
        self.assertEqual(p["sort"], "endingSoonest")
        self.assertIn("itemLocationCountry:US", p["filter"])  # still US only
        self.assertIn("price:[..80],priceCurrency:USD", p["filter"])
        self.assertNotIn("7000", p["filter"])  # "for parts" is not searched for auctions either
        self.assertEqual(deals.ebay_search_params("x")["sort"], "price")  # the default is unchanged

    def test_non_us_is_opt_in(self):
        p = deals.ebay_search_params("x", include_non_us=True)
        self.assertNotIn("itemLocationCountry", p["filter"])
        self.assertIn("deliveryCountry:US", p["filter"])  # it must still ship to the US
        abroad = dict(DRIVE, itemLocation={"city": "Shenzhen", "country": "CN"})
        self.assertTrue(deals.shape_ebay_item(abroad)["outside_us"])
        self.assertFalse(deals.shape_ebay_item(DRIVE)["outside_us"])
        self.assertIsNone(deals.shape_ebay_item({"title": "x"})["outside_us"])  # no country given: not guessed

    def test_auction_is_shaped_as_a_bid_not_a_price(self):
        a = deals.shape_ebay_auction(AUCTION, now=NOW)
        self.assertEqual((a["current_bid"], a["price_kind"], a["bid_count"]), (41.0, "current_bid", 7))
        self.assertEqual(a["ends"], "2026-12-04T16:30:00Z")
        self.assertEqual(a["time_remaining"], "2d 4h")
        self.assertEqual((a["shipping"], a["current_bid_plus_shipping"]), (18.4, 59.4))
        self.assertEqual(a["location"], "US")
        self.assertFalse(a["outside_us"])
        self.assertIsNone(a["buy_it_now_price"])  # cannot be bought outright
        self.assertEqual(a["url"], "https://www.ebay.com/itm/326012345678")
        for key in ("price", "total", "usd_per_tb"):  # nothing that reads as an asking price
            self.assertNotIn(key, a)
        self.assertEqual(deals.shape_ebay_item(DRIVE)["price_kind"], "asking")

    def test_auction_with_buy_it_now_and_no_end_date(self):
        both = dict(AUCTION, buyingOptions=["AUCTION", "FIXED_PRICE"], price={"value": "150.00"}, bidCount=0)
        del both["itemEndDate"]
        a = deals.shape_ebay_auction(both, now=NOW)
        self.assertEqual((a["current_bid"], a["buy_it_now_price"], a["bid_count"]), (41.0, 150.0, 0))
        self.assertIsNone(a["ends"])
        self.assertIsNone(a["time_remaining"])

    def test_time_remaining(self):
        def at(**kw):
            return deals._remaining(NOW + datetime.timedelta(**kw), NOW)

        self.assertEqual(at(hours=3, minutes=12, seconds=40), "3h 12m")
        self.assertEqual(at(minutes=12), "12m")
        self.assertEqual(at(seconds=20), "under 1m")
        self.assertEqual(at(seconds=-5), "ended")
        self.assertIsNone(deals._remaining(deals._when("soon"), NOW))

    def test_summary_ignores_auction_bids(self):
        asking = [deals.shape_ebay_item(dict(DRIVE, price={"value": v})) for v in ("100", "120", "140")]
        bids = [deals.shape_ebay_auction(dict(AUCTION, currentBidPrice={"value": "0.99"}), now=NOW)]
        bids.append({"price_kind": "current_bid", "total": 1.0, "multi_unit_listing": False})  # even with a total
        self.assertEqual(deals.summarize_ebay(asking + bids), deals.summarize_ebay(asking))
        self.assertEqual(deals.summarize_ebay(asking)["lowest_total"], 112.5)
        self.assertEqual(deals.summarize_ebay(bids)["single_unit_listings"], 0)

    def search(self, **kw):
        """ebay_search against a fake eBay; returns (result, the search URLs requested)."""
        urls = []
        later = dict(AUCTION, title="ends later", itemEndDate="2026-12-09T01:00:00.000Z")
        undated = {k: v for k, v in AUCTION.items() if k != "itemEndDate"}

        def fake(url, **_):
            if url == deals.EBAY_TOKEN_URL:
                return {"access_token": "tok", "expires_in": 7200}
            urls.append(url)
            if "AUCTION" in url:
                return {"total": 3, "itemSummaries": [undated, later, AUCTION]}
            return {"total": 321, "itemSummaries": [DRIVE]}

        env = {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "secret"}
        with mock.patch.dict(os.environ, env), mock.patch.object(deals, "get_json", fake):
            return deals.ebay_search("X10DRi", **kw), urls

    def test_default_search_is_still_buy_it_now_only(self):
        r, urls = self.search()
        self.assertEqual(len(urls), 1)
        self.assertIn("FIXED_PRICE", urls[0])
        self.assertNotIn("auctions", r)
        self.assertEqual((r["matches_on_ebay"], r["returned"], r["summary"]["lowest_total"]), (321, 1, 152.49))

    def test_auction_search(self):
        r, urls = self.search(listing_type="auction")
        self.assertEqual(len(urls), 1)
        self.assertIn("AUCTION", urls[0])
        self.assertIn("sort=endingSoonest", urls[0])
        for key in ("items", "summary"):  # no asking prices were searched, so none are implied
            self.assertNotIn(key, r)
        ends = [a["ends"] for a in r["auctions"]["items"]]
        self.assertEqual(ends, ["2026-12-04T16:30:00Z", "2026-12-09T01:00:00Z", None])  # soonest first
        self.assertEqual((r["auctions"]["matches_on_ebay"], r["auctions"]["returned"]), (3, 3))
        self.assertIn("not a price", r["auctions"]["note"])

    def test_both_keeps_asking_prices_and_bids_apart(self):
        r, urls = self.search(listing_type="both")
        self.assertEqual(len(urls), 2)
        self.assertEqual({i["price_kind"] for i in r["items"]}, {"asking"})
        self.assertEqual({a["price_kind"] for a in r["auctions"]["items"]}, {"current_bid"})
        # the summary is the Buy It Now one: three 41.00 bids did not move it
        self.assertEqual(r["summary"], {"lowest_total": 152.49, "median_of_cheapest_5": 152.49, "single_unit_listings": 1})
        self.assertIn("listing_type must be", self.search(listing_type="sold")[0]["error"])

    def test_api_error_is_returned_not_raised(self):
        env = {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "secret"}
        with mock.patch.dict(os.environ, env), mock.patch.object(deals, "get_json", side_effect=FetchError("HTTP 500")):
            self.assertEqual(deals.ebay_search("x"), {"error": "HTTP 500"})
            self.assertIn("condition must be", deals.ebay_search("x", "broken")["error"])


class EbayItem(unittest.TestCase):
    ENV = {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "secret"}

    def setUp(self):
        deals._token.update(value="", expires=0.0)

    def open(self, item, answer, **kw):
        """ebay_item against a fake eBay; returns (result, the item requests as (url, headers))."""
        calls = []

        def fake(url, **got):
            if url == deals.EBAY_TOKEN_URL:
                return {"access_token": "tok", "expires_in": 7200}
            calls.append((url, got["headers"]))
            reply = answer(url) if callable(answer) else answer
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(deals, "get_json", fake):
            return deals.ebay_item(item, **kw), calls

    def test_item_number_from_a_number_or_a_url(self):
        ref = deals.parse_ebay_item_ref
        legacy = {"legacy_item_id": "126012345678"}
        for given in (
            "126012345678",
            " 126012345678 ",
            "https://www.ebay.com/itm/126012345678",
            "https://www.ebay.com/itm/126012345678?hash=item1d5&_trkparms=x",
            "https://www.ebay.com/itm/Supermicro-X10DRi-Motherboard/126012345678?epid=9",
            "http://ebay.com/itm/126012345678/",
            "www.ebay.com/itm/126012345678",
            "https://www.ebay.co.uk/itm/126012345678",
        ):
            self.assertEqual(ref(given), legacy, given)
        self.assertEqual(
            ref("https://www.ebay.com/itm/126012345678?var=426012345001"),
            {"legacy_item_id": "126012345678", "legacy_variation_id": "426012345001"},
        )
        self.assertEqual(ref("https://www.ebay.com/itm/126012345678?var=0"), legacy)
        self.assertEqual(ref("v1|126012345678|0"), {"item_id": "v1|126012345678|0"})
        for given in ("", "X10DRi", "12345", "https://www.ebay.com/sch/i.html?_nkw=126012345678",
                      "https://example.com/itm/126012345678", "https://notebay.com/itm/126012345678"):
            self.assertIsNone(ref(given), given)

    def test_listing_is_shaped(self):
        o = deals.shape_ebay_listing(LISTING, now=NOW)
        self.assertEqual((o["price"], o["price_kind"], o["currency"]), (129.95, "asking", "USD"))
        self.assertEqual(o["buying_options"], ["FIXED_PRICE", "BEST_OFFER"])
        self.assertEqual(o["condition"], "Used")
        self.assertIn("No bent pins", o["condition_description"])
        self.assertEqual((o["quantity_available"], o["quantity_sold"]), (4, 23))
        self.assertEqual((o["shipping"], o["total"]), (14.85, 144.8))  # the cheapest option
        self.assertEqual(
            o["shipping_options"][0],
            {"service": "UPS Ground", "carrier": "UPS", "speed": "Standard Shipping", "cost": 14.85,
             "cost_type": "CALCULATED", "estimated_delivery": "2026-12-05 to 2026-12-09"},
        )
        self.assertEqual(o["location"], "Chattanooga, Tennessee, US")
        self.assertEqual((o["seller"], o["seller_feedback_pct"], o["seller_feedback_count"]), ("serverpartsdepot", "99.6", 48213))
        self.assertEqual((o["returns_accepted"], o["return_period"], o["return_shipping_paid_by"]), (True, "30 calendar days", "BUYER"))
        self.assertEqual(o["specifics"]["Socket Type"], "LGA 2011-3")
        self.assertEqual(len(o["specifics"]), 4)
        # tags, the style sheet, the script and the comment are gone; entities are decoded
        self.assertEqual(o["description"], "Supermicro X10DRi Board only & IO shield. No CPU, no RAM.")
        self.assertFalse(o["description_truncated"])
        self.assertEqual(o["image_count"], 3)
        self.assertEqual(o["url"], "https://www.ebay.com/itm/126012345678")
        for key in ("bid_count", "time_remaining", "ends", "ended", "current_bid"):  # not an auction
            self.assertNotIn(key, o)

    def test_long_description_is_cut_and_says_so(self):
        o = deals.shape_ebay_listing(dict(LISTING, description="<p>" + "word " * 1000 + "</p>"), now=NOW)
        self.assertLessEqual(len(o["description"]), deals.DESCRIPTION_LIMIT)
        self.assertTrue(o["description_truncated"])
        self.assertEqual(o["description_length"], 4999)

    def test_missing_fields_are_not_stated_not_guessed(self):
        o = deals.shape_ebay_listing({"title": "Bare listing", "price": {"value": "10.00"}, "buyingOptions": ["FIXED_PRICE"]}, now=NOW)
        for key in ("condition", "shipping", "location", "seller", "seller_feedback_pct", "returns_accepted", "description"):
            self.assertEqual(o[key], "not stated", key)
        for key in ("total", "specifics", "shipping_options", "quantity_available", "outside_us", "condition_description"):
            self.assertNotIn(key, o)
        self.assertEqual(o["image_count"], 0)
        self.assertFalse(deals.shape_ebay_listing(dict(LISTING, returnTerms={"returnsAccepted": False}), now=NOW)["returns_accepted"])
        many = dict(LISTING, estimatedAvailabilities=[{"availabilityThresholdType": "MORE_THAN", "availabilityThreshold": 10}])
        self.assertEqual(deals.shape_ebay_listing(many, now=NOW)["quantity_available"], "more than 10")
        nothing = deals.shape_ebay_listing({}, now=NOW)
        self.assertEqual((nothing["price"], nothing["price_kind"]), ("not stated", "not stated"))

    def test_auction_listing_price_is_a_bid(self):
        auction = dict(
            LISTING, buyingOptions=["AUCTION"], price={"value": "55.00", "currency": "USD"},
            currentBidPrice={"value": "55.00", "currency": "USD"}, minimumPriceToBid={"value": "56.00"},
            bidCount=9, itemEndDate="2026-12-02T15:12:00.000Z",
        )
        o = deals.shape_ebay_listing(auction, now=NOW)
        self.assertEqual((o["price"], o["price_kind"], o["bid_count"], o["minimum_next_bid"]), (55.0, "current_bid", 9, 56.0))
        self.assertEqual((o["ends"], o["time_remaining"]), ("2026-12-02T15:12:00Z", "3h 12m"))
        self.assertNotIn("total", o)  # a bid plus shipping is not a total price
        self.assertNotIn("ended", o)
        over = deals.shape_ebay_listing(dict(auction, itemEndDate="2026-12-01T15:12:00.000Z"), now=NOW)
        self.assertEqual((over["time_remaining"], over["ended"]), ("ended", True))
        # an auction that can still be bought outright: the price is the asking one, the bid is beside it
        outright = deals.shape_ebay_listing(dict(auction, buyingOptions=["AUCTION", "FIXED_PRICE"], price={"value": "150.00"}), now=NOW)
        self.assertEqual((outright["price"], outright["price_kind"], outright["current_bid"]), (150.0, "asking", 55.0))

    def test_tool_looks_the_item_up_by_its_number(self):
        r, calls = self.open("https://www.ebay.com/itm/126012345678?hash=item1d5", LISTING)
        url, headers = calls[0]
        self.assertEqual(url, "https://api.ebay.com/buy/browse/v1/item/get_item_by_legacy_id?legacy_item_id=126012345678")
        self.assertEqual(headers, {"Authorization": "Bearer tok", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
        self.assertEqual((r["title"], r["price_kind"]), (LISTING["title"], "asking"))
        self.assertNotIn("shipping_note", r)

    def test_tool_passes_a_zip_and_says_when_one_is_needed(self):
        unpriced = {k: v for k, v in LISTING.items() if k != "shippingOptions"}
        r, _ = self.open("126012345678", unpriced)
        self.assertEqual(r["shipping"], "not stated")
        self.assertIn("ship_to_zip", r["shipping_note"])
        r, calls = self.open("126012345678", LISTING, ship_to_zip="30301")
        self.assertEqual(calls[0][1]["X-EBAY-C-ENDUSERCTX"], "contextualLocation=country%3DUS%2Czip%3D30301")
        self.assertIn("5-digit", self.open("126012345678", LISTING, ship_to_zip="Atlanta")[0]["error"])

    def test_tool_opens_a_browse_item_id(self):
        _, calls = self.open("v1|126012345678|426012345001", LISTING)
        self.assertEqual(calls[0][0], "https://api.ebay.com/buy/browse/v1/item/v1%7C126012345678%7C426012345001")

    def test_not_found_and_ended(self):
        body = '{"errors":[{"errorId":11003,"domain":"API_BROWSE","category":"REQUEST","message":"The specified legacy item ID was not found."}]}'
        r, _ = self.open("126012345678", FetchError("HTTP 404 from api.ebay.com: " + body, status=404, body=body))
        self.assertIn("no available listing 126012345678", r["error"])
        self.assertIn("ended and been removed", r["error"])
        gone = '{"errors":[{"errorId":11004,"message":"The item is not available for purchase."}]}'
        r, _ = self.open("126012345678", FetchError("HTTP 400 from api.ebay.com: " + gone, status=400, body=gone))
        self.assertIn("ended or sold out", r["error"])
        r, _ = self.open("126012345678", FetchError("HTTP 404 from api.ebay.com: ", status=404))
        self.assertIn("no available listing", r["error"])
        r, _ = self.open("126012345678", FetchError("HTTP 500 from api.ebay.com: oops", status=500, body="oops"))
        self.assertEqual(r, {"error": "HTTP 500 from api.ebay.com: oops"})  # anything else is passed on as it is

    def test_listing_with_variations_lists_them(self):
        body = '{"errors":[{"errorId":11006,"message":"The legacy ID is invalid. Use ... to get the item group details."}]}'

        def ram(n, size, usd):
            return {
                "itemId": f"v1|126012345678|{n}", "title": "Samsung DDR4 ECC RDIMM", "price": {"value": usd},
                "localizedAspects": [{"name": "Brand", "value": "Samsung"}, {"name": "Capacity", "value": size}],
            }

        def answer(url):
            if "get_items_by_item_group" in url:
                return {"items": [ram(1, "16 GB", "24.00"), ram(2, "32 GB", "49.00")]}
            return FetchError("HTTP 400 from api.ebay.com: " + body, status=400, body=body)

        r, calls = self.open("126012345678", answer)
        self.assertTrue(calls[1][0].endswith("/item/get_items_by_item_group?item_group_id=126012345678"))
        self.assertEqual(
            r["variations"][1],
            {"item_id": "v1|126012345678|2", "title": "Samsung DDR4 ECC RDIMM", "price": 49.0, "price_kind": "asking",
             "specifics": {"Capacity": "32 GB"}},  # only what differs between the variations
        )

    def test_bad_input_and_not_configured(self):
        r, calls = self.open("X10DRi motherboard", LISTING)
        self.assertIn("item must be an eBay item number", r["error"])
        self.assertEqual(calls, [])  # nothing was requested
        with mock.patch.dict(os.environ, {"EBAY_CLIENT_ID": "", "EBAY_CLIENT_SECRET": ""}):
            self.assertIn("not configured", deals.ebay_item("126012345678")["error"])

    def test_only_reads_and_only_from_the_ebay_api(self):
        seen = []

        def fake(url, **kw):
            seen.append((url, kw.get("data")))
            if url == deals.EBAY_TOKEN_URL:
                return {"access_token": "tok", "expires_in": 7200}
            return {"itemSummaries": []} if "item_summary" in url else LISTING

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(deals, "get_json", fake):
            deals.ebay_search("x", listing_type="both")
            deals.ebay_item("126012345678", ship_to_zip="30301")
        self.assertEqual(len(seen), 4)
        for url, data in seen:
            self.assertTrue(url.startswith("https://api.ebay.com/"), url)
            self.assertEqual(data is not None, url == deals.EBAY_TOKEN_URL, url)  # only the token request posts


class GsaAuctions(unittest.TestCase):
    def test_whole_word_match_and_order(self):
        found, total = deals.match_gsa_lots(LOTS, ["rack", "Dell R740", "switches"])
        self.assertEqual(total, 4)
        # name matches first, soonest close first; description-only matches last
        self.assertEqual([f["name"] for f in found], ["Cisco switches", "DELL R740 SERVER", "2012 Flat Rack Trailer", "2019 Ford F-150"])
        self.assertEqual(found[-1]["matched_in_description_only"], ["rack"])
        self.assertEqual(found[1]["pickup"], "CORVALLIS, OR")

    def test_partial_words_do_not_match(self):
        self.assertEqual(deals.match_gsa_lots(LOTS, ["switch"])[1], 0)  # "switches" is another word
        self.assertEqual(deals.match_gsa_lots(LOTS, ["R74"])[1], 0)

    def test_names_only_state_and_limit(self):
        self.assertEqual(deals.match_gsa_lots(LOTS, ["rack"], search_description=False)[1], 1)
        self.assertEqual(deals.match_gsa_lots(LOTS, ["rack"], state="co")[0][0]["name"], "2019 Ford F-150")
        found, total = deals.match_gsa_lots(LOTS, ["rack", "Dell R740", "switches"], limit=2)
        self.assertEqual((len(found), total), (2, 4))

    def test_description_is_cleaned(self):
        found, _ = deals.match_gsa_lots(LOTS, ["rack"], state="CO")
        self.assertEqual(found[0]["description"], "pickup with ladder rack & toolbox")

    def test_tool(self):
        deals._gsa.update(lots=[], fetched=0.0)
        with mock.patch.object(deals, "get_json", return_value={"Results": LOTS}) as fake:
            r = deals.gsa_auctions_search(["Dell R740"])
            deals.gsa_auctions_search(["rack"])  # served from the cache
        self.assertEqual(fake.call_count, 1)
        self.assertEqual((r["active_lots_checked"], r["matching"]), (4, 1))
        self.assertIn("at least one keyword", deals.gsa_auctions_search([" "])["error"])
        deals._gsa.update(lots=[], fetched=0.0)
        with mock.patch.object(deals, "get_json", side_effect=FetchError("HTTP 429 from api.gsa.gov")):
            self.assertIn("429", deals.gsa_auctions_search(["x"])["error"])


if __name__ == "__main__":
    unittest.main()
