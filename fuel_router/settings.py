"""
Django settings for fuel_router project.

Configured for Django 6.1+ with Django REST Framework, in-memory caching
for rapid route/map lookups, and configurable external routing/geocoding APIs.
"""

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or secrets.token_urlsafe(50)

DEBUG = os.environ.get('DJANGO_DEBUG', 'False').lower() in ('true', '1', 'yes')

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get(
        'DJANGO_ALLOWED_HOSTS',
        'localhost,127.0.0.1,testserver,.railway.app',
    ).split(',')
    if h.strip()
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'drf_spectacular',
    'routing.apps.RoutingConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'fuel_router.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'fuel_router.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'fuel-router-cache',
        'OPTIONS': {
            'MAX_ENTRIES': 5000,
        },
    }
}

REST_FRAMEWORK = {
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
        'rest_framework.renderers.BrowsableAPIRenderer',
    ],
    'DEFAULT_PARSER_CLASSES': [
        'rest_framework.parsers.JSONParser',
        'rest_framework.parsers.FormParser',
        'rest_framework.parsers.MultiPartParser',
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    # Rate limiting — disabled for assessment; enable for production:
    # 'DEFAULT_THROTTLE_CLASSES': [
    #     'rest_framework.throttling.AnonRateThrottle',
    #     'rest_framework.throttling.UserRateThrottle',
    # ],
    # 'DEFAULT_THROTTLE_RATES': {'anon': '60/minute', 'user': '300/minute'},
}

SPECTACULAR_SETTINGS = {
    'TITLE': 'SmartFuel Route Planner API',
    'DESCRIPTION': (
        'Plans a cost-optimal fuel-stop itinerary for US road trips. '
        'Uses Dynamic Programming to minimise total fuel expenditure '
        'subject to a 500-mile vehicle range constraint.'
    ),
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
}

FUEL_ROUTER = {
    'RAW_CSV_PATH': BASE_DIR / 'data' / 'fuel-prices-for-be-assessment.csv',
    'GAZETTEER_PATH': BASE_DIR / 'data' / 'us_cities_gazetteer.json.gz',
    'OSRM_BASE_URL': os.environ.get('OSRM_BASE_URL', 'https://router.project-osrm.org'),
    'PHOTON_BASE_URL': os.environ.get('PHOTON_BASE_URL', 'https://photon.komoot.io/api/'),
    'NOMINATIM_BASE_URL': os.environ.get('NOMINATIM_BASE_URL', 'https://nominatim.openstreetmap.org'),
    'REQUEST_TIMEOUT_SECONDS': float(os.environ.get('EXTERNAL_API_TIMEOUT', '12.0')),
    'DEFAULT_MAX_RANGE_MILES': 500.0,
    'DEFAULT_MPG': 10.0,
    'DEFAULT_CORRIDOR_MILES': 15.0,
    'MAX_CORRIDOR_MILES': 75.0,
    'ROUTE_CACHE_TTL_SECONDS': 3600,
    'MAP_CACHE_TTL_SECONDS': 3600,
    'GEOCODE_CACHE_TTL_SECONDS': 86400 * 7,
}
