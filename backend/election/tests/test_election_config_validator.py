import pytest

from election.election_config_validator import validate_election_config
from election.models import TimelineEvent

APPENDED_INDEX = len(TimelineEvent.required())
"""Index of the entry that `_config(extra=...)` appends after the required events."""

ELECTION = {
    "id": "TK2025",
    "label": "Tweede Kamer Verkiezingen 2025",
    "category": "TK",
    "date": "2025-04-12T10:00:00",
    "issue_report_opens_at": "2025-08-18T11:00:00",
    "issue_report_deadline": "2025-09-12T10:00:00",
}


def _config(*, without: str | None = None, extra: list | None = None, **overrides) -> dict:
    """A valid config with one date per required event; `overrides` replace keys of the first one."""
    dates = [
        {"event": event.value, "date": "2025-12-15T11:00:00"}
        for event in sorted(TimelineEvent.required())
        if event != without
    ]
    dates[0] = {**dates[0], **overrides}
    return {"election": ELECTION, "timeline_dates": dates + (extra or [])}


def test_config_with_a_date_for_every_required_event_is_valid():
    assert validate_election_config(_config(qualifier="expected")) == []


def test_optional_events_are_accepted():
    extra = [{"event": "candidate_vote_count", "date": "2025-12-16T09:00:00"}]

    assert validate_election_config(_config(extra=extra)) == []


def test_voting_day_is_optional():
    events = ["sb_vote_count", "municipality_vote_count", "csb_check", "csb_result_publish"]
    timeline_dates = [{"event": event, "date": "2025-12-15T11:00:00"} for event in events]

    assert validate_election_config({"election": ELECTION, "timeline_dates": timeline_dates}) == []


@pytest.mark.parametrize("timeline_dates", [None, {}, "sb_vote_count"])
def test_timeline_dates_must_be_a_list(timeline_dates):
    errors = validate_election_config({"election": ELECTION, "timeline_dates": timeline_dates})

    assert errors == [f"timeline_dates: expected a list, got {type(timeline_dates).__name__}"]


def test_missing_required_event_is_reported():
    errors = validate_election_config(_config(without=TimelineEvent.CSB_CHECK))

    assert errors == ["timeline_dates: some events are missing: csb_check"]


def test_missing_required_event_is_reported_next_to_an_optional_event():
    extra = [{"event": "candidate_vote_count", "date": "2025-12-16T09:00:00"}]

    errors = validate_election_config(_config(without=TimelineEvent.CSB_CHECK, extra=extra))

    assert errors == ["timeline_dates: some events are missing: csb_check"]


@pytest.mark.parametrize(
    ("extra", "expected_error"),
    [
        ({"event": "recount", "date": "2025-12-16T09:00:00"}, f"timeline_dates[{APPENDED_INDEX}].event: is not one of"),
        ({"date": "2025-12-16T09:00:00"}, f"timeline_dates[{APPENDED_INDEX}].event: required"),
        ({"event": "candidate_vote_count"}, f"timeline_dates[{APPENDED_INDEX}].date: required"),
        (
            {"event": "candidate_vote_count", "date": "16 december"},
            f"timeline_dates[{APPENDED_INDEX}].date: '16 december' is not",
        ),
        (
            {"event": "candidate_vote_count", "date": "2025-12-16T09:00:00+01:00"},
            f"timeline_dates[{APPENDED_INDEX}].date: '2025-12-16T09:00:00+01:00' must be a naive datetime",
        ),
        (
            {"event": "candidate_vote_count", "date": "2025-12-16T09:00:00", "qualifier": "around"},
            f"timeline_dates[{APPENDED_INDEX}].qualifier: is not one of",
        ),
        ("candidate_vote_count", f"timeline_dates[{APPENDED_INDEX}]: expected an object, got str"),
        (
            {"event": ["candidate_vote_count"], "date": "2025-12-16T09:00:00"},
            f"timeline_dates[{APPENDED_INDEX}].event: is not one of",
        ),
    ],
)
def test_malformed_timeline_date_is_reported(extra, expected_error):
    errors = validate_election_config(_config(extra=[extra]))

    assert len(errors) == 1
    assert errors[0].startswith(expected_error)


def test_missing_required_event_and_malformed_date_are_both_reported():
    extra = [{"event": "candidate_vote_count", "date": "16 december"}]

    errors = validate_election_config(_config(without=TimelineEvent.CSB_CHECK, extra=extra))

    assert errors[0] == "timeline_dates: some events are missing: csb_check"
    assert errors[1].startswith(f"timeline_dates[{APPENDED_INDEX - 1}].date: '16 december' is not")
    assert len(errors) == 2


def test_unhashable_required_event_is_reported_as_missing_and_invalid():
    errors = validate_election_config(_config(event=["csb_check"]))

    assert errors[0] == "timeline_dates: some events are missing: csb_check"
    assert errors[1].startswith("timeline_dates[0].event: is not one of")
    assert len(errors) == 2
