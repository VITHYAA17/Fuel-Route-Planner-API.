import math
from unittest.mock import patch, call

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from .models import FuelStation
from .services.planner import MILES_PER_METER, _optimize_fuel_stops
from .services.planner import RoutePlanError, build_route_plan
from .services.providers import geocode_us_location, get_route


def station(opis_id: int, route_mile: float, price: float) -> dict:
    return {'opis_id': opis_id, 'route_mile': route_mile, 'retail_price': price}


# ---------------------------------------------------------------------------
# DP optimizer
# ---------------------------------------------------------------------------

class FuelStopOptimizationTests(SimpleTestCase):
    def test_selects_price_effective_stops_without_exceeding_range(self):
        stations = [station(1, 0, 3.00), station(2, 400, 2.00), station(3, 800, 4.00)]
        stops, total_cost, initial_price, _ = _optimize_fuel_stops(stations, 900)

        self.assertEqual([s['opis_id'] for s in stops], [2])
        self.assertEqual(initial_price, 3.00)
        self.assertEqual(total_cost, 220.0)
        self.assertLessEqual(stops[0]['route_mile'], 500)
        self.assertLessEqual(900 - stops[0]['route_mile'], 500)

    def test_trip_within_one_tank_has_no_en_route_stops(self):
        stops, total_cost, initial_price, _ = _optimize_fuel_stops([station(1, 0, 3.25)], 300)

        self.assertEqual(stops, [])
        self.assertEqual(total_cost, 97.5)
        self.assertEqual(initial_price, 3.25)

    def test_unreachable_station_gap_returns_actionable_error(self):
        with self.assertRaisesRegex(RoutePlanError, 'no sequence of stations'):
            _optimize_fuel_stops([station(1, 0, 3.00), station(2, 700, 3.00)], 900)

    def test_prefers_cheaper_station_even_if_further(self):
        stations = [
            station(1, 0, 3.00),
            station(2, 300, 4.00),
            station(3, 400, 2.00),
            station(4, 800, 3.00),
        ]
        stops, _, _, _ = _optimize_fuel_stops(stations, 900)
        stop_ids = [s['opis_id'] for s in stops]
        self.assertIn(3, stop_ids)
        self.assertNotIn(2, stop_ids)

    def test_greedy_mode_returns_result(self):
        stations = [station(1, 0, 3.00), station(2, 400, 2.00), station(3, 800, 4.00)]
        stops, total_cost, initial_price, greedy_cost = _optimize_fuel_stops(stations, 900, mode='greedy')
        self.assertIsNone(greedy_cost)
        self.assertGreater(total_cost, 0)

    def test_dp_cheaper_than_or_equal_to_greedy(self):
        stations = [
            station(1, 0, 3.50), station(2, 200, 4.00), station(3, 350, 2.00),
            station(4, 600, 3.00), station(5, 800, 2.50),
        ]
        _, dp_cost, _, greedy_cost = _optimize_fuel_stops(stations, 1000)
        self.assertIsNotNone(greedy_cost)
        self.assertLessEqual(round(dp_cost, 4), round(greedy_cost, 4))

    def test_no_stations_raises_error(self):
        with self.assertRaisesRegex(RoutePlanError, 'No fuel stations'):
            _optimize_fuel_stops([], 300)


# ---------------------------------------------------------------------------
# API layer
# ---------------------------------------------------------------------------

class RoutePlanApiTests(SimpleTestCase):
    # health_check now queries DB for station count
    databases = ('default',)

    def setUp(self):
        self.client = APIClient()

    def test_route_plan_requires_both_locations(self):
        response = self.client.post('/api/v1/route/optimize/', {'start': 'Boston'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('finish', response.json())

    def test_route_plan_rejects_blank_start(self):
        response = self.client.post(
            '/api/v1/route/optimize/', {'start': '', 'finish': 'New York, NY'}, format='json'
        )
        self.assertEqual(response.status_code, 400)

    def test_route_plan_rejects_invalid_mode(self):
        response = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY', 'mode': 'invalid'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    @patch('routing.views.build_route_plan')
    def test_route_plan_returns_planner_result(self, mock_build):
        expected = {'distance_miles': 100, 'fuel_stops': []}
        mock_build.return_value = expected

        response = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        mock_build.assert_called_once_with('Boston, MA', 'New York, NY', 'optimal')

    @patch('routing.views.build_route_plan')
    def test_route_plan_greedy_mode_passes_mode(self, mock_build):
        mock_build.return_value = {'distance_miles': 100, 'fuel_stops': []}
        self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY', 'mode': 'greedy'},
            format='json',
        )
        mock_build.assert_called_once_with('Boston, MA', 'New York, NY', 'greedy')

    def test_health_endpoint(self):
        response = self.client.get('/api/v1/health/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'ok')
        self.assertIn('fuel_stations_loaded', data)


# ---------------------------------------------------------------------------
# Provider caching
# ---------------------------------------------------------------------------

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
            'geometry': {'type': 'LineString', 'coordinates': [[-71.06, 42.36], [-71.05, 42.37]]},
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


# ---------------------------------------------------------------------------
# Full integration
# ---------------------------------------------------------------------------

class RoutePlannerIntegrationTests(TestCase):
    def _make_stations(self):
        longitudes = [-100, -95, -90, -85, -80]
        prices = [3.50, 2.50, 2.00, 2.40, 4.00]
        for idx, (lon, price) in enumerate(zip(longitudes, prices), start=1):
            FuelStation.objects.create(
                opis_id=idx, name=f'Station {idx}', address='',
                city='Test City', state='TX',
                retail_price=price, max_retail_price=price,
                latitude=40, longitude=lon,
            )

    def _route_miles(self):
        return (
            2 * 3958.7613
            * math.asin(math.sin(math.radians(10)) * math.cos(math.radians(40)))
        )

    def _mock_geocode_side_effect(self):
        return [
            {'label': 'Start', 'coordinates': [-100, 40]},
            {'label': 'Finish', 'coordinates': [-80, 40]},
        ]

    def _mock_route(self, route_miles):
        return {
            'distance_meters': route_miles / MILES_PER_METER,
            'duration_seconds': 3600,
            'geometry': {'type': 'LineString', 'coordinates': [[-100, 40], [-80, 40]]},
        }

    @patch('routing.services.planner.get_route')
    @patch('routing.services.planner.geocode_pair')
    def test_builds_mapped_plan_with_all_legs_within_range(self, mock_geocode, mock_route):
        self._make_stations()
        route_miles = self._route_miles()
        mock_geocode.return_value = self._mock_geocode_side_effect()
        mock_route.return_value = self._mock_route(route_miles)

        result = build_route_plan('Start, TX', 'Finish, TX')

        self.assertGreater(result['distance_miles'], 500)
        self.assertEqual(len(result['fuel_stops']), 3)
        self.assertEqual(result['map']['route_geometry']['type'], 'LineString')

        prev_mile = 0.0
        for stop in result['fuel_stops']:
            self.assertLessEqual(stop['route_mile'] - prev_mile, 500)
            prev_mile = stop['route_mile']
        self.assertLessEqual(result['distance_miles'] - prev_mile, 500)
        self.assertGreater(result['fuel']['estimated_total_cost_usd'], 0)
        self.assertEqual(mock_route.call_count, 1)

    @patch('routing.services.planner.get_route')
    @patch('routing.services.planner.geocode_pair')
    def test_stop_details_include_enriched_fields(self, mock_geocode, mock_route):
        self._make_stations()
        route_miles = self._route_miles()
        mock_geocode.return_value = self._mock_geocode_side_effect()
        mock_route.return_value = self._mock_route(route_miles)

        result = build_route_plan('Start, TX', 'Finish, TX')

        for stop in result['fuel_stops']:
            self.assertIn('leg_miles_from_previous', stop)
            self.assertIn('gallons_to_fill', stop)
            self.assertIn('leg_fuel_cost_usd', stop)

    @patch('routing.services.planner.get_route')
    @patch('routing.services.planner.geocode_pair')
    def test_fuel_summary_includes_savings(self, mock_geocode, mock_route):
        self._make_stations()
        route_miles = self._route_miles()
        mock_geocode.return_value = self._mock_geocode_side_effect()
        mock_route.return_value = self._mock_route(route_miles)

        result = build_route_plan('Start, TX', 'Finish, TX')

        self.assertIn('worst_case_cost_usd', result['fuel'])
        self.assertIn('savings_vs_worst_case_usd', result['fuel'])
        self.assertGreaterEqual(result['fuel']['savings_vs_worst_case_usd'], 0)

    @patch('routing.services.planner.get_route')
    @patch('routing.services.planner.geocode_pair')
    def test_full_plan_is_cached(self, mock_geocode, mock_route):
        cache.clear()
        self._make_stations()
        route_miles = self._route_miles()
        mock_geocode.return_value = self._mock_geocode_side_effect()
        mock_route.return_value = self._mock_route(route_miles)

        build_route_plan('Start, TX', 'Finish, TX')
        build_route_plan('Start, TX', 'Finish, TX')

        # geocode_pair and get_route should each be called only once
        self.assertEqual(mock_geocode.call_count, 1)
        self.assertEqual(mock_route.call_count, 1)
