import csv
import gzip
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation


def normalize_name(value: str) -> str:
    value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', ' ', value.casefold()).strip()


class Command(BaseCommand):
    help = 'Import the provided fuel-price CSV and match station cities to bundled US coordinates.'

    def add_arguments(self, parser):
        parser.add_argument('--csv', dest='csv_path', type=Path)
        parser.add_argument('--gazetteer', dest='gazetteer_path', type=Path)

    def handle(self, *args, **options):
        csv_path = options['csv_path'] or Path(settings.FUEL_ROUTER['RAW_CSV_PATH'])
        gazetteer_path = options['gazetteer_path'] or Path(settings.FUEL_ROUTER['GAZETTEER_PATH'])
        if not csv_path.is_file():
            raise CommandError(f'Fuel-price CSV not found: {csv_path}')
        if not gazetteer_path.is_file():
            raise CommandError(f'City gazetteer not found: {gazetteer_path}')

        with gzip.open(gazetteer_path, 'rt', encoding='utf-8') as file:
            gazetteer = json.load(file)
        city_coordinates = {}
        for key, coordinates in gazetteer.items():
            city, separator, state = key.rpartition('|')
            if separator:
                city_coordinates[(normalize_name(city), state.strip().upper())] = coordinates

        deduplicated = {}
        skipped_rows = 0
        with csv_path.open('r', encoding='utf-8-sig', newline='') as file:
            for row in csv.DictReader(file):
                try:
                    opis_id = int(row['OPIS Truckstop ID'])
                    price = Decimal(row['Retail Price'])
                    if not price.is_finite() or price <= 0:
                        raise InvalidOperation
                except (KeyError, ValueError, InvalidOperation):
                    skipped_rows += 1
                    continue
                state = row['State'].strip().upper()
                city = row['City'].strip()
                coordinates = city_coordinates.get((normalize_name(city), state))
                if coordinates is None:
                    skipped_rows += 1
                    continue

                station = {
                    'opis_id': opis_id,
                    'name': row['Truckstop Name'].strip(),
                    'address': row['Address'].strip(),
                    'city': city,
                    'state': state,
                    'rack_id': int(row['Rack ID']) if row.get('Rack ID', '').isdigit() else None,
                    'retail_price': price,
                    'latitude': float(coordinates[0]),
                    'longitude': float(coordinates[1]),
                }
                existing = deduplicated.get(opis_id)
                if existing is None:
                    station['max_retail_price'] = price
                    station['price_entries_count'] = 1
                    deduplicated[opis_id] = station
                else:
                    existing['price_entries_count'] += 1
                    existing['max_retail_price'] = max(existing['max_retail_price'], price)
                    if price < existing['retail_price']:
                        station['max_retail_price'] = existing['max_retail_price']
                        station['price_entries_count'] = existing['price_entries_count']
                        deduplicated[opis_id] = station

        if not deduplicated:
            raise CommandError('No usable station records matched the bundled city gazetteer.')

        records = [FuelStation(**station) for station in deduplicated.values()]
        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(records, batch_size=1000)

        self.stdout.write(self.style.SUCCESS(
            f'Imported {len(records)} unique stations; skipped {skipped_rows} rows '
            f'without valid prices or matching city coordinates.'
        ))
