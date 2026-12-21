import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Self
from zoneinfo import ZoneInfo

from django.db import models
from django.db.models import Q
from django.db.models.enums import Choices

from election.utils import visibility_cutoff
from mainsite.models import BaseModel, RegionCategory
from mainsite.utils.eml_type import EmlType
from mainsite.utils.utils import name_to_slug
from pv_ocr.utils.toc_schema import TableOfContentsField
from region.models import Region, hsb_kieskringen

# Subdirectories within an election's folder in object storage, so no single folder grows huge.
# Older documents may still sit directly in the election folder; their storage_key says where.
EML_DIRECTORY = "emls"
CSV_DIRECTORY = "csvs"
PV_DIRECTORY = "pvs"
PV_THUMBNAIL_DIRECTORY = "pv_thumbnails"


@dataclass
class ElectionCategoryConfig:
    csb: RegionCategory
    # All counts belong to the one contest, whatever contest identifier the 510 files name (EP: the kieskring number).
    single_contest: bool = False
    # Known by category, so also before any region is imported.
    has_hsb: bool = False


class ElectionCategory(Choices):
    def __new__(cls, value: str, config: ElectionCategoryConfig):
        obj = object.__new__(cls)
        obj._value_ = value
        obj._config_ = config
        return obj

    @property
    def config(self):
        return self._config_

    TK = "TK", ElectionCategoryConfig(csb=RegionCategory.STAAT, has_hsb=True), "Tweede Kamerverkiezing"
    PS = "PS", ElectionCategoryConfig(csb=RegionCategory.PROVINCIE), "Provinciale Statenverkiezing"
    WS = "WS", ElectionCategoryConfig(csb=RegionCategory.WATERSCHAP), "Waterschapsverkiezing"
    GR = "GR", ElectionCategoryConfig(csb=RegionCategory.GEMEENTE), "Gemeenteraadsverkiezing"
    EP = (
        "EP",
        ElectionCategoryConfig(csb=RegionCategory.STAAT, single_contest=True, has_hsb=True),
        "Europees Parlementsverkiezing",
    )


class ElectionConfigManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(date__gte=visibility_cutoff())


class ElectionConfig(BaseModel):
    objects = ElectionConfigManager()
    with_expired = models.Manager[Self]()

    identifier = models.CharField(max_length=64, unique=True)
    category = models.CharField(max_length=2, choices=ElectionCategory.choices)
    label = models.CharField(max_length=255, default="")
    slug = models.SlugField(unique=True, db_index=True)
    date = models.DateTimeField()
    issue_report_opens_at = models.DateTimeField(
        default=datetime(2026, 12, 8, 9, 0, tzinfo=ZoneInfo("Europe/Amsterdam")),
    )
    issue_report_deadline = models.DateTimeField(
        default=datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Europe/Amsterdam")),
    )
    report_error_url = models.URLField(max_length=500, blank=True, default="")
    counting_info_url = models.URLField(max_length=500, blank=True, default="")
    voting_url = models.URLField(max_length=500, blank=True, default="")
    gh_counting_results_branch = models.CharField(max_length=255, null=True)
    gh_exchange_branch = models.CharField(max_length=255, null=True)
    source_hash = models.CharField(max_length=64, null=True, blank=True)

    @property
    def csb_type(self):
        return ElectionCategory(self.category).config.csb

    @property
    def has_hsb(self) -> bool:
        if ElectionCategory(self.category).config.has_hsb:
            return True
        return hsb_kieskringen(Region.objects.filter(election__election_config=self)).exists()

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = name_to_slug(self.identifier)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.identifier


class Election(BaseModel):
    name = models.CharField(max_length=255)
    subcategory = models.CharField(max_length=8)
    date = models.DateField()
    slug = models.CharField(max_length=64, unique=True, db_index=True)
    election_config = models.ForeignKey(
        "election.ElectionConfig",
        on_delete=models.CASCADE,
        related_name="elections",
    )

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = name_to_slug(self.name)[:49]
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"<Election {self.name} ({self.pk})>"


class TimelineEvent(models.TextChoices):
    VOTING_DAY = "voting_day", "Voting day"
    SB_VOTE_COUNT = "sb_vote_count", "SB Vote count"
    CANDIDATE_VOTE_COUNT = "candidate_vote_count", "Candidate Vote count"
    MUNICIPALITY_VOTE_COUNT = "municipality_vote_count", "Municipality Vote count"
    ELECTORAL_DISTRICT_VOTE_COUNT = "electoral_district_vote_count", "Electoral district Vote count"
    CSB_CHECK = "csb_check", "CSB Check"
    CSB_RESULT_PUBLISH = "csb_result_publish", "CSB Result publish"

    @classmethod
    def required(cls) -> set[str]:
        return {
            cls.VOTING_DAY,
            cls.SB_VOTE_COUNT,
            cls.MUNICIPALITY_VOTE_COUNT,
            cls.CSB_CHECK,
            cls.CSB_RESULT_PUBLISH,
        }


class TimelineDateQualifier(models.TextChoices):
    ALL_DAY = "all_day", "All day"
    FROM = "from", "From"
    UNTIL = "until", "Until"
    EXPECTED = "expected", "Expected"


class TimelineDate(BaseModel):
    election_config = models.ForeignKey(
        "election.ElectionConfig",
        on_delete=models.CASCADE,
        related_name="timeline_dates",
    )
    event = models.CharField(max_length=128, choices=TimelineEvent.choices)
    date = models.DateTimeField()
    qualifier = models.CharField(
        max_length=8,
        choices=TimelineDateQualifier.choices,
        default=TimelineDateQualifier.ALL_DAY,
    )


class TimelineVariant(models.TextChoices):
    CSO = "CSO", "Centrale Stemopname"
    DSO = "DSO", "Decentrale Stemopname"
    DEFAULT = "DEFAULT", "Default"


class Contest(BaseModel):
    identifier = models.CharField(max_length=255, blank=True)
    election = models.ForeignKey(
        "election.Election",
        on_delete=models.CASCADE,
        related_name="contests",
    )
    name = models.CharField(max_length=255, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["election", "identifier"],
                name="unique_contest_identifier_per_election",
            )
        ]


class EMLTypeMixin(models.Model):
    class Meta:
        abstract = True

    eml_type = models.CharField(max_length=32, choices=EmlType.choices, null=True)


class VoteCount(EMLTypeMixin, BaseModel):
    contest = models.ForeignKey(
        "election.Contest",
        on_delete=models.CASCADE,
        related_name="vote_counts",
    )
    region = models.ForeignKey(
        "region.Region",
        on_delete=models.CASCADE,
        related_name="vote_counts",
    )
    party = models.ForeignKey(
        "party.Party",
        on_delete=models.CASCADE,
        related_name="vote_counts",
    )
    candidate = models.ForeignKey(
        "party.Candidate",
        on_delete=models.CASCADE,
        related_name="vote_counts",
        null=True,
        blank=True,
    )
    valid_votes = models.PositiveIntegerField()

    RESULT_LEVEL_PARTY = "PARTY"
    RESULT_LEVEL_CANDIDATE = "CANDIDATE"
    RESULT_LEVEL_CHOICES = [
        (RESULT_LEVEL_PARTY, "Party"),
        (RESULT_LEVEL_CANDIDATE, "Candidate"),
    ]
    result_level = models.CharField(
        max_length=32,
        choices=RESULT_LEVEL_CHOICES,
        default=RESULT_LEVEL_CANDIDATE,
    )

    class Meta:
        indexes = [models.Index(fields=["region", "eml_type"], name="votecount_region_eml_type")]


class CurrentQuerySet(models.QuerySet):
    def archive(self):
        return self.update(is_current=False)


class CurrentManager(models.Manager.from_queryset(CurrentQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(is_current=True)


# Spelled as raw values because a model's Meta cannot reach its own class attributes.
_CORRECTION_FILE_TYPES = ("PDF_NA14-1", "PDF_NA14-2", "PDF_NA14-2-B1", "PDF_P1F-1")


class ElectionDocument(BaseModel):
    """
    Archivable ElectionDoc
    """

    class FileType(models.TextChoices):
        """
        Source files listed in FILE_TYPE_MAPPINGS, including the scanned proces-verbaal forms.

        Keep in sync with api/types.ts
        """

        EML_110A = "EML110a", "Verkiezingsdefinitie"
        EML_230B = "EML230b", "Kandidatenlijst"
        EML_510B = "EML510b", "Telling GSB"
        EML_510C = "EML510c", "Totaaltelling HSB"
        EML_510D = "EML510d", "Totaaltelling CSB"
        EML_520 = "EML520", "Resultaat"
        CSV_OSV43 = "CSV_OSV4-3", "OSV4-3 telling CSV"
        PDF_N10_1 = "PDF_N10-1", "Proces-verbaal stembureau"
        PDF_N10_2 = "PDF_N10-2", "Proces-verbaal stembureau in een gemeente die CSB is"
        PDF_NA14_1 = "PDF_NA14-1", "Corrigendum proces-verbaal stembureau"
        PDF_NA31_1 = "PDF_NA31-1", "Proces-verbaal gemeentelijk stembureau (DSO)"
        PDF_NA31_2 = "PDF_NA31-2", "Proces-verbaal gemeentelijk stembureau (CSO)"
        PDF_NA31_2_B1 = "PDF_NA31-2-B1", "Bijlage 1 van Proces-verbaal gemeentelijk stembureau (CSO)"
        PDF_NA31_2_B2 = "PDF_NA31-2-B2", "Bijlage 2 van Proces-verbaal gemeentelijk stembureau (CSO)"
        PDF_NA14_2 = "PDF_NA14-2", "Corrigendum proces-verbaal gemeentelijk stembureau"
        PDF_NA14_2_B1 = "PDF_NA14-2-B1", "Bijlage 1 van corrigendum proces-verbaal gemeentelijk stembureau"
        PDF_O7 = "PDF_O7", "Proces-verbaal hoofdstembureau"
        PDF_P1F_1 = "PDF_P1F-1", "Corrigendum proces-verbaal hoofdstembureau"
        PDF_P22_1 = "PDF_P22-1", "Proces-verbaal centraal stembureau met meerdere kieskringen"
        PDF_P22_2 = "PDF_P22-2", "Proces-verbaal centraal stembureau met één kieskring"
        PDF_SB_ZIP = "PDF_SB-ZIP", "Proces-verbalen van stembureaus in zip bestand"

        @classmethod
        def from_form_code(cls, form_code: str) -> Self | None:
            """Map a form code (N10-1) to its PDF_ file type."""
            form_code = form_code.upper()
            return next(
                (
                    file_type
                    for file_type in cls
                    if file_type.startswith("PDF_") and file_type.removeprefix("PDF_") == form_code
                ),
                None,
            )

    # Scanned forms. Kept out of the source-file list on a region.
    CERTIFIED_FILE_TYPES = frozenset(
        {
            FileType.PDF_N10_1,
            FileType.PDF_N10_2,
            FileType.PDF_NA14_1,
            FileType.PDF_NA31_1,
            FileType.PDF_NA31_2,
            FileType.PDF_NA31_2_B1,
            FileType.PDF_NA31_2_B2,
            FileType.PDF_NA14_2,
            FileType.PDF_NA14_2_B1,
            FileType.PDF_O7,
            FileType.PDF_P1F_1,
            FileType.PDF_P22_1,
            FileType.PDF_P22_2,
        }
    )

    # The results box shows a correction ahead of the proces-verbaal it corrects. A region can
    # have several of them at once: each corrects the one before it, so none replaces the other.
    CORRECTION_FILE_TYPES = frozenset(_CORRECTION_FILE_TYPES)

    storage_key = models.CharField(max_length=512, unique=True)
    size = models.PositiveIntegerField()

    region = models.ForeignKey(
        "region.Region",
        on_delete=models.CASCADE,
        related_name="documents",
        null=True,
        blank=True,
    )

    content_type = models.CharField(max_length=128, default="application/xml")

    file_type = models.CharField(
        max_length=32,
        choices=FileType.choices,
        default=FileType.EML_510B,
        help_text="Type of the election document",
    )
    is_current = models.BooleanField(default=True, db_index=True)
    metadata = models.JSONField(default=dict)
    # What each page of a PV holds; null until determined.
    toc = TableOfContentsField(null=True, blank=True)
    # The EML's <kr:CreationDateTime>; empty for other file types.
    eml_created_at = models.DateTimeField(null=True, blank=True)

    objects = CurrentManager()
    all_objects = models.Manager()

    @property
    def correction_number(self) -> int:
        """Position of this correction among those on the same form, counted from one."""
        if self.file_type not in self.CORRECTION_FILE_TYPES or not self.created_at:
            return 1
        earlier = ElectionDocument.all_objects.filter(region=self.region, file_type=self.file_type).filter(
            Q(created_at__lt=self.created_at) | Q(created_at=self.created_at, pk__lt=self.pk)
        )
        return earlier.count() + 1

    @property
    def preview_storage_key(self) -> str:
        """Where the PNG preview of a PV is stored: in the thumbnail folder next to the PV folder, or, for PVs
        stored before those folders existed, beside the PV itself."""
        path = Path(self.storage_key).with_suffix(".png")
        if path.parent.name == PV_DIRECTORY:
            path = path.parent.with_name(PV_THUMBNAIL_DIRECTORY) / path.name
        return path.as_posix()

    @property
    def download_filename(self) -> str:
        """Storage keys carry the raw EML region id (0638::SB001); browsers get a readable name."""
        if self.region is None or self.file_type not in {*self.CERTIFIED_FILE_TYPES, self.FileType.PDF_SB_ZIP}:
            return Path(self.storage_key).name
        parts = [self.region.election.election_config.identifier]
        # The zip is keyed by region pk, so it is named after the gemeente.
        if self.file_type == self.FileType.PDF_SB_ZIP:
            parts += [self.region.region_name, "processen-verbaal stembureaus"]
            return re.sub(r"[^\w .-]", "-", " ".join(filter(None, parts))) + ".zip"
        if self.region.region_category == RegionCategory.STEMBUREAU and self.region.parent:
            parts += [self.region.parent.region_name, (self.region.region_number or "").split("::")[-1]]
        parts += [self.region.region_name, str(self.file_type).removeprefix("PDF_")]
        # Corrections on one form share every part above, so the later ones are numbered.
        number = self.correction_number
        if number > 1:
            parts.append(str(number))
        return re.sub(r"[^\w .-]", "-", " ".join(filter(None, parts))) + ".pdf"

    class Meta:
        base_manager_name = "all_objects"
        constraints = [
            models.UniqueConstraint(
                fields=["region", "file_type"],
                condition=Q(is_current=True) & ~Q(file_type__in=_CORRECTION_FILE_TYPES),
                name="unique_current_document_per_region_and_file_type",
            )
        ]


class VoterTurnoutCount(EMLTypeMixin, BaseModel):
    contest = models.ForeignKey(
        "election.Contest",
        on_delete=models.CASCADE,
        related_name="voter_turnout_counts",
    )
    region = models.ForeignKey(
        "region.Region",
        on_delete=models.CASCADE,
        related_name="voter_turnout_counts",
    )

    CATEGORY_REJECTED = "REJECTED"
    CATEGORY_UNCOUNTED = "UNCOUNTED"
    CATEGORY_TOTALS = "TOTALS"
    CATEGORY_CHOICES = [
        (CATEGORY_REJECTED, "Rejected votes"),
        (CATEGORY_UNCOUNTED, "Uncounted votes"),
        (CATEGORY_TOTALS, "Total votes"),
    ]
    category = models.CharField(max_length=16, choices=CATEGORY_CHOICES)
    reason_code = models.CharField(max_length=64)
    votes = models.PositiveIntegerField()

    class Meta:
        indexes = [models.Index(fields=["region", "eml_type"], name="turnoutcount_region_eml_type")]
