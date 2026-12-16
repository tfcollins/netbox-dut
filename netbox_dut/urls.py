from django.urls import include, path
from utilities.urls import get_model_urls

from . import views
from .onboard import views as onboard

app_name = "netbox_dut"

urlpatterns = [
    path("setups/", include(get_model_urls("netbox_dut", "setup", detail=False))),
    path("setups/<int:pk>/", include(get_model_urls("netbox_dut", "setup"))),
    path("boards/", include(get_model_urls("netbox_dut", "board", detail=False))),
    path("boards/<int:pk>/", include(get_model_urls("netbox_dut", "board"))),
    path("boards/<int:pk>/finish/", onboard.BoardFinishView.as_view(), name="board_finish"),
    path("boards/<int:pk>/finish/items/", onboard.BoardFinishItemsView.as_view(), name="board_finish_items"),
    path("boards/<int:pk>/activate/", onboard.BoardActivateView.as_view(), name="board_activate"),
    path("boards/<int:pk>/manage/", views.BoardManageView.as_view(), name="board_manage"),
    path("boards/<int:pk>/unmanage/", views.BoardUnmanageView.as_view(), name="board_unmanage"),
    path("proposals/", include(get_model_urls("netbox_dut", "proposedchange", detail=False))),
    path("proposals/<int:pk>/", include(get_model_urls("netbox_dut", "proposedchange"))),
    path("proposals/<int:pk>/apply/", views.ProposalApplyView.as_view(), name="proposedchange_apply"),
    path("proposals/<int:pk>/dismiss/", views.ProposalDismissView.as_view(), name="proposedchange_dismiss"),
    path("hosts/", views.HostsView.as_view(), name="hosts"),
    path("add-board/", onboard.AddBoardStartView.as_view(), name="add_board"),
    path("add-board/start-over/", onboard.AddBoardResetView.as_view(), name="add_board_reset"),
    path("add-board/create/", onboard.AddBoardCreateView.as_view(), name="add_board_create"),
    path("add-board/next-free/<int:prefix_id>/", onboard.AddBoardNextFreeView.as_view(), name="add_board_next_free"),
    path("add-board/type-ports/", onboard.AddBoardTypePortsView.as_view(), name="add_board_type_ports"),
    path("add-board/<str:step>/", onboard.AddBoardStepView.as_view(), name="add_board_step"),
]
