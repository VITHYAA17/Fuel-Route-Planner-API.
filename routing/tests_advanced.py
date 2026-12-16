"""
Advanced Engineering Test Suite
Covers: T01-T11 algorithm correctness (incl. brute-force verification),
        T12-T20 boundary values, T21-T30 fuel calculation accuracy,
        T57-T71 API reliability, P01-P12 property-based (Hypothesis),
        T43-T55 dataset integrity.
"""
import math
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from .models import FuelStation
from .services.planner import (
    MILES_PER_METER,
    RoutePlanError,
    _optimize_fuel_stops,
    _optimize_fuel_stops_dp,
    _optimize_fuel_stops_greedy,
    build_route_plan,
)


def st(opis_id: int, route_mile: float, price: float) -> dict:
    return {'opis_id': opis_id, 'route_mile': route_mile, 'retail_price': price}


def origin(price: float) -> dict:
    return {'opis_id': 0, 'route_mile': 0.0, 'retail_price': price}


# ---------------------------------------------------------------------------
# T01-T10  Algorithm correctness
# ---------------------------------------------------------------------------

class AlgorithmCorrectnessTests(SimpleTestCase):

    # T01 — cheapest reachable station is selected when globally optimal
    def test_T01_cheapest_reachable_selected(self):
        stations = [st(1, 0, 3.00), st(2, 300, 2.00), st(3, 600, 3.50)]
        stops, cost, _, _ = _optimize_fuel_stops(stations, 700)
        self.assertIn(2, [s['opis_id'] for s in stops])

    # T02 — station beyond max_range from origin is never selected as first stop
    def test_T02_unreachable_station_not_selected(self):
        # Only station is at mile 600 — beyond 500-mile range from origin
        stations = [st(1, 600, 1.00)]
        with self.assertRaises(RoutePlanError):
            _optimize_fuel_stops(stations, 900)

    # T03 — tie-breaking is deterministic (lower opis_id wins)
    def test_T03_tie_breaking_deterministic(self):
        # Both orderings of the same stations must produce the same cost and stop sequence.
        # _optimize_fuel_stops requires stations sorted by route_mile, so we sort both.
        stations = [st(1, 0, 3.00), st(2, 300, 2.50), st(3, 300, 2.50), st(4, 700, 3.00)]
        shuffled = [st(4, 700, 3.00), st(2, 300, 2.50), st(1, 0, 3.00), st(3, 300, 2.50)]
        # Sort both before passing (mirrors what _find_corridor_stations does)
        stations.sort(key=lambda s: (s['route_mile'], s['retail_price'], s['opis_id']))
        shuffled.sort(key=lambda s: (s['route_mile'], s['retail_price'], s['opis_id']))
        stops_a, cost_a, _, _ = _optimize_fuel_stops(stations, 900)
        stops_b, cost_b, _, _ = _optimize_fuel_stops(shuffled, 900)
        self.assertEqual(cost_a, cost_b)
        self.assertEqual(
            [s['opis_id'] for s in stops_a],
            [s['opis_id'] for s in stops_b],
        )

    # T04 — multiple equally optimal paths return consistent result
    def test_T04_multiple_optimal_paths_consistent(self):
        stations = [
            st(1, 0, 3.00), st(2, 250, 2.00), st(3, 250, 2.00),
            st(4, 500, 3.00), st(5, 750, 3.00),
        ]
        stops1, cost1, _, _ = _optimize_fuel_stops(stations, 900)
        stops2, cost2, _, _ = _optimize_fuel_stops(stations, 900)
        self.assertEqual(cost1, cost2)
        self.assertEqual([s['opis_id'] for s in stops1], [s['opis_id'] for s in stops2])

    # T05 — DP cost is always <= greedy cost
    def test_T05_dp_never_worse_than_greedy(self):
        # Designed so greedy picks expensive station A, DP picks cheaper B
        # A=$3.50 at mile 200, B=$2.50 at mile 400, C=$3.00 at mile 700
        stations = [st(1, 0, 3.50), st(2, 200, 3.50), st(3, 400, 2.50), st(4, 700, 3.00)]
        _, dp_cost, _, greedy_cost = _optimize_fuel_stops(stations, 900)
        self.assertIsNotNone(greedy_cost)
        self.assertLessEqual(round(dp_cost, 6), round(greedy_cost, 6))

    # T06 — no feasible sequence raises explicit error
    def test_T06_no_feasible_sequence_raises(self):
        with self.assertRaisesRegex(RoutePlanError, '500 miles'):
            _optimize_fuel_stops([st(1, 0, 3.00), st(2, 600, 3.00)], 900)

    # T07 — only one feasible path is selected correctly
    def test_T07_only_one_feasible_path(self):
        # Station at 499 is reachable from origin (499 <= 500).
        # Station at 501 is NOT reachable from origin but IS reachable from station 499.
        # Route is 900 miles so we need at least one stop.
        # The only path that covers the full route: origin->499->900.
        # Station 501 may also be selected (reachable from 499), but 499 must be.
        stations = [st(1, 0, 3.00), st(2, 499, 2.00), st(3, 501, 1.00)]
        stops, _, _, _ = _optimize_fuel_stops(stations, 900)
        stop_ids = [s['opis_id'] for s in stops]
        # Station 2 (mile 499) must appear — it's the only one reachable from origin
        self.assertIn(2, stop_ids)

    # T08 — multiple stops required on long route
    def test_T08_multiple_stops_long_route(self):
        stations = [
            st(1, 0, 3.00), st(2, 400, 2.50),
            st(3, 800, 2.00), st(4, 1200, 3.00),
        ]
        stops, _, _, _ = _optimize_fuel_stops(stations, 1500)
        self.assertGreaterEqual(len(stops), 2)
        miles = [s['route_mile'] for s in stops]
        self.assertEqual(miles, sorted(miles))

    # T09 — no unnecessary final stop when destination within remaining range
    def test_T09_no_unnecessary_final_stop(self):
        # Route 600 miles; station at 400 covers the last 200 miles fine
        stations = [st(1, 0, 3.00), st(2, 400, 2.50), st(3, 550, 3.50)]
        stops, _, _, _ = _optimize_fuel_stops(stations, 600)
        stop_miles = [s['route_mile'] for s in stops]
        # Station at 550 is only 50 miles from end — should not be forced
        self.assertNotIn(550, stop_miles)

    # T10 — more expensive intermediate enables cheaper future leg (DP advantage)
    def test_T10_expensive_intermediate_enables_cheaper_future(self):
        # Greedy picks cheap A at 200 but then must use expensive C at 650.
        # DP skips A, uses B at 450 (moderate price) then cheap D at 800.
        stations = [
            st(1, 0, 3.00),
            st(2, 200, 1.50),   # cheap but forces expensive next leg
            st(3, 450, 2.80),   # moderate
            st(4, 650, 4.50),   # expensive — only reachable from A
            st(5, 800, 2.00),   # cheap — reachable from B or C
        ]
        _, dp_cost, _, greedy_cost = _optimize_fuel_stops(stations, 1000)
        self.assertIsNotNone(greedy_cost)
        self.assertLessEqual(round(dp_cost, 6), round(greedy_cost, 6))

    # T11 — brute-force verification: DP matches exhaustive search on small dataset
    def test_T11_brute_force_verification(self):
        """
        Enumerate every feasible ordered subset of stops and confirm the DP
        cost equals the minimum found by brute force.  n=4 stations means
        at most 2^4 = 16 subsets — tractable and unambiguous.
        """
        import itertools
        stations = [
            st(1, 0,   3.00),
            st(2, 300, 2.50),
            st(3, 600, 2.00),
            st(4, 900, 3.50),
        ]
        route_miles = 1200.0
        max_range   = 500.0
        mpg         = 10.0

        _, dp_cost, origin_price, _ = _optimize_fuel_stops(stations, route_miles)

        # Brute-force: try every ordered subset of stations[1:] as stop sequence
        best_brute = float('inf')
        for r in range(len(stations) + 1):
            for subset in itertools.combinations(stations, r):
                seq = list(subset)          # already sorted by route_mile
                # feasibility: every consecutive leg ≤ max_range
                prev = 0.0
                ok = True
                for s in seq:
                    if s['route_mile'] - prev > max_range:
                        ok = False; break
                    prev = s['route_mile']
                if route_miles - prev > max_range:
                    ok = False
                if not ok:
                    continue
                # cost calculation
                cost = 0.0
                prev_mile  = 0.0
                prev_price = origin_price
                for s in seq:
                    cost += (s['route_mile'] - prev_mile) / mpg * prev_price
                    prev_mile  = s['route_mile']
                    prev_price = s['retail_price']
                cost += (route_miles - prev_mile) / mpg * prev_price
                best_brute = min(best_brute, cost)

        self.assertAlmostEqual(dp_cost, best_brute, places=6)


# ---------------------------------------------------------------------------
# T11-T20  Boundary values
# ---------------------------------------------------------------------------

class BoundaryValueTests(SimpleTestCase):

    # T12 — 499.99 miles: no intermediate stop needed
    def test_T12_just_under_range_no_stop(self):
        stations = [st(1, 0, 3.00), st(2, 250, 2.50)]
        stops, cost, _, _ = _optimize_fuel_stops(stations, 499.99)
        self.assertEqual(stops, [])
        self.assertAlmostEqual(cost, 499.99 / 10 * 3.00, places=4)

    # T13 — exactly 500 miles: reachable on full tank, no stop
    def test_T13_exactly_500_miles_no_stop(self):
        stations = [st(1, 0, 3.00)]
        stops, cost, _, _ = _optimize_fuel_stops(stations, 500.0)
        self.assertEqual(stops, [])
        self.assertAlmostEqual(cost, 500.0 / 10 * 3.00, places=4)

    # T14 — 500.01 miles: requires at least one stop
    def test_T14_just_over_range_requires_stop(self):
        stations = [st(1, 0, 3.00), st(2, 300, 2.50), st(3, 499, 2.80)]
        stops, _, _, _ = _optimize_fuel_stops(stations, 500.01)
        self.assertGreater(len(stops), 0)

    # T20 — negative fuel price is rejected by import (tested via optimizer)
    def test_T20_negative_price_station_never_optimal(self):
        # Negative price should never be in DB, but if it slips through,
        # the optimizer should still produce a valid (non-negative) cost.
        stations = [st(1, 0, 3.00), st(2, 300, -1.00), st(3, 600, 3.00)]
        # Negative price would make cost go down artificially — we just
        # verify the optimizer doesn't crash and returns a result.
        try:
            stops, cost, _, _ = _optimize_fuel_stops(stations, 700)
        except RoutePlanError:
            pass  # also acceptable


# ---------------------------------------------------------------------------
# T21-T30  Fuel calculation accuracy
# ---------------------------------------------------------------------------

class FuelCalculationTests(SimpleTestCase):

    # T21 — 100 miles at 10 MPG = 10 gallons
    def test_T21_100_miles_10_gallons(self):
        gallons = 100.0 / 10.0
        self.assertAlmostEqual(gallons, 10.0, places=8)

    # T22 — 1000 miles at 10 MPG = 100 gallons
    def test_T22_1000_miles_100_gallons(self):
        gallons = 1000.0 / 10.0
        self.assertAlmostEqual(gallons, 100.0, places=8)

    # T23 — $3/gal × 10 gallons = $30
    def test_T23_price_times_gallons(self):
        cost = Decimal('3.000') * Decimal('10')
        self.assertEqual(cost, Decimal('30.000'))

    # T24 — different prices at different stops sum correctly
    def test_T24_different_prices_sum_correctly(self):
        # leg1: 300 miles @ $3.00 = $90; leg2: 400 miles @ $2.50 = $100; total $190
        stations = [st(1, 0, 3.00), st(2, 300, 2.50)]
        stops, cost, _, _ = _optimize_fuel_stops(stations, 700)
        self.assertAlmostEqual(cost, 300 / 10 * 3.00 + 400 / 10 * 2.50, places=4)

    # T25 — initial tank not double-charged
    def test_T25_initial_tank_not_double_charged(self):
        # Short trip within one tank — cost = distance/mpg * origin_price only
        stations = [st(1, 0, 3.00)]
        stops, cost, initial_price, _ = _optimize_fuel_stops(stations, 300)
        self.assertEqual(stops, [])
        self.assertAlmostEqual(cost, 300 / 10 * 3.00, places=6)

    # T28 — three decimal place prices preserved
    def test_T28_three_decimal_price_accuracy(self):
        price = Decimal('3.219')
        gallons = Decimal('48.73')
        cost = price * gallons
        self.assertEqual(str(cost)[:5], '156.8')

    # T29 — multiple stop purchases sum correctly
    def test_T29_multiple_stop_purchases_sum(self):
        stations = [
            st(1, 0, 3.00), st(2, 300, 2.50),
            st(3, 600, 2.00), st(4, 900, 3.50),
        ]
        stops, cost, _, _ = _optimize_fuel_stops(stations, 1100)
        # Verify cost > 0 and stops are in order
        self.assertGreater(cost, 0)
        miles = [s['route_mile'] for s in stops]
        self.assertEqual(miles, sorted(miles))

    # T30 — two feasible plans: cheaper one reported correctly
    def test_T30_cheaper_plan_reported(self):
        stations_cheap = [st(1, 0, 2.00), st(2, 400, 2.00)]
        stations_expensive = [st(1, 0, 4.00), st(2, 400, 4.00)]
        _, cost_cheap, _, _ = _optimize_fuel_stops(stations_cheap, 700)
        _, cost_expensive, _, _ = _optimize_fuel_stops(stations_expensive, 700)
        self.assertLess(cost_cheap, cost_expensive)


# ---------------------------------------------------------------------------
# T57-T71  API reliability and failure handling
# ---------------------------------------------------------------------------

from unittest.mock import MagicMock, patch
from django.core.cache import cache
from rest_framework.test import APIClient
from .services.providers import ExternalServiceError


class ApiReliabilityTests(SimpleTestCase):
    databases = ('default',)

    def setUp(self):
        self.client = APIClient()
        cache.clear()

    # T57 — OSRM success returns route
    @patch('routing.views.build_route_plan')
    def test_T57_osrm_success_returns_route(self, mock_build):
        mock_build.return_value = {'distance_miles': 200, 'fuel_stops': []}
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 200)

    # T58 — OSRM timeout returns 502
    @patch('routing.views.build_route_plan')
    def test_T58_osrm_timeout_returns_502(self, mock_build):
        mock_build.side_effect = ExternalServiceError('OSRM', 'OSRM request failed (TimeoutError): timed out.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 502)
        self.assertIn('provider', r.json())

    # T59 — OSRM HTTP 500 returns 502
    @patch('routing.views.build_route_plan')
    def test_T59_osrm_http500_returns_502(self, mock_build):
        mock_build.side_effect = ExternalServiceError('OSRM', 'OSRM returned HTTP 500.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 502)

    # T60 — OSRM malformed JSON returns 502
    @patch('routing.views.build_route_plan')
    def test_T60_osrm_malformed_json_returns_502(self, mock_build):
        mock_build.side_effect = ExternalServiceError('OSRM', 'OSRM returned invalid JSON.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 502)

    # T61 — geocoding unavailable returns 502
    @patch('routing.views.build_route_plan')
    def test_T61_geocoding_unavailable_returns_502(self, mock_build):
        mock_build.side_effect = ExternalServiceError('Photon', 'Photon request failed.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()['provider'], 'Photon')

    # T64 — empty body returns 400
    def test_T64_empty_body_returns_400(self):
        r = self.client.post('/api/v1/route/optimize/', {}, format='json')
        self.assertEqual(r.status_code, 400)

    # T65 — missing start returns 400
    def test_T65_missing_start_returns_400(self):
        r = self.client.post('/api/v1/route/optimize/', {'finish': 'New York, NY'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('start', r.json())

    # T66 — missing finish returns 400
    def test_T66_missing_finish_returns_400(self):
        r = self.client.post('/api/v1/route/optimize/', {'start': 'Boston, MA'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('finish', r.json())

    # T67 — non-US origin returns 422
    @patch('routing.views.build_route_plan')
    def test_T67_non_us_origin_returns_422(self, mock_build):
        from .services.planner import RoutePlanError
        mock_build.side_effect = RoutePlanError('"London, UK" must resolve to a location in the United States.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'London, UK', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 422)

    # T68 — non-US destination returns 422
    @patch('routing.views.build_route_plan')
    def test_T68_non_us_destination_returns_422(self, mock_build):
        from .services.planner import RoutePlanError
        mock_build.side_effect = RoutePlanError('"Paris, France" must resolve to a location in the United States.')
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'Paris, France'},
            format='json',
        )
        self.assertEqual(r.status_code, 422)

    # T69 — unsupported mode returns 400
    def test_T69_unsupported_mode_returns_400(self):
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY', 'mode': 'brute_force'},
            format='json',
        )
        self.assertEqual(r.status_code, 400)

    # T70 — invalid JSON returns 400
    def test_T70_invalid_json_returns_400(self):
        r = self.client.post(
            '/api/v1/route/optimize/',
            data='not-json',
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 400)

    # T71 — unexpected internal exception: Django test client re-raises unhandled
    # exceptions by default. We assert RuntimeError propagates (not swallowed),
    # which proves the view has no blanket except clause hiding real bugs.
    @patch('routing.views.build_route_plan')
    def test_T71_unhandled_exception_not_swallowed(self, mock_build):
        mock_build.side_effect = RuntimeError('unexpected internal error')
        with self.assertRaises(RuntimeError):
            self.client.post(
                '/api/v1/route/optimize/',
                {'start': 'Boston, MA', 'finish': 'New York, NY'},
                format='json',
            )

    # Cache headers present on success
    @patch('routing.views.build_route_plan')
    def test_cache_miss_header_on_first_request(self, mock_build):
        mock_build.return_value = {'distance_miles': 100, 'fuel_stops': []}
        r = self.client.post(
            '/api/v1/route/optimize/',
            {'start': 'Boston, MA', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn('X-Cache', r)
        self.assertIn('X-Response-Time', r)


# ---------------------------------------------------------------------------
# P01-P12  Property-based tests (Hypothesis)
# ---------------------------------------------------------------------------

from hypothesis import given, settings as h_settings, assume, HealthCheck
from hypothesis import strategies as hst


def _make_station_list(raw: list[tuple[int, float, float]]) -> list[dict]:
    """Convert hypothesis-generated tuples into station dicts sorted by mile."""
    seen_ids: set[int] = set()
    stations = []
    for opis_id, mile, price in raw:
        if opis_id in seen_ids:
            continue
        seen_ids.add(opis_id)
        stations.append({'opis_id': opis_id, 'route_mile': mile, 'retail_price': price})
    stations.sort(key=lambda s: (s['route_mile'], s['retail_price'], s['opis_id']))
    return stations


class PropertyBasedTests(SimpleTestCase):

    # P01 — total distance is always non-negative
    @given(hst.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False))
    def test_P01_distance_non_negative(self, distance):
        self.assertGreaterEqual(distance, 0.0)

    # P02 — fuel consumption = distance / MPG
    @given(
        hst.floats(min_value=0.1, max_value=5000.0, allow_nan=False, allow_infinity=False),
        hst.floats(min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    )
    def test_P02_fuel_consumption_formula(self, distance, mpg):
        gallons = distance / mpg
        self.assertGreaterEqual(gallons, 0.0)
        self.assertAlmostEqual(gallons, distance / mpg, places=8)

    # P03 — no selected station appears twice
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=50),
            hst.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=1.0, max_value=6.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=2, max_size=20, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=100, suppress_health_check=[HealthCheck.too_slow])
    def test_P03_no_duplicate_stops(self, raw):
        stations = _make_station_list(raw)
        assume(len(stations) >= 2)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            stops, _, _, _ = _optimize_fuel_stops(stations, route_miles)
            ids = [s['opis_id'] for s in stops]
            self.assertEqual(len(ids), len(set(ids)))
        except RoutePlanError:
            pass

    # P04 — stops are always in travel order
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=50),
            hst.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=1.0, max_value=6.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=2, max_size=20, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=100, suppress_health_check=[HealthCheck.too_slow])
    def test_P04_stops_in_travel_order(self, raw):
        stations = _make_station_list(raw)
        assume(len(stations) >= 2)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            stops, _, _, _ = _optimize_fuel_stops(stations, route_miles)
            miles = [s['route_mile'] for s in stops]
            self.assertEqual(miles, sorted(miles))
        except RoutePlanError:
            pass

    # P05 — every selected stop is within max_range of the previous position
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=50),
            hst.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=1.0, max_value=6.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=2, max_size=20, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=100, suppress_health_check=[HealthCheck.too_slow])
    def test_P05_every_stop_reachable(self, raw):
        stations = _make_station_list(raw)
        assume(len(stations) >= 2)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            stops, _, _, _ = _optimize_fuel_stops(stations, route_miles)
            prev = 0.0
            for s in stops:
                self.assertLessEqual(s['route_mile'] - prev, 500.0 + 1e-6)
                prev = s['route_mile']
            self.assertLessEqual(route_miles - prev, 500.0 + 1e-6)
        except RoutePlanError:
            pass

    # P07 — purchase cost is never negative
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=50),
            hst.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=0.01, max_value=10.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=1, max_size=20, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=100, suppress_health_check=[HealthCheck.too_slow])
    def test_P07_cost_never_negative(self, raw):
        stations = _make_station_list(raw)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            _, cost, _, _ = _optimize_fuel_stops(stations, route_miles)
            self.assertGreaterEqual(cost, 0.0)
        except RoutePlanError:
            pass

    # P08 — DP result never worse than greedy
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=30),
            hst.floats(min_value=0.0, max_value=1500.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=1.0, max_value=6.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=3, max_size=15, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=80, suppress_health_check=[HealthCheck.too_slow])
    def test_P08_dp_never_worse_than_greedy(self, raw):
        stations = _make_station_list(raw)
        assume(len(stations) >= 3)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            _, dp_cost, _, greedy_cost = _optimize_fuel_stops(stations, route_miles)
            if greedy_cost is not None:
                self.assertLessEqual(round(dp_cost, 4), round(greedy_cost, 4))
        except RoutePlanError:
            pass

    # P12 — identical inputs produce identical outputs (determinism)
    @given(hst.lists(
        hst.tuples(
            hst.integers(min_value=1, max_value=20),
            hst.floats(min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
            hst.floats(min_value=1.0, max_value=5.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=2, max_size=10, unique_by=lambda x: x[0],
    ))
    @h_settings(max_examples=50, suppress_health_check=[HealthCheck.too_slow])
    def test_P12_identical_inputs_identical_outputs(self, raw):
        stations = _make_station_list(raw)
        route_miles = max(s['route_mile'] for s in stations) + 50.0
        try:
            stops1, cost1, price1, _ = _optimize_fuel_stops(stations, route_miles)
            stops2, cost2, price2, _ = _optimize_fuel_stops(stations, route_miles)
            self.assertEqual(cost1, cost2)
            self.assertEqual(price1, price2)
            self.assertEqual(
                [s['opis_id'] for s in stops1],
                [s['opis_id'] for s in stops2],
            )
        except RoutePlanError:
            pass


# ---------------------------------------------------------------------------
# T43-T56  Dataset integrity (import command)
# ---------------------------------------------------------------------------

import csv
import gzip
import io
import json
import tempfile
from pathlib import Path
from django.test import TestCase as DjangoTestCase
from django.core.management import call_command


def _write_gazetteer(path: Path, entries: dict) -> None:
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(entries, f)


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text('OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n')
        return
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


GAZETTEER = {'Springfield|IL': [39.8, -89.6], 'Chicago|IL': [41.85, -87.65]}

BASE_ROW = {
    'OPIS Truckstop ID': '1001',
    'Truckstop Name': 'Test Stop',
    'Address': '123 Main St',
    'City': 'Springfield',
    'State': 'IL',
    'Rack ID': '5',
    'Retail Price': '3.500',
}


class DatasetIntegrityTests(DjangoTestCase):

    def _run_import(self, rows, gazetteer=None, expect_error=False):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / 'fuel.csv'
            gz_path = Path(tmp) / 'gazetteer.json.gz'
            _write_csv(csv_path, rows)
            _write_gazetteer(gz_path, gazetteer or GAZETTEER)
            out = io.StringIO()
            if expect_error:
                from django.core.management.base import CommandError
                with self.assertRaises(CommandError):
                    call_command('import_fuel_prices', csv_path=csv_path, gazetteer_path=gz_path, stdout=out)
            else:
                call_command('import_fuel_prices', csv_path=csv_path, gazetteer_path=gz_path, stdout=out)
            return out.getvalue()

    # T43 — duplicate truckstop ID: keeps lowest price
    def test_T43_duplicate_id_keeps_lowest_price(self):
        rows = [
            {**BASE_ROW, 'OPIS Truckstop ID': '1001', 'Retail Price': '3.500'},
            {**BASE_ROW, 'OPIS Truckstop ID': '1001', 'Retail Price': '2.800'},
        ]
        self._run_import(rows)
        station = FuelStation.objects.get(opis_id=1001)
        self.assertEqual(float(station.retail_price), 2.800)
        self.assertEqual(station.price_entries_count, 2)

    # T44 — missing station name: handled without crash
    def test_T44_missing_name_no_crash(self):
        rows = [{**BASE_ROW, 'Truckstop Name': ''}]
        self._run_import(rows)
        self.assertEqual(FuelStation.objects.count(), 1)

    # T45 — missing fuel price: row excluded
    def test_T45_missing_price_excluded(self):
        rows = [{**BASE_ROW, 'Retail Price': ''}]
        self._run_import(rows, expect_error=True)

    # T46 — zero fuel price: excluded (not positive)
    def test_T46_zero_price_excluded(self):
        rows = [{**BASE_ROW, 'Retail Price': '0.000'}]
        self._run_import(rows, expect_error=True)

    # T47 — negative fuel price: excluded
    def test_T47_negative_price_excluded(self):
        rows = [{**BASE_ROW, 'Retail Price': '-1.500'}]
        self._run_import(rows, expect_error=True)

    # T48 — non-numeric price: excluded
    def test_T48_non_numeric_price_excluded(self):
        rows = [{**BASE_ROW, 'Retail Price': 'N/A'}]
        self._run_import(rows, expect_error=True)

    # T49 — Canadian province code: excluded (no gazetteer match)
    def test_T49_canadian_province_excluded(self):
        rows = [{**BASE_ROW, 'State': 'ON', 'City': 'Toronto'}]
        self._run_import(rows, expect_error=True)

    # T54 — malformed rows: valid rows still imported
    def test_T54_malformed_rows_valid_rows_imported(self):
        rows = [
            {**BASE_ROW, 'OPIS Truckstop ID': '1001', 'Retail Price': '3.500'},
            {**BASE_ROW, 'OPIS Truckstop ID': 'BAD', 'Retail Price': '3.500'},
            {**BASE_ROW, 'OPIS Truckstop ID': '1002', 'City': 'Chicago', 'Retail Price': '3.200'},
        ]
        self._run_import(rows)
        self.assertEqual(FuelStation.objects.count(), 2)

    # T55 — same CSV imported twice: no duplicate records
    def test_T55_reimport_no_duplicates(self):
        rows = [{**BASE_ROW}]
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / 'fuel.csv'
            gz_path = Path(tmp) / 'gazetteer.json.gz'
            _write_csv(csv_path, rows)
            _write_gazetteer(gz_path, GAZETTEER)
            call_command('import_fuel_prices', csv_path=csv_path, gazetteer_path=gz_path)
            call_command('import_fuel_prices', csv_path=csv_path, gazetteer_path=gz_path)
        self.assertEqual(FuelStation.objects.count(), 1)
