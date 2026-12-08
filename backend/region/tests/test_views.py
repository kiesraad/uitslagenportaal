import datetime

import pytest
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from election.models import ElectionCategory, ElectionDocument, VoteCount, VoterTurnoutCount
from election.tests.factories import (
    CertifiedElectionDocumentFactory,
    ContestFactory,
    ElectionDocumentFactory,
    ElectionFactory,
)
from election.utils import VISIBILITY_MONTHS
from mainsite.models import RegionCategory
from mainsite.utils.eml_type import EmlType
from party.tests.factories import CandidateFactory, PartyFactory
from pv_ocr.utils.toc_schema import PageContent, TableOfContents, TocEntry
from region.tests.factories import RegionFactory
from region.views import RegionDetailView, RegionListView

factory = APIRequestFactory()


def list_regions(election, params):
    slug = election.election_config.slug
    request = factory.get(f"/api/{slug}/regions/", params)
    return RegionListView.as_view()(request, election_config=slug)


def get_region(election, region_slug, params):
    slug = election.election_config.slug
    request = factory.get(f"/api/{slug}/regions/{region_slug}", params)
    return RegionDetailView.as_view()(request, election_config=slug, region=region_slug)


@pytest.mark.django_db
def test_region_list_requires_a_filter():
    response = list_regions(ElectionFactory(), {})

    assert response.status_code == 400


@pytest.mark.django_db
def test_region_list_rejects_unknown_region_category():
    response = list_regions(ElectionFactory(), {"region_category": "NOT_A_CATEGORY"})

    assert response.status_code == 400


@pytest.mark.django_db
def test_region_list_filters_by_election_config_and_region_category():
    election = ElectionFactory()
    RegionFactory(election=election, region_category=RegionCategory.GEMEENTE, region_name="Bravo")
    RegionFactory(election=election, region_category=RegionCategory.GEMEENTE, region_name="Alpha")
    RegionFactory(election=election, region_category=RegionCategory.WATERSCHAP)

    response = list_regions(election, {"region_category": RegionCategory.GEMEENTE})

    assert response.status_code == 200
    names = [region["region_name"] for region in response.data]
    assert names == ["Alpha", "Bravo"]


@pytest.mark.django_db
def test_region_list_filters_gemeentes_by_csb():
    election = ElectionFactory()
    waterschap_a = RegionFactory(
        election=election,
        region_category=RegionCategory.WATERSCHAP,
        region_name="Aa en Maas",
        slug="20-aa-en-maas",
    )
    waterschap_b = RegionFactory(
        election=election,
        region_category=RegionCategory.WATERSCHAP,
        region_name="Brabantse Delta",
        slug="25-brabantse-delta",
    )
    kieskring_a = RegionFactory(
        election=election,
        parent=waterschap_a,
        csb=waterschap_a,
        region_category=RegionCategory.KIESKRING,
        region_name="Kieskring A",
    )
    kieskring_b = RegionFactory(
        election=election,
        parent=waterschap_b,
        csb=waterschap_b,
        region_category=RegionCategory.KIESKRING,
        region_name="Kieskring B",
    )
    RegionFactory(
        election=election,
        parent=kieskring_a,
        csb=waterschap_a,
        region_category=RegionCategory.GEMEENTE,
        region_name="Asten",
    )
    RegionFactory(
        election=election,
        parent=kieskring_a,
        csb=waterschap_a,
        region_category=RegionCategory.GEMEENTE,
        region_name="Someren",
    )
    RegionFactory(
        election=election,
        parent=kieskring_b,
        csb=waterschap_b,
        region_category=RegionCategory.GEMEENTE,
        region_name="Breda",
    )

    response = list_regions(election, {"region_category": RegionCategory.GEMEENTE, "csb": waterschap_a.slug})

    assert response.status_code == 200
    names = [region["region_name"] for region in response.data]
    assert names == ["Asten", "Someren"]


@pytest.mark.django_db
def test_region_list_of_kieskringen_has_only_those_with_their_own_hsb():
    """Drenthe's sole kieskring is counted by its CSB; Zuid-Holland's kieskringen are listed before any results."""
    election = ElectionFactory()
    drenthe = RegionFactory(election=election, region_category=RegionCategory.PROVINCIE, region_name="Drenthe")
    zuid_holland = RegionFactory(
        election=election, region_category=RegionCategory.PROVINCIE, region_name="Zuid-Holland"
    )
    for csb, name in [(drenthe, "Assen"), (zuid_holland, "Leiden"), (zuid_holland, "Rotterdam")]:
        RegionFactory(
            election=election, parent=csb, csb=csb, region_category=RegionCategory.KIESKRING, region_name=name
        )

    response = list_regions(election, {"region_category": RegionCategory.KIESKRING})

    assert response.status_code == 200
    assert [region["region_name"] for region in response.data] == ["Leiden", "Rotterdam"]


@pytest.mark.django_db
def test_region_detail_requires_reporting_level():
    response = get_region(ElectionFactory(), "anywhere", {})

    assert response.status_code == 400
    assert "level" in response.data


@pytest.mark.django_db
def test_region_detail_returns_404_for_nonexistent_region():
    response = get_region(ElectionFactory(), "does-not-exist", {"level": "gsb"})

    assert response.status_code == 404
    assert response.data["detail"] == "Region not found for this election."


@pytest.mark.django_db
def test_region_detail_has_no_certified_document_preview_without_a_document():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)

    data = region_detail(region, "gsb")

    assert data["certified_documents"] == []


@pytest.mark.django_db
def test_region_detail_links_the_certified_document_when_one_is_imported():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    document = CertifiedElectionDocumentFactory(region=region, storage_key="TK2025/pv.pdf")
    ElectionDocumentFactory(
        region=region,
        storage_key="TK2025/telling.xml",
        file_type=ElectionDocument.FileType.EML_510B,
    )
    default_storage.save("TK2025/pv.pdf", ContentFile(b"%PDF"))
    default_storage.save("TK2025/pv.png", ContentFile(b"\x89PNG"))

    data = region_detail(region, "gsb")

    by_type = {item["file_type"]: item for item in data["documents"]}
    assert set(by_type) == {ElectionDocument.FileType.EML_510B, ElectionDocument.FileType.PDF_NA31_2}
    assert by_type[ElectionDocument.FileType.PDF_NA31_2]["url"] == f"/api/documents/{document.pk}/download/"
    assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{document.pk}/"
    assert data["certified_documents"][0]["preview_url"] == f"/api/certified-documents/{document.pk}/preview/"
    assert data["certified_documents"][0]["toc"] is None


@pytest.mark.django_db
def test_region_detail_has_the_table_of_contents_of_the_certified_document():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    CertifiedElectionDocumentFactory(
        region=region,
        toc=TableOfContents([TocEntry(1, PageContent.COVER), TocEntry(3, PageContent.ADMITTED_VOTERS)]),
    )

    data = region_detail(region, "gsb")

    assert data["certified_documents"][0]["toc"] == [
        {"page": 1, "content": "cover"},
        {"page": 3, "content": "admitted-voters"},
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("category", "level", "original_type", "correction_type"),
    [
        (
            RegionCategory.STEMBUREAU,
            "sb",
            ElectionDocument.FileType.PDF_N10_1,
            ElectionDocument.FileType.PDF_NA14_1,
        ),
        (
            RegionCategory.GEMEENTE,
            "gsb",
            ElectionDocument.FileType.PDF_NA31_2,
            ElectionDocument.FileType.PDF_NA14_2,
        ),
        (
            RegionCategory.KIESKRING,
            "hsb",
            ElectionDocument.FileType.PDF_O7,
            ElectionDocument.FileType.PDF_P1F_1,
        ),
    ],
)
def test_region_detail_lists_each_proces_verbaal_and_previews_the_correction(
    category, level, original_type, correction_type
):
    region = RegionFactory(region_category=category)
    # The original is newer than the correction.
    correction = CertifiedElectionDocumentFactory(
        region=region,
        storage_key=f"TK2025/{correction_type}.pdf",
        file_type=correction_type,
    )
    original = CertifiedElectionDocumentFactory(
        region=region,
        storage_key=f"TK2025/{original_type}.pdf",
        file_type=original_type,
    )
    for file_type in (correction_type, original_type):
        default_storage.save(f"TK2025/{file_type}.pdf", ContentFile(b"%PDF"))
        default_storage.save(f"TK2025/{file_type}.png", ContentFile(b"\x89PNG"))

    data = region_detail(region, level)

    assert {item["file_type"] for item in data["documents"]} == {original_type, correction_type}
    assert {item["url"] for item in data["documents"]} == {
        f"/api/documents/{original.pk}/download/",
        f"/api/documents/{correction.pk}/download/",
    }
    assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{correction.pk}/"
    assert data["certified_documents"][0]["preview_url"] == f"/api/certified-documents/{correction.pk}/preview/"


@pytest.mark.django_db
def test_stembureau_detail_lists_the_correction_bijlage_of_that_stembureau():
    station = RegionFactory(region_category=RegionCategory.STEMBUREAU)
    bijlage = CertifiedElectionDocumentFactory(
        region=station, storage_key="TK2025/na14-2-b1.pdf", file_type=ElectionDocument.FileType.PDF_NA14_2_B1
    )

    data = region_detail(station, "sb")

    assert [item["url"] for item in data["documents"]] == [f"/api/documents/{bijlage.pk}/download/"]


@pytest.mark.django_db
def test_region_detail_lists_every_correction_and_previews_the_last_one():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    CertifiedElectionDocumentFactory(
        region=region,
        storage_key="TK2025/pv.pdf",
        file_type=ElectionDocument.FileType.PDF_NA31_2,
    )
    first = CertifiedElectionDocumentFactory(
        region=region,
        storage_key="TK2025/correction.pdf",
        file_type=ElectionDocument.FileType.PDF_NA14_2,
    )
    last = CertifiedElectionDocumentFactory(
        region=region,
        storage_key="TK2025/correction-again.pdf",
        file_type=ElectionDocument.FileType.PDF_NA14_2,
    )
    for key in ("TK2025/pv", "TK2025/correction", "TK2025/correction-again"):
        default_storage.save(f"{key}.pdf", ContentFile(b"%PDF"))
        default_storage.save(f"{key}.png", ContentFile(b"\x89PNG"))

    data = region_detail(region, "gsb")

    corrections = [item for item in data["documents"] if item["file_type"] == ElectionDocument.FileType.PDF_NA14_2]
    assert [item["url"] for item in corrections] == [
        f"/api/documents/{first.pk}/download/",
        f"/api/documents/{last.pk}/download/",
    ]
    assert [item["correction_number"] for item in corrections] == [1, 2]
    assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{last.pk}/"
    assert data["certified_documents"][0]["preview_url"] == f"/api/certified-documents/{last.pk}/preview/"


@pytest.mark.django_db
def test_region_detail_correction_date_is_the_latest_corrected_510b():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    ElectionDocumentFactory(
        region=region, storage_key="TK2025/telling.xml", file_type=ElectionDocument.FileType.EML_510B, is_current=False
    )
    CertifiedElectionDocumentFactory(
        region=region, storage_key="TK2025/correction.pdf", file_type=ElectionDocument.FileType.PDF_NA14_2
    )

    assert region_detail(region, "gsb")["correction_date"] is None

    corrected = ElectionDocumentFactory(
        region=region, storage_key="TK2025/telling-2.xml", file_type=ElectionDocument.FileType.EML_510B
    )
    cache.clear()

    assert region_detail(region, "gsb")["correction_date"] == corrected.created_at


@pytest.mark.django_db
def test_region_detail_dates_come_from_the_emls():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    original_created_at = timezone.make_aware(datetime.datetime(2026, 3, 19, 14, 30))
    corrected_created_at = timezone.make_aware(datetime.datetime(2026, 3, 24, 10, 0))
    ElectionDocumentFactory(
        region=region,
        storage_key="TK2025/telling.xml",
        file_type=ElectionDocument.FileType.EML_510B,
        eml_created_at=original_created_at,
        is_current=False,
    )
    ElectionDocumentFactory(
        region=region,
        storage_key="TK2025/telling-2.xml",
        file_type=ElectionDocument.FileType.EML_510B,
        eml_created_at=corrected_created_at,
    )

    data = region_detail(region, "gsb")
    assert data["eml_dates"]["municipality_vote_count"] == original_created_at
    assert data["correction_date"] == corrected_created_at


@pytest.mark.django_db
def test_region_detail_correction_date_of_a_kieskring_is_the_latest_corrected_510c():
    region = RegionFactory(region_category=RegionCategory.KIESKRING)
    ElectionDocumentFactory(
        region=region, storage_key="TK2025/telling.xml", file_type=ElectionDocument.FileType.EML_510C, is_current=False
    )
    corrected = ElectionDocumentFactory(
        region=region, storage_key="TK2025/telling-2.xml", file_type=ElectionDocument.FileType.EML_510C
    )

    assert region_detail(region, "hsb")["correction_date"] == corrected.created_at


@pytest.mark.django_db
def test_region_detail_previews_the_newer_proces_verbaal_when_there_is_no_correction():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    CertifiedElectionDocumentFactory(
        region=region,
        storage_key="TK2025/older.pdf",
        file_type=ElectionDocument.FileType.PDF_NA31_1,
    )
    newer = CertifiedElectionDocumentFactory(
        region=region,
        storage_key="TK2025/newer.pdf",
        file_type=ElectionDocument.FileType.PDF_NA31_2,
    )
    for key in ("TK2025/older", "TK2025/newer"):
        default_storage.save(f"{key}.pdf", ContentFile(b"%PDF"))
        default_storage.save(f"{key}.png", ContentFile(b"\x89PNG"))

    data = region_detail(region, "gsb")

    assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{newer.pk}/"
    assert data["certified_documents"][0]["preview_url"] == f"/api/certified-documents/{newer.pk}/preview/"


def add_counts(region, file_type, versions):
    """Import `versions` count EMLs on the region; all but the first are corrections."""
    for version in range(versions):
        ElectionDocumentFactory(region=region, file_type=file_type, is_current=version == versions - 1)


@pytest.mark.django_db
def test_region_detail_lists_every_pv_best_first_and_numbers_the_corrections():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    documents = [
        CertifiedElectionDocumentFactory(region=region, storage_key=f"TK2025/{key}.pdf", file_type=file_type)
        for key, file_type in (
            ("original", ElectionDocument.FileType.PDF_NA31_2),
            ("first", ElectionDocument.FileType.PDF_NA14_2),
            ("second", ElectionDocument.FileType.PDF_NA14_2),
        )
    ]
    for key in ("original", "first", "second"):
        default_storage.save(f"TK2025/{key}.pdf", ContentFile(b"%PDF"))
    original, first, second = documents

    listed = region_detail(region, "gsb")["certified_documents"]

    assert [(document["url"], document["file_type"], document["correction_number"]) for document in listed] == [
        (f"/api/certified-documents/{second.pk}/", ElectionDocument.FileType.PDF_NA14_2, 2),
        (f"/api/certified-documents/{first.pk}/", ElectionDocument.FileType.PDF_NA14_2, 1),
        (f"/api/certified-documents/{original.pk}/", ElectionDocument.FileType.PDF_NA31_2, None),
    ]


@pytest.mark.django_db
def test_region_detail_numbers_corrections_across_forms():
    station = RegionFactory(region_category=RegionCategory.STEMBUREAU)
    CertifiedElectionDocumentFactory(region=station, file_type=ElectionDocument.FileType.PDF_N10_1)
    CertifiedElectionDocumentFactory(region=station, file_type=ElectionDocument.FileType.PDF_NA14_1)
    CertifiedElectionDocumentFactory(region=station, file_type=ElectionDocument.FileType.PDF_NA14_2_B1)

    documents = region_detail(station, "sb")["certified_documents"]

    assert {document["file_type"]: document["correction_number"] for document in documents} == {
        ElectionDocument.FileType.PDF_NA14_2_B1: 2,
        ElectionDocument.FileType.PDF_NA14_1: 1,
        ElectionDocument.FileType.PDF_N10_1: None,
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("category", "level", "eml_type", "original_type", "correction_type"),
    [
        (
            RegionCategory.GEMEENTE,
            "gsb",
            ElectionDocument.FileType.EML_510B,
            ElectionDocument.FileType.PDF_NA31_2,
            ElectionDocument.FileType.PDF_NA14_2,
        ),
        (
            RegionCategory.KIESKRING,
            "hsb",
            ElectionDocument.FileType.EML_510C,
            ElectionDocument.FileType.PDF_O7,
            ElectionDocument.FileType.PDF_P1F_1,
        ),
    ],
)
@pytest.mark.parametrize(
    ("eml_versions", "pv_corrections", "may_differ"),
    [(1, 0, False), (2, 0, True), (1, 1, True), (2, 1, True), (3, 1, True)],
)
def test_region_detail_warns_the_pv_may_differ_once_either_side_is_corrected(
    category, level, eml_type, original_type, correction_type, eml_versions, pv_corrections, may_differ
):
    region = RegionFactory(region_category=category)
    add_counts(region, eml_type, eml_versions)
    CertifiedElectionDocumentFactory(region=region, file_type=original_type)
    for _ in range(pv_corrections):
        CertifiedElectionDocumentFactory(region=region, file_type=correction_type)

    data = region_detail(region, level)

    assert len(data["certified_documents"]) == 1 + pv_corrections
    assert data["pv_may_differ"] == may_differ


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("eml_versions", "correction_type", "may_differ"),
    [
        (1, None, False),
        (2, None, True),
        (1, ElectionDocument.FileType.PDF_NA14_1, True),
        (1, ElectionDocument.FileType.PDF_NA14_2_B1, True),
        (2, ElectionDocument.FileType.PDF_NA14_1, True),
    ],
)
def test_stembureau_detail_warns_the_pv_may_differ_once_either_side_is_corrected(
    eml_versions, correction_type, may_differ
):
    gemeente = RegionFactory(region_category=RegionCategory.GEMEENTE)
    station = RegionFactory(election=gemeente.election, parent=gemeente, region_category=RegionCategory.STEMBUREAU)
    add_counts(gemeente, ElectionDocument.FileType.EML_510B, eml_versions)
    CertifiedElectionDocumentFactory(region=station, file_type=ElectionDocument.FileType.PDF_N10_1)
    if correction_type:
        CertifiedElectionDocumentFactory(region=station, file_type=correction_type)

    assert region_detail(station, "sb")["pv_may_differ"] == may_differ


@pytest.mark.django_db
def test_region_detail_does_not_warn_without_a_pv():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    add_counts(region, ElectionDocument.FileType.EML_510B, 2)

    data = region_detail(region, "gsb")

    assert data["certified_documents"] == []
    assert data["pv_may_differ"] is False


@pytest.mark.django_db
def test_region_detail_has_no_preview_when_the_png_is_missing():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    document = CertifiedElectionDocumentFactory(region=region, storage_key="TK2025/missing.pdf")
    default_storage.save("TK2025/missing.pdf", ContentFile(b"%PDF"))

    data = region_detail(region, "gsb")

    assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{document.pk}/"
    assert data["certified_documents"][0]["preview_url"] is None


@pytest.mark.django_db
def test_csb_region_detail_returns_404_for_unknown_election_config():
    request = factory.get("/api/unknown/regions/anywhere", {"level": "csb"})

    response = RegionDetailView.as_view()(request, election_config="unknown", region="anywhere")

    assert response.status_code == 404


def region_detail(region, level):
    response = get_region(region.election, region.slug, {"level": level})
    assert response.status_code == 200
    return response.data


@pytest.mark.django_db
def test_gsb_returns_510b_and_csb_returns_510d_for_the_same_region():
    # A gemeente is only the CSB in a gemeenteraadsverkiezing.
    contest = ContestFactory(election__election_config__category=ElectionCategory.GR.value)
    party = PartyFactory(election=contest.election)
    region = RegionFactory(election=contest.election, region_category=RegionCategory.GEMEENTE)
    VoteCount.objects.create(
        contest=contest,
        region=region,
        party=party,
        valid_votes=100,
        result_level=VoteCount.RESULT_LEVEL_PARTY,
        eml_type=EmlType.EML_510b,
    )
    VoteCount.objects.create(
        contest=contest,
        region=region,
        party=party,
        valid_votes=200,
        result_level=VoteCount.RESULT_LEVEL_PARTY,
        eml_type=EmlType.EML_510d,
    )

    gsb = region_detail(region, "gsb")
    csb = region_detail(region, "csb")

    assert len(gsb["vote_counts"]) == 1
    assert gsb["vote_counts"][0]["eml_type"] == EmlType.EML_510b
    assert gsb["vote_counts"][0]["valid_votes"] == 100
    assert len(csb["vote_counts"]) == 1
    assert csb["vote_counts"][0]["eml_type"] == EmlType.EML_510d
    assert csb["vote_counts"][0]["valid_votes"] == 200


@pytest.mark.django_db
def test_csb_includes_the_520_document_and_gsb_does_not():
    region = RegionFactory(
        election__election_config__category=ElectionCategory.GR.value,
        region_category=RegionCategory.GEMEENTE,
    )
    ElectionDocumentFactory(region=region, file_type=ElectionDocument.FileType.EML_520)
    ElectionDocumentFactory(region=region, file_type=ElectionDocument.FileType.EML_510D)
    ElectionDocumentFactory(region=region, file_type=ElectionDocument.FileType.EML_510B)

    assert {item["file_type"] for item in region_detail(region, "csb")["documents"]} == {
        ElectionDocument.FileType.EML_520,
        ElectionDocument.FileType.EML_510D,
    }
    assert {item["file_type"] for item in region_detail(region, "gsb")["documents"]} == {
        ElectionDocument.FileType.EML_510B,
    }


@pytest.mark.django_db
def test_region_detail_documents_include_the_eml_creation_date():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)
    eml_created_at = timezone.make_aware(datetime.datetime(2026, 3, 19, 14, 30))
    ElectionDocumentFactory(region=region, file_type=ElectionDocument.FileType.EML_510B, eml_created_at=eml_created_at)

    [document] = region_detail(region, "gsb")["documents"]
    assert datetime.datetime.fromisoformat(document["eml_created_at"]) == eml_created_at


@pytest.mark.django_db
def test_gsb_and_csb_each_list_and_preview_their_own_proces_verbaal_for_the_same_region():
    region = RegionFactory(
        election__election_config__category=ElectionCategory.GR.value,
        region_category=RegionCategory.GEMEENTE,
    )
    documents = {
        file_type: CertifiedElectionDocumentFactory(
            region=region, storage_key=f"GR2026/{file_type}.pdf", file_type=file_type
        )
        for file_type in (
            ElectionDocument.FileType.PDF_NA31_1,
            ElectionDocument.FileType.PDF_NA14_2,
            ElectionDocument.FileType.PDF_P22_2,
        )
    }
    for file_type in documents:
        default_storage.save(f"GR2026/{file_type}.pdf", ContentFile(b"%PDF"))

    gsb = region_detail(region, "gsb")
    csb = region_detail(region, "csb")

    assert {item["file_type"] for item in gsb["documents"]} == {
        ElectionDocument.FileType.PDF_NA31_1,
        ElectionDocument.FileType.PDF_NA14_2,
    }
    gsb_preview = documents[ElectionDocument.FileType.PDF_NA14_2]
    assert gsb["certified_documents"][0]["url"] == f"/api/certified-documents/{gsb_preview.pk}/"
    assert {item["file_type"] for item in csb["documents"]} == {ElectionDocument.FileType.PDF_P22_2}
    csb_preview = documents[ElectionDocument.FileType.PDF_P22_2]
    assert csb["certified_documents"][0]["url"] == f"/api/certified-documents/{csb_preview.pk}/"


@pytest.mark.django_db
def test_gsb_is_empty_without_a_510b_telling():
    contest = ContestFactory()
    party = PartyFactory(election=contest.election)
    region = RegionFactory(election=contest.election, region_category=RegionCategory.GEMEENTE)
    VoteCount.objects.create(
        contest=contest,
        region=region,
        party=party,
        valid_votes=100,
        result_level=VoteCount.RESULT_LEVEL_PARTY,
        eml_type=EmlType.EML_510d,
    )
    VoterTurnoutCount.objects.create(
        contest=contest,
        region=region,
        category=VoterTurnoutCount.CATEGORY_TOTALS,
        reason_code="total counted",
        votes=100,
        eml_type=EmlType.EML_510d,
    )

    data = region_detail(region, "gsb")

    assert data["vote_counts"] == []
    assert data["voter_turnout_counts"] == []


@pytest.mark.django_db
def test_region_detail_returns_510c_for_hsb():
    contest = ContestFactory()
    party = PartyFactory(election=contest.election)
    region = RegionFactory(election=contest.election, region_category=RegionCategory.KIESKRING)
    VoteCount.objects.create(
        contest=contest,
        region=region,
        party=party,
        valid_votes=100,
        result_level=VoteCount.RESULT_LEVEL_PARTY,
        eml_type=EmlType.EML_510c,
    )
    VoteCount.objects.create(
        contest=contest,
        region=region,
        party=party,
        valid_votes=100,
        result_level=VoteCount.RESULT_LEVEL_PARTY,
        eml_type=EmlType.EML_510d,
    )

    data = region_detail(region, "hsb")

    assert len(data["vote_counts"]) == 1
    assert data["vote_counts"][0]["eml_type"] == EmlType.EML_510c


@pytest.mark.django_db
def test_region_detail_returns_510c_turnout_for_hsb():
    contest = ContestFactory()
    region = RegionFactory(election=contest.election, region_category=RegionCategory.KIESKRING)
    VoterTurnoutCount.objects.create(
        contest=contest,
        region=region,
        category=VoterTurnoutCount.CATEGORY_TOTALS,
        reason_code="total counted",
        votes=100,
        eml_type=EmlType.EML_510c,
    )
    VoterTurnoutCount.objects.create(
        contest=contest,
        region=region,
        category=VoterTurnoutCount.CATEGORY_TOTALS,
        reason_code="total counted",
        votes=100,
        eml_type=EmlType.EML_510d,
    )

    data = region_detail(region, "hsb")

    assert len(data["voter_turnout_counts"]) == 1
    assert data["voter_turnout_counts"][0]["eml_type"] == EmlType.EML_510c


@pytest.mark.django_db
def test_region_detail_orders_vote_counts_by_list_number_and_candidate_position():
    contest = ContestFactory()
    region = RegionFactory(election=contest.election, region_category=RegionCategory.GEMEENTE)
    # Created against list order, so ordering by primary key would fail.
    second = PartyFactory(election=contest.election, list_number=2)
    first = PartyFactory(election=contest.election, list_number=1)
    candidates = [CandidateFactory(contest=contest, party=first, position=position) for position in (2, 1)]
    for party, candidate in [(second, None), (first, None), *((first, candidate) for candidate in candidates)]:
        VoteCount.objects.create(
            contest=contest,
            region=region,
            party=party,
            candidate=candidate,
            valid_votes=100,
            result_level=VoteCount.RESULT_LEVEL_CANDIDATE if candidate else VoteCount.RESULT_LEVEL_PARTY,
            eml_type=EmlType.EML_510b,
        )

    data = region_detail(region, "gsb")

    assert [
               (count["party"]["list_number"], count["candidate"] and count["candidate"]["position"])
               for count in data["vote_counts"]
           ] == [(1, 1), (1, 2), (1, None), (2, None)]


@pytest.mark.django_db
def test_region_detail_disambiguates_by_parent_region():
    election = ElectionFactory()
    municipality_a = RegionFactory(
        election=election,
        region_category=RegionCategory.GEMEENTE,
        region_name="Alkmaar",
        slug="alkmaar",
    )
    municipality_b = RegionFactory(
        election=election,
        region_category=RegionCategory.GEMEENTE,
        region_name="Bergen",
        slug="bergen",
    )
    RegionFactory(
        election=election,
        parent=municipality_a,
        region_category=RegionCategory.STEMBUREAU,
        region_name="School Alkmaar",
        region_number="SB1",
        slug="SB1-basisschool",
    )
    RegionFactory(
        election=election,
        parent=municipality_b,
        region_category=RegionCategory.STEMBUREAU,
        region_name="School Bergen",
        region_number="SB1",
        slug="SB1-basisschool",
    )

    ambiguous_response = get_region(election, "SB1-basisschool", {"level": "sb"})
    assert ambiguous_response.status_code == 400

    response = get_region(election, "SB1-basisschool", {"parent_region": "bergen", "level": "sb"})

    assert response.status_code == 200
    assert response.data["region_name"] == "School Bergen"


@pytest.mark.django_db
def test_region_detail_disambiguates_waterschap_polling_station_by_csb_and_parent_region():
    """
    Waterschap elections: Waterschap -> Kieskring -> Gemeente -> Stembureau.

    Polling station detail must resolve when disambiguated with both parent gemeente
    and CSB slug (as in /gsb/{gemeente}/csb/{waterschap}/{stembureau} URLs).
    """
    election = ElectionFactory()
    waterschap = RegionFactory(
        election=election,
        region_category=RegionCategory.WATERSCHAP,
        region_name="Aa en Maas",
        slug="20-aa-en-maas",
    )
    kieskring = RegionFactory(
        election=election,
        parent=waterschap,
        csb=waterschap,
        region_category=RegionCategory.KIESKRING,
        region_name="Kieskring Noord",
        slug="kieskring-noord",
    )
    gemeente = RegionFactory(
        election=election,
        parent=kieskring,
        csb=waterschap,
        region_category=RegionCategory.GEMEENTE,
        region_name="Asten",
        slug="743-asten",
    )
    stembureau = RegionFactory(
        election=election,
        parent=gemeente,
        csb=waterschap,
        region_category=RegionCategory.STEMBUREAU,
        region_name="Soosgebouw DN Dissel",
        region_number="SB1",
        slug="SB1-soosgebouw-dn-dissel",
    )

    response = get_region(
        election, stembureau.slug, {"parent_region": gemeente.slug, "csb": waterschap.slug, "level": "sb"}
    )

    assert response.status_code == 200
    assert response.data["region_name"] == stembureau.region_name
    assert response.data["slug"] == stembureau.slug
    assert response.data["csb"]["slug"] == waterschap.slug
    assert response.data["csb"]["region_name"] == waterschap.region_name
    assert response.data["station_number"] == 1


@pytest.mark.django_db
def test_region_list_includes_station_number_for_stembureaus():
    election = ElectionFactory()
    gemeente = RegionFactory(election=election, region_category=RegionCategory.GEMEENTE, slug="borsele")
    RegionFactory(
        election=election,
        parent=gemeente,
        region_category=RegionCategory.STEMBUREAU,
        region_name="De Regenboog",
        region_number="0203::SB1",
    )
    RegionFactory(
        election=election,
        parent=gemeente,
        region_category=RegionCategory.STEMBUREAU,
        region_name="De Regenboog",
        region_number="SB2",
    )

    response = list_regions(election, {"parent_region": gemeente.slug, "region_category": RegionCategory.STEMBUREAU})

    assert response.status_code == 200
    assert {(region["region_name"], region["station_number"]) for region in response.data} == {
        ("De Regenboog", 1),
        ("De Regenboog", 2),
    }


def make_station(gemeente, number, name, postal_code):
    return RegionFactory(
        election=gemeente.election,
        parent=gemeente,
        region_category=RegionCategory.STEMBUREAU,
        region_name=name,
        region_number=f"0352::SB{number}",
        slug=f"SB{number}-{name.lower().replace(' ', '-')}",
        postal_code=postal_code,
    )


@pytest.mark.django_db
def test_region_list_includes_the_other_stations_at_the_same_location():
    gemeente = RegionFactory(region_category=RegionCategory.GEMEENTE, slug="wijk-bij-duurstede")
    make_station(gemeente, 1, "Huis van de Gemeente", "3961 BA")
    make_station(gemeente, 2, "Huis van de Gemeente", "3961 BA")
    make_station(gemeente, 3, "Gymzaal", "3961 AB")
    make_station(gemeente, 4, "Gymzaal", "3962 CD")

    response = list_regions(
        gemeente.election, {"parent_region": gemeente.slug, "region_category": RegionCategory.STEMBUREAU}
    )

    assert response.status_code == 200
    assert {region["station_number"]: region["same_location_stations"] for region in response.data} == {
        1: [{"station_number": 2, "slug": "SB2-huis-van-de-gemeente"}],
        2: [{"station_number": 1, "slug": "SB1-huis-van-de-gemeente"}],
        3: [],
        4: [],
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("region_category", "eml_types", "has_results"),
    [
        (RegionCategory.WATERSCHAP, [EmlType.EML_510d], True),
        (RegionCategory.WATERSCHAP, [EmlType.EML_510b], False),
        (RegionCategory.KIESKRING, [EmlType.EML_510c], True),
        (RegionCategory.KIESKRING, [EmlType.EML_510d], False),
        (RegionCategory.GEMEENTE, [EmlType.EML_510b, EmlType.EML_510c, EmlType.EML_510d], True),
        (RegionCategory.GEMEENTE, [EmlType.EML_510c, EmlType.EML_510d], False),
        (RegionCategory.STEMBUREAU, [EmlType.EML_510b], True),
        (RegionCategory.STEMBUREAU, [], False),
    ],
)
def test_region_list_has_results_only_with_the_count_its_page_shows(region_category, eml_types, has_results):
    """A region counts as having results once the telling its linked page reads is in, not any higher one."""
    contest = ContestFactory()
    party = PartyFactory(election=contest.election)
    parent = RegionFactory(election=contest.election, region_category=RegionCategory.STAAT)
    region = RegionFactory(election=contest.election, parent=parent, region_category=region_category)
    for eml_type in eml_types:
        VoteCount.objects.create(
            contest=contest,
            region=region,
            party=party,
            valid_votes=100,
            result_level=VoteCount.RESULT_LEVEL_PARTY,
            eml_type=eml_type,
        )

    response = list_regions(contest.election, {"parent_region": parent.slug})

    assert response.status_code == 200
    assert [row["has_results"] for row in response.data] == [has_results]


@pytest.mark.django_db
def test_region_list_of_kieskringen_has_results_from_their_hsb_count():
    contest = ContestFactory()
    party = PartyFactory(election=contest.election)
    provincie = RegionFactory(election=contest.election, region_category=RegionCategory.PROVINCIE)
    leiden, rotterdam = (
        RegionFactory(
            election=contest.election,
            parent=provincie,
            csb=provincie,
            region_category=RegionCategory.KIESKRING,
            region_name=name,
        )
        for name in ("Leiden", "Rotterdam")
    )
    for region, eml_type in [(leiden, EmlType.EML_510c), (rotterdam, EmlType.EML_510d)]:
        VoteCount.objects.create(
            contest=contest,
            region=region,
            party=party,
            valid_votes=100,
            result_level=VoteCount.RESULT_LEVEL_PARTY,
            eml_type=eml_type,
        )

    response = list_regions(contest.election, {"region_category": RegionCategory.KIESKRING})

    assert response.status_code == 200
    assert [(row["region_name"], row["has_results"]) for row in response.data] == [
        ("Leiden", True),
        ("Rotterdam", False),
    ]


@pytest.mark.django_db
def test_region_detail_without_postal_code_has_no_same_location_stations():
    gemeente = RegionFactory(region_category=RegionCategory.GEMEENTE, slug="wijk-bij-duurstede")
    station = make_station(gemeente, 1, "Huis van de Gemeente", None)
    make_station(gemeente, 2, "Huis van de Gemeente", None)

    response = get_region(station.election, station.slug, {"level": "sb", "parent_region": gemeente.slug})

    assert response.status_code == 200
    assert response.data["same_location_stations"] == []


@pytest.mark.django_db
def test_region_detail_includes_the_other_stations_at_the_same_location():
    gemeente = RegionFactory(region_category=RegionCategory.GEMEENTE, slug="wijk-bij-duurstede")
    station = make_station(gemeente, 1, "Huis van de Gemeente", "3961 BA")
    make_station(gemeente, 2, "Huis van de Gemeente", "3961 BA")

    response = get_region(station.election, station.slug, {"level": "sb", "parent_region": gemeente.slug})

    assert response.status_code == 200
    assert response.data["same_location_stations"] == [{"station_number": 2, "slug": "SB2-huis-van-de-gemeente"}]


@pytest.mark.django_db
def test_region_detail_includes_station_number_for_a_stembureau():
    gemeente = RegionFactory(region_category=RegionCategory.GEMEENTE, slug="borsele")
    station = RegionFactory(
        election=gemeente.election,
        parent=gemeente,
        region_category=RegionCategory.STEMBUREAU,
        region_name="De Regenboog",
        region_number="0484::SB6",
        slug="SB6-de-regenboog",
    )

    response = get_region(station.election, station.slug, {"level": "sb", "parent_region": gemeente.slug})

    assert response.status_code == 200
    assert response.data["station_number"] == 6


@pytest.mark.django_db
def test_region_detail_station_number_is_none_for_a_gemeente():
    region = RegionFactory(region_category=RegionCategory.GEMEENTE)

    data = region_detail(region, "gsb")

    assert data["station_number"] is None


@pytest.mark.django_db
def test_region_list_is_empty_for_an_expired_election():
    # The /<slug>/gsb page reads this endpoint, so a hidden election has to
    # yield no municipalities rather than the full list.
    started = timezone.now() - datetime.timedelta(days=31 * VISIBILITY_MONTHS + 1)
    election = ElectionFactory(election_config__identifier="GR2026", election_config__date=started)
    RegionFactory(election=election, region_category=RegionCategory.GEMEENTE, region_name="Amstelveen")

    response = list_regions(election, {"region_category": RegionCategory.GEMEENTE})

    assert response.status_code == 200
    assert list(response.data) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("file_types", "shown"),
    [
        # Centrale stemopneming: the bijlage with counts per candidate beats the totals-only N 10-2,
        # whatever order they were scraped in.
        (
            [
                ElectionDocument.FileType.PDF_NA31_2_B1,
                ElectionDocument.FileType.PDF_NA31_2_B2,
                ElectionDocument.FileType.PDF_NA31_2,
                ElectionDocument.FileType.PDF_N10_2,
            ],
            ElectionDocument.FileType.PDF_NA31_2_B1,
        ),
        # A correction beats the original, and its bijlage beats the correction itself.
        (
            [
                ElectionDocument.FileType.PDF_NA14_2_B1,
                ElectionDocument.FileType.PDF_NA14_2,
                ElectionDocument.FileType.PDF_NA31_2_B1,
                ElectionDocument.FileType.PDF_N10_2,
            ],
            ElectionDocument.FileType.PDF_NA14_2_B1,
        ),
        # Decentrale stemopneming.
        (
            [ElectionDocument.FileType.PDF_NA14_1, ElectionDocument.FileType.PDF_N10_1],
            ElectionDocument.FileType.PDF_NA14_1,
        ),
        # Bijlage 2 has no vote counts and is never shown.
        ([ElectionDocument.FileType.PDF_NA31_2_B2], None),
    ],
)
def test_stembureau_detail_previews_the_proces_verbaal_by_priority(file_types, shown):
    station = RegionFactory(region_category=RegionCategory.STEMBUREAU)
    documents = {}
    for file_type in file_types:
        documents[file_type] = CertifiedElectionDocumentFactory(
            region=station, storage_key=f"TK2025/{file_type}.pdf", file_type=file_type
        )
        default_storage.save(f"TK2025/{file_type}.pdf", ContentFile(b"%PDF"))
        default_storage.save(f"TK2025/{file_type}.png", ContentFile(b"\x89PNG"))

    data = region_detail(station, "sb")

    if shown is None:
        assert data["certified_documents"] == []
    else:
        assert data["certified_documents"][0]["url"] == f"/api/certified-documents/{documents[shown].pk}/"
        assert (
            data["certified_documents"][0]["preview_url"] == f"/api/certified-documents/{documents[shown].pk}/preview/"
        )
