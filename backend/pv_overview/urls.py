from django.urls import path

from .views import ElectionListView, ElectionPvStatusView, PollingStationPvStatusView

urlpatterns = [
    path("", ElectionListView.as_view(), name="pv-overview-elections"),
    path("<slug:election_config>/", ElectionPvStatusView.as_view(), name="pv-overview-election"),
    path(
        "<slug:election_config>/polling-stations/<int:municipality_id>/",
        PollingStationPvStatusView.as_view(),
        name="pv-overview-polling-stations",
    ),
]
