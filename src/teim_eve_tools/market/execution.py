from decimal import Decimal as D
from itertools import accumulate

from ..errors import EveToolsError
from .data import HUBS
from .pricing import executable
from .tracking import epoch


def order_market_quantity(book, price, *, exclude_id, issued_at=None):
    ahead = newer = 0
    for offer in book:
        if offer["order_id"] == exclude_id or offer.get("is_buy_order", False):
            continue
        ask = D(offer["price"])
        if ask > price:
            continue
        is_newer = issued_at is not None and offer.get("issued") and epoch(offer["issued"]) > issued_at
        if ask == price and is_newer:
            continue
        ahead += offer["volume_remain"]
        if is_newer:
            newer += offer["volume_remain"]
    return ahead, newer


def resolve_bid_ranges(market, hub, book, distances):
    """Resolve off-station bid coverage using only public system and route data."""
    station = HUBS[hub][1]
    eligible, unresolved = [], []
    station_key = ("station", station)
    for row in book:
        if not row.get("is_buy_order") or row["location_id"] == station:
            continue
        order_range = str(row.get("range", "station"))
        if order_range == "region":
            eligible.append(row["order_id"])
            continue
        if order_range != "solarsystem" and not order_range.isdecimal():
            continue
        try:
            if station_key not in distances:
                try:
                    distances[station_key] = market.get(f"/universe/stations/{station}/", static=True)["system_id"]
                except (EveToolsError, KeyError, TypeError):
                    distances[station_key] = None
            destination = distances[station_key]
            if destination is None:
                unresolved.append(row["order_id"])
                continue
            origin = row["system_id"]
            if origin == destination:
                eligible.append(row["order_id"])
                continue
            if order_range == "solarsystem":
                continue
            key = (origin, destination)
            if key not in distances and len(distances) < 24:
                try:
                    distances[key] = market.route_distance(origin, destination)
                except (EveToolsError, KeyError, TypeError):
                    distances[key] = None
            distance = distances.get(key)
            if distance is None:
                unresolved.append(row["order_id"])
            elif distance <= int(order_range):
                eligible.append(row["order_id"])
        except (EveToolsError, KeyError, TypeError):
            unresolved.append(row["order_id"])
    return dict(eligible=eligible, unresolved=unresolved)


def market_bids(item, hub, own):
    station = HUBS[hub][1]
    coverage = item.get("bid_ranges", {}).get(hub, {})
    eligible = set(coverage.get("eligible", ()))
    unresolved = set(coverage.get("unresolved", ()))
    book = []
    unresolved.difference_update(own)
    for row in item["books"].get(hub, ()):
        if not row.get("is_buy_order") or row["order_id"] in own or row["volume_remain"] <= 0:
            continue
        price = D(row["price"])
        if price <= 0:
            continue
        if row["location_id"] == station or row["order_id"] in eligible or row.get("range") == "region":
            book.append((price, row.get("issued", ""), row["volume_remain"], row.get("min_volume", 1)))
        elif hub not in item.get("bid_ranges", {}) and row.get("range") not in (None, "station"):
            unresolved.add(row["order_id"])
    # Equal prices retain the public book order when age is unavailable.
    book.sort(key=lambda bid: (-bid[0], not bid[1], bid[1]))
    return [(price, volume, minimum) for price, _, volume, minimum in book], unresolved


def _submit(book, quantity):
    left = quantity
    remainder = list(book)
    limit = None
    for index, (price, volume, minimum) in enumerate(book):
        take = min(volume, left)
        if take < min(minimum, volume) or not take:
            continue
        remainder[index] = (price, volume - take, minimum)
        limit = price
        left -= take
        if not left:
            break
    return dict(quantity=quantity - left, limit=limit), remainder


def liquidation(book, quantity):
    """Compare one submission with bounded two-submission plans on remaining depth."""
    depth, depth_covered = executable([(p, q, 1) for p, q, _ in book], quantity)
    single, _ = _submit(book, quantity)
    covered = single["quantity"]
    submissions = [single] if covered == quantity else []
    gross = single["limit"] * quantity if submissions else None
    single_gross = gross
    if book and quantity > 1 and (gross is None or single["limit"] < book[0][0]):
        boundaries = {quantity // 2, *accumulate(q for _, q, _ in book[:12])}
        boundaries.update(minimum - 1 for _, _, minimum in book[:12])
        sizes = {size for boundary in boundaries for size in (boundary, quantity - boundary) if 0 < size < quantity}
        for size in sorted(sizes, key=lambda size: (abs(2 * size - quantity), size))[:16]:
            first, remaining = _submit(book, size)
            if first["quantity"] != size:
                continue
            second, _ = _submit(remaining, quantity - size)
            covered = max(covered, size + second["quantity"])
            if second["quantity"] != quantity - size:
                continue
            value = size * first["limit"] + second["quantity"] * second["limit"]
            if gross is None or value > gross:
                gross, submissions = value, [first, second]
    return dict(depth_vwap=depth, depth_covered=depth_covered, single_gross=single_gross,
                single_covered=single["quantity"], gross=gross, covered=covered, submissions=submissions)
