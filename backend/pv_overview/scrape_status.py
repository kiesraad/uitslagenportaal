from mainsite.models import RegionCategory
from pv_scraper.models import ScrapeSource
from pv_scraper.utils.pv_storage import SOURCE_NAME_PREFIX_RE
from region.models import Region


def _authority_key(kind: str, name: str) -> tuple[str, str]:
    return kind, SOURCE_NAME_PREFIX_RE.sub("", name).casefold()


class ScrapeStatusLookup:
    """Finds the last scrape of a region's website; loads every source once."""

    def __init__(self):
        sources = list(ScrapeSource.objects.defer("errors", "election_pages"))
        self._by_code = {source.code: source for source in sources}
        self._by_name = {_authority_key(source.kind, source.name): source for source in sources}

    def _source(self, region: Region) -> ScrapeSource | None:
        match region.region_category:
            case RegionCategory.STAAT:
                return self._by_code.get("nl")
            case RegionCategory.GEMEENTE:
                # The EML leaves out the leading zeros of the gemeente code.
                return self._by_code.get(f"gm{(region.region_number or '').zfill(4)}")
            case RegionCategory.WATERSCHAP | RegionCategory.PROVINCIE:
                # Their EML numbers have nothing to do with the codes of the sources.
                return self._by_name.get(_authority_key(region.region_category, region.region_name))
        return None

    def for_region(self, region: Region) -> dict | None:
        """The last scrape of the region's website, or None when it has no scrape source."""
        source = self._source(region)
        if source is None:
            return None
        return {
            "website": source.website,
            "disabled": source.disabled,
            "status": source.last_run_status,
            "finished_at": source.last_run_finished_at,
        }
