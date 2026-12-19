import asyncio
import os
import unittest
from unittest.mock import patch

import httpx

from catalog.sources.wb_details import BasketRoutes, WildberriesDetails, WB_ROUTES, description_from_card
from catalog.errors import SourceError


class WildberriesDescriptionTest(unittest.TestCase):
    def test_route_uses_correct_volume_and_part(self):
        routes = BasketRoutes({"origin": {"mediabasket_route_map": [{"hosts": [
            {"vol_range_from": 1008, "vol_range_to": 1061, "host": "basket-06.wbbasket.ru"},
            {"vol_range_from": 720, "vol_range_to": 1007, "host": "basket-05.wbbasket.ru"},
        ]}]}})
        self.assertEqual(routes.card_url(100016242),
                         "https://basket-05.wbbasket.ru/vol1000/part100016/100016242/info/ru/card.json")
        with self.assertRaises(SourceError):
            routes.card_url(106200000)

    def test_card_id_must_match_and_missing_description_is_allowed(self):
        self.assertEqual(description_from_card({"nm_id": 1, "description": " Хлопок\x00 "}, 1), "Хлопок")
        self.assertIsNone(description_from_card({"nm_id": 1}, 1))
        with self.assertRaises(SourceError):
            description_from_card({"nm_id": 2, "description": "Другой товар"}, 1)


class WildberriesDetailRequestsTest(unittest.IsolatedAsyncioTestCase):
    routes = {"origin": {"mediabasket_route_map": [{"hosts": [
        {"vol_range_from": 0, "vol_range_to": 0, "host": "basket-01.wbbasket.ru"},
        {"vol_range_from": 1, "vol_range_to": 1, "host": "basket-02.wbbasket.ru"},
    ]}]}}

    async def test_other_basket_runs_while_first_is_busy_and_results_stay_ordered(self):
        second_started = asyncio.Event()
        starts = {}
        route_requests = 0

        async def respond(request):
            nonlocal route_requests
            if str(request.url) == WB_ROUTES:
                route_requests += 1
                await asyncio.sleep(0)
                return httpx.Response(200, json=self.routes)
            sku = int(request.url.path.split("/")[-4])
            starts[sku] = asyncio.get_running_loop().time()
            if sku == 1:
                await asyncio.wait_for(second_started.wait(), 2)
            elif sku == 100001:
                second_started.set()
            return httpx.Response(200, json={"nm_id": sku, "description": str(sku)})

        with patch.dict(os.environ, WB_DETAIL_RPS="20"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                details = WildberriesDetails(client)
                page = await details.batch_details(["1", "2", "100001"])
                await details.batch_details(["3"])
        self.assertEqual(route_requests, 1)
        self.assertEqual([p.description for p in page], ["1", "2", "100001"])
        self.assertEqual(list(starts), [1, 100001, 2, 3])
        self.assertGreaterEqual(starts[100001] - starts[1], 0.045)
        self.assertGreaterEqual(starts[2] - starts[1], 0.195)
        self.assertGreaterEqual(starts[3] - starts[2], 0.195)

    async def test_rate_limit_aborts_page_and_cancels_other_basket(self):
        cancelled = asyncio.Event()

        async def respond(request):
            if str(request.url) == WB_ROUTES:
                return httpx.Response(200, json=self.routes)
            if request.url.host == "basket-02.wbbasket.ru":
                return httpx.Response(429)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.dict(os.environ, WB_DETAIL_RPS="50"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                details = WildberriesDetails(client)
                with self.assertRaises(SourceError) as error:
                    await asyncio.wait_for(details.batch_details(["1", "100001"]), 2)
        self.assertEqual(error.exception.http_status, 429)
        self.assertTrue(cancelled.is_set())

    async def test_timeout_and_invalid_json_have_distinct_errors(self):
        async def timed_out(request):
            raise httpx.ReadTimeout("timeout", request=request)

        for respond, message in (
            (timed_out, "Сетевая ошибка ReadTimeout"),
            (lambda request: httpx.Response(200, text="invalid JSON"), "не вернул ожидаемый JSON"),
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.assertRaisesRegex(SourceError, message):
                    await WildberriesDetails(client).detail("1")

    def test_invalid_rate_fails_before_network_request(self):
        for value in ("0", "51", "bad"):
            with self.subTest(value=value), patch.dict(os.environ, WB_DETAIL_RPS=value):
                with self.assertRaisesRegex(SourceError, "WB_DETAIL_RPS"):
                    WildberriesDetails(None)
