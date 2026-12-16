import math
from collections.abc import Sequence
from urllib.parse import urlencode

from django.conf import settings

from routing.models import FuelStation
from .providers import geocode_us_location, get_route

MILES_PER_METER = 0.000621371
EARTH_RADIUS_MILES = 3958.7613


class RoutePlanError(Exception):
    pass


class FuelDataUnavailable(RoutePlanError):
    pass


def _haversine_miles(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    delta_lat = lat2_rad - lat1_rad
    delta_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(delta_lon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(min(1.0, a)))


def _sample_route(coordinates: Sequence[Sequence[float]]) -> list[tuple[float, float, float]]:
    points = [(float(point[0]), float(point[1])) for point in coordinates]
    cumulative = [0.0]
    for previous, current in zip(points, points[1:]):
        cumulative.append(
            cumulative[-1] + _haversine_miles(*previous, *current)
        )
    total_miles = cumulative[-1]
    if total_miles == 0:
        raise RoutePlanError('The route has no measurable distance.')

    step_miles = 5.0
    target_distances = [float(index) * step_miles for index in range(int(total_miles / step_miles) + 1)]
    if not target_distances or target_distances[-1] < total_miles:
        target_distances.append(total_miles)
    samples = []
    segment_index = 0
    for target in target_distances:
        while segment_index < len(cumulative) - 2 and cumulative[segment_index + 1] < target:
            segment_index += 1
        segment_start = cumulative[segment_index]
        segment_length = cumulative[segment_index + 1] - segment_start
        fraction = 0.0 if segment_length == 0 else (target - segment_start) / segment_length
        lon1, lat1 = points[segment_index]
        lon2, lat2 = points[segment_index + 1]
        samples.append((lon1 + fraction * (lon2 - lon1), lat1 + fraction * (lat2 - lat1), target))
    return samples


def _find_corridor_stations(
    samples: Sequence[tuple[float, float, float]],
    corridor_miles: float,
) -> list[dict]:
    min_lon = min(point[0] for point in samples)
    max_lon = max(point[0] for point in samples)
    min_lat = min(point[1] for point in samples)
    max_lat = max(point[1] for point in samples)
    latitude_padding = corridor_miles / 69.0
    max_abs_latitude = min(89.0, max(abs(min_lat), abs(max_lat)) + latitude_padding)
    longitude_padding = corridor_miles / (69.0 * max(0.1, math.cos(math.radians(max_abs_latitude))))

    candidates = FuelStation.objects.filter(
        latitude__gte=min_lat - latitude_padding,
        latitude__lte=max_lat + latitude_padding,
        longitude__gte=min_lon - longitude_padding,
        longitude__lte=max_lon + longitude_padding,
    ).values(
        'opis_id',
        'name',
        'address',
        'city',
        'state',
        'retail_price',
        'latitude',
        'longitude',
    )

    stations = []
    max_distance_squared = corridor_miles ** 2
    for station in candidates:
        lat_scale = 69.0
        lon_scale = 69.0 * math.cos(math.radians(station['latitude']))
        nearest = None
        nearest_distance_squared = float('inf')
        for lon, lat, route_mile in samples:
            dx = (station['longitude'] - lon) * lon_scale
            dy = (station['latitude'] - lat) * lat_scale
            distance_squared = dx * dx + dy * dy
            if distance_squared < nearest_distance_squared:
                nearest_distance_squared = distance_squared
                nearest = route_mile
        if nearest is not None and nearest_distance_squared <= max_distance_squared:
            station['route_mile'] = nearest
            station['retail_price'] = float(station['retail_price'])
            stations.append(station)

    stations.sort(key=lambda station: (station['route_mile'], station['retail_price'], station['opis_id']))
    return stations


def _optimize_fuel_stops(stations: Sequence[dict], route_miles: float) -> tuple[list[dict], float, float]:
    max_range = float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES'])
    mpg = float(settings.FUEL_ROUTER['DEFAULT_MPG'])
    if not stations:
        raise RoutePlanError(
            'No fuel stations from the supplied data were found within the route corridor.'
        )

    start_reachable = [station for station in stations if station['route_mile'] <= max_range]
    if not start_reachable:
        raise RoutePlanError(
            'No listed fuel station is reachable within the first 500 miles of this route.'
        )
    near_origin = [
        station
        for station in start_reachable
        if station['route_mile'] <= corridor_limit_miles()
    ]
    start_price_station = min(
        near_origin or start_reachable,
        key=lambda station: (station['retail_price'], station['route_mile'], station['opis_id']),
    )

    # No starting fuel level is provided, so price a full origin tank using the
    # cheapest listed station near the route origin.
    best_cost = [float('inf')] * len(stations)
    previous = [-2] * len(stations)
    for index, station in enumerate(stations):
        distance = station['route_mile']
        if distance <= max_range:
            best_cost[index] = distance / mpg * start_price_station['retail_price']
            previous[index] = -1
        for prior in range(index):
            leg_miles = station['route_mile'] - stations[prior]['route_mile']
            if leg_miles > max_range:
                continue
            if best_cost[prior] == float('inf'):
                continue
            cost = best_cost[prior] + leg_miles / mpg * stations[prior]['retail_price']
            if cost < best_cost[index]:
                best_cost[index] = cost
                previous[index] = prior

    best_total = float('inf')
    last_station = None
    for index, station in enumerate(stations):
        remaining = route_miles - station['route_mile']
        if remaining <= max_range and best_cost[index] != float('inf'):
            total = best_cost[index] + remaining / mpg * station['retail_price']
            if total < best_total:
                best_total, last_station = total, index

    if route_miles <= max_range:
        best_total = route_miles / mpg * start_price_station['retail_price']
        last_station = None
    elif last_station is None:
        raise RoutePlanError(
            'The supplied fuel-price data has no sequence of stations that keeps every leg within 500 miles.'
        )

    selected = []
    cursor = last_station
    while cursor is not None:
        selected.append(stations[cursor])
        cursor = previous[cursor]
        if cursor == -1:
            break
    selected.reverse()

    # Stops at route origin are covered by the initial full-tank assumption.
    selected = [station for station in selected if station['route_mile'] > 1.0]
    return selected, best_total, start_price_station['retail_price']


def build_route_plan(start: str, finish: str) -> dict:
    if not FuelStation.objects.exists():
        raise FuelDataUnavailable(
            'Fuel-price data is not loaded. Run "python manage.py import_fuel_prices" first.'
        )
    try:
        start_location = geocode_us_location(start)
        finish_location = geocode_us_location(finish)
        route = get_route(
            start_location['coordinates'],
            finish_location['coordinates'],
        )
    except ValueError as exc:
        raise RoutePlanError(str(exc)) from exc

    route_miles = route['distance_meters'] * MILES_PER_METER
    samples = _sample_route(route['geometry']['coordinates'])
    corridor = min(
        float(settings.FUEL_ROUTER['DEFAULT_CORRIDOR_MILES']),
        float(settings.FUEL_ROUTER['MAX_CORRIDOR_MILES']),
    )
    stations = _find_corridor_stations(samples, corridor)
    stops, total_cost, initial_price = _optimize_fuel_stops(stations, route_miles)
    stop_details = []
    for station in stops:
        stop_details.append({
            'opis_id': station['opis_id'],
            'name': station['name'],
            'address': station['address'],
            'city': station['city'],
            'state': station['state'],
            'latitude': station['latitude'],
            'longitude': station['longitude'],
            'price_per_gallon': round(station['retail_price'], 3),
            'route_mile': round(station['route_mile'], 1),
            'distance_from_previous_stop_miles': round(
                station['route_mile'] - (stop_details[-1]['route_mile'] if stop_details else 0.0),
                1,
            ),
        })

    return {
        'start': start_location,
        'finish': finish_location,
        'distance_miles': round(route_miles, 1),
        'duration_minutes': round(route['duration_seconds'] / 60, 1),
        'vehicle': {
            'maximum_range_miles': float(settings.FUEL_ROUTER['DEFAULT_MAX_RANGE_MILES']),
            'miles_per_gallon': float(settings.FUEL_ROUTER['DEFAULT_MPG']),
        },
        'fuel': {
            'estimated_gallons': round(route_miles / float(settings.FUEL_ROUTER['DEFAULT_MPG']), 2),
            'estimated_total_cost_usd': round(total_cost, 2),
            'initial_tank_price_per_gallon_usd': round(initial_price, 3),
            'pricing_assumption': (
                'The vehicle starts with a full tank, priced using the cheapest supplied station '
                'within 30 route miles of the origin (or, if none is nearby, the cheapest station '
                'reachable within 500 route miles); subsequent route legs use the price at the '
                'preceding selected stop.'
            ),
        },
        'fuel_stops': stop_details,
        'map': {
            'provider': 'OpenStreetMap / OSRM',
            'openstreetmap_directions_url': (
                'https://www.openstreetmap.org/directions?'
                + urlencode({
                    'engine': 'fossgis_osrm_car',
                    'route': (
                        f'{start_location["coordinates"][1]},{start_location["coordinates"][0]};'
                        f'{finish_location["coordinates"][1]},{finish_location["coordinates"][0]}'
                    ),
                })
            ),
            'route_geometry': route['geometry'],
            'fuel_station_markers': [
                {
                    'opis_id': stop['opis_id'],
                    'name': stop['name'],
                    'coordinates': [stop['longitude'], stop['latitude']],
                    'price_per_gallon': round(stop['retail_price'], 3),
                }
                for stop in stops
            ],
        },
        'data': {
            'fuel_price_source': 'Provided OPIS truckstop assessment CSV',
            'station_count_considered': len(stations),
            'corridor_width_miles': corridor,
        },
    }


def corridor_limit_miles() -> float:
    return min(
        float(settings.FUEL_ROUTER['DEFAULT_CORRIDOR_MILES']) * 2,
        float(settings.FUEL_ROUTER['MAX_CORRIDOR_MILES']),
    )
