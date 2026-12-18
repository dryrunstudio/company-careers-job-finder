"""Finding the job board: from board links, from pages that embed a board, and from a company's website."""
import asyncio

import pytest

from careers_jobs.discover import (BoardRef, board_from_url, boards_in_html, careers_links, find_board, guess_slugs,
                                   site_name)
from careers_jobs.net import Page


@pytest.mark.parametrize("url, vendor, slug, region", [
    ("https://boards.greenhouse.io/examplecorp", "greenhouse", "examplecorp", ""),
    ("https://job-boards.greenhouse.io/examplecorp/jobs/123", "greenhouse", "examplecorp", ""),
    ("https://job-boards.eu.greenhouse.io/examplecorp", "greenhouse", "examplecorp", "eu"),
    ("https://boards.greenhouse.io/embed/job_board?for=examplecorp&b=x", "greenhouse", "examplecorp", ""),
    ("https://boards-api.greenhouse.io/v1/boards/examplecorp/jobs", "greenhouse", "examplecorp", ""),
    ("https://jobs.lever.co/example-co/abc-123", "lever", "example-co", ""),
    ("https://jobs.eu.lever.co/example-co", "lever", "example-co", "eu"),
    ("https://api.lever.co/v0/postings/example-co?mode=json", "lever", "example-co", ""),
    ("https://jobs.ashbyhq.com/Example", "ashby", "Example", ""),
    ("https://apply.workable.com/example-ltd/", "workable", "example-ltd", ""),
    ("https://example-ltd.workable.com", "workable", "example-ltd", ""),
    ("https://example.recruitee.com/o/engineer", "recruitee", "example", ""),
    ("https://example.jobs.personio.de/job/1", "personio", "example", ""),
    ("https://example.jobs.personio.com", "personio", "example", ""),
    ("https://example.breezy.hr/p/1-dev", "breezy", "example", ""),
    ("https://jobs.smartrecruiters.com/ExampleInc", "smartrecruiters", "ExampleInc", ""),
    ("https://example.wd5.myworkdayjobs.com/en-US/External", "workday", "", ""),
    ("https://careers-example.icims.com/jobs", "icims", "", ""),
])
def test_board_addresses_are_recognised(url, vendor, slug, region):
    ref = board_from_url(url)
    assert ref is not None and (ref.vendor, ref.slug, ref.region) == (vendor, slug, region)


@pytest.mark.parametrize("url", ["https://example.com/careers", "https://www.example.org", "https://jobs.lever.co/",
                                 "https://apply.workable.com/j/ABC123"])
def test_other_addresses_are_not_a_company_board(url):
    ref = board_from_url(url)
    assert ref is None or not ref.readable


def test_readable_boards_come_first_and_embeds_are_found():
    page = """<a href="https://example.wd1.myworkdayjobs.com/x">Old jobs</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=examplecorp"></script>
      <a href="https://boards.greenhouse.io/examplecorp/jobs/1">One</a>
      <a href="https:\\/\\/jobs.lever.co\\/other">json-escaped</a>"""
    refs = boards_in_html(page, "https://example.com/careers")
    assert refs[0].key == "greenhouse:examplecorp"
    assert {ref.vendor for ref in refs} == {"greenhouse", "lever", "workday"}
    assert refs[-1].vendor == "workday"


def test_careers_links_stay_on_the_company_site_and_rank_by_words():
    page = """<a href="/about">About</a><a href="/company/careers">Careers</a>
      <a href="https://jobs.example.com/">Jobs</a><a href="https://www.linkedin.com/company/x/jobs">LinkedIn jobs</a>
      <a href="/blog/how-we-hire">How we hire at Example, a long story about our process</a>
      <a href="https://jobs.lever.co/example">Open roles</a>"""
    links = careers_links(page, "https://www.example.com/")
    assert links[0] == "https://jobs.lever.co/example"
    assert "https://www.example.com/company/careers" in links and "https://jobs.example.com/" in links
    assert not any("linkedin" in link for link in links) and "https://www.example.com/about" not in links


def test_site_name_prefers_the_short_brand():
    assert site_name("<title>Example Corp | Build things faster</title>") == "Example Corp"
    assert site_name('<meta property="og:site_name" content="Example"><title>x</title>') == "Example"
    assert site_name("<title>Home - Example</title>") == "Example"
    assert site_name("<title>Example: Secure cloud storage, file sharing</title>") == "Example"


def test_guess_slugs_from_a_host():
    assert guess_slugs("www.example-corp.co.uk") == ["example-corp", "examplecorp"]


class FakeNet:
    def __init__(self, pages: dict[str, Page]) -> None:
        self.pages, self.asked = pages, []

    async def get(self, url, **_):
        self.asked.append(url)
        return self.pages.get(url) or Page(url, 404, "not here")


def run(coro):
    return asyncio.run(coro)


def test_website_to_careers_page_to_board():
    net = FakeNet({
        "https://example.com": Page("https://www.example.com/", 200,
                                    '<title>Example Inc</title><a href="/careers">Careers</a>'),
        "https://www.example.com/careers": Page("https://www.example.com/careers", 200,
                                                '<iframe src="https://jobs.ashbyhq.com/example/embed"></iframe>'),
    })
    found = run(find_board(net, "example.com"))
    assert not found.status and found.board.key == "ashby:example"
    assert found.company_name == "Example Inc" and found.careers_page == "https://www.example.com/careers"


def test_a_careers_link_straight_to_a_board_is_not_opened():
    net = FakeNet({"https://example.com": Page("https://example.com/", 200,
                                               '<a href="https://apply.workable.com/example/">Jobs</a>')})
    found = run(find_board(net, "https://example.com"))
    assert found.board.key == "workable:example" and net.asked == ["https://example.com"]


def test_board_link_given_directly_needs_no_website():
    net = FakeNet({})
    found = run(find_board(net, "jobs.lever.co/example"))
    assert found.board.key == "lever:example" and net.asked == []


def test_unsupported_board_is_named():
    net = FakeNet({"https://example.com": Page("https://example.com/", 200,
                                               '<a href="https://example.wd3.myworkdayjobs.com/Careers">Careers</a>')})
    found = run(find_board(net, "example.com"))
    assert found.status == "unsupported-board" and "Workday" in found.note


def test_robots_protected_board_is_reported_not_read():
    found = run(find_board(FakeNet({}), "https://jobs.smartrecruiters.com/ExampleInc"))
    assert found.status == "unsupported-board" and "robots.txt" in found.note


def test_greenhouse_ids_on_own_pages_are_checked_before_use():
    net = FakeNet({"https://example.com": Page("https://example.com/", 200,
                                               '<a href="/jobs/search?gh_jid=123">Engineer</a>')})
    asked = []

    async def verify(ref, texts, site, name):
        asked.append((ref.vendor, ref.slug, site))
        return ref.vendor == "greenhouse" and ref.slug == "example"

    found = run(find_board(net, "example.com", verify))
    assert found.board.key == "greenhouse:example" and asked[0] == ("greenhouse", "example", "example.com")

    async def refuse(ref, texts, site, name):
        return False

    found = run(find_board(net, "example.com", refuse))
    assert found.status == "board-not-found"


def test_problems_are_named():
    assert run(find_board(FakeNet({}), "not a website")).status == "not-a-web-address"
    blocked = FakeNet({"https://example.com": Page("https://example.com", 403, "<title>Just a moment...</title>", blocked=True)})
    assert run(find_board(blocked, "example.com")).status == "blocked"
    robots = FakeNet({"https://example.com": Page("https://example.com", error="robots")})
    assert run(find_board(robots, "example.com")).status == "robots-disallowed"
    down = FakeNet({"https://example.com": Page("https://example.com", error="timeout")})
    assert run(find_board(down, "example.com")).status == "unreachable"
    empty = FakeNet({"https://example.com": Page("https://example.com/", 200, "<title>Example</title>")})
    assert run(find_board(empty, "example.com")).status == "board-not-found"


def test_board_ref_key_and_name():
    ref = BoardRef("greenhouse", "ExampleCorp", "eu")
    assert ref.key == "greenhouse:eu:examplecorp" and ref.name == "Greenhouse" and ref.readable


def test_titles_on_the_careers_page_confirm_a_guessed_board():
    from careers_jobs.discover import page_texts_match
    titles = ["Senior Backend Engineer", "Account Executive, Mid-Market", "Product Designer", "Data"]
    page = "<li>Senior Backend Engineer</li><li>Account Executive, Mid-Market</li>"
    assert page_texts_match(titles, [page])
    assert not page_texts_match(titles, ["<li>Senior Backend Engineer</li>"])
    assert page_texts_match(["Head of Finance & Ops"], ['{"title":"Head of Finance \\u0026 Ops"}'])
    assert not page_texts_match(["Data"], ["Data"])


def test_same_company_names():
    from careers_jobs.discover import same_company
    assert same_company("Example, Inc.", "Example", "example.com")
    assert same_company("Example GmbH", "Welcome to the future", "www.example.de")
    assert not same_company("Example Prospects", "Example", "example.com")
    assert not same_company("", "Example", "example.com")


def test_a_jobs_page_listing_other_companies_boards_is_no_evidence():
    # A real case: a company's /jobs page listed openings at 100+ other companies, each linked to their own board.
    # Before the fix the first stranger's board was read as this company's.
    strangers = "".join(f'<a href="https://jobs.ashbyhq.com/{slug}/123">Apply</a>'
                        for slug in ("otherco", "anotherco", "thirdco", "fourthco"))
    strangers += '<a href="https://job-boards.greenhouse.io/fifthco/jobs/9">Apply</a>'
    net = FakeNet({
        "https://example.com": Page("https://www.example.com/", 200, '<title>Example</title><a href="/jobs">Jobs</a>'),
        "https://www.example.com/jobs": Page("https://www.example.com/jobs", 200, strangers),
    })
    asked = []

    async def verify(ref, texts, site, name):
        asked.append((ref.key, bool(texts)))
        return True                       # would accept anything: the strangers' boards must never be offered

    found = run(find_board(net, "example.com", verify))
    assert found.board is not None and found.board.slug in ("example",)      # only the company's own names
    assert all(key.split(":")[-1] in ("example",) for key, _ in asked)
    assert not any(with_texts for _, with_texts in asked)    # titles on an aggregator page prove nothing

    async def refuse(ref, texts, site, name):
        return False

    found = run(find_board(net, "example.com", refuse))
    assert found.board is None and found.status == "board-not-found" and "other companies" in found.note
    assert run(find_board(net, "example.com")).status == "board-not-found"


def test_a_lone_link_to_another_companys_board_must_pass_the_checks():
    # A real case: a home page with one "Apply →" link to another company's board.
    home = ('<title>Example</title><a href="https://otherco.example">otherco.example</a>'
            '<a href="https://jobs.ashbyhq.com/OtherCo" aria-label="Apply to OtherCo">Apply →</a>')
    net = FakeNet({"https://example.com": Page("https://www.example.com/", 200, home)})
    asked = []

    async def refuse(ref, texts, site, name):
        asked.append(ref.key)
        return False

    found = run(find_board(net, "example.com", refuse))
    assert found.board is None and found.status == "board-not-found" and "OtherCo" in found.note
    assert asked[0] == "ashby:otherco"

    async def accept_otherco(ref, texts, site, name):
        return ref.slug == "OtherCo"     # e.g. its jobs link back to the website, or its titles are on the page

    assert run(find_board(net, "example.com", accept_otherco)).board.key == "ashby:otherco"


def test_a_menu_careers_link_to_an_oddly_named_board_is_the_companys():
    net = FakeNet({"https://example.com": Page("https://example.com/", 200,
                   '<title>Example</title><nav><a href="https://jobs.lever.co/exmpl-hq">Careers</a></nav>')})

    async def refuse(ref, texts, site, name):
        return False

    assert run(find_board(net, "example.com", refuse)).board.key == "lever:exmpl-hq"


def test_a_board_named_after_the_company_beats_a_side_board():
    net = FakeNet({"https://example.com": Page("https://example.com/", 200,
                   '<title>Example</title><a href="https://boards.greenhouse.io/examplecrm">Talent pool</a>')})

    async def verify(ref, texts, site, name):
        return ref.slug == "example"

    found = run(find_board(net, "example.com", verify))
    assert found.board.key == "greenhouse:example" and found.others == ["greenhouse:examplecrm"]
