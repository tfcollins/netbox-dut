from dcim.models import Device
from django.shortcuts import get_object_or_404
from netbox.api.authentication import TokenWritePermission
from netbox.api.viewsets import NetBoxModelViewSet, NetBoxReadOnlyModelViewSet
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import filtersets
from ..collect import collect
from ..models import Board, ProposedChange, Setup
from ..report import ReportError, ingest_report
from ..spec import build_spec
from ..views import is_dut
from . import serializers


class SetupViewSet(NetBoxModelViewSet):
    queryset = Setup.objects.all()
    serializer_class = serializers.SetupSerializer
    filterset_class = filtersets.SetupFilterSet


class BoardViewSet(NetBoxModelViewSet):
    queryset = Board.objects.select_related("device", "exporter_host", "setup")
    serializer_class = serializers.BoardSerializer
    filterset_class = filtersets.BoardFilterSet


class ProposedChangeViewSet(NetBoxReadOnlyModelViewSet):
    """Read-only: proposals come from agent reports and are resolved in the UI."""

    queryset = ProposedChange.objects.all()
    serializer_class = serializers.ProposedChangeSerializer
    filterset_class = filtersets.ProposedChangeFilterSet


class HasPerm(BasePermission):
    """Checks a NetBox permission name (``app.action_model``) for the requesting user."""

    perm = ""

    def has_permission(self, request, view):
        return request.user.has_perm(self.perm)


class CanViewDevice(HasPerm):
    perm = "dcim.view_device"


class CanReport(HasPerm):
    # HostScan's Meta.permissions has ("report", ...); NetBox's ObjectPermission actions
    # resolve that to "<app>.<action>_<model>", not Django's bare "netbox_dut.report".
    perm = "netbox_dut.report_hostscan"


class SpecView(APIView):
    permission_classes = [IsAuthenticated, CanViewDevice]

    def get(self, request, name):
        device = get_object_or_404(Device.objects.restrict(request.user, "view"), name=name)
        if not is_dut(device):
            return Response({"detail": "Not found."}, status=404)
        board = Board.objects.filter(device=device).select_related("setup", "exporter_host").first()
        location = device.location.name if device.location_id else device.site.name
        spec = build_spec(
            *collect(device), board.fields() if board else None, device_id=device.pk, location=location
        )
        return Response(spec)


class ReportView(APIView):
    # TokenWritePermission is NetBox's own write_enabled check. Allowed-IP, expiry and
    # enabled checks live in the default TokenAuthentication, which this view keeps.
    permission_classes = [IsAuthenticated, TokenWritePermission, CanReport]

    def post(self, request):
        try:
            return Response(ingest_report(request.data))
        except ReportError as e:
            return Response({"detail": str(e)}, status=400)
