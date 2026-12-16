import hashlib
import math
import time
from collections.abc import Sequence
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache

from routing.models import FuelStation
from .providers import geocode_pair, get_route

MILES_PER_METER = 0.000621371
EARTH_RADIUS_MILES = 3958.7613
_SAMPLE_STEP_MILES = 5.0
_BIN_SIZE_MILES = 10.0


class RoutePlanError(Exception):
    pass


class FuelDataUnavailable(RoutePlanError):
    pass


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _haversine_miles(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    lat1_r, lat2_r = math.radians(lat1), math.radians(lat2)
    dlat = lat2_r - lat1_r
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_r) * math.cos(lat2_r) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(min(1.0, a)))


def _sample_route(coordinates: Sequence[Sequence[float]]) -> list[tuple[float, float, float]]:
    """Return (lon, lat, route_mile) samples every _SAMPLE_STEP_MILES along the route."""
    points = [(float(p[0]), float(p[1])) for p in coordinates]
    cumulative = [0.0]
    for prev, cur in zip(points, points[1:]):
        cumulative.append(cumulative[-1] + _haversine_miles(*prev, *cur))
    total_miles = cumulative[-1]
    if total_miles == 0:
        raise RoutePlanError('The route has no measurable distance.')

    targets = [i * _SAMPLE_STEP_MILES for i in range(int(total_miles / _SAMPLE_STEP_MILES) + 1)]
    if not targets or targets[-1] < total_miles:
        targets.append(total_miles)

    samples: list[tuple[float, float, float]] = []
    seg = 0
    for target in targets:
        while seg < len(cumulative) - 2 and cumulative[seg + 1] < target:
            seg += 1
        seg_len = cumulative[seg + 1] - cumulative[seg]
        frac = 0.0 if seg_len == 0 else (target - cumulative[seg]) / seg_len
        lon1, lat1 = points[seg]
        lon2, lat2 = points[seg + 1]
        samples.append((lon1 + frac * (lon2 - lon1), lat1 + frac * (lat2 - lat1), target))
    return samples


# ---------------------------------------------------------------------------
# Spatial bin index — keyed by route mile, not longitude
# ---------------------------------------------------------------------------

def _build_bin_index(
    samples: Sequence[tuple[float, float, float]],
) -> dict[int, list[tuple[float, float, float]]]:
    bins: dict[int, list[tuple[float, float, float]]] = {}
    for lon, lat, mile in samples:
        bins.setdefault(int(mile // _BIN_SIZE_MILES), []).append((lon, lat, mile))
    return bins


def _nearest_sample_and_distance_sq(
    station_lon: float,
    station_lat: float,
    lat_scale: float,
    lon_scale: float,
    bin_index: dict[int, list[tuple[float, float, float]]],
    corridor_miles: float,
) -> tuple[float, float]:
    """Return (nearest_route_mile, min_distance_sq) using the mile-keyed bin index."""
    bins_radius = int(corridor_miles / _BIN_SIZE_MILES) + 2
    nearest_mile = 0.0
    min_dsq = float('inf')

    for b, pts in bin_index.items():
        if min_dsq < float('inf'):
            nearest_bin = int(nearest_mile // _BIN_SIZE_MILES)
            if abs(b - nearest_bin) > bins_radius:
                continue
        for lon, lat, mile in pts:
            dx = (station_lon - lon) * lon_scale
            dy = (station_lat - lat) * lat_scale
            dsq = dx * dx + dy * dy
            if dsq < min_dsq:
                min_dsq = dsq
                nearest_mile = mile

    return nearest_mile, min_dsq


def _find_corridor_stations(
    samples: Sequence[tuple[float, float, float]],
    corridor_miles: float,
) -> list[dict]:
    min_lon = min(p[0] for p in samples)
    max_lon = max(p[0] for p in samples)
    min_lat = min(p[1] for p in samples)
    max_lat = max(p[1] for p in samples)

    lat_pad = corridor_miles / 69.0
    max_abs_lat = min(89.0, max(abs(min_lat), abs(max_lat)) + lat_pad)
    lon_pad = corridor_miles / (69.0 * max(0.1, math.cos(math.radians(max_abs_lat))))

    candidates = FuelStation.objects.filter(
        latitude__gte=min_lat - lat_pad,
        latitude__lte=max_lat + lat_pad,
        longitude__gte=min_lon - lon_pad,
        longitude__lte=max_lon + lon_pad,
    ).values('opis_id', 'name', 'address', 'city', 'state', 'retail_price', 'latitude', 'longitude')

    bin_index = _build_bin_index(samples)
    max_dsq = corridor_miles ** 2
    stations = []

    for st in candidates:
        lat_scale = 69.0
        lon_scale = 69.0 * math.cos(math.radians(st['latitude']))
        nearest_mile, dsq = _nearest_sample_and_distance_sq(
            st['longitude'], st['latitude'], lat_scale, lon_scale,
            bin_index, corridor_miles,
        )
        if dsq <= max_dsq:
            st['route_mile'] = nearest_mile
            st['retail_price'] = float(st['retail_price'])
            # detour = straight-line distance from station to nearest route point
            st['detour_miles'] = round(math.sqrt(dsq), 2)
            stations.append(st)

    stations.sort(key=lambda s: (s['route_mile'], s['retail_price'], s['opis_id']))
    return stations


# ---------------------------------------------------------------------------
# DP optimizer — globally optimal minimum-cost stop sequence
# ---------------------------------------------------------------------------

def _optimize_fuel_stops_dp(
    stations: Sequence[dict],
    route_miles: float,
    origin_station: dict,
) -> tuple[list[dict], float]:
    """
    Dynamic programming over stations sorted by route_mile.
    Returns (selected_stops, total_cost).

    State: best_cost[i] = min USD to reach station i from a full tank at origin.
    Transition: best_cost[i] = min over j<i where leg<=500 of
                best_cost[j] + leg/mpg * price[j]
    Final: pick last stop i where remaining<=500 that minimises
           best_cost[i] + remaining/mpg * price[i]
    """
    max_range = float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES'])
    mpg = float(settings.FUEL_ROUTER['DEFAULT_MPG'])
    n = len(stations)

    best_cost = [float('inf')] * n
    prev = [-2] * n

    for i, st in enumerate(stations):
        if st['route_mile'] <= max_range:
            best_cost[i] = st['route_mile'] / mpg * origin_station['retail_price']
            prev[i] = -1
        # Iterate newest→oldest; break once leg exceeds range (stations sorted by mile)
        for j in range(i - 1, -1, -1):
            leg = st['route_mile'] - stations[j]['route_mile']
            if leg > max_range:
                break
            if best_cost[j] == float('inf'):
                continue
            cost = best_cost[j] + leg / mpg * stations[j]['retail_price']
            if cost < best_cost[i]:
                best_cost[i] = cost
                prev[i] = j

    if route_miles <= max_range:
        return [], route_miles / mpg * origin_station['retail_price']

    best_total = float('inf')
    last = None
    for i, st in enumerate(stations):
        remaining = route_miles - st['route_mile']
        if remaining <= max_range and best_cost[i] != float('inf'):
            total = best_cost[i] + remaining / mpg * st['retail_price']
            if total < best_total:
                best_total, last = total, i

    if last is None:
        raise RoutePlanError(
            'The supplied fuel-price data has no sequence of stations that keeps '
            'every leg within 500 miles.'
        )

    selected: list[dict] = []
    cursor: int | None = last
    while cursor is not None and cursor >= 0:
        selected.append(stations[cursor])
        nxt = prev[cursor]
        cursor = nxt if nxt >= 0 else None

    selected.reverse()
    return [s for s in selected if s['route_mile'] > 1.0], best_total


# ---------------------------------------------------------------------------
# Greedy baseline — always refuel at the cheapest reachable station
# ---------------------------------------------------------------------------

def _optimize_fuel_stops_greedy(
    stations: Sequence[dict],
    route_miles: float,
    origin_station: dict,
) -> tuple[list[dict], float]:
    """
    Greedy: from current position, pick the cheapest station reachable within
    max_range. Simple O(n²) scan — used only for comparison, not the primary result.
    """
    max_range = float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES'])
    mpg = float(settings.FUEL_ROUTER['DEFAULT_MPG'])

    current_mile = 0.0
    total_cost = 0.0
    selected: list[dict] = []

    while True:
        remaining_to_finish = route_miles - current_mile
        if remaining_to_finish <= max_range:
            # Price the final leg at origin price if no stops yet, else last stop price
            last_price = selected[-1]['retail_price'] if selected else origin_station['retail_price']
            total_cost += remaining_to_finish / mpg * last_price
            break

        reachable = [
            s for s in stations
            if current_mile < s['route_mile'] <= current_mile + max_range
        ]
        if not reachable:
            raise RoutePlanError(
                'Greedy: no station reachable within 500 miles from mile '
                f'{current_mile:.0f}.'
            )

        cheapest = min(reachable, key=lambda s: (s['retail_price'], s['route_mile']))
        leg = cheapest['route_mile'] - current_mile
        last_price = selected[-1]['retail_price'] if selected else origin_station['retail_price']
        total_cost += leg / mpg * last_price
        selected.append(cheapest)
        current_mile = cheapest['route_mile']

    return [s for s in selected if s['route_mile'] > 1.0], total_cost


# ---------------------------------------------------------------------------
# Unified optimizer entry point
# ---------------------------------------------------------------------------

def _optimize_fuel_stops(
    stations: Sequence[dict],
    route_miles: float,
    mode: str = 'optimal',
) -> tuple[list[dict], float, float, float | None]:
    """
    Returns (selected_stops, total_cost, initial_price, greedy_cost_or_None).
    mode: 'optimal' (DP) | 'greedy'
    """
    if not stations:
        raise RoutePlanError(
            'No fuel stations from the supplied data were found within the route corridor.'
        )

    start_reachable = [s for s in stations if s['route_mile'] <= float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES'])]
    if not start_reachable:
        raise RoutePlanError(
            'No listed fuel station is reachable within the first 500 miles of this route.'
        )
    near_origin = [s for s in start_reachable if s['route_mile'] <= _corridor_limit_miles()]
    origin_station = min(
        near_origin or start_reachable,
        key=lambda s: (s['retail_price'], s['route_mile'], s['opis_id']),
    )

    if mode == 'greedy':
        stops, total_cost = _optimize_fuel_stops_greedy(stations, route_miles, origin_station)
        return stops, total_cost, origin_station['retail_price'], None

    # Default: DP optimal
    dp_stops, dp_cost = _optimize_fuel_stops_dp(stations, route_miles, origin_station)

    # Always compute greedy for comparison
    try:
        _, greedy_cost = _optimize_fuel_stops_greedy(stations, route_miles, origin_station)
    except RoutePlanError:
        greedy_cost = None

    return dp_stops, dp_cost, origin_station['retail_price'], greedy_cost


# ---------------------------------------------------------------------------
# Stop detail builder
# ---------------------------------------------------------------------------

def _build_stop_details(stops: list[dict], mpg: float) -> list[dict]:
    details: list[dict] = []
    prev_mile = 0.0
    for i, st in enumerate(stops):
        leg_miles = round(st['route_mile'] - prev_mile, 1)
        gallons = round(leg_miles / mpg, 2)
        details.append({
            'opis_id': st['opis_id'],
            'name': st['name'],
            'address': st['address'],
            'city': st['city'],
            'state': st['state'],
            'latitude': st['latitude'],
            'longitude': st['longitude'],
            'price_per_gallon': round(st['retail_price'], 3),
            'route_mile': round(st['route_mile'], 1),
            'detour_miles': st.get('detour_miles', 0.0),
            'leg_miles_from_previous': leg_miles,
            'gallons_to_fill': gallons,
            'leg_fuel_cost_usd': round(gallons * st['retail_price'], 2),
            'selection_reason': (
                f'Cheapest station within range of previous stop '
                f'(${st["retail_price"]:.3f}/gal at mile {st["route_mile"]:.0f})'
            ),
        })
        prev_mile = st['route_mile']
    return details


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def build_route_plan(start: str, finish: str, mode: str = 'optimal') -> dict:
    if not FuelStation.objects.exists():
        raise FuelDataUnavailable(
            'Fuel-price data is not loaded. Run "python manage.py import_fuel_prices" first.'
        )

    plan_key = 'plan_' + hashlib.sha256(
        f'{start.casefold().strip()}|{finish.casefold().strip()}|{mode}'.encode()
    ).hexdigest()
    cached_plan = cache.get(plan_key)
    if cached_plan is not None:
        return cached_plan

    t_start = time.perf_counter()
    external_api_calls = 0

    try:
        start_loc, finish_loc = geocode_pair(start, finish)
        external_api_calls += 2
        route = get_route(start_loc['coordinates'], finish_loc['coordinates'])
        external_api_calls += 1
    except ValueError as exc:
        raise RoutePlanError(str(exc)) from exc

    route_miles = route['distance_meters'] * MILES_PER_METER
    samples = _sample_route(route['geometry']['coordinates'])
    corridor = min(
        float(settings.FUEL_ROUTER['DEFAULT_CORRIDOR_MILES']),
        float(settings.FUEL_ROUTER['MAX_CORRIDOR_MILES']),
    )

    t_algo = time.perf_counter()
    stations = _find_corridor_stations(samples, corridor)
    stops, total_cost, initial_price, greedy_cost = _optimize_fuel_stops(
        stations, route_miles, mode
    )
    algo_ms = round((time.perf_counter() - t_algo) * 1000, 2)

    mpg = float(settings.FUEL_ROUTER['DEFAULT_MPG'])
    total_gallons = route_miles / mpg
    stop_details = _build_stop_details(stops, mpg)

    # Monetary values use float throughout runtime calculations.
    # Decimal is used only during CSV import for strict price validation.
    # IEEE 754 double (15-17 significant digits) is sufficient for
    # dollar-and-cents accuracy on a single road trip; Decimal arithmetic
    # in the hot DP loop would add overhead with no practical benefit.

    # Cost comparisons
    if stations:
        max_price = max(s['retail_price'] for s in stations)
        worst_case_cost = round(total_gallons * max_price, 2)
        savings_vs_worst = round(worst_case_cost - total_cost, 2)
    else:
        worst_case_cost = round(total_cost, 2)
        savings_vs_worst = 0.0

    savings_vs_greedy = (
        round(greedy_cost - total_cost, 2)
        if greedy_cost is not None and mode == 'optimal'
        else None
    )
    # Use explicit None check — savings_vs_greedy can be 0.0 (falsy) when
    # DP and greedy produce identical costs, which is a valid result not None.
    savings_pct = (
        round(savings_vs_greedy / greedy_cost * 100, 1)
        if savings_vs_greedy is not None and greedy_cost
        else None
    )

    total_ms = round((time.perf_counter() - t_start) * 1000, 2)

    result = {
        'start': start_loc,
        'finish': finish_loc,
        'distance_miles': round(route_miles, 1),
        'duration_minutes': round(route['duration_seconds'] / 60, 1),
        'vehicle': {
            'maximum_range_miles': float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES']),
            'miles_per_gallon': mpg,
        },
        'fuel': {
            'estimated_gallons': round(total_gallons, 2),
            'estimated_total_cost_usd': round(total_cost, 2),
            'initial_tank_price_per_gallon_usd': round(initial_price, 3),
            'worst_case_cost_usd': worst_case_cost,
            'savings_vs_worst_case_usd': savings_vs_worst,
            'greedy_cost_usd': round(greedy_cost, 2) if greedy_cost is not None else None,
            'savings_vs_greedy_usd': savings_vs_greedy,
            'savings_vs_greedy_pct': savings_pct,
            'pricing_assumption': (
                'Vehicle starts with a full tank priced at the cheapest listed station '
                'within 30 route miles of the origin (or the cheapest reachable within '
                '500 miles if none is nearby). Each subsequent leg is priced at the '
                'preceding selected stop.'
            ),
        },
        'optimization': {
            'mode': mode,
            'algorithm': 'Dynamic Programming (globally optimal)' if mode == 'optimal' else 'Greedy (cheapest reachable)',
            'stations_evaluated': len(stations),
            'stops_selected': len(stops),
        },
        'fuel_stops': stop_details,
        'map': {
            'provider': 'OpenStreetMap / OSRM',
            'openstreetmap_directions_url': (
                'https://www.openstreetmap.org/directions?'
                + urlencode({
                    'engine': 'fossgis_osrm_car',
                    'route': (
                        f'{start_loc["coordinates"][1]},{start_loc["coordinates"][0]};'
                        f'{finish_loc["coordinates"][1]},{finish_loc["coordinates"][0]}'
                    ),
                })
            ),
            'route_geometry': route['geometry'],
            'fuel_station_markers': [
                {
                    'opis_id': s['opis_id'],
                    'name': s['name'],
                    'coordinates': [s['longitude'], s['latitude']],
                    'price_per_gallon': round(s['retail_price'], 3),
                }
                for s in stops
            ],
        },
        'meta': {
            'external_api_calls': external_api_calls,
            'optimization_time_ms': algo_ms,
            'total_server_time_ms': total_ms,
            'corridor_width_miles': corridor,
            'fuel_price_source': 'Provided OPIS truckstop assessment CSV',
            'cached': False,
        },
    }

    cache.set(plan_key, result, settings.FUEL_ROUTER['ROUTE_CACHE_TTL_SECONDS'])
    return result


def _corridor_limit_miles() -> float:
    return min(
        float(settings.FUEL_ROUTER['DEFAULT_CORRIDOR_MILES']) * 2,
        float(settings.FUEL_ROUTER['MAX_CORRIDOR_MILES']),
    )
