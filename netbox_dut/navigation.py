from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem

ADD_BOARD = PluginMenuButton(
    link="plugins:netbox_dut:add_board", title="Add board", icon_class="mdi mdi-plus-thick",
    permissions=["netbox_dut.add_board"],
)

menu = PluginMenu(
    label="DUT lab",
    icon_class="mdi mdi-chip",
    groups=(
        (
            "Lab boards",
            (
                PluginMenuItem(
                    link="plugins:netbox_dut:board_list", link_text="Boards", permissions=["netbox_dut.view_board"],
                    buttons=(ADD_BOARD,),
                ),
                PluginMenuItem(
                    link="plugins:netbox_dut:add_board", link_text="Add board", permissions=["netbox_dut.add_board"],
                ),
                PluginMenuItem(link="plugins:netbox_dut:setup_list", link_text="Setups", permissions=["netbox_dut.view_setup"]),
                PluginMenuItem(
                    link="plugins:netbox_dut:proposedchange_list", link_text="Proposals",
                    permissions=["netbox_dut.view_proposedchange"],
                ),
                PluginMenuItem(link="plugins:netbox_dut:hosts", link_text="Hosts", permissions=["netbox_dut.view_hostscan"]),
            ),
        ),
    ),
)
