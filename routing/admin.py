from django.contrib import admin

from .models import FuelStation


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = (
        'opis_id',
        'name',
        'city',
        'state',
        'retail_price',
        'max_retail_price',
        'price_entries_count',
        'latitude',
        'longitude',
    )
    list_filter = ('state', 'geocode_source')
    search_fields = ('opis_id', 'name', 'city', 'address')
    ordering = ('retail_price',)
