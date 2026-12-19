from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal
from itertools import zip_longest


DEFAULT_TARGET = 400_000
CATEGORY_SIZE = 3_000


@dataclass(frozen=True)
class Category:
    code: str
    name: str
    cuts: tuple[int, ...]
    aliases: tuple[str, ...] = ()
    wb_subject_names: tuple[str, ...] = ()
    wb_subject_ids: tuple[int, ...] = ()
    wb_title_terms: tuple[str, ...] = ()
    native_id: int | None = None
    search_phrase: str | None = None
    estimated_cards: int | None = None

    def band(self, price: Decimal) -> int:
        return bisect_right(self.cuts, price)

    @property
    def band_count(self) -> int:
        return len(self.cuts) + 1

    def labels(self) -> tuple[str, ...]:
        middle = (f"{lo}–<{hi}" for lo, hi in zip(self.cuts, self.cuts[1:]))
        return (f"< {self.cuts[0]}", *middle, f"≥ {self.cuts[-1]}")


# Контрольные категории для probe и распознавания сохранённых ответов.
# Рабочие категории и ценовые границы collect берёт из плана в PostgreSQL.
CATEGORIES = (
    Category("smartphones", "Смартфоны", (10000, 20000, 40000), ("Мобильные телефоны",),
             ("Смартфон", "Мобильный телефон")),
    Category("laptops", "Ноутбуки", (30000, 50000, 85000), wb_subject_names=("Ноутбук",), wb_subject_ids=(2290,)),
    Category("headphones", "Наушники", (900, 2200, 5500), ("Наушники и гарнитуры", "Наушники и Bluetooth-гарнитуры"),
             ("Наушники беспроводные", "Наушники проводные", "Наушники игровые", "Гарнитура")),
    Category("monitors", "Мониторы", (8500, 15000, 26000), wb_subject_names=("Монитор",), wb_subject_ids=(2892,)),
    Category("vacuums", "Пылесосы", (4500, 9000, 18000), ("Роботы-пылесосы", "Вертикальные пылесосы"),
             ("Пылесос", "Робот-пылесос")),
    Category("kettles", "Электрочайники", (1500, 2700, 4500),
             ("Электрические чайники", "Электрочайники и термопоты", "Чайники электрические"),
             ("Электрочайник", "Электрический чайник", "Чайник электрический"), (616,)),
    Category("blenders", "Блендеры", (1800, 3300, 6500), ("Погружные блендеры", "Стационарные блендеры"),
             ("Блендер",)),
    Category("frying_pans", "Сковороды", (1000, 1800, 3200), ("Сковороды и сотейники", "Сковороды, сотейники"),
             ("Сковорода", "Вок", "Сотейник")),
    Category("bed_linen", "Постельное бельё", (1400, 2600, 4800), ("Комплекты постельного белья",),
             ("Постельное бельё для малыша",)),
    Category("curtains", "Шторы", (800, 1700, 3300), ("Шторы и тюль", "Портьеры"),
             ("Шторы интерьерные", "Фотоштора", "Рулонная штора", "Римская штора")),
    Category("pillows", "Подушки", (600, 1300, 2500), ("Подушки для сна", "Подушки спальные"),
             ("Подушка", "Подушка анатомическая")),
    Category("towels", "Полотенца", (400, 850, 1600), ("Полотенца банные", "Банные полотенца"),
             ("Полотенце пляжное", "Полотенце спортивное", "Полотенце кухонное")),
    Category("tshirts", "Футболки", (500, 1000, 1800), ("Футболки и майки", "Футболки, топы и майки"),
             ("Футболка", "Футболка для малыша", "Футболка спортивная")),
    Category("jeans", "Джинсы", (1400, 2400, 4000), wb_subject_names=("Джинсы для малыша",)),
    Category("dresses", "Платья", (1100, 2000, 3500), ("Платья и сарафаны",),
             ("Платье", "Платье спортивное", "Платье для малыша", "Сарафан")),
    Category("hoodies", "Толстовки", (1200, 2100, 3500),
             ("Худи", "Толстовки и свитшоты", "Толстовки, худи и свитшоты"),
             ("Толстовка", "Толстовка для малыша", "Худи для малыша", "Свитшот")),
    Category("sneakers", "Кроссовки", (1500, 2800, 5000), ("Кроссовки и кеды", "Кроссовки, кеды")),
    Category("backpacks", "Рюкзаки", (850, 1700, 3200), ("Городские рюкзаки", "Рюкзаки городские"), ("Рюкзак",)),
    Category("shampoos", "Шампуни", (300, 650, 1300), ("Шампуни для волос",),
             ("Шампунь", "Твёрдый шампунь", "Шампунь сухой")),
    Category("face_creams", "Кремы для лица", (350, 750, 1500), ("Крем для лица",), ("Крем",),
             wb_title_terms=("для лица", "для кожи лица")),
    Category("perfumes", "Парфюмерия", (850, 1900, 4500), ("Парфюмерная вода", "Туалетная вода", "Духи")),
    Category("toothbrushes", "Зубные щётки", (200, 500, 1600),
             ("Электрические зубные щётки", "Зубные щётки и ирригаторы"),
             ("Зубная щётка", "Электрическая зубная щётка")),
    Category("construction_toys", "Игрушечные конструкторы", (650, 1400, 3000),
             ("Конструкторы", "Детские конструкторы", "Конструкторы для детей"), ("Конструктор", "Конструктор LEGO")),
    Category("board_games", "Настольные игры", (500, 1100, 2100), ("Игры настольные",),
             ("Настольная игра для детей", "Настольная игра для взрослых")),
    Category("plush_toys", "Мягкие игрушки", (450, 900, 1800), ("Игрушки мягкие",), ("Мягкая игрушка",)),
    Category("cat_food", "Корм для кошек", (500, 1200, 3000),
             ("Корма для кошек", "Сухой корм для кошек", "Влажный корм для кошек"), ("Корм сухой", "Корм влажный"),
             wb_title_terms=("для кошек", "для котят", "для котов", "кошачий")),
    Category("dog_food", "Корм для собак", (650, 1600, 3800),
             ("Корма для собак", "Сухой корм для собак", "Влажный корм для собак"), ("Корм сухой", "Корм влажный"),
             wb_title_terms=("для собак", "для щенков", "собачий")),
    Category("drills", "Шуруповёрты", (2300, 4500, 8500), ("Дрели-шуруповёрты", "Дрели и шуруповёрты"),
             ("Шуруповёрт", "Дрель-шуруповёрт")),
    Category("car_mats", "Автомобильные коврики", (1300, 2400, 4500),
             ("Коврики автомобильные", "Коврики в салон и багажник", "Коврики в салон"),
             ("Коврик автомобильный",), (930,)),
    Category("exercise_mats", "Коврики для фитнеса", (550, 1100, 2100),
             ("Коврики для йоги", "Коврики для йоги и фитнеса", "Коврики спортивные"),
             ("Коврик спортивный", "Коврик для йоги"), (388,)),
)


BY_CODE = {category.code: category for category in CATEGORIES}


def category_key(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


CATEGORY_LOOKUP = {
    category_key(alias): category
    for category in CATEGORIES
    for alias in (category.code, category.name, *category.aliases)
}


def resolve_category(path: list[str]) -> tuple[Category, str] | None:
    for part in reversed(path):
        category = CATEGORY_LOOKUP.get(category_key(part))
        if category:
            return category, part
    return None


def section_order(rows):
    # Both storefronts label categories as "category · parent section".
    sections = {}
    for row in rows:
        section = row["name"].rsplit(" · ", 1)[-1]
        sections.setdefault(section, []).append(row)
    for group in zip_longest(*sections.values()):
        yield from (row for row in group if row is not None)


def category_fits(estimate: int | None, target: int) -> bool:
    return estimate is None or estimate >= min(CATEGORY_SIZE, target)


def make_quotas(target: int, categories: tuple[Category, ...]) -> dict[tuple[str, int], int]:
    # Only an explicit single-category trial may use less than a full quota.
    amount = min(CATEGORY_SIZE, target)
    remaining = target
    quotas = {}
    for category in categories:
        if remaining < amount:
            break
        if not category_fits(category.estimated_cards, target):
            continue
        per_band, extra = divmod(amount, category.band_count)
        for band in range(category.band_count):
            quotas[category.code, band] = per_band + (band < extra)
        remaining -= amount
    return quotas


@dataclass(frozen=True)
class PriceDistribution:
    total: int
    minimum_u: int | None = None
    maximum_u: int | None = None
    cuts: tuple[int, ...] | None = None


@dataclass(frozen=True)
class CatalogCategory:
    code: str
    name: str
    phrase: str
    native_id: int
