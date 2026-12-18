"""Each board's feed becomes the same row shape. Fixtures follow the vendors' real field names, with example data."""
import asyncio
import json

import pytest

from careers_jobs.boards import BoardProblem, iso, plain_text, read_board, _salary
from careers_jobs.discover import BoardRef
from careers_jobs.net import Page


class FakeNet:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    async def get(self, url, **_):
        self.asked.append(url)
        found = self.pages.get(url)
        if found is None:
            return Page(url, 404, "not found")
        return found if isinstance(found, Page) else Page(url, 200, found if isinstance(found, str) else json.dumps(found))


def read(vendor, slug, pages, descriptions=True, region=""):
    return asyncio.run(read_board(FakeNet(pages), BoardRef(vendor, slug, region), descriptions))


def test_plain_text_keeps_lines_and_unescapes():
    text = plain_text("&lt;h2&gt;About&lt;/h2&gt;&lt;p&gt;We build&amp;nbsp;tools.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;", escaped=True)
    assert text == "About\nWe build tools.\n\n- Python" or text.splitlines()[0] == "About"
    assert "Python" in text and "<" not in text
    assert plain_text("<p>One</p><p>\xa0</p><p>Two\xa0words</p>") == "One\n\nTwo words"


def test_iso_handles_every_feed_style():
    assert iso("2026-11-06T10:32:55-05:00") == "2026-11-06T15:32:55Z"
    assert iso(1786469891368) == "2026-08-11T17:38:11Z"
    assert iso("2026-12-15 10:26:39 UTC") == "2026-12-15T10:26:39Z"
    assert iso("2026-05-29") == "2026-05-29"
    assert iso("") is None and iso("soon") is None


def test_salary_wording():
    assert _salary(120000, 150000, "usd", "per-year-salary") == "USD 120,000 - 150,000 per year"
    assert _salary(None, None, "EUR", "year") is None
    assert _salary(25, 25, "gbp", "hour") == "GBP 25.00 per hour"


def test_greenhouse():
    jobs = {"jobs": [{"id": 11, "title": " Data  Engineer ", "company_name": "Example Corp",
                      "absolute_url": "https://example.com/jobs?gh_jid=11", "location": {"name": "Remote - US"},
                      "first_published": "2026-12-01T09:00:00-05:00", "updated_at": "2026-12-10T09:00:00-05:00",
                      "departments": [{"name": "Data"}], "offices": [{"name": "New York"}],
                      "content": "&lt;p&gt;Hello&lt;/p&gt;"}]}
    result = read("greenhouse", "examplecorp", {"https://boards-api.greenhouse.io/v1/boards/examplecorp/jobs?content=true": jobs})
    job = result.jobs[0]
    assert result.company_name == "Example Corp" and result.board_url == "https://job-boards.greenhouse.io/examplecorp"
    assert (job["jobId"], job["title"], job["department"], job["location"]) == ("11", "Data Engineer", "Data", "Remote - US")
    assert job["locations"] == ["Remote - US", "New York"] and job["remote"] is True and job["description"] == "Hello"
    assert job["postedAt"] == "2026-12-01T14:00:00Z"


def test_greenhouse_missing_board():
    with pytest.raises(BoardProblem) as problem:
        read("greenhouse", "nobody", {})
    assert problem.value.status == "board-not-found"


def test_lever_falls_back_to_the_eu_host():
    posting = [{"id": "a-1", "text": "Account Executive", "categories": {"team": "Sales", "department": "Revenue",
                "location": "Berlin", "commitment": "Full-time", "allLocations": ["Berlin", "Munich"]},
                "country": "DE", "workplaceType": "hybrid", "createdAt": 1764583200000,
                "hostedUrl": "https://jobs.eu.lever.co/example/a-1", "applyUrl": "https://jobs.eu.lever.co/example/a-1/apply",
                "descriptionPlain": "Intro", "lists": [{"text": "You bring", "content": "<li>Grit</li>"}],
                "additionalPlain": "Benefits", "salaryRange": {"min": 60000, "max": 80000, "currency": "EUR", "interval": "per-year-salary"}}]
    result = read("lever", "example", {"https://api.eu.lever.co/v0/postings/example?mode=json": posting})
    job = result.jobs[0]
    assert result.board_url == "https://jobs.eu.lever.co/example"
    assert job["workplaceType"] == "hybrid" and job["remote"] is False and job["locations"] == ["Berlin", "Munich"]
    assert job["salary"] == "EUR 60,000 - 80,000 per year" and "You bring\n- Grit" in job["description"]


def test_ashby_skips_unlisted_jobs():
    data = {"jobs": [{"id": "x1", "title": "Designer", "department": "Design", "employmentType": "FullTime",
                      "location": "London", "secondaryLocations": [{"location": "Remote (UK)"}], "isRemote": True,
                      "workplaceType": "Remote", "publishedAt": "2026-12-01T10:00:00.000+00:00", "isListed": True,
                      "jobUrl": "https://jobs.ashbyhq.com/example/x1", "applyUrl": "https://jobs.ashbyhq.com/example/x1/application",
                      "descriptionPlain": "Draw", "compensation": {"compensationTierSummary": "£60K – £70K"}},
                     {"id": "x2", "title": "Hidden", "isListed": False}]}
    result = read("ashby", "example", {"https://api.ashbyhq.com/posting-api/job-board/example?includeCompensation=true": data})
    assert len(result.jobs) == 1
    job = result.jobs[0]
    assert job["employmentType"] == "Full-Time" and job["salary"] == "£60K – £70K" and job["remote"] is True
    assert job["locations"] == ["London", "Remote (UK)"]


def test_workable_without_descriptions():
    data = {"name": "Example Ltd", "jobs": [{"title": "Support Agent", "shortcode": "AB12", "employment_type": "Part-time",
            "telecommuting": False, "department": "Support", "url": "https://apply.workable.com/j/AB12",
            "application_url": "https://apply.workable.com/j/AB12/apply", "published_on": "2026-12-02",
            "country": "Greece", "city": "Athens", "state": "", "locations": [{"country": "Greece", "city": "Athens", "hidden": False}]}]}
    result = read("workable", "example", {"https://apply.workable.com/api/v1/widget/accounts/example": data}, descriptions=False)
    job = result.jobs[0]
    assert result.company_name == "Example Ltd" and job["jobId"] == "AB12" and job["location"] == "Athens, Greece"
    assert job["remote"] is False and job["description"] is None and job["postedAt"] == "2026-12-02"


def test_recruitee_keeps_published_offers_only():
    data = {"offers": [{"id": 5, "title": "Analyst", "status": "published", "company_name": "Example BV",
                        "location": "Amsterdam, Netherlands", "locations": [{"city": "Amsterdam", "country": "Netherlands"}],
                        "country": "Netherlands", "remote": False, "hybrid": True, "on_site": False,
                        "employment_type_code": "fulltime_permanent", "salary": {"min": None, "max": None},
                        "published_at": "2026-12-15 10:26:39 UTC", "careers_url": "https://example.recruitee.com/o/analyst",
                        "careers_apply_url": "https://example.recruitee.com/o/analyst/c/new",
                        "description": "<p>Numbers</p>", "requirements": "<ul><li>SQL</li></ul>"},
                       {"id": 6, "title": "Old", "status": "closed"}]}
    result = read("recruitee", "example", {"https://example.recruitee.com/api/offers/": data})
    assert len(result.jobs) == 1 and result.company_name == "Example BV"
    job = result.jobs[0]
    assert job["workplaceType"] == "hybrid" and job["employmentType"] == "fulltime permanent"
    assert job["description"] == "Numbers\n\n- SQL"


def test_personio_xml():
    xml = """<?xml version="1.0" encoding="UTF-8"?><workzag-jobs><position><id>77</id><subcompany>Example GmbH</subcompany>
      <office>Munich</office><additionalOffices><office>Berlin</office></additionalOffices><department>Sales</department>
      <recruitingCategory>Sales</recruitingCategory><name>Account Manager (d/f/m)</name>
      <jobDescriptions><jobDescription><name>Your role</name><value><![CDATA[<p>Sell &amp; grow</p>]]></value></jobDescription></jobDescriptions>
      <employmentType>permanent</employmentType><schedule>full-time</schedule><createdAt>2026-12-01T08:00:00+00:00</createdAt>
      </position></workzag-jobs>"""
    result = read("personio", "example", {"https://example.jobs.personio.de/xml?language=en":
                                          Page("https://example.jobs.personio.de/xml?language=en", 200, xml)})
    job = result.jobs[0]
    assert result.company_name == "Example GmbH" and job["locations"] == ["Munich", "Berlin"]
    assert job["jobUrl"] == "https://example.jobs.personio.de/job/77" and job["description"] == "Your role\nSell & grow"
    assert job["employmentType"] == "full-time permanent" and job["postedAt"] == "2026-12-01T08:00:00Z"


def test_breezy():
    data = [{"id": "b1", "name": "Driver", "url": "https://example.breezy.hr/p/b1-driver", "published_date": "2026-12-03T10:00:00.000Z",
             "type": {"name": "Full-Time"}, "location": {"name": "Tampa, FL", "city": "Tampa", "state": {"name": "Florida"},
             "country": {"name": "United States"}, "is_remote": False}, "department": "Ops", "salary": "$20 - $25 / hour",
             "company": {"name": "Example Co"}}]
    result = read("breezy", "example", {"https://example.breezy.hr/json": data})
    job = result.jobs[0]
    assert result.company_name == "Example Co" and job["location"] == "Tampa, FL" and job["salary"] == "$20 - $25 / hour"
    assert job["applyUrl"] == "https://example.breezy.hr/p/b1-driver/apply" and job["description"] is None


def test_feed_problems_are_named():
    blocked = {"https://api.ashbyhq.com/posting-api/job-board/example?includeCompensation=true":
               Page("x", 403, "denied", blocked=True)}
    with pytest.raises(BoardProblem) as problem:
        read("ashby", "example", blocked)
    assert problem.value.status == "blocked"
    robots = {"https://example.breezy.hr/json": Page("x", error="robots")}
    with pytest.raises(BoardProblem) as problem:
        read("breezy", "example", robots)
    assert problem.value.status == "robots-disallowed"
    garbage = {"https://example.breezy.hr/json": Page("x", 200, "<html>")}
    with pytest.raises(BoardProblem) as problem:
        read("breezy", "example", garbage)
    assert problem.value.status == "error"
