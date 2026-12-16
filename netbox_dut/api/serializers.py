from dcim.api.serializers import DeviceSerializer
from netbox.api.serializers import NetBoxModelSerializer

from ..models import Board, ProposedChange, Setup


class SetupSerializer(NetBoxModelSerializer):
    class Meta:
        model = Setup
        fields = (
            "id", "url", "display", "name", "slug", "description", "template", "boot_strategy",
            "required", "optional", "host_needs", "defaults", "tags", "custom_fields", "created", "last_updated",
        )
        brief_fields = ("id", "url", "display", "name", "slug")


class BoardSerializer(NetBoxModelSerializer):
    device = DeviceSerializer(nested=True)
    exporter_host = DeviceSerializer(nested=True, required=False, allow_null=True)
    setup = SetupSerializer(nested=True, required=False, allow_null=True)

    class Meta:
        model = Board
        fields = (
            "id", "url", "display", "device", "setup", "exporter_host", "state", "extra_tags", "template_vars",
            "kuiper_release", "kuiper_bootbin", "kuiper_devicetree", "kuiper_kernel", "managed", "apply_status",
            "apply_message", "applied_hash", "applied_at",
            "tags", "custom_fields", "created", "last_updated",
        )
        brief_fields = ("id", "url", "display", "device", "state")
        # managed changes only through the Board page's Manage (gated on check 1) and Stop managing buttons
        read_only_fields = ("managed", "apply_status", "apply_message", "applied_hash", "applied_at")


class ProposedChangeSerializer(NetBoxModelSerializer):
    class Meta:
        model = ProposedChange
        fields = (
            "id", "url", "display", "board_name", "device", "host", "kind", "fingerprint", "summary",
            "found", "netbox", "ops", "applicable", "status", "resolved_by", "resolved_at",
            "tags", "custom_fields", "created", "last_updated",
        )
        brief_fields = ("id", "url", "display", "board_name", "status")
