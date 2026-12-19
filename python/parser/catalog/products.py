import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .planning import Category, resolve_category


MARKETPLACES = {"wb": "Wildberries", "aliexpress": "AliExpress"}
PRICE_LIMIT = Decimal("9999999999.99")
KOPECK = Decimal("0.01")


def as_number(value) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip().replace(",", "."))
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def as_count(value) -> int | None:
    number = as_number(value)
    if number is not None and 0 <= number <= 2_147_483_647 and number == number.to_integral_value():
        return int(number)
    return None


def as_text(value) -> str | None:
    if isinstance(value, str):
        return value.replace("\x00", "").strip() or None
    return None


def as_date(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else None
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Product:
    external_id: str
    category: str
    price_band: int
    title: str
    price: Decimal
    brand: str | None
    url: str | None
    description: str | None
    old_price: Decimal | None
    rating: Decimal | None
    reviews_count: int | None
    stock_qty: int | None
    sales_units: int | None
    sales_period_days: int | None
    attributes: str
    observed_at: datetime | None
    source: str
    description_checked: bool = False


@dataclass(frozen=True)
class ProductDetails:
    description: str | None = None
    brand: str | None = None
    attributes: dict = field(default_factory=dict)

    def apply(self, product: Product) -> Product:
        attributes = json.loads(product.attributes)
        attributes.update(self.attributes)
        return replace(product, description=self.description or product.description,
                       brand=self.brand or product.brand, description_checked=True,
                       attributes=json.dumps(attributes, ensure_ascii=False))


@dataclass(frozen=True)
class CatalogPage:
    products: list[Product | None]
    has_more: bool
    estimated_total: int | None = None


def normalize(row: dict, source: str, selected: Category | None = None) -> Product | None:
    external_id = row.get("external_id")
    if type(external_id) is int:
        external_id = str(external_id)
    external_id = as_text(external_id)
    title = as_text(row.get("title"))
    if selected is None and (category := as_text(row.get("category"))):
        matched = resolve_category([category])
        selected = matched[0] if matched else None
    price = as_number(row.get("price"))
    currency = as_text(row.get("currency")) or "RUB"
    if not external_id or len(external_id) > 64 or not title or selected is None:
        return None
    if price is None or not KOPECK <= price <= PRICE_LIMIT or currency.upper() != "RUB":
        return None
    price = price.quantize(KOPECK)
    old_price = as_number(row.get("old_price"))
    if old_price is not None and price <= old_price <= PRICE_LIMIT:
        old_price = old_price.quantize(KOPECK)
    else:
        old_price = None
    rating = as_number(row.get("rating"))
    if rating is not None and not 0 < rating <= 5:
        rating = None
    brand = as_text(row.get("brand"))
    sales_units = as_count(row.get("sales_units"))
    sales_period = as_count(row.get("sales_period_days"))
    if not sales_period or sales_units is None:
        sales_units = sales_period = None
    attributes = row.get("attributes") or {}
    if isinstance(attributes, str):
        try:
            attributes = json.loads(attributes)
        except ValueError:
            attributes = {}
    try:
        attributes_json = json.dumps(attributes if isinstance(attributes, dict) else {}, allow_nan=False)
        # PostgreSQL JSONB rejects NUL even when escaped.
        if "\\u0000" in attributes_json:
            attributes_json = "{}"
    except (ValueError, TypeError):
        attributes_json = "{}"
    return Product(
        external_id, selected.code, selected.band(price), title[:500], price,
        brand[:255] if brand else None, as_text(row.get("url")), as_text(row.get("description")),
        old_price, rating, as_count(row.get("reviews_count")), as_count(row.get("stock_qty")),
        sales_units, sales_period, attributes_json, as_date(row.get("observed_at")), source,
    )
