
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN DJANGO_SECRET_KEY=build-only DJANGO_ALLOWED_HOSTS=* python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py import_fuel_prices && gunicorn fuel_router.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 2 --timeout 120"]
