FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN python manage.py collectstatic --noinput || true

EXPOSE 8000

# Use gunicorn for production; runserver is dev-only (single-threaded, no static serving)
CMD ["gunicorn", "fuel_router.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "120"]
