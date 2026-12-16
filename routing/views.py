from django.http import JsonResponse
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .services.planner import FuelDataUnavailable, RoutePlanError, build_route_plan
from .services.providers import ExternalServiceError


class RoutePlanRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200, trim_whitespace=True)
    finish = serializers.CharField(max_length=200, trim_whitespace=True)

    def validate_start(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value

    def validate_finish(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value


@api_view(['POST'])
def route_plan(request):
    serializer = RoutePlanRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        result = build_route_plan(
            serializer.validated_data['start'],
            serializer.validated_data['finish'],
        )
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
    return Response(result)


@api_view(['GET'])
def health_check(request):
    return JsonResponse({'status': 'ok'})
