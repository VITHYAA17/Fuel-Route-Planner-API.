import hashlib
import time

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import FuelStation
from .services.planner import FuelDataUnavailable, RoutePlanError, build_route_plan
from .services.providers import ExternalServiceError


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

class RoutePlanRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=200,
        trim_whitespace=True,
        help_text='US origin location, e.g. "Los Angeles, CA"',
    )
    finish = serializers.CharField(
        max_length=200,
        trim_whitespace=True,
        help_text='US destination location, e.g. "New York, NY"',
    )
    mode = serializers.ChoiceField(
        choices=['optimal', 'greedy'],
        default='optimal',
        help_text=(
            '"optimal" uses Dynamic Programming for the globally cheapest stop sequence. '
            '"greedy" always picks the cheapest reachable station (faster, sub-optimal).'
        ),
    )

    def validate_start(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value

    def validate_finish(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value


# ---------------------------------------------------------------------------
# Cache key helper (must match planner.py)
# ---------------------------------------------------------------------------

def _plan_cache_key(start: str, finish: str, mode: str) -> str:
    return 'plan_' + hashlib.sha256(
        f'{start.casefold().strip()}|{finish.casefold().strip()}|{mode}'.encode()
    ).hexdigest()


# ---------------------------------------------------------------------------
# POST /api/v1/route/optimize/
# ---------------------------------------------------------------------------

@extend_schema(
    summary='Plan an optimised fuel-stop itinerary',
    description=(
        'Given a US start and finish location, returns the driving route, '
        'the cheapest sequence of fuel stops (DP or greedy), per-stop cost '
        'breakdown, total expenditure, and savings vs worst-case and greedy strategies.'
    ),
    request=RoutePlanRequestSerializer,
    responses={
        200: OpenApiResponse(description='Successful route plan'),
        400: OpenApiResponse(description='Invalid or missing request fields'),
        422: OpenApiResponse(description='Non-US location, no route, or no feasible stop sequence'),
        502: OpenApiResponse(description='Geocoding or routing provider error'),
        503: OpenApiResponse(description='Fuel-price database not imported'),
    },
)
@api_view(['POST'])
def route_plan(request):
    serializer = RoutePlanRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    start = serializer.validated_data['start']
    finish = serializer.validated_data['finish']
    mode = serializer.validated_data['mode']

    cache_hit = cache.get(_plan_cache_key(start, finish, mode)) is not None

    t0 = time.perf_counter()
    try:
        result = build_route_plan(start, finish, mode)
    except RoutePlanError as exc:
        error_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if isinstance(exc, FuelDataUnavailable)
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        return Response({'error': str(exc)}, status=error_status)
    except ExternalServiceError as exc:
        return Response(
            {'error': str(exc), 'provider': exc.provider},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    if cache_hit:
        result['meta']['cached'] = True

    response = Response(result)
    response['X-Cache'] = 'HIT' if cache_hit else 'MISS'
    response['X-Response-Time'] = f'{elapsed_ms}ms'
    return response


# ---------------------------------------------------------------------------
# GET /api/v1/fuel-stations/
# ---------------------------------------------------------------------------

@extend_schema(
    summary='List all imported fuel stations',
    description='Returns all fuel stations currently in the database, ordered by price.',
    parameters=[
        OpenApiParameter('state', str, description='Filter by US state abbreviation, e.g. "CA"'),
        OpenApiParameter('limit', int, description='Max results to return (default 100, max 500)'),
    ],
    responses={200: OpenApiResponse(description='List of fuel stations')},
)
@api_view(['GET'])
def fuel_stations(request):
    state = request.query_params.get('state', '').strip().upper()
    try:
        limit = min(int(request.query_params.get('limit', 100)), 500)
    except (ValueError, TypeError):
        limit = 100

    qs = FuelStation.objects.order_by('retail_price', 'opis_id')
    if state:
        qs = qs.filter(state=state)

    stations = list(qs.values(
        'opis_id', 'name', 'address', 'city', 'state',
        'retail_price', 'latitude', 'longitude',
    )[:limit])

    for s in stations:
        s['retail_price'] = float(s['retail_price'])

    return Response({
        'count': len(stations),
        'stations': stations,
    })


# ---------------------------------------------------------------------------
# GET /api/v1/health/
# ---------------------------------------------------------------------------

@extend_schema(
    summary='Health check',
    responses={200: OpenApiResponse(description='Service is healthy')},
)
@api_view(['GET'])
def health_check(request):
    station_count = FuelStation.objects.count()
    return JsonResponse({
        'status': 'ok',
        'fuel_stations_loaded': station_count,
        'database': 'sqlite' if 'sqlite' in settings.DATABASES['default']['ENGINE'] else 'other',
    })
