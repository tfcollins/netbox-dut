from dcim.models import Device
from django import forms
from netbox.forms import NetBoxModelFilterSetForm, NetBoxModelForm
from utilities.forms import add_blank_choice
from utilities.forms.fields import DynamicModelChoiceField, JSONField

from .choices import BoardStateChoices, ProposalStatusChoices
from .models import Board, ProposedChange, Setup


class SetupForm(NetBoxModelForm):
    required = JSONField(required=False, help_text='e.g. ["power", "uart", "sd", "ethernet"]')
    optional = JSONField(required=False)
    host_needs = JSONField(required=False, help_text='any of "jtag", "sdmux", "vivado"')
    defaults = JSONField(required=False)

    class Meta:
        model = Setup
        fields = (
            "name", "slug", "description", "template", "boot_strategy",
            "required", "optional", "host_needs", "defaults", "tags",
        )


class SetupFilterForm(NetBoxModelFilterSetForm):
    model = Setup


class BoardForm(NetBoxModelForm):
    device = DynamicModelChoiceField(queryset=Device.objects.all())
    setup = DynamicModelChoiceField(queryset=Setup.objects.all(), required=False)
    exporter_host = DynamicModelChoiceField(queryset=Device.objects.all(), required=False)
    extra_tags = JSONField(required=False)
    template_vars = JSONField(required=False)

    class Meta:
        model = Board
        fields = (
            "device", "setup", "exporter_host", "state", "extra_tags", "template_vars",
            "kuiper_release", "kuiper_bootbin", "kuiper_devicetree", "kuiper_kernel", "tags",
        )


class BoardFilterForm(NetBoxModelFilterSetForm):
    model = Board
    state = forms.MultipleChoiceField(choices=BoardStateChoices, required=False)


class ProposedChangeFilterForm(NetBoxModelFilterSetForm):
    model = ProposedChange
    status = forms.MultipleChoiceField(choices=ProposalStatusChoices, required=False)
    host = forms.CharField(required=False)
    board_name = forms.CharField(required=False, label="Board")
