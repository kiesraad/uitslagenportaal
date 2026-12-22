import pytest

from mainsite.models import RegionCategory
from pv_overview.scrape_status import ScrapeStatusLookup
from pv_scraper.tests.factories import ScrapeSourceFactory
from region.tests.factories import RegionFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("category", "source_name", "region_name"),
    [
        (RegionCategory.PROVINCIE, "Provincie Utrecht", "Utrecht"),
        (RegionCategory.WATERSCHAP, "Hoogheemraadschap van Delfland", "Delfland"),
        (RegionCategory.WATERSCHAP, "Hoogheemraadschap De Stichtse Rijnlanden", "De Stichtse Rijnlanden"),
        (RegionCategory.WATERSCHAP, "Wetterskip Fryslân", "Fryslân"),
        (RegionCategory.WATERSCHAP, "Aa en Maas", "Aa en Maas"),
    ],
)
def test_waterschap_and_provincie_match_by_name_without_prefix(category, source_name, region_name):
    source = ScrapeSourceFactory(code="ws0001", kind=category, name=source_name)
    region = RegionFactory(region_category=category, region_name=region_name)

    assert ScrapeStatusLookup().for_region(region)["website"] == source.website


def test_name_matches_only_a_source_of_the_same_kind():
    ScrapeSourceFactory(code="pv31", kind=RegionCategory.PROVINCIE, name="Provincie Limburg")
    region = RegionFactory(region_category=RegionCategory.WATERSCHAP, region_name="Limburg")

    assert ScrapeStatusLookup().for_region(region) is None


def test_region_without_source_has_no_scrape():
    assert ScrapeStatusLookup().for_region(RegionFactory(region_number="9999")) is None
