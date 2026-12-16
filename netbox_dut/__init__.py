"""netbox-dut: a Connections tab on DUT devices, drawing everything cabled to the board."""

__version__ = "0.3.2"

try:
    from netbox.plugins import PluginConfig
except ImportError:  # outside NetBox (unit tests of graph/render)
    PluginConfig = None

if PluginConfig is not None:

    class NetBoxDutConfig(PluginConfig):
        name = "netbox_dut"
        verbose_name = "DUT Connections"
        description = "One diagram of everything cabled to a DUT: host PC, power, UART, JTAG, SD mux, Ethernet"
        version = __version__
        author = "Travis Collins"
        base_url = "dut"
        min_version = "4.7.2"
        default_settings = {
            # Device role slugs that get the Connections tab.
            "roles": ["labgrid-target", "dut"],
            # Base URL of the labgrid coordinator web UI; the place link is hidden when empty.
            "coordinator_url": "",
        }

        def ready(self):
            super().ready()
            from . import views  # noqa: F401  registers the Device tab

    config = NetBoxDutConfig
