"""Keep personal PDF selections separate from whole-team data exports."""
from dataclasses import replace

import pytest

pytest.importorskip("sqlalchemy", reason="Requires the installed application runtime")

from nicegui_app.services.head_report_exports import HeadReportDownloadAuthority


@pytest.mark.parametrize(("report", "source"), [("hours", "all"), ("period", "dated")])
def test_personal_statement_cannot_be_changed_into_a_team_download(report, source):
    team = HeadReportDownloadAuthority(
        subject="synthetic-head", school_year=2026, report_kind=report, start=None,
        end=None, source=source, digest="a" * 64, format="json",
    )
    person = replace(team, format="zh", person_id="synthetic-member")
    assert replace(person, format="en").person_id == person.person_id
    with pytest.raises(ValueError):
        replace(person, format="json")
