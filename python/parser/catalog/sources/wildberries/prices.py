from ...errors import SourceError
from ...planning import CATEGORY_SIZE, PriceDistribution
from ...products import as_count


def filter_data(response: dict) -> dict:
    data = response.get("data", response)
    if not isinstance(data, dict) or as_count(data.get("total")) is None:
        raise SourceError("Wildberries: в ценовом фильтре отсутствует количество товаров.")
    return data


def read_bounds(response: dict) -> PriceDistribution:
    data = filter_data(response)
    total = int(data["total"])
    for item in data.get("filters") or []:
        if not isinstance(item, dict) or not (item.get("key") == "priceU" or item.get("name") == "Цена"):
            continue
        low, high = item.get("minPriceU"), item.get("maxPriceU")
        if type(low) is int and type(high) is int and 0 <= low <= high:
            return PriceDistribution(total, low, high)
    if total < CATEGORY_SIZE:
        return PriceDistribution(total)
    raise SourceError("Wildberries: не получены корректные minPriceU и maxPriceU. План можно продолжить позже.")
