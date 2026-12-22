import datetime

import pytest
from django.utils import timezone

from election.models import ElectionDocument
from election.tests.factories import CertifiedElectionDocumentFactory, ElectionConfigFactory, ElectionFactory
from election.utils import VISIBILITY_MONTHS
from mainsite.models import RegionCategory
from pv_scraper.models import ScrapeStatus
from pv_scraper.tests.factories import ScrapeSourceFactory
from region.tests.factories import RegionFactory

FileType = ElectionDocument.FileType

pytestmark = pytest.mark.django_db


def create_election(category, **config):
    return ElectionFactory(election_config=ElectionConfigFactory(category=category, **config))


def get_status(client, election):
    response = client.get(f"/internal/pv-overview/{election.election_config.slug}/")
    assert response.status_code == 200
    return response.json()


def get_polling_stations(client, election, municipality):
    return client.get(f"/internal/pv-overview/{election.election_config.slug}/polling-stations/{municipality.pk}/")


def create_station(municipality, number, **kwargs):
    return RegionFactory(
        election=municipality.election,
        parent=municipality,
        region_category=RegionCategory.STEMBUREAU,
        region_number=f"0228::SB{number}",
        **kwargs,
    )


@pytest.fixture
def national():
    """A TK election with a CSB, two kieskringen and a gemeente under the first."""
    election = create_election("TK")
    csb = RegionFactory(
        election=election, region_category=RegionCategory.STAAT, region_name="Nederland", region_number=None
    )
    hsb, _ = [
        RegionFactory(
            election=election, region_category=RegionCategory.KIESKRING, region_name=name, parent=csb, csb=csb
        )
        for name in ("Arnhem", "Zwolle")
    ]
    gsb = RegionFactory(election=election, region_name="Ede", region_number="228", parent=hsb, csb=csb)
    return {"election": election, "csb": csb, "hsb": hsb, "gsb": gsb}


@pytest.mark.parametrize(
    ("level", "file_type", "model"),
    [
        ("csb", FileType.PDF_P22_1, "P22-1"),
        ("csb", FileType.PDF_P22_2, "P22-2"),
        ("hsb", FileType.PDF_O7, "O7"),
        ("gsb", FileType.PDF_NA31_1, "NA31-1"),
        ("gsb", FileType.PDF_NA31_2, "NA31-2"),
    ],
)
def test_region_has_a_pv_with_a_main_model_of_its_level(client, national, level, file_type, model):
    before = get_status(client, national["election"])
    assert not any(row["has_pv"] for name in ("csb", "hsb", "gsb") for row in before[name])

    CertifiedElectionDocumentFactory(region=national[level], file_type=file_type)

    rows = {row["id"]: row for row in get_status(client, national["election"])[level]}
    assert rows[national[level].pk]["has_pv"] is True
    assert rows[national[level].pk]["models"] == [model]


@pytest.mark.parametrize(("level", "file_type"), [("hsb", FileType.PDF_P1F_1), ("gsb", FileType.PDF_NA14_2)])
def test_corrigendum_is_listed_but_leaves_the_pv_missing(client, national, level, file_type):
    CertifiedElectionDocumentFactory(region=national[level], file_type=file_type)

    row = get_status(client, national["election"])[level][0]

    assert row["has_pv"] is False
    assert row["models"] == [file_type.removeprefix("PDF_")]


def test_archived_and_non_pv_documents_do_not_count(client, national):
    CertifiedElectionDocumentFactory(region=national["gsb"], file_type=FileType.PDF_NA31_2, is_current=False)
    CertifiedElectionDocumentFactory(region=national["gsb"], file_type=FileType.EML_510B)
    CertifiedElectionDocumentFactory(region=national["gsb"], file_type=FileType.PDF_NA31_2_B2)

    row = get_status(client, national["election"])["gsb"][0]

    assert row["has_pv"] is False
    assert row["models"] == []


def test_municipality_names_its_hsb_and_counts_its_polling_stations(client, national):
    municipality = national["gsb"]
    stations = [create_station(municipality, number) for number in range(1, 6)]
    CertifiedElectionDocumentFactory(region=stations[0], file_type=FileType.PDF_N10_1)
    # Two PVs of one stembureau count once.
    CertifiedElectionDocumentFactory(region=stations[1], file_type=FileType.PDF_N10_2)
    CertifiedElectionDocumentFactory(region=stations[1], file_type=FileType.PDF_NA31_2_B1)
    CertifiedElectionDocumentFactory(region=stations[2], file_type=FileType.PDF_NA14_1)
    CertifiedElectionDocumentFactory(region=stations[3], file_type=FileType.PDF_N10_1, is_current=False)

    row = get_status(client, national["election"])["gsb"][0]

    assert row["hsb_name"] == "Arnhem"
    assert row["csb_name"] == "Nederland"
    assert row["polling_stations"] == {"total": 5, "missing": 3}


def test_gr_municipality_has_separate_pvs_as_csb_and_gsb(client):
    election = create_election("GR")
    municipality = RegionFactory(election=election, region_name="Ede")
    CertifiedElectionDocumentFactory(region=municipality, file_type=FileType.PDF_P22_2)

    status = get_status(client, election)

    assert [(row["id"], row["has_pv"]) for row in status["csb"]] == [(municipality.pk, True)]
    assert [(row["id"], row["has_pv"]) for row in status["gsb"]] == [(municipality.pk, False)]
    assert status["hsb"] == []


def test_waterschap_municipality_is_listed_per_csb_without_hsb(client):
    election = create_election("WS")
    municipalities = {}
    for name in ("Rivierenland", "Vallei en Veluwe"):
        csb = RegionFactory(election=election, region_category=RegionCategory.WATERSCHAP, region_name=name)
        kieskring = RegionFactory(
            election=election, region_category=RegionCategory.KIESKRING, region_name=name, parent=csb, csb=csb
        )
        municipalities[name] = RegionFactory(
            election=election, region_name="Ede", region_number="228", parent=kieskring, csb=csb
        )
    CertifiedElectionDocumentFactory(region=municipalities["Rivierenland"], file_type=FileType.PDF_NA31_1)

    status = get_status(client, election)

    assert status["hsb"] == []
    assert {(row["csb_name"], row["hsb_name"], row["has_pv"]) for row in status["gsb"]} == {
        ("Rivierenland", None, True),
        ("Vallei en Veluwe", None, False),
    }


def test_number_of_queries_does_not_grow_with_the_regions(client, national, django_assert_max_num_queries):
    for number in range(20):
        municipality = RegionFactory(
            election=national["election"], region_number=str(number), parent=national["hsb"], csb=national["csb"]
        )
        create_station(municipality, 1)

    with django_assert_max_num_queries(10):
        status = get_status(client, national["election"])

    assert len(status["gsb"]) == 21


def test_polling_stations_are_listed_by_number_with_their_pvs(client, national):
    municipality = national["gsb"]
    tenth = create_station(municipality, 10, region_name="Sporthal", postal_code="6711 AA")
    second = create_station(municipality, 2, region_name="Stadhuis")
    CertifiedElectionDocumentFactory(region=tenth, file_type=FileType.PDF_NA31_2_B1)
    CertifiedElectionDocumentFactory(region=second, file_type=FileType.PDF_NA14_2_B1)

    data = get_polling_stations(client, national["election"], municipality).json()

    assert data["name"] == "Ede"
    assert data["polling_stations"] == [
        {
            "id": second.pk,
            "number": 2,
            "name": "Stadhuis",
            "postal_code": None,
            "has_pv": False,
            "models": ["NA14-2-B1"],
        },
        {
            "id": tenth.pk,
            "number": 10,
            "name": "Sporthal",
            "postal_code": "6711 AA",
            "has_pv": True,
            "models": ["NA31-2-B1"],
        },
    ]


def test_polling_stations_of_another_election_or_region_type_are_not_found(client, national):
    other = create_election("GR")

    assert get_polling_stations(client, other, national["gsb"]).status_code == 404
    assert get_polling_stations(client, national["election"], national["hsb"]).status_code == 404


def test_elections_the_portal_no_longer_shows_are_available(client):
    expired_date = timezone.now() - datetime.timedelta(days=31 * (VISIBILITY_MONTHS + 1))
    expired = create_election("GR", identifier="GR2026", label="Gemeenteraad 2026", date=expired_date)
    municipality = RegionFactory(election=expired)
    create_election("PS", identifier="PS2027")

    elections = client.get("/internal/pv-overview/").json()

    assert [(election["slug"], election["label"]) for election in elections] == [
        ("ps2027", "PS2027"),
        ("gr2026", "Gemeenteraad 2026"),
    ]
    assert len(get_status(client, expired)["gsb"]) == 1
    assert get_polling_stations(client, expired, municipality).status_code == 200


def test_election_list_counts_the_pvs_of_all_levels_together(client, national):
    stations = [create_station(national["gsb"], number) for number in range(1, 5)]
    CertifiedElectionDocumentFactory(region=national["hsb"], file_type=FileType.PDF_O7)
    CertifiedElectionDocumentFactory(region=national["gsb"], file_type=FileType.PDF_NA14_2)
    # Two PVs of one stembureau count once.
    CertifiedElectionDocumentFactory(region=stations[0], file_type=FileType.PDF_N10_2)
    CertifiedElectionDocumentFactory(region=stations[0], file_type=FileType.PDF_NA31_2_B1)

    [election] = client.get("/internal/pv-overview/").json()

    # One CSB, two HSBs, one GSB and four stembureaus.
    assert election["pvs"] == {"total": 8, "found": 2}


def test_gr_municipality_counts_as_csb_and_gsb_in_the_election_list(client):
    election = create_election("GR")
    municipality = RegionFactory(election=election)
    CertifiedElectionDocumentFactory(region=municipality, file_type=FileType.PDF_P22_2)

    [listed] = client.get("/internal/pv-overview/").json()

    assert listed["pvs"] == {"total": 2, "found": 1}


def test_unknown_election_is_not_found(client):
    assert client.get("/internal/pv-overview/unknown/").status_code == 404


def test_rows_carry_the_last_scrape_of_their_website(client, national):
    finished_at = timezone.now()
    source = ScrapeSourceFactory(code="gm0228", last_run_status=ScrapeStatus.BLOCKED, last_run_finished_at=finished_at)
    ScrapeSourceFactory(code="nl", kind=RegionCategory.STAAT, name="Nederland")

    status = get_status(client, national["election"])

    scrape = status["gsb"][0]["scrape"]
    assert scrape["website"] == source.website
    assert scrape["status"] == "blocked"
    assert datetime.datetime.fromisoformat(scrape["finished_at"]) == finished_at
    assert status["csb"][0]["scrape"]["status"] is None
    # A kieskring has no website of its own.
    assert status["hsb"][0]["scrape"] is None
