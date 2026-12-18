# SmartFuel — Fuel Route Planner API

**Live API**: https://fuel-route-planner-api-production-b4ed04f8.up.railway.app/api/docs/

A Django REST API that plans a **globally cost-optimal fuel-stop itinerary** for any US road trip.

Given a start and finish location it returns the driving route, the cheapest sequence of fuel stops that keeps every leg ≤ 500 miles, per-stop cost breakdown, total expenditure, and savings vs both worst-case and greedy strategies.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  POST /api/v1/route/optimize/                                   │
│                                                                 │
│  ┌──────────┐    ┌──────────────┐    ┌───────────────────────┐ │
│  │ Serializer│───▶│ build_route_ │───▶│  geocode_pair()       │ │
│  │ (validate)│    │ plan()       │    │  ThreadPoolExecutor   │ │
│  └──────────┘    │              │    │  (start + finish       │ │
│                  │  Full-plan   │    │   concurrently)        │ │
│                  │  cache check │    └───────────┬───────────┘ │
│                  │  (SHA-256    │                │ 2 geocodes  │ │
│                  │   key)       │    ┌───────────▼───────────┐ │
│                  │              │───▶│  get_route() — OSRM   │ │
│                  │              │    │  1 API call, cached   │ │
│                  │              │    └───────────┬───────────┘ │
│                  │              │                │ GeoJSON     │ │
│                  │              │    ┌───────────▼───────────┐ │
│                  │              │───▶│ _sample_route()       │ │
│                  │              │    │ every 5 miles         │ │
│                  │              │    └───────────┬───────────┘ │
│                  │              │                │             │ │
│                  │              │    ┌───────────▼───────────┐ │
│                  │              │───▶│ _find_corridor_       │ │
│                  │              │    │ stations()            │ │
│                  │              │    │ DB bbox filter +      │ │
│                  │              │    │ mile-bin spatial index│ │
│                  │              │    └───────────┬───────────┘ │
│                  │              │                │             │ │
│                  │              │    ┌───────────▼───────────┐ │
│                  │              │───▶│ _optimize_fuel_stops()│ │
│                  │              │    │ DP (optimal) or       │ │
│                  │              │    │ Greedy (comparison)   │ │
│                  │              │    └───────────┬───────────┘ │
│                  │              │                │             │ │
│                  │              │◀───────────────┘             │ │
│                  │  Cache result│                              │ │
│                  └──────────────┘                              │ │
└─────────────────────────────────────────────────────────────────┘
```

---

## Optimization Algorithm

### Dynamic Programming (default mode)

The problem is modelled as a shortest-path problem on a DAG:

- **Nodes**: origin (virtual), each corridor station, destination (virtual)
- **Edges**: (i → j) exists iff `route_mile[j] - route_mile[i] ≤ 500`
- **Edge weight**: `(route_mile[j] - route_mile[i]) / 10 × price[i]`

**State**: `best_cost[i]` = minimum USD to reach station `i` from a full tank at origin.

**Recurrence**:
```
best_cost[i] = min over all j < i where leg ≤ 500:
                 best_cost[j] + leg / 10 × price[j]

Base case (reachable from origin):
  best_cost[i] = route_mile[i] / 10 × origin_price   if route_mile[i] ≤ 500
```

**Final answer**: pick last stop `i` where `route_miles - route_mile[i] ≤ 500` that minimises:
```
best_cost[i] + (route_miles - route_mile[i]) / 10 × price[i]
```

**Complexity**: O(n × k) where n = corridor stations, k = stations within 500 miles of each station (typically 20–50). Early break in inner loop once leg exceeds range.

**Why DP beats greedy**: Greedy always picks the cheapest *reachable* station, which can force expensive legs later. DP considers all future legs simultaneously and finds the globally cheapest sequence.

### Greedy baseline (mode=greedy)

From current position, always pick the cheapest station reachable within 500 miles. Returned alongside DP result for comparison — the response shows `savings_vs_greedy_usd` and `savings_vs_greedy_pct`.

---

## Dataset Processing

The OPIS CSV is processed by `python manage.py import_fuel_prices`:

1. Reads all rows, skips any with missing/invalid/non-positive `Retail Price`
2. Filters out non-US records (Canadian stations have no gazetteer match)
3. Normalises city names (Unicode → ASCII, lowercase, collapse whitespace)
4. Matches each station's `(city, state)` to the bundled US city gazetteer for coordinates — no per-station geocoding API calls
5. Deduplicates by `OPIS Truckstop ID`: keeps the lowest price entry, tracks `max_retail_price` and `price_entries_count`
6. Bulk-inserts into SQLite in a single transaction

**Indexes**: `(latitude, longitude)`, `(state, city)`, `retail_price`, `opis_id` — all used by the corridor bounding-box query.

> **Database note**: SQLite is used for simplicity and zero-dependency deployment. A production deployment would swap to PostgreSQL (change one `ENGINE` line in `settings.py`) and optionally add PostGIS for native spatial queries. The application logic is database-agnostic — no SQLite-specific SQL is used anywhere.

---

## Performance

| Scenario | Latency |
|----------|---------|
| First request (cold cache) | ~1–2 s (dominated by Photon + OSRM network) |
| Repeat request (cache HIT) | < 1 ms |
| DP optimization (LA→NYC, ~300 corridor stations) | < 5 ms |

Every response includes:
- `X-Cache: HIT / MISS`
- `X-Response-Time: <ms>`
- `meta.external_api_calls` — always ≤ 3 (2 geocodes + 1 route)
- `meta.optimization_time_ms`

---

## Setup

```powershell
cd Backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py import_fuel_prices
python manage.py runserver
```

### Docker (one command)

```bash
cp .env.example .env
docker-compose up
```

This runs `migrate` + `import_fuel_prices` + `gunicorn` automatically.
The API is served by Gunicorn (2 workers) — not Django's dev server.

---

## API Reference

### `POST /api/v1/route/optimize/`

**Request**
```json
{
  "start": "Los Angeles, CA",
  "finish": "New York, NY",
  "mode": "optimal"
}
```

`mode`: `"optimal"` (DP, default) or `"greedy"` (cheapest-reachable baseline).

**Response**
```json
{
  "start": { "label": "Los Angeles", "coordinates": [-118.24, 34.05] },
  "finish": { "label": "New York City", "coordinates": [-74.01, 40.71] },
  "distance_miles": 2789.4,
  "duration_minutes": 2398.7,
  "vehicle": { "maximum_range_miles": 500.0, "miles_per_gallon": 10.0 },
  "fuel": {
    "estimated_gallons": 278.94,
    "estimated_total_cost_usd": 912.45,
    "initial_tank_price_per_gallon_usd": 3.219,
    "worst_case_cost_usd": 1043.12,
    "savings_vs_worst_case_usd": 130.67,
    "greedy_cost_usd": 934.20,
    "savings_vs_greedy_usd": 21.75,
    "savings_vs_greedy_pct": 2.3
  },
  "optimization": {
    "mode": "optimal",
    "algorithm": "Dynamic Programming (globally optimal)",
    "stations_evaluated": 312,
    "stops_selected": 5
  },
  "fuel_stops": [
    {
      "opis_id": 12345,
      "name": "LOVES TRAVEL STOP #123",
      "address": "1234 I-40",
      "city": "Flagstaff",
      "state": "AZ",
      "latitude": 35.19,
      "longitude": -111.65,
      "price_per_gallon": 3.219,
      "route_mile": 487.3,
      "detour_miles": 0.4,
      "leg_miles_from_previous": 487.3,
      "gallons_to_fill": 48.73,
      "leg_fuel_cost_usd": 156.87,
      "selection_reason": "Cheapest station within range of previous stop ($3.219/gal at mile 487)"
    }
  ],
  "map": {
    "provider": "OpenStreetMap / OSRM",
    "openstreetmap_directions_url": "https://www.openstreetmap.org/directions?...",
    "route_geometry": { "type": "LineString", "coordinates": [[...]] },
    "fuel_station_markers": [...]
  },
  "meta": {
    "external_api_calls": 3,
    "optimization_time_ms": 3.2,
    "total_server_time_ms": 1842.1,
    "corridor_width_miles": 15.0,
    "fuel_price_source": "Provided OPIS truckstop assessment CSV",
    "cached": false
  }
}
```

**Error codes**

| Code | Meaning |
|------|---------|
| 400 | Missing/blank fields or invalid `mode` |
| 422 | Non-US location, no drivable route, or no feasible stop sequence |
| 502 | Photon or OSRM unavailable |
| 503 | Fuel-price database not imported |

### `GET /api/v1/fuel-stations/?state=TX&limit=50`

Returns all imported stations ordered by price. Optional `state` and `limit` filters.

### `GET /api/v1/health/`

```json
{ "status": "ok", "fuel_stations_loaded": 6843, "database": "sqlite" }
```

### Swagger UI

`GET /api/docs/` — interactive Swagger UI  
`GET /api/redoc/` — ReDoc documentation  
`GET /api/schema/` — raw OpenAPI 3.0 schema

---

## Tests

```powershell
python manage.py test routing --verbosity=2
```

**74 tests, 0 failures** (`tests.py` × 20 + `tests_advanced.py` × 54):

| Class | Tests |
|-------|-------|
| `FuelStopOptimizationTests` | DP correctness, within-range trip, unreachable gap, cheaper-further preference, greedy mode, DP ≤ greedy cost, no-stations error |
| `RoutePlanApiTests` | Missing field, blank field, invalid mode, result passthrough, greedy mode forwarding, health check |
| `ProviderCacheTests` | Geocode cache hit, route cache hit, non-US rejection |
| `RoutePlannerIntegrationTests` | All legs within range, enriched stop fields, savings fields, full-plan cache hit |
| `AlgorithmCorrectnessTests` | T01–T11: cheapest selected, unreachable not selected, tie-breaking, multiple optimal paths, DP ≤ greedy, no feasible sequence, only one feasible path, multiple stops, no unnecessary final stop, expensive intermediate, **brute-force verification** |
| `BoundaryValueTests` | T12–T20: 499.99 mi no stop, exactly 500 mi, 500.01 mi requires stop, negative price handling |
| `FuelCalculationTests` | T21–T30: gallon arithmetic, price × gallons, multi-stop sum, no double-charge, 3-decimal precision |
| `ApiReliabilityTests` | T57–T71: OSRM timeout/500/bad JSON → 502, geocoding → 502, empty body/missing fields → 400, non-US → 422, invalid mode → 400, invalid JSON → 400, unhandled exception propagates, cache headers |
| `PropertyBasedTests` | P01–P12 (Hypothesis): distance ≥ 0, fuel formula, no duplicate stops, travel order, every stop reachable, cost ≥ 0, DP ≤ greedy, determinism |
| `DatasetIntegrityTests` | T43–T55: duplicate ID keeps lowest price, missing name, missing/zero/negative/non-numeric price excluded, Canadian province excluded, malformed rows, idempotent reimport |

---

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `DJANGO_SECRET_KEY` | random | Set persistent value for deployment |
| `DJANGO_DEBUG` | `False` | Enable debug mode |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated hosts |
| `OSRM_BASE_URL` | `https://router.project-osrm.org` | OSRM routing instance |
| `PHOTON_BASE_URL` | `https://photon.komoot.io/api/` | Photon geocoder |
| `EXTERNAL_API_TIMEOUT` | `12.0` | Request timeout in seconds |

---

## Key Engineering Decisions

1. **Single OSRM call** — `overview=full&geometries=geojson` returns the complete polyline in one request. No per-station routing calls.
2. **Gazetteer geocoding** — station coordinates come from a bundled city gazetteer, not per-station API calls. Import is instant and offline.
3. **Concurrent geocoding** — start and finish geocoded in parallel via `ThreadPoolExecutor`, halving network latency.
4. **Mile-keyed spatial bin index** — route samples bucketed by route mile. Station-to-route projection checks only nearby bins, not all samples.
5. **DP with early break** — inner loop iterates newest→oldest and breaks once leg exceeds 500 miles, reducing O(n²) to O(n×k).
6. **Three-layer cache** — geocode results (7 days), route geometry (1 hour), full assembled plan (1 hour). Repeat requests return in < 1 ms.
7. **Zero heavy dependencies** — no PostGIS, no numpy, no Celery. Runs on plain SQLite with two pip packages.
8. **Decimal for import, float for calculations** — `Decimal` is used during CSV import to catch malformed/non-finite prices precisely. Runtime fuel calculations use `float` because IEEE 754 double precision (15–17 significant digits) is more than sufficient for dollar-and-cents accuracy at the scale of a single road trip, and avoids the overhead of `Decimal` arithmetic in the hot DP loop.
9. **Rate limiting** — not implemented in this assessment build. In production, add `DEFAULT_THROTTLE_CLASSES` / `DEFAULT_THROTTLE_RATES` in `REST_FRAMEWORK` settings (DRF built-in) or an upstream API gateway (AWS API Gateway, nginx `limit_req`).
