import django_filters
from netbox.filtersets import NetBoxModelFilterSet
from utilities.filters import MultiValueCharFilter, MultiValueNumberFilter

from .models import Board, ProposedChange, Setup


class SetupFilterSet(NetBoxModelFilterSet):
    slug = MultiValueCharFilter()

    class Meta:
        model = Setup
        fields = ("id", "name", "slug", "template", "boot_strategy")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(name__icontains=value) | queryset.filter(slug__icontains=value)


class BoardFilterSet(NetBoxModelFilterSet):
    device_id = MultiValueNumberFilter(field_name="device_id")
    device = MultiValueCharFilter(field_name="device__name")
    exporter_host_id = MultiValueNumberFilter(field_name="exporter_host_id")
    exporter_host = MultiValueCharFilter(field_name="exporter_host__name")
    state = MultiValueCharFilter()
    setup = MultiValueCharFilter(field_name="setup__slug")

    class Meta:
        model = Board
        fields = ("id", "state")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(device__name__icontains=value)


class ProposedChangeFilterSet(NetBoxModelFilterSet):
    status = MultiValueCharFilter()
    host = MultiValueCharFilter()
    board_name = MultiValueCharFilter()
    kind = MultiValueCharFilter()
    applicable = django_filters.BooleanFilter()

    class Meta:
        model = ProposedChange
        fields = ("id", "status", "host", "board_name", "kind", "applicable")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(board_name__icontains=value) | queryset.filter(summary__icontains=value)
