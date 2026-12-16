from django.urls import path
from netbox.api.routers import NetBoxRouter

from . import views

app_name = "netbox_dut"

router = NetBoxRouter()
router.register("setups", views.SetupViewSet)
router.register("boards", views.BoardViewSet)
router.register("proposals", views.ProposedChangeViewSet)

urlpatterns = [
    path("specs/<str:name>/", views.SpecView.as_view(), name="spec"),
    path("agent/report/", views.ReportView.as_view(), name="report"),
] + router.urls
