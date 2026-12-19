import re
from html.parser import HTMLParser

from ...errors import CardDetailsError
from ...products import ProductDetails, as_count, as_text


ITEM_ID = r"^([1-9][0-9]*_)?[1-9][0-9]*$"
BRAND_NAMES = {"название бренда", "бренд", "brand", "brand name"}
NO_BRAND = {"нет", "без бренда", "нет бренда", "другое", "без названия", "none", "no", "other",
            "no name", "no brand", "unbranded", "noname", "n/a", "generic", "-"}


class DescriptionText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "template"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "template"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def description_text(html: str | None) -> str | None:
    if html is None:
        return None
    if not isinstance(html, str):
        raise CardDetailsError("AliExpress: изменился формат описания товара.")
    parser = DescriptionText()
    parser.feed(html)
    parser.close()
    return as_text(" ".join(" ".join(parser.parts).split()))


def item_details(data: dict, slug: str) -> ProductDetails:
    if not isinstance(data, dict):
        raise CardDetailsError("AliExpress: изменился формат данных карточки.")
    source, _, identifier = slug.rpartition("_")
    source = source or "0"
    if (str(data.get("id")) != identifier or str(data.get("sourceId", 0)) != source
            or not re.fullmatch(ITEM_ID, slug)):
        raise CardDetailsError(f"AliExpress: ответ не соответствует карточке {slug}.")
    if ("html" not in data or not isinstance(data.get("properties"), list)
            or (data["html"] is None and not data["properties"])):
        raise CardDetailsError("AliExpress: изменился формат данных карточки.")
    values = {}
    brand = None
    for block in data["properties"]:
        if not isinstance(block, dict):
            raise CardDetailsError("AliExpress: изменился формат блока характеристик.")
        if str(block.get("id")) != identifier or str(block.get("sourceId", 0)) != source:
            continue
        groups = block.get("groups")
        if groups is not None and not isinstance(groups, list):
            raise CardDetailsError("AliExpress: изменился формат группы характеристик.")
        for group in groups or ():
            if not isinstance(group, dict):
                raise CardDetailsError("AliExpress: изменился формат группы характеристик.")
            properties = group.get("properties")
            if properties is not None and not isinstance(properties, list):
                raise CardDetailsError("AliExpress: изменился формат характеристик.")
            for prop in properties or ():
                if not isinstance(prop, dict):
                    raise CardDetailsError("AliExpress: изменился формат характеристик.")
                name, value = as_text(prop.get("name")), as_text(prop.get("value"))
                if not name or not value:
                    continue
                if name.casefold() in BRAND_NAMES:
                    if value.casefold() in NO_BRAND:
                        continue
                    brand = value[:255]
                values[name] = value
    attrs = {"characteristics": values} if values else {}
    if (count := as_count(data.get("galleryCount"))) is not None:
        attrs["photo_count"] = count
    return ProductDetails(description_text(data["html"]), brand, attrs)
