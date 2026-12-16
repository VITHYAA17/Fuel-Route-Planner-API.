from django.db import models


class FuelStation(models.Model):
    """Deduplicated US fuel station from OPIS fuel price data with coordinates."""

    opis_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=120, db_index=True)
    state = models.CharField(max_length=10, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5, db_index=True)
    max_retail_price = models.DecimalField(max_digits=8, decimal_places=5)
    price_entries_count = models.PositiveIntegerField(default=1)
    latitude = models.FloatField(db_index=True)
    longitude = models.FloatField(db_index=True)
    geocode_source = models.CharField(max_length=32, default='gazetteer')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['retail_price', 'opis_id']
        indexes = [
            models.Index(fields=['state', 'city'], name='idx_station_state_city'),
            models.Index(fields=['latitude', 'longitude'], name='idx_station_lat_lon'),
        ]

    def __str__(self) -> str:
        return f'{self.name} ({self.city}, {self.state}) - ${self.retail_price}/gal'
