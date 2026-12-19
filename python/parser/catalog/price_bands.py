import math
from collections.abc import Awaitable, Callable
from statistics import NormalDist

from .planning import CATEGORY_SIZE, PriceDistribution


PRICE_BANDS = 10
MIN_PER_BAND = CATEGORY_SIZE // PRICE_BANDS
MAX_COUNT_REQUESTS = 60
normal_quantile = NormalDist().inv_cdf


def next_price(counts: dict[int, int], goal: int, start: int, total: int, left: int, right: int) -> int:
    # For skewed prices try a log-normal estimate from the nearest measured percentiles.
    # This only chooses a query. The storefront must still confirm every cut.
    linear_count = (left - start) / (right - start) * counts[right]
    if abs(linear_count - counts[left]) > total * 0.02:
        nearest = sorted((p for p, n in counts.items() if 0.01 * total < n < 0.99 * total),
                         key=lambda p: abs(counts[p] - goal))
        if len(nearest) >= 2:
            a, b = nearest[:2]
            if abs(counts[b] - counts[a]) > total * 0.04:
                z = normal_quantile(counts[a] / total)
                ratio = (normal_quantile(goal / total) - z) / (normal_quantile(counts[b] / total) - z)
                estimate = math.log(a) + ratio * math.log(b / a)
                if math.log(max(1, left)) < estimate < math.log(right):
                    return max(left + 1, min(right - 1, round(math.exp(estimate))))
    if right > 4 * max(1, left):
        guess = math.sqrt(max(1, left) * right)
    else:
        fraction = (goal - counts[left]) / (counts[right] - counts[left])
        guess = left + max(0.1, min(0.9, fraction)) * (right - left)
    return max(left + 1, min(right - 1, round(guess)))


async def deciles(bounds: PriceDistribution, count_below: Callable[[int], Awaitable[int]]) -> tuple[int, ...] | None:
    """Find nine inclusive lower bounds in rubles using cumulative storefront counts."""
    total = bounds.total
    if total < CATEGORY_SIZE or bounds.minimum_u is None or bounds.maximum_u is None:
        return None
    start, end = bounds.minimum_u // 100, bounds.maximum_u // 100 + 1
    if end - start < PRICE_BANDS:
        return None

    counts = {start: 0, end: total}
    cuts = []
    previous = start
    # Aim for 10% per band, allowing one percentage point of error.
    for i in range(1, PRICE_BANDS):
        minimum = counts[previous] + MIN_PER_BAND
        maximum = total - (PRICE_BANDS - i) * MIN_PER_BAND
        goal = max(minimum, min(maximum, round(total * i / PRICE_BANDS)))
        while True:
            candidates = [p for p, n in counts.items() if p > previous and minimum <= n <= maximum]
            best = min(candidates, key=lambda p: abs(counts[p] - goal), default=None)
            if best is not None and abs(counts[best] - goal) <= total / 100:
                break
            left = max(p for p, n in counts.items() if n < goal)
            right = min(p for p, n in counts.items() if n >= goal)
            if right - left <= 1 or len(counts) - 2 >= MAX_COUNT_REQUESTS:
                if best is None:
                    return None
                break
            price = next_price(counts, goal, start, total, left, right)
            observed = await count_below(price)
            # Counts can drift while the storefront is being queried.
            counts[price] = max(counts[left], min(counts[right], observed))
        cuts.append(best)
        previous = best
    return tuple(cuts)
