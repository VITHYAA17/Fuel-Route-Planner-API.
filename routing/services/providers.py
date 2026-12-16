import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache


class ExternalServiceError(Exception):
    def __init__(self, provider: str, message: str):
        self.provider = provider
        super().__init__(message)


def _get_json(url: str, provider: str) -> dict:
    """Fetch URL and parse JSON, asserting the root is a dict."""
    return _get_json_any(url, provider, expect_dict=True)  # type: ignore[return-value]


def _get_json_any(url: str, provider: str, expect_dict: bool = False) -> dict | list:
    """Fetch URL and parse JSON. Raises ExternalServiceError on any failure."""
    request = Request(url, headers={'User-Agent': 'FuelRoutePlanner/1.0'})
    try:
        with urlopen(
            request,
            timeout=settings.FUEL_ROUTER['REQUEST_TIMEOUT_SECONDS'],
        ) as response:
            payload = response.read()
    except HTTPError as exc:
        raise ExternalServiceError(
            provider,
            f'{provider} returned HTTP {exc.code}.',
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, 'reason', exc)
        raise ExternalServiceError(
            provider,
            f'{provider} request failed ({type(reason).__name__}): {reason}',
        ) from exc
    try:
        result = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ExternalServiceError(
            provider,
            f'{provider} returned invalid JSON: {exc}',
        ) from exc
    if expect_dict and not isinstance(result, dict):
        raise ExternalServiceError(provider, f'{provider} returned an unexpected response shape.')
    return result


def geocode_us_location(location: str) -> dict:
    location_hash = hashlib.sha256(location.casefold().strip().encode()).hexdigest()
    cache_key = f'geocode_{location_hash}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    endpoint = settings.FUEL_ROUTER['PHOTON_BASE_URL']
    url = f'{endpoint}?{urlencode({"q": location, "limit": 1, "lang": "en"})}'
    result = _get_json(url, 'Photon')
    features = result.get('features') or []
    if not features:
        raise ValueError(f'Could not find a location for "{location}".')

    feature = features[0]
    if not isinstance(feature, dict):
        raise ExternalServiceError('Photon', 'Geocoding provider returned an invalid location.')
    properties = feature.get('properties') or {}
    if not isinstance(properties, dict):
        raise ExternalServiceError('Photon', 'Geocoding provider returned invalid location details.')
    country_code = (properties.get('countrycode') or '').upper()
    country_name = (properties.get('country') or '').casefold()
    if country_code != 'US' and country_name not in {'united states', 'usa'}:
        raise ValueError(f'"{location}" must resolve to a location in the United States.')

    coordinates = (feature.get('geometry') or {}).get('coordinates') or []
    if len(coordinates) < 2:
        raise ExternalServiceError('Photon', 'Geocoding provider returned invalid coordinates.')
    try:
        longitude, latitude = float(coordinates[0]), float(coordinates[1])
    except (TypeError, ValueError) as exc:
        raise ExternalServiceError('Photon', 'Geocoding provider returned invalid coordinates.') from exc
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise ExternalServiceError('Photon', 'Geocoding provider returned out-of-range coordinates.')
    result_location = {
        'label': properties.get('name') or location,
        'coordinates': [longitude, latitude],
    }
    cache.set(cache_key, result_location, settings.FUEL_ROUTER['GEOCODE_CACHE_TTL_SECONDS'])
    return result_location


def geocode_pair(start: str, finish: str) -> tuple[dict, dict]:
    """Geocode start and finish concurrently to halve round-trip latency."""
    results: dict[str, dict] = {}
    errors: dict[str, Exception] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(geocode_us_location, start): 'start',
            pool.submit(geocode_us_location, finish): 'finish',
        }
        for future in as_completed(futures):
            key = futures[future]
            try:
                results[key] = future.result()
            except Exception as exc:
                errors[key] = exc
    if errors:
        raise next(iter(errors.values()))
    return results['start'], results['finish']


def get_route(start: list[float], finish: list[float]) -> dict:
    coordinates = f'{start[0]},{start[1]};{finish[0]},{finish[1]}'
    endpoint = settings.FUEL_ROUTER['OSRM_BASE_URL'].rstrip('/')
    url = (
        f'{endpoint}/route/v1/driving/{coordinates}?'
        f'{urlencode({"overview": "full", "geometries": "geojson", "steps": "false"})}'
    )
    route_key = f'{start[0]:.5f},{start[1]:.5f}:{finish[0]:.5f},{finish[1]:.5f}'
    cache_key = f'route_{hashlib.sha256(route_key.encode()).hexdigest()}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    result = _get_json(url, 'OSRM')
    routes = result.get('routes') or []
    if result.get('code') != 'Ok' or not routes:
        raise ValueError('No driving route could be found between these locations.')
    route = routes[0]
    if not isinstance(route, dict):
        raise ExternalServiceError('OSRM', 'Routing provider returned an invalid route.')
    geometry = route.get('geometry') or {}
    if not isinstance(geometry, dict):
        raise ExternalServiceError('OSRM', 'Routing provider returned invalid route geometry.')
    route_coordinates = geometry.get('coordinates') or []
    if geometry.get('type') != 'LineString' or len(route_coordinates) < 2:
        raise ExternalServiceError('OSRM', 'Routing provider returned invalid route geometry.')
    for point in route_coordinates:
        if not isinstance(point, list) or len(point) < 2:
            raise ExternalServiceError('OSRM', 'Routing provider returned invalid route geometry.')
        try:
            longitude, latitude = float(point[0]), float(point[1])
        except (TypeError, ValueError) as exc:
            raise ExternalServiceError('OSRM', 'Routing provider returned invalid route geometry.') from exc
        if (
            not math.isfinite(longitude)
            or not math.isfinite(latitude)
            or not (-180 <= longitude <= 180 and -90 <= latitude <= 90)
        ):
            raise ExternalServiceError('OSRM', 'Routing provider returned invalid route geometry.')
    try:
        distance_meters = float(route['distance'])
        duration_seconds = float(route['duration'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ExternalServiceError('OSRM', 'Routing provider returned invalid route metrics.') from exc
    if (
        not math.isfinite(distance_meters)
        or not math.isfinite(duration_seconds)
        or distance_meters <= 0
        or duration_seconds < 0
    ):
        raise ExternalServiceError('OSRM', 'Routing provider returned invalid route metrics.')
    route_data = {
        'distance_meters': distance_meters,
        'duration_seconds': duration_seconds,
        'geometry': geometry,
    }
    cache.set(cache_key, route_data, settings.FUEL_ROUTER['ROUTE_CACHE_TTL_SECONDS'])
    return route_data
