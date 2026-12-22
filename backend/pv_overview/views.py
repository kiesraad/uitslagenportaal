from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from election.models import ElectionConfig
from mainsite.utils.eml_type import ReportingLevel
from pv_overview.pv_status import (
    election_pv_counts,
    polling_station_counts,
    pv_status,
    regions_at_level,
    with_level_documents,
)
from pv_overview.scrape_status import ScrapeStatusLookup
from region.models import Region


def _election_config(slug: str) -> ElectionConfig:
    return get_object_or_404(ElectionConfig.with_expired, slug=slug)


class ElectionListView(APIView):
    """Every election, newest first, including those the portal no longer shows."""

    def get(self, request):
        configs = ElectionConfig.with_expired.order_by("-date", "identifier")
        return Response(
            [
                {
                    "slug": config.slug,
                    "label": config.label or config.identifier,
                    "date": config.date,
                    "pvs": election_pv_counts(config),
                }
                for config in configs
            ]
        )


class ElectionPvStatusView(APIView):
    """The PV status of every CSB, HSB and GSB of an election, with stembureau totals per gemeente."""

    def get(self, request, election_config):
        config = _election_config(election_config)
        scrapes = ScrapeStatusLookup()
        station_counts = polling_station_counts(config)
        hsb_names = dict(regions_at_level(config, ReportingLevel.HSB).values_list("pk", "region_name"))

        def regions(level):
            queryset = regions_at_level(config, level).select_related("csb").order_by("region_name", "pk")
            return with_level_documents(queryset, level)

        def row(region: Region, level: ReportingLevel) -> dict:
            return {
                "id": region.pk,
                "name": region.region_name,
                "csb_name": region.csb.region_name if region.csb else None,
                **pv_status(region, level),
                "scrape": scrapes.for_region(region),
            }

        return Response(
            {
                "slug": config.slug,
                "label": config.label or config.identifier,
                "csb": [row(region, ReportingLevel.CSB) for region in regions(ReportingLevel.CSB)],
                "hsb": [row(region, ReportingLevel.HSB) for region in regions(ReportingLevel.HSB)],
                "gsb": [
                    {
                        **row(region, ReportingLevel.GSB),
                        "hsb_name": hsb_names.get(region.parent_id),
                        "polling_stations": station_counts.get(region.pk, {"total": 0, "missing": 0}),
                    }
                    for region in regions(ReportingLevel.GSB)
                ],
            }
        )


class PollingStationPvStatusView(APIView):
    """The PV status of the stembureaus of one gemeente."""

    def get(self, request, election_config, municipality_id):
        config = _election_config(election_config)
        municipality = (
            regions_at_level(config, ReportingLevel.GSB).select_related("csb").filter(pk=municipality_id).first()
        )
        if municipality is None:
            raise Http404("Gemeente not found for this election.")

        stations = with_level_documents(
            regions_at_level(config, ReportingLevel.SB).filter(parent=municipality), ReportingLevel.SB
        )
        return Response(
            {
                "name": municipality.region_name,
                "csb_name": municipality.csb.region_name if municipality.csb else None,
                "election_label": config.label or config.identifier,
                "scrape": ScrapeStatusLookup().for_region(municipality),
                "polling_stations": [
                    {
                        "id": station.pk,
                        "number": station.station_number,
                        "name": station.region_name,
                        "postal_code": station.postal_code,
                        **pv_status(station, ReportingLevel.SB),
                    }
                    for station in sorted(stations, key=lambda station: (station.station_number or 0, station.pk))
                ],
            }
        )
