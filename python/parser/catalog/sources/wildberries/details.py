import asyncio
import os
import re
from bisect import bisect_right
from collections import defaultdict
from urllib.parse import urlsplit

import httpx

from ...errors import SourceError
from ...products import ProductDetails, as_count, as_text


HOST_INTERVAL = 0.2
DETAIL_CONNECTIONS = 12
MAX_DETAIL_RPS = 50
WB_ROUTES = "https://cdn.wbbasket.ru/api/v3/upstreams"
BASKET_HOST = re.compile(r"basket-[0-9]+\.wbbasket\.ru")


async def get_json(client: httpx.AsyncClient, url: str, *, missing_ok: bool = False):
    try:
        response = await client.get(url)
        if missing_ok and response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("expected an object")
        return data
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise SourceError(f"Wildberries: сервер карточек вернул HTTP {status}.", status,
                          retry_after=exc.response.headers.get("Retry-After")) from exc
    except httpx.RequestError as exc:
        raise SourceError(f"Wildberries: не удалось получить данные карточки. Сетевая ошибка {type(exc).__name__}.") from exc
    except ValueError as exc:
        raise SourceError("Wildberries: сервер карточек не вернул ожидаемый JSON.") from exc


class BasketRoutes:
    def __init__(self, data):
        try:
            hosts = data["origin"]["mediabasket_route_map"][0]["hosts"]
            self.ranges = sorted(
                (entry["vol_range_from"], entry["vol_range_to"], entry["host"])
                for entry in hosts
                if BASKET_HOST.fullmatch(entry["host"])
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise SourceError("Wildberries: изменился формат карты CDN.") from exc
        if not self.ranges:
            raise SourceError("Wildberries: карта CDN не содержит адресов карточек.")
        self.starts = [start for start, _, _ in self.ranges]

    def card_url(self, sku: int) -> str:
        volume = sku // 100_000
        index = bisect_right(self.starts, volume) - 1
        if index < 0 or volume > self.ranges[index][1]:
            raise SourceError(f"Wildberries: в карте CDN нет корзины для артикула {sku}.")
        host = self.ranges[index][2]
        return f"https://{host}/vol{volume}/part{sku // 1_000}/{sku}/info/ru/card.json"


def description_from_card(card: dict, sku: int) -> str | None:
    if not isinstance(card, dict) or card.get("nm_id") != sku:
        raise SourceError(f"Wildberries: ответ не соответствует карточке {sku}.")
    description = card.get("description")
    if description is None:
        return None
    if not isinstance(description, str):
        raise SourceError(f"Wildberries: изменился формат описания карточки {sku}.")
    return as_text(description)


def product_characteristics(card: dict) -> dict:
    options = card.get("options")
    values = {}
    if isinstance(options, list):
        for option in options:
            if isinstance(option, dict):
                name = as_text(option.get("name"))
                value = as_text(option.get("value"))
                if name and value:
                    values[name] = value
    result = {"characteristics": values} if values else {}
    media = card.get("media")
    if isinstance(media, dict) and (count := as_count(media.get("photo_count"))) is not None:
        result["photo_count"] = count
    return result


class WildberriesDetails:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.routes = None
        try:
            rate = int(os.getenv("WB_DETAIL_RPS", str(MAX_DETAIL_RPS)))
            if not 1 <= rate <= MAX_DETAIL_RPS:
                raise ValueError
        except ValueError:
            raise SourceError(f"WB_DETAIL_RPS должен быть целым числом от 1 до {MAX_DETAIL_RPS}.") from None
        self.interval = 1 / rate
        self.host_locks = defaultdict(asyncio.Lock)
        self.host_ready = {}
        self.throttle = asyncio.Lock()
        self.connections = asyncio.Semaphore(DETAIL_CONNECTIONS)
        self.next_request = 0.0

    async def card(self, sku: int) -> dict | None:
        if self.routes is None:
            async with self.throttle:
                if self.routes is None:
                    self.routes = BasketRoutes(await get_json(self.client, WB_ROUTES))
        url = self.routes.card_url(sku)
        host = urlsplit(url).hostname
        loop = asyncio.get_running_loop()
        # A busy basket must not occupy slots or delay requests to other baskets.
        async with self.host_locks[host]:
            await asyncio.sleep(max(0, self.host_ready.get(host, 0) - loop.time()))
            async with self.connections:
                async with self.throttle:
                    await asyncio.sleep(max(0, self.next_request - loop.time()))
                    started = loop.time()
                    self.next_request = started + self.interval
                    self.host_ready[host] = started + HOST_INTERVAL
                return await get_json(self.client, url, missing_ok=True)

    async def detail(self, external_id: str) -> ProductDetails:
        sku = int(external_id)
        card = await self.card(sku)
        if card is None:
            return ProductDetails()
        return ProductDetails(description_from_card(card, sku), attributes=product_characteristics(card))

    async def batch_details(self, external_ids: list[str]) -> list[ProductDetails]:
        tasks = [asyncio.create_task(self.detail(external_id)) for external_id in external_ids]
        try:
            return await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
