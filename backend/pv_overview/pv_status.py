from django.db.models import Count, Exists, OuterRef, Prefetch, QuerySet

from election.models import ElectionConfig, ElectionDocument
from mainsite.models import RegionCategory
from mainsite.utils.eml_type import ReportingLevel
from region.models import Region, hsb_kieskringen

FileType = ElectionDocument.FileType

PV_FILE_TYPES = {
    ReportingLevel.CSB: (FileType.PDF_P22_1, FileType.PDF_P22_2),
    ReportingLevel.HSB: (FileType.PDF_O7,),
    ReportingLevel.GSB: (FileType.PDF_NA31_1, FileType.PDF_NA31_2),
    ReportingLevel.SB: (FileType.PDF_N10_1, FileType.PDF_N10_2, FileType.PDF_NA31_2_B1),
}
"""The models of which a region needs at least one for its PV to count as present."""

CORRIGENDUM_FILE_TYPES = {
    ReportingLevel.CSB: (),
    ReportingLevel.HSB: (FileType.PDF_P1F_1,),
    ReportingLevel.GSB: (FileType.PDF_NA14_2,),
    ReportingLevel.SB: (FileType.PDF_NA14_1, FileType.PDF_NA14_2_B1),
}
"""Shown next to the PV, but no replacement for it: with only a corrigendum the original is still missing."""


def regions_at_level(election_config: ElectionConfig, level: ReportingLevel) -> QuerySet[Region]:
    """The regions that have to publish a PV at a level. A GR gemeente is one at both GSB and CSB level."""
    regions = Region.objects.filter(election__election_config=election_config)
    if level == ReportingLevel.HSB:
        return hsb_kieskringen(regions)
    category = {
        ReportingLevel.CSB: election_config.csb_type,
        ReportingLevel.GSB: RegionCategory.GEMEENTE,
        ReportingLevel.SB: RegionCategory.STEMBUREAU,
    }[level]
    return regions.filter(region_category=category)


def with_level_documents(regions: QuerySet[Region], level: ReportingLevel) -> QuerySet[Region]:
    """Prefetch the current PVs and corrigenda of a level as `level_documents`."""
    file_types = PV_FILE_TYPES[level] + CORRIGENDUM_FILE_TYPES[level]
    documents = ElectionDocument.objects.filter(file_type__in=file_types).only("region_id", "file_type")
    return regions.prefetch_related(Prefetch("documents", queryset=documents, to_attr="level_documents"))


def pv_status(region: Region, level: ReportingLevel) -> dict:
    """Whether the region's PV is present and the form codes (NA31-2) found, from `with_level_documents`."""
    found = {document.file_type for document in region.level_documents}
    return {
        "has_pv": not found.isdisjoint(PV_FILE_TYPES[level]),
        "models": sorted(file_type.removeprefix("PDF_") for file_type in found),
    }


def _has_pv(level: ReportingLevel) -> Exists:
    return Exists(ElectionDocument.objects.filter(region=OuterRef("pk"), file_type__in=PV_FILE_TYPES[level]))


def election_pv_counts(election_config: ElectionConfig) -> dict:
    """The number of PVs an election should have over all levels together, and how many of them are present."""
    counts = [
        regions_at_level(election_config, level).aggregate(total=Count("pk"), found=Count("pk", filter=_has_pv(level)))
        for level in PV_FILE_TYPES
    ]
    return {key: sum(count[key] for count in counts) for key in ("total", "found")}


def polling_station_counts(election_config: ElectionConfig) -> dict[int, dict]:
    """The number of stembureaus per gemeente id, and how many of them have no PV."""
    counts = (
        regions_at_level(election_config, ReportingLevel.SB)
        .values("parent_id")
        .annotate(total=Count("pk"), missing=Count("pk", filter=~_has_pv(ReportingLevel.SB)))
    )
    return {row["parent_id"]: {"total": row["total"], "missing": row["missing"]} for row in counts}
