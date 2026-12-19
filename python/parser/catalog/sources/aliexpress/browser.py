import json
import logging
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit

from selenium import webdriver
from selenium.common.exceptions import (
    InvalidArgumentException,
    JavascriptException,
    SessionNotCreatedException,
    TimeoutException,
    UnexpectedAlertPresentException,
    WebDriverException,
)
from selenium.webdriver.chrome.remote_connection import ChromeRemoteConnection
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.remote.client_config import ClientConfig
from selenium.webdriver.support.ui import WebDriverWait
from urllib3.exceptions import HTTPError

from ...errors import SourceError, StorefrontPause, TemporarySourceError


ALIEXPRESS = "https://aliexpress.ru"
SEARCH_PATH = "/wholesale"
CATEGORY_INDEX = "/category.html"
COMMAND_TIMEOUT = 30
DATA_TIMEOUT = 15
LOG = logging.getLogger(__name__)


class DirectoryRedirect(SourceError):
    pass


def driver_error(exc: Exception) -> str:
    # Avoid logging stack traces, URLs with query strings or WebDriver session IDs.
    message = (getattr(exc, "msg", None) or "").strip().partition("\n")[0]
    message = re.sub(r"https?://\S+", "[URL]", message)
    message = re.sub(r"\b[a-fA-F0-9]{24,}\b", "[ID]", message)
    return type(exc).__name__ + (f" — {message[:200]}" if message else "")


def request_label(url: str) -> str:
    parts = urlsplit(url)
    if parts.path.startswith("/item/"):
        return "товар " + parts.path.split("/")[-1].removesuffix(".html")
    params = parse_qs(parts.query)
    labels = [f"страница {params.get('page', ['1'])[0]}"]
    for key, name in (("CatId", "категория"), ("SortType", "сортировка"),
                      ("minPrice", "цена от"), ("maxPrice", "цена до")):
        if key in params:
            labels.append(f"{name} {params[key][0]}")
    return ", ".join(labels)


# The publicly rendered search page embeds the same listing fields as the JSON
# export. Omit unrelated widgets and tracking data from the WebDriver response.
READ_SEARCH_FEED = """
const state = document.getElementById("__AER_DATA__");
if (!state) return null;
const widgets = [...(JSON.parse(state.textContent).widgets || [])];
while (widgets.length) {
    const widget = widgets.shift();
    const props = widget.props;
    const cards = props?.productsFeed?.productsV2;
    if (Array.isArray(cards)) {
        return {
            pagination: props.pagination,
            resultsCount: props.breadcrumbs?.resultsCount,
            priceFilter: {
                minPrice: props.mainFilters?.priceFilter?.minPrice,
                maxPrice: props.mainFilters?.priceFilter?.maxPrice,
            },
            selectedSort: props.mainFilters?.sortBy?.find(x => x.selected)?.trackingInfo?.aerEvent?.sortId,
            categoryPath: (props.sideFilter?.categoriesPath || []).map(category => category.id),
            productsFeed: {
                productsV2: cards.map(card => {
                    const item = card?.snippetContainer?.itemData;
                    return {snippetContainer: {itemData: {
                        properties: item?.properties,
                        pdpInfo: {preloadedData: item?.pdpInfo?.preloadedData}
                    }}};
                })
            }
        };
    }
    if (Array.isArray(widget.children)) widgets.push(...widget.children);
}
return null;
"""


READ_ITEM = """
const state = document.getElementById("__AER_DATA__");
if (!state) return null;
const widgets = [...(JSON.parse(state.textContent).widgets || [])];
let context, html = null, properties = [];
while (widgets.length) {
    const widget = widgets.shift();
    const name = widget.widgetId || "";
    const p = widget.props || {};
    if (name.startsWith("bx/SnowProductContextWidget/")) context = p;
    if (name.startsWith("bx/SnowProductContent/") && typeof p.html === "string") html = p.html;
    if (name.startsWith("bx/HazeProductCharacteristics/") && Array.isArray(p.groups)) {
        properties.push({id: p.productId, sourceId: p.sourceId, groups: p.groups});
    }
    if (Array.isArray(widget.children)) widgets.push(...widget.children);
}
if (!context) return null;
return {id: context.id, sourceId: context.sourceId, title: context.name, html, properties,
        galleryCount: Array.isArray(context.gallery) ? context.gallery.length : null};
"""


READ_CATEGORIES = """
const state = document.getElementById("__AER_DATA__");
if (!state) return null;
const widgets = [...(JSON.parse(state.textContent).widgets || [])];
while (widgets.length) {
    const widget = widgets.shift();
    const name = widget.widgetId || "";
    if (name.startsWith("bx/SnowCategories/") || name.startsWith("bx/CategoriesContextWidget/")) {
        return {categories: (widget.props?.subCategories || []).map(row => ({
            id: row.id, title: row.title, link: row.link
        }))};
    }
    if (Array.isArray(widget.children)) widgets.push(...widget.children);
}
return location.pathname === "/category.html" ? null : {categories: []};
"""


def search_url(phrase: str, lo: int, hi: int | None, page: int, native_id: int | None = None,
               sort: str | None = None) -> str:
    params = {"CatId": str(native_id)} if native_id is not None else {}
    if phrase or native_id is None:
        params["SearchText"] = phrase
    if sort:
        params["SortType"] = sort
    if lo:
        params["minPrice"] = str(lo)
    if hi is not None:
        params["maxPrice"] = f"{hi - 1}.99"
    if page > 1:
        params["page"] = str(page)
    return f"{ALIEXPRESS}{SEARCH_PATH}?{urlencode(params)}"


def document_response(entries: list[dict], path: str, *, host: str | None = "aliexpress.ru") -> dict:
    document = {}
    for record in entries:
        message = json.loads(record["message"])["message"]
        if message["method"] != "Network.responseReceived":
            continue
        params = message["params"]
        response = params["response"]
        url = urlsplit(response["url"])
        if params.get("type") == "Document" and url.hostname == host and url.path == path:
            document = response
    return document


def response_retry_after(document: dict) -> str | None:
    return next((value for name, value in document.get("headers", {}).items()
                 if name.lower() == "retry-after"), None)


def redirect_diagnostic(resolved: SplitResult, status: int | None) -> str:
    # Не записываем параметры, фрагмент и непрозрачные сегменты, в которых может быть токен.
    path = "/".join(part if re.fullmatch(r"[a-zA-Z0-9._-]{0,32}", part) else "…"
                    for part in resolved.path.split("/"))[:150]
    destination = f"{resolved.hostname or 'адрес без хоста'}{path}"
    http = f"HTTP {status}" if status is not None else "HTTP-статус неизвестен"
    return f"{destination} ({http})"


def same_catalog_page(path, resolved) -> bool:
    if resolved.hostname != "aliexpress.ru":
        return False
    if resolved.path.rstrip("/") == path.rstrip("/"):
        return True
    group = path.strip("/").split("/")
    if len(group) < 3 or group[0] != "category" or not group[1].isdigit():
        return False
    native_id = group[1]
    return resolved.path.rstrip("/") == f"/category/{native_id}" or resolved.path.startswith(f"/category/{native_id}/") or (
        resolved.path.rstrip("/") == SEARCH_PATH and parse_qs(resolved.query).get("CatId") == [native_id]
    )


def cached_driver() -> str | None:
    cache = Path(os.environ.get("SE_CACHE_PATH", str(Path.home() / ".cache" / "selenium")))
    binary = "chromedriver.exe" if os.name == "nt" else "chromedriver"
    versions = {
        tuple(map(int, path.parent.name.split("."))): path
        for path in (cache / "chromedriver").glob(f"*/*/{binary}")
        if all(part.isdecimal() for part in path.parent.name.split(".")) and path.is_file()
    }
    return str(versions[max(versions)]) if versions else None


class LocalChromeService(Service):
    def stop(self):
        process = getattr(self, "process", None)
        if process is None:
            return
        if process.poll() is None:
            # Зависший ChromeDriver может проигнорировать и HTTP-запрос завершения.
            try:
                if os.name == "nt":
                    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                    subprocess.run(
                        [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW, timeout=5,
                    )
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                LOG.warning("AliExpress: не удалось остановить дерево процессов ChromeDriver.")
            if process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    LOG.warning("AliExpress: не удалось завершить процесс ChromeDriver.")
        if process.stdin is not None:
            process.stdin.close()


class LocalChrome(webdriver.Chrome):
    def start_session(self, capabilities):
        address = self.service.service_url
        config = ClientConfig(
            remote_server_addr=address,
            timeout=COMMAND_TIMEOUT,
            init_args_for_pool_manager={"init_args_for_pool_manager": {"retries": False}},
        )
        self.command_executor.close()
        self.command_executor = ChromeRemoteConnection(address, client_config=config)
        super().start_session(capabilities)


class AliExpressBrowser:
    def __init__(self):
        self.driver = self.open_driver()

    @staticmethod
    def open_driver() -> LocalChrome:
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        options.page_load_strategy = "eager"
        options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
        options.add_experimental_option("prefs", {"profile.managed_default_content_settings.images": 2})
        popen_options = {"creation_flags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        configured_driver = os.environ.get("SE_CHROMEDRIVER")
        installed_driver = cached_driver() if not configured_driver else None
        os.environ.setdefault("SE_TIMEOUT", "8")
        os.environ.setdefault("SE_AVOID_STATS", "true")
        os.environ.setdefault("SE_AVOID_BROWSER_DOWNLOAD", "true")
        try:
            try:
                driver = LocalChrome(
                    options=options,
                    service=LocalChromeService(
                        executable_path=configured_driver or installed_driver,
                        popen_kw=popen_options.copy(),
                    ),
                )
            except SessionNotCreatedException:
                if installed_driver is None:
                    raise
                driver = LocalChrome(options=options, service=LocalChromeService(popen_kw=popen_options.copy()))
            try:
                driver.set_page_load_timeout(20)
            except (WebDriverException, HTTPError):
                driver.command_executor.close()
                driver.service.stop()
                raise
            return driver
        except (WebDriverException, HTTPError) as exc:
            raise TemporarySourceError(
                "AliExpress: не удалось запустить Chrome. Проверьте браузер и ChromeDriver. "
                "Путь к драйверу можно указать в SE_CHROMEDRIVER."
            ) from exc

    def read(self, url: str, script: str) -> dict:
        restarted = False
        reloaded = False
        label = request_label(url)
        while True:
            try:
                return self.read_page(url, script)
            except TimeoutException as exc:
                if reloaded:
                    subject, _, filters = label.partition(", ")
                    context = f" ({filters})" if filters else ""
                    raise TemporarySourceError(
                        f"AliExpress: {subject} повторно без данных за {DATA_TIMEOUT} с{context}."
                    ) from exc
                reloaded = True
                LOG.warning("AliExpress: нет данных за %s с (%s). Повторяем через 3 с.", DATA_TIMEOUT, label)
                time.sleep(3)
            except (JavascriptException, InvalidArgumentException, UnexpectedAlertPresentException) as exc:
                raise SourceError(f"AliExpress: {label}. {driver_error(exc)}") from exc
            except (HTTPError, WebDriverException) as exc:
                # Only replay the failed navigation. HTTP statuses and access
                # restrictions detected by check_page propagate as SourceError.
                reason = driver_error(exc)
                self.discard_driver()
                if restarted:
                    problem = "не ответил" if isinstance(exc, HTTPError) else "не загрузил данные"
                    raise TemporarySourceError(
                        f"AliExpress: локальный ChromeDriver повторно {problem} ({label}). {reason}"
                    ) from exc
                restarted = True
                LOG.warning("AliExpress: %s (%s). Перезапускаем Chrome и повторяем запрос.", reason, label)
                self.driver = self.open_driver()

    def read_page(self, url: str, script: str) -> dict:
        driver = self.driver
        path = urlsplit(url).path
        driver.get_log("performance")
        try:
            driver.get(url)
        except TimeoutException:
            # The catalog JSON can be ready before all page resources finish.
            pass
        self.check_page(path, request_label(url))
        try:
            return WebDriverWait(driver, DATA_TIMEOUT).until(lambda browser: browser.execute_script(script))
        except TimeoutException:
            # A late redirect or HTTP error must not be retried as a slow page.
            self.check_page(path, request_label(url))
            raise

    def check_page(self, path: str, label: str):
        driver = self.driver
        entries = driver.get_log("performance")
        original_document = document_response(entries, path)
        resolved = urlsplit(driver.current_url)
        final_document = (original_document if resolved.hostname == "aliexpress.ru" and resolved.path == path
                          else document_response(entries, resolved.path, host=resolved.hostname))
        final_status = final_document.get("status")
        destination = redirect_diagnostic(resolved, final_status)
        access_statuses = {401, 403, 429}
        known_host = resolved.hostname in {"aliexpress.ru", "g.alicdn.com"}

        # Страница проверки имеет приоритет над ответами промежуточного адреса.
        if known_host and "_____tmd_____" in resolved.path.split("/"):
            location = "к карточке" if path.startswith("/item/") else (
                "к выдаче каталога" if path == SEARCH_PATH else "к справочнику категорий")
            access_document = final_document if final_status in access_statuses else original_document
            access_status = access_document.get("status")
            raise StorefrontPause(f"AliExpress ограничил доступ {location} ({label}). "
                                  f"Переход на {destination}. Запросы приостановлены.",
                                  access_status if access_status in access_statuses else None,
                                  retry_after=response_retry_after(access_document) or response_retry_after(final_document))

        expected_page = same_catalog_page(path, resolved)
        missing_page = {"/error/404": 404, "/error/410": 410}.get(resolved.path.rstrip("/"))
        if resolved.hostname != "aliexpress.ru":
            missing_page = None
        use_final_status = expected_page or missing_page is not None or (known_host and final_status in access_statuses)
        document = (final_document or original_document) if use_final_status else original_document
        status = document.get("status")
        if status is not None and status >= 400:
            suffix = f"Переход на {destination}." if document is final_document and not expected_page else f"HTTP {status}."
            raise SourceError(f"AliExpress: {label}. {suffix}", status, retry_after=response_retry_after(document))
        if missing_page:
            raise SourceError(f"AliExpress: страница не найдена. Переход на {destination}.", missing_page)
        if expected_page:
            return
        if resolved.hostname == "aliexpress.ru" and path.startswith("/category/"):
            raise DirectoryRedirect(f"AliExpress: раздел переадресован на {destination}.")
        raise SourceError(f"AliExpress: {label}. Неожиданное перенаправление на {destination}. Запросы приостановлены.")

    def search(self, phrase: str, lo: int, hi: int | None, page: int, native_id: int | None = None,
               sort: str | None = None) -> dict:
        return self.read(search_url(phrase, lo, hi, page, native_id, sort), READ_SEARCH_FEED)

    def item(self, slug: str) -> dict:
        return self.read(f"{ALIEXPRESS}/item/{slug}.html", READ_ITEM)

    def categories(self, path: str = CATEGORY_INDEX) -> list:
        return self.read(ALIEXPRESS + path, READ_CATEGORIES)["categories"]

    def discard_driver(self):
        driver, self.driver = self.driver, None
        try:
            driver.command_executor.close()
        finally:
            driver.service.stop()

    def close(self):
        driver, self.driver = self.driver, None
        if driver is not None:
            try:
                driver.quit()
            except (HTTPError, WebDriverException) as exc:
                # Cleanup must not hide the navigation error and its retry policy.
                LOG.warning("AliExpress: ошибка при закрытии Chrome (%s).", driver_error(exc))
                driver.service.stop()
