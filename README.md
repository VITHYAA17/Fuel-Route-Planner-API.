# Fuel Route Planner API

A Django REST API that returns an OpenStreetMap driving route with fuel stations
selected to minimize estimated fuel cost, subject to a 500-mile vehicle range.
Fuel prices come from the supplied OPIS assessment CSV. Station coordinates use
the bundled US city gazetteer, so station import does not make per-station
geocoding requests.

## Requirements

- Python 3.12+
- Django 6.1.4
- djangorestframework 3.18.3
- Internet access for the free Photon and OSRM public services

The public services are:

- [Photon](https://photon.komoot.io/) for the two location lookups. Each lookup
  is cached for seven days.
- [OSRM demo server](https://router.project-osrm.org/) for the driving route.
  The result is cached for one hour.
- OpenStreetMap data is returned as GeoJSON route geometry; no separate map
  image request is needed.

The public demo services have usage limits and no uptime guarantee. For
production, use a hosted provider or self-host the services and configure their
base URLs.

## Setup

From the `Backend` directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py import_fuel_prices
python manage.py runserver
```

By default the import command reads `data/fuel-prices-for-be-assessment.csv` and
`data/us_cities_gazetteer.json.gz`. To use the original supplied file directly:

```powershell
python manage.py import_fuel_prices --csv "D:\Downloads\fuel-prices-for-be-assessment.csv"
```

The importer normalizes city names, matches state and city to gazetteer
coordinates, deduplicates OPIS identifiers, and reports skipped rows. Rerunning
the command replaces the local station table with the current source data.

## API

### `POST /api/route-plan/`

Request:

```json
{
  "start": "Boston, MA",
  "finish": "New York, NY"
}
```

Both locations must geocode within the United States. The response includes
distance and duration estimates, the GeoJSON route line, route stop markers,
selected stops in route order, and estimated gallons and total cost.

Example response shape:

```json
{
  "start": {"label": "Boston", "coordinates": [-71.06, 42.36]},
  "finish": {"label": "New York", "coordinates": [-74.01, 40.71]},
  "distance_miles": 215.2,
  "duration_minutes": 248.1,
  "vehicle": {"maximum_range_miles": 500.0, "miles_per_gallon": 10.0},
  "fuel": {
    "estimated_gallons": 21.52,
    "estimated_total_cost_usd": 72.13,
    "initial_tank_price_per_gallon_usd": 3.35,
    "pricing_assumption": "..."
  },
  "fuel_stops": [],
  "map": {
    "provider": "OpenStreetMap / OSRM",
    "route_geometry": {"type": "LineString", "coordinates": []},
    "fuel_station_markers": []
  },
  "data": {
    "fuel_price_source": "Provided OPIS truckstop assessment CSV",
    "station_count_considered": 20,
    "corridor_width_miles": 15.0
  }
}
```

The route geometry coordinates and station markers use GeoJSON order
`[longitude, latitude]`. Fuel station coordinates are city-centroid estimates,
not surveyed station positions. Stations beyond the configured 15-mile route
corridor are excluded.

The 10 MPG estimate converts route miles into gallons. Since the starting fuel
level is unspecified, the estimate assumes a full tank at the origin priced at
the cheapest supplied station within 30 route miles (or the cheapest station
reachable in 500 route miles if none is nearby). Each subsequent leg is priced
at the preceding selected stop's listed price. A route is rejected if the
provided stations cannot support a path with every leg at most 500 miles.

Errors:

- `400`: invalid/missing request fields.
- `422`: invalid/non-US location, no route, or no feasible fuel-stop sequence.
- `502`: Photon or OSRM unavailable or returned invalid data.
- `503`: the fuel-price database has not been imported.

### `GET /api/health/`

Returns `{"status": "ok"}`.

## Postman

Import `postman_collection.json`, start the local server, and send the
`Build fuel-efficient route` request.

## Tests

```powershell
python manage.py test routing
```

## Configuration

The environment variables `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`,
`DJANGO_ALLOWED_HOSTS`, `OSRM_BASE_URL`, `PHOTON_BASE_URL`, and
`EXTERNAL_API_TIMEOUT` can be used to configure deployment. The API uses
Django's in-memory cache by default; configure a shared cache backend if the
application runs with multiple worker processes.

For local development, the secret key is generated at process startup when
`DJANGO_SECRET_KEY` is unset. Set a persistent secret and `DJANGO_DEBUG=False`
for deployment.
