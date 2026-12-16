import math
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from .models import FuelStation
from .services.planner import MILES_PER_METER, _optimize_fuel_stops
from .services.planner import RoutePlanError, build_route_plan
from .services.providers import geocode_us_location, get_route


def station(opis_id: int, route_mile: float, price: float) -> dict:
    return {
        'opis_id': opis_id,
        'route_mile': route_mile,
        'retail_price': price,
    }


class FuelStopOptimizationTests(SimpleTestCase):
    def test_selects_price_effective_stops_without_exceeding_range(self):
        stations = [
            station(1, 0, 3.00),
            station(2, 400, 2.00),
            station(3, 800, 4.00),
        ]

        stops, total_cost, initial_price = _optimize_fuel_stops(stations, 900)

        self.assertEqual([stop['opis_id'] for stop in stops], [2])
        self.assertEqual(initial_price, 3.00)
        self.assertEqual(total_cost, 220.0)
        self.assertLessEqual(stops[0]['route_mile'], 500)
        self.assertLessEqual(900 - stops[0]['route_mile'], 500)

    def test_trip_within_one_tank_has_no_en_route_stops(self):
        stops, total_cost, initial_price = _optimize_fuel_stops(
            [station(1, 0, 3.25)],
            300,
        )

        self.assertEqual(stops, [])
        self.assertEqual(total_cost, 97.5)
        self.assertEqual(initial_price, 3.25)

    def test_unreachable_station_gap_returns_actionable_error(self):
        with self.assertRaisesRegex(RoutePlanError, 'no sequence of stations'):
            _optimize_fuel_stops(
                [station(1, 0, 3.00), station(2, 700, 3.00)],
                900,
            )


class RoutePlanApiTests(SimpleTestCase):
    def setUp(self):
        self.client = APIClient()

    def test_route_plan_requires_both_locations(self):
        response = self.client.post('/api/route-plan/', {'start': 'Boston'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('finish', response.json())

    @patch('routing.views.build_route_plan')
    def test_route_plan_returns_planner_result(self, build_route_plan):
        expected = {'distance_miles': 100, 'fuel_stops': []}
        build_route_plan.return_value = expected

        response = self.client.post(
            '/api/route-plan/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        build_route_plan.assert_called_once_with('Boston, MA', 'New York, NY')

    def test_health_endpoint(self):
        response = self.client.get('/api/health/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})


class ProviderCacheTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @patch('routing.services.providers._get_json')
    def test_geocoding_is_cached_and_returns_lon_lat(self, get_json):
        get_json.return_value = {
            'features': [{
                'properties': {'countrycode': 'US', 'name': 'Boston'},
                'geometry': {'coordinates': [-71.06, 42.36]},
            }],
        }

        first = geocode_us_location('Boston, MA')
        second = geocode_us_location('Boston, MA')

        self.assertEqual(first, {'label': 'Boston', 'coordinates': [-71.06, 42.36]})
        self.assertEqual(second, first)
        get_json.assert_called_once()

    @patch('routing.services.providers._get_json')
    def test_route_request_is_cached(self, get_json):
        route = {
            'distance_meters': 1000.0,
            'duration_seconds': 100.0,
            'geometry': {
                'type': 'LineString',
                'coordinates': [[-71.06, 42.36], [-71.05, 42.37]],
            },
        }
        get_json.return_value = {'code': 'Ok', 'routes': [{
            'distance': route['distance_meters'],
            'duration': route['duration_seconds'],
            'geometry': route['geometry'],
        }]}

        first = get_route([-71.06, 42.36], [-71.05, 42.37])
        second = get_route([-71.06, 42.36], [-71.05, 42.37])

        self.assertEqual(first, route)
        self.assertEqual(second, route)
        get_json.assert_called_once()

    @patch('routing.services.providers._get_json')
    def test_geocoder_rejects_non_us_locations(self, get_json):
        get_json.return_value = {
            'features': [{
                'properties': {'countrycode': 'CA'},
                'geometry': {'coordinates': [-73.56, 45.50]},
            }],
        }

        with self.assertRaisesRegex(ValueError, 'United States'):
            geocode_us_location('Montreal')


class RoutePlannerIntegrationTests(TestCase):
    @patch('routing.services.planner.get_route')
    @patch('routing.services.planner.geocode_us_location')
    def test_builds_mapped_plan_with_all_legs_within_range(self, geocode, get_route):
        longitudes = [-100, -95, -90, -85, -80]
        prices = [3.50, 2.50, 2.00, 2.40, 4.00]
        for index, (longitude, price) in enumerate(zip(longitudes, prices), start=1):
            FuelStation.objects.create(
                opis_id=index,
                name=f'Station {index}',
                address='',
                city='Test City',
                state='TX',
                retail_price=price,
                max_retail_price=price,
                latitude=40,
                longitude=longitude,
            )
        geocode.side_effect = [
            {'label': 'Start', 'coordinates': [-100, 40]},
            {'label': 'Finish', 'coordinates': [-80, 40]},
        ]
        route_miles = (
            2
            * 3958.7613
            * math.asin(math.sin(math.radians(10)) * math.cos(math.radians(40)))
        )
        get_route.return_value = {
            'distance_meters': route_miles / MILES_PER_METER,
            'duration_seconds': 3600,
            'geometry': {
                'type': 'LineString',
                'coordinates': [[-100, 40], [-80, 40]],
            },
        }

        result = build_route_plan('Start, TX', 'Finish, TX')

        self.assertGreater(result['distance_miles'], 500)
        self.assertEqual(len(result['fuel_stops']), 3)
        self.assertEqual(result['map']['route_geometry']['type'], 'LineString')
        previous_mile = 0.0
        for stop in result['fuel_stops']:
            self.assertLessEqual(stop['route_mile'] - previous_mile, 500)
            previous_mile = stop['route_mile']
        self.assertLessEqual(result['distance_miles'] - previous_mile, 500)
        self.assertGreater(result['fuel']['estimated_total_cost_usd'], 0)
        self.assertEqual(get_route.call_count, 1)
