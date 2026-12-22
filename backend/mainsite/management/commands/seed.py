from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from election.models import ElectionConfig, TimelineDate

ELECTION_DAY_AGE_DAYS = 7
"""How long ago the seed's reference day is; well inside the three months an election stays visible."""

TIMELINE_DATES = [
    {"event": "csb_result_publish", "date": (3, 16)},
    {"event": "csb_check", "date": (3, 9)},
    {"event": "electoral_district_vote_count", "date": (2, 9)},
    {"event": "municipality_vote_count", "date": (1, 9)},
    {"event": "sb_vote_count", "date": (0, 20)},
    {"event": "voting_day", "date": (0, 8)},
]
"""Timeline of every seeded election, as (days, hour) offsets from that election's own day. The other seed dates are
offsets from the reference day, so a fresh seed is always visible."""

WS2023_ELECTION_SEED = {
    "election": {
        "id": "AB2023",
        "label": "Waterschapsverkiezingen 2023",
        "category": "WS",
        "date": (0, 8),
        "issue_report_opens_at": (0, 10),
        "issue_report_deadline": (4, 17),
        "report_error_url": "https://www.kiesraad.nl/service/contact",
        "counting_info_url": "https://www.kiesraad.nl/verkiezingen",
        "voting_url": "https://www.kiesraad.nl/actueel/agenda",
        "gh_counting_results_branch": "auto-ab2023-partial-tel",
        "gh_exchange_branch": "auto-ab2023-uit",
    },
    "timeline_dates": TIMELINE_DATES,
}

PS2023_ELECTION_SEED = {
    "election": {
        "id": "PS2023",
        "label": "Provinciale Statenverkiezingen 2023",
        "category": "PS",
        "date": (0, 8),
        "issue_report_opens_at": (0, 10),
        "issue_report_deadline": (4, 17),
        "report_error_url": "https://www.kiesraad.nl/service/contact",
        "counting_info_url": "https://www.kiesraad.nl/verkiezingen",
        "voting_url": "https://www.kiesraad.nl/actueel/agenda",
        "gh_counting_results_branch": "auto-ps2023-partial-tel",
        "gh_exchange_branch": "auto-ps2023-uit",
    },
    "timeline_dates": TIMELINE_DATES,
}

GR2026_ELECTION_SEED = {
    "election": {
        "id": "GR2026",
        "label": "Gemeenteraadsverkiezingen 2026",
        "category": "GR",
        "date": (-11, 10),
        "issue_report_opens_at": (-36, 11),
        "issue_report_deadline": (-11, 10),
        "gh_counting_results_branch": "auto-tk2026-tel",
        "gh_exchange_branch": "auto-tk2026-uit",
    },
    "timeline_dates": TIMELINE_DATES,
}


TK2025_ELECTION_SEED = {
    "election": {
        "id": "TK2025",
        "label": "Tweede Kamer Verkiezingen 2025",
        "category": "TK",
        "date": (-11, 10),
        "issue_report_opens_at": (-36, 11),
        "issue_report_deadline": (-11, 10),
        "gh_counting_results_branch": "auto-tk2025-tel",
        "gh_exchange_branch": "auto-tk2025-uit",
    },
    "timeline_dates": TIMELINE_DATES,
}
EP2024_ELECTION_SEED = {
    "election": {
        "id": "EP2024",
        "label": "Europees Parlementsverkiezing 2024",
        "category": "EP",
        "date": (-11, 10),
        "issue_report_opens_at": (-36, 11),
        "issue_report_deadline": (-11, 10),
        "gh_counting_results_branch": "auto-ep2024-tel",
        "gh_exchange_branch": "auto-ep2024-uit",
    },
    "timeline_dates": TIMELINE_DATES,
}


ELECTION_SEED = [
    WS2023_ELECTION_SEED,
    PS2023_ELECTION_SEED,
    GR2026_ELECTION_SEED,
    TK2025_ELECTION_SEED,
    EP2024_ELECTION_SEED,
]


class Command(BaseCommand):
    help = "Seed the database with fixture data."

    def handle(self, *args, **options):
        with transaction.atomic():
            self._seed_election(ELECTION_SEED)

        self.stdout.write(self.style.SUCCESS("Seed completed."))

    def _seed_election(self, data):
        today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        election_day = today - timedelta(days=ELECTION_DAY_AGE_DAYS)

        def seed_date(offset, day=election_day):
            days, hour = offset
            return day + timedelta(days=days, hours=hour)

        for item in data:
            election_data = item["election"]
            election_config = ElectionConfig.objects.create(
                identifier=election_data["id"],
                category=election_data["category"],
                label=election_data["label"],
                date=seed_date(election_data["date"]),
                issue_report_opens_at=seed_date(election_data["issue_report_opens_at"]),
                issue_report_deadline=seed_date(election_data["issue_report_deadline"]),
                report_error_url=election_data.get("report_error_url", ""),
                counting_info_url=election_data.get("counting_info_url", ""),
                voting_url=election_data.get("voting_url", ""),
                gh_counting_results_branch=election_data.get("gh_counting_results_branch"),
                gh_exchange_branch=election_data.get("gh_exchange_branch"),
            )
            own_day = election_day + timedelta(days=election_data["date"][0])
            for date_data in item.get("timeline_dates", []):
                TimelineDate.objects.create(
                    election_config=election_config,
                    event=date_data["event"],
                    date=seed_date(date_data["date"], own_day),
                )
            self.stdout.write("Elections seeded")
