import json
import unittest
from decimal import Decimal
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

from selenium.common.exceptions import JavascriptException, TimeoutException, WebDriverException
from urllib3.exceptions import ReadTimeoutError

from catalog.sources.aliexpress_browser import AliExpressBrowser, search_url
from catalog.sources.aliexpress import decode_page, page_products
from catalog.errors import SourceError, StorefrontPause
from cli import retry_delay


def response_entry(url, status, resource_type="Document", headers=None):
    return {"message": json.dumps({"message": {
        "method": "Network.responseReceived",
        "params": {"type": resource_type, "response": {"url": url, "status": status, "headers": headers or {}}},
    }})}


class StorefrontTest(unittest.TestCase):
    def test_tab_crash_restarts_once_and_keeps_price_probe(self):
        broken, ready = Mock(), Mock()
        broken.get.side_effect = WebDriverException("tab crashed\nStack trace")
        ready.get_log.return_value = []
        ready.current_url = url = search_url("", 0, 1387, 1, 5, "price_asc")
        ready.execute_script.return_value = {"productsFeed": {"productsV2": []}}
        with patch.object(AliExpressBrowser, "open_driver", side_effect=[broken, ready]) as open_driver:
            browser = AliExpressBrowser()
            with self.assertLogs("catalog.sources.aliexpress_browser", level="WARNING") as logs:
                data = browser.search("", 0, 1387, 1, 5, "price_asc")
            browser.close()
        self.assertEqual(open_driver.call_count, 2)
        self.assertEqual(data, ready.execute_script.return_value)
        broken.get.assert_called_once_with(url)
        broken.service.stop.assert_called_once()
        ready.get.assert_called_once_with(url)
        self.assertIn("tab crashed", logs.output[0])
        self.assertIn("категория 5", logs.output[0])
        self.assertIn("1386.99", logs.output[0])

    def test_second_navigation_failure_has_reason_and_no_third_attempt(self):
        drivers = [Mock(), Mock()]
        for driver in drivers:
            driver.get.side_effect = WebDriverException(
                "unknown error: net::ERR_CONNECTION_RESET https://example.org/?private=hidden\nStack trace")
        with patch.object(AliExpressBrowser, "open_driver", side_effect=drivers) as open_driver:
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "ERR_CONNECTION_RESET") as caught:
                browser.search("", 0, 700, 1, 5, "price_asc")
            browser.close()
        self.assertEqual(open_driver.call_count, 2)
        self.assertNotIn("hidden", str(caught.exception))
        self.assertNotIn("Stack trace", str(caught.exception))

    def test_script_error_is_reported_without_restarting_browser(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.get_log.return_value = []
            driver.current_url = search_url("", 0, None, 1, 5)
            driver.execute_script.side_effect = JavascriptException("bad widget")
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "bad widget"):
                browser.search("", 0, None, 1, 5)
            browser.close()
            open_driver.assert_called_once()

    def test_aliexpress_keeps_ruble_listing_and_sales_label(self):
        display = {"title": "Наушники", "price": {"value": 900, "currency": "RUB"}, "salesCount": "600 купили"}
        item = {
            "properties": {"id": "123", "sourceId": 1, "preselectSkuId": "456"},
            "pdpInfo": {"preloadedData": display},
        }
        data = {"data": {"productsFeed": {"productsV2": [{"snippetContainer": {"itemData": item}}]}}}
        product, = page_products(decode_page(data), None)
        self.assertEqual((product.external_id, product.price, product.price_band), ("1_123", Decimal(900), 1))
        self.assertIsNone(product.sales_units)
        self.assertEqual(json.loads(product.attributes)["sales_label"], "600 купили")
        display["price"]["currency"] = "USD"
        self.assertEqual(list(page_products(decode_page(data), None)), [None])

    def test_aliexpress_public_search_keeps_filters_on_next_page(self):
        url = urlsplit(search_url("Наушники", 900, 2200, 2))
        self.assertEqual((url.hostname, url.path), ("aliexpress.ru", "/wholesale"))
        self.assertEqual(parse_qs(url.query), {
            "SearchText": ["Наушники"], "minPrice": ["900"], "maxPrice": ["2199.99"], "page": ["2"],
        })

    def test_aliexpress_stops_on_rate_limit(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.current_url = "https://aliexpress.ru/wholesale"
            driver.get_log.side_effect = [[], [{"message": json.dumps({"message": {
                "method": "Network.responseReceived",
                "params": {"type": "Document", "response": {
                    "url": "https://aliexpress.ru/wholesale", "status": 429,
                }},
            }})}]]
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "HTTP 429"):
                browser.search("Наушники", 900, 2200, 2)
            driver.get.assert_called_once()
            driver.execute_script.assert_not_called()
            open_driver.assert_called_once()
            browser.close()
            driver.quit.assert_called_once()

    def test_chromedriver_timeout_repeats_current_page_once(self):
        stalled = Mock()
        stalled.get_log.side_effect = [[], ReadTimeoutError(None, "/session/test/log", "timed out")]
        ready = Mock()
        ready.get_log.return_value = []
        ready.current_url = url = search_url("", 0, 18343, 2, native_id=327)
        ready.execute_script.return_value = {"productsFeed": {"productsV2": []}}

        with patch.object(AliExpressBrowser, "open_driver", side_effect=[stalled, ready]) as open_driver:
            browser = AliExpressBrowser()
            self.assertEqual(browser.search("", 0, 18343, 2, native_id=327), ready.execute_script.return_value)
            self.assertEqual(open_driver.call_count, 2)
            stalled.get.assert_called_once_with(url)
            stalled.service.stop.assert_called_once()
            stalled.quit.assert_not_called()
            ready.get.assert_called_once_with(url)
            browser.close()

    def test_second_chromedriver_timeout_is_a_source_error(self):
        first, second = Mock(), Mock()
        for driver in (first, second):
            driver.get_log.side_effect = ReadTimeoutError(None, "/session/test/log", "timed out")

        with patch.object(AliExpressBrowser, "open_driver", side_effect=[first, second]) as open_driver:
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "локальный ChromeDriver повторно не ответил"):
                browser.search("Наушники", 900, 2200, 1)
            self.assertEqual(open_driver.call_count, 2)
            second.service.stop.assert_called_once()
            browser.close()
            second.quit.assert_not_called()

    @patch("catalog.sources.aliexpress_browser.time.sleep")
    def test_slow_page_after_driver_restart_gets_one_reload(self, sleep):
        stalled, ready = Mock(), Mock()
        stalled.get_log.side_effect = ReadTimeoutError(None, "/session/test/log", "timed out")
        ready.get_log.return_value = []
        ready.current_url = url = search_url("", 0, 189, 16, 1085)
        feed = {"productsFeed": {"productsV2": []}}
        ready.execute_script.side_effect = [TimeoutException(), feed]
        with patch.object(AliExpressBrowser, "open_driver", side_effect=[stalled, ready]):
            browser = AliExpressBrowser()
            self.assertEqual(browser.search("", 0, 189, 16, 1085), feed)
            browser.close()
        self.assertEqual(ready.get.call_args_list, [call(url), call(url)])
        sleep.assert_called_once_with(3)

    @patch("catalog.sources.aliexpress_browser.time.sleep")
    def test_no_data_twice_does_not_count_as_exhausted_page(self, sleep):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.get_log.return_value = []
            driver.current_url = search_url("", 0, 189, 16, 1085)
            driver.execute_script.side_effect = TimeoutException()
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "страница 16 повторно"):
                browser.search("", 0, 189, 16, 1085)
            self.assertEqual(driver.get.call_count, 2)
            open_driver.assert_called_once()
            sleep.assert_called_once_with(3)
            browser.close()

    def test_late_access_redirect_prevents_reload(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.get_log.return_value = []
            driver.current_url = search_url("", 0, 189, 16, 1085)

            def redirect(script):
                driver.current_url = "https://aliexpress.ru/_____tmd_____/"
                raise TimeoutException()

            driver.execute_script.side_effect = redirect
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(StorefrontPause, "ограничил доступ к выдаче каталога") as error:
                browser.search("", 0, 189, 16, 1085)
            self.assertIsNone(retry_delay(error.exception))
            self.assertIn("категория 1085", str(error.exception))
            self.assertIn("HTTP-статус неизвестен", str(error.exception))
            driver.get.assert_called_once()
            browser.close()

    def test_detail_redirect_is_distinct_from_listing_and_not_retried_immediately(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.current_url = "https://aliexpress.ru/_____tmd_____/?token=private#hidden"
            driver.get_log.side_effect = [[], [response_entry(driver.current_url, 403)]]
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(StorefrontPause, "к карточке .*1005004813721113") as error:
                browser.item("1005004813721113")
            self.assertIn("aliexpress.ru/_____tmd_____/ (HTTP 403)", str(error.exception))
            self.assertNotIn("private", str(error.exception))
            self.assertNotIn("hidden", str(error.exception))
            self.assertIsNone(retry_delay(error.exception))
            driver.get.assert_called_once()
            driver.execute_script.assert_not_called()
            browser.close()

    def test_access_rate_limit_reports_final_status_and_retry_after(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.current_url = "https://aliexpress.ru//item/4001230119480.html/_____tmd_____/punish"
            driver.get_log.side_effect = [[], [
                response_entry("https://aliexpress.ru/item/4001230119480.html", 404),
                response_entry(driver.current_url, 429, headers={"retry-after": "7200"}),
            ]]
            browser = AliExpressBrowser()
            with self.assertRaises(StorefrontPause) as error:
                browser.item("4001230119480")
            self.assertEqual(error.exception.http_status, 429)
            self.assertEqual(error.exception.retry_after, "7200")
            self.assertIsNone(retry_delay(error.exception))
            driver.get.assert_called_once()
            driver.execute_script.assert_not_called()
            browser.close()

    def test_explicit_missing_item_page_uses_real_final_http_status(self):
        for response, expected in ((None, 404), (200, 404), (429, 429), (503, 503)):
            with self.subTest(response=response), patch.object(AliExpressBrowser, "open_driver") as open_driver:
                driver = open_driver.return_value
                driver.current_url = "https://aliexpress.ru/error/404"
                entries = [response_entry(driver.current_url, response)] if response else []
                driver.get_log.side_effect = [[], entries]
                browser = AliExpressBrowser()
                with self.assertRaises(SourceError) as error:
                    browser.item("1005009567876601")
                self.assertEqual(error.exception.http_status, expected)
                driver.get.assert_called_once_with("https://aliexpress.ru/item/1005009567876601.html")
                driver.execute_script.assert_not_called()
                browser.close()

    def test_unexpected_cdn_redirect_keeps_product_pending_and_reports_document_status(self):
        with patch.object(AliExpressBrowser, "open_driver") as open_driver:
            driver = open_driver.return_value
            driver.current_url = "https://g.alicdn.com/assets/catalog.html?token=hidden"
            driver.get_log.side_effect = [[], [
                response_entry(driver.current_url, 404),
                response_entry(driver.current_url, 200, "Script"),
            ]]
            browser = AliExpressBrowser()
            with self.assertRaisesRegex(SourceError, "товар 4001230119480.*Неожиданное перенаправление") as error:
                browser.item("4001230119480")
            self.assertNotIsInstance(error.exception, StorefrontPause)
            self.assertIn("g.alicdn.com/assets/catalog.html (HTTP 404)", str(error.exception))
            self.assertNotIn("hidden", str(error.exception))
            # Не выдаём ошибку CDN за 404 карточки, иначе товар будет помечен проверенным.
            self.assertIsNone(error.exception.http_status)
            self.assertIsNone(retry_delay(error.exception))
            driver.get.assert_called_once()
            driver.execute_script.assert_not_called()
            browser.close()
