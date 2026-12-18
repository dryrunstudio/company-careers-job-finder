"""Read one job board through its vendor's official public feed and turn every job into the same row shape."""
from __future__ import annotations

import html as htmllib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .discover import BoardRef, host_of, registered_domain
from .net import Net, Page


async def job_pages_open(net: Net, ref: BoardRef) -> bool:
    """Ashby can list a board's jobs in its feed while the board's own pages are switched off (they answer 404).
    One request per company tells which; the other boards' feeds only list jobs whose pages are public."""
    if ref.vendor != "ashby":
        return True
    page = await net.get(f"https://jobs.ashbyhq.com/{ref.slug}")
    return page.status != 404


FEED_MAX_BYTES = 40_000_000
DESCRIPTION_LIMIT = 30_000
_WS = re.compile(r"[^\S\n]+")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")


class BoardProblem(Exception):
    def __init__(self, status: str, note: str) -> None:
        super().__init__(note)
        self.status, self.note = status, note


@dataclass
class BoardResult:
    company_name: str = ""
    board_url: str = ""
    jobs: list[dict] = field(default_factory=list)


def plain_text(markup: str | None, escaped: bool = False) -> str:
    """Readable text from a job description written in HTML. Paragraphs and list items keep their own lines."""
    if not markup:
        return ""
    if escaped:
        markup = htmllib.unescape(markup)
    markup = re.sub(r"(?i)<br\s*/?>", "\n", markup)
    markup = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|ul|ol)>", "\n", markup)
    markup = re.sub(r"(?i)<li[^>]*>", "\n- ", markup)
    try:
        text = HTMLParser(f"<body>{markup}</body>").body.text(separator="")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", markup)
    text = htmllib.unescape(text).replace("\xa0", " ")
    lines = [_WS.sub(" ", line).strip() for line in text.split("\n")]
    text = _BLANKS.sub("\n\n", "\n".join(lines)).strip()
    return text[:DESCRIPTION_LIMIT]


def iso(value) -> str | None:
    """A posting time as ISO 8601 in UTC, or the date alone when the feed gives only a date."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)):
            stamp = value / 1000 if value > 10_000_000_000 else value
            return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = str(value).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return text
        text = text.replace(" UTC", "+00:00").replace("Z", "+00:00")
        if re.match(r"\d{4}-\d{2}-\d{2} \d", text):
            text = text.replace(" ", "T", 1)
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


def _clean(text) -> str | None:
    text = " ".join(str(text or "").split())
    return text or None


def _workplace(raw) -> str | None:
    text = str(raw or "").lower().replace("_", "-").replace(" ", "-")
    if not text:
        return None
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    if text in ("on-site", "onsite", "in-office", "office", "on-premise"):
        return "on-site"
    return None


def _job(**fields) -> dict:
    row = {"jobId": None, "title": None, "department": None, "team": None, "location": None, "locations": [],
           "country": None, "workplaceType": None, "remote": None, "employmentType": None, "salary": None,
           "postedAt": None, "updatedAt": None, "jobUrl": None, "applyUrl": None, "description": None}
    row.update(fields)
    row["jobId"] = str(row["jobId"]) if row["jobId"] is not None else None
    row["title"] = _clean(row["title"])
    row["locations"] = [loc for loc in dict.fromkeys(_clean(loc) for loc in row["locations"] or []) if loc]
    if row["location"] is None and row["locations"]:
        row["location"] = row["locations"][0]
    if row["location"] and not row["locations"]:
        row["locations"] = [row["location"]]
    if row["remote"] is None and row["workplaceType"]:
        row["remote"] = row["workplaceType"] == "remote"
    return row


def _salary(low, high, currency, period) -> str | None:
    def money(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return f"{value:,.0f}" if value >= 100 else f"{value:,.2f}"
    low, high = money(low), money(high)
    if not low and not high:
        return None
    span = f"{low} - {high}" if low and high and low != high else (low or high)
    unit = {"year": "per year", "yearly": "per year", "per-year-salary": "per year", "month": "per month",
            "monthly": "per month", "hour": "per hour", "hourly": "per hour", "per-hour-wage": "per hour"}.get(
        str(period or "").lower(), str(period or "").lower() or None)
    return " ".join(part for part in (str(currency or "").upper() or None, span, unit) if part)


def _problem(page: Page, vendor_name: str) -> BoardProblem:
    if page.error == "robots":
        return BoardProblem("robots-disallowed", f"{vendor_name}'s robots.txt asks automated visitors to stay out of this feed.")
    if page.error == "too large":
        return BoardProblem("error", f"The {vendor_name} feed is larger than {FEED_MAX_BYTES // 1_000_000} MB.")
    if page.blocked:
        return BoardProblem("blocked", f"{vendor_name} refused the request (HTTP {page.status}).")
    if page.status in (404, 410):
        return BoardProblem("board-not-found", f"No {vendor_name} board under this name.")
    if page.error:
        return BoardProblem("unreachable", f"The {vendor_name} feed could not be opened ({page.error}).")
    return BoardProblem("unreachable", f"The {vendor_name} feed answered with HTTP {page.status}.")


async def _json(net: Net, url: str, vendor_name: str):
    page = await net.get(url, max_bytes=FEED_MAX_BYTES, accept="application/json")
    if not page.ok:
        raise _problem(page, vendor_name)
    try:
        return page.json()
    except (json.JSONDecodeError, ValueError):
        raise BoardProblem("error", f"The {vendor_name} feed did not answer with readable data.") from None


async def read_greenhouse(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    api = f"https://boards-api{'.eu' if ref.region else ''}.greenhouse.io/v1/boards/{ref.slug}"
    data = await _json(net, api + "/jobs" + ("?content=true" if descriptions else ""), "Greenhouse")
    jobs = []
    for item in data.get("jobs") or []:
        offices = [office.get("name") for office in item.get("offices") or [] if office.get("name")]
        location = (item.get("location") or {}).get("name")
        jobs.append(_job(
            jobId=item.get("id"), title=item.get("title"),
            department=", ".join(d["name"] for d in item.get("departments") or [] if d.get("name")) or None,
            location=_clean(location), locations=[location] + offices if location else offices,
            workplaceType=_workplace(location) if location and "remote" in location.lower() else None,
            postedAt=iso(item.get("first_published")) or iso(item.get("updated_at")), updatedAt=iso(item.get("updated_at")),
            jobUrl=item.get("absolute_url"), applyUrl=item.get("absolute_url"),
            description=plain_text(item.get("content"), escaped=True) if descriptions else None))
    name = next((item.get("company_name") for item in data.get("jobs") or [] if item.get("company_name")), "")
    if not name:
        try:
            name = (await _json(net, api, "Greenhouse")).get("name") or ""
        except BoardProblem:
            name = ""
    host = "job-boards.eu.greenhouse.io" if ref.region else "job-boards.greenhouse.io"
    return BoardResult(name, f"https://{host}/{ref.slug}", jobs)


async def board_belongs_to(net: Net, ref: BoardRef, texts: list[str], site_domain: str, site_title: str = "") -> bool:
    """For a guessed board: True when its job links point to the company's website, when the board's own company name
    is the website's name, or when enough of its job titles are written on the company's own careers pages."""
    from .discover import page_texts_match, same_company
    try:
        result = await read_board(net, ref, descriptions=False)
    except BoardProblem:
        return False
    if not result.jobs:
        return False
    links = [job.get("jobUrl") or "" for job in result.jobs[:50]]
    if any(registered_domain(host_of(link)) == site_domain for link in links if link):
        return True
    if result.company_name and same_company(result.company_name, site_title, site_domain):
        return True
    return page_texts_match([job.get("title") or "" for job in result.jobs], texts)


async def read_lever(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    regions = [ref.region] if ref.region else ["", "eu"]
    for region in regions:
        try:
            data = await _json(net, f"https://api{'.eu' if region else ''}.lever.co/v0/postings/{ref.slug}?mode=json", "Lever")
            break
        except BoardProblem as problem:
            if problem.status != "board-not-found" or region == regions[-1]:
                raise
    jobs = []
    for item in data if isinstance(data, list) else []:
        cats = item.get("categories") or {}
        salary = item.get("salaryRange") or {}
        text = None
        if descriptions:
            parts = [item.get("descriptionPlain") or plain_text(item.get("description"))]
            for block in item.get("lists") or []:
                parts.append(f"{block.get('text', '')}\n{plain_text(block.get('content'))}")
            parts.append(item.get("additionalPlain") or plain_text(item.get("additional")))
            text = "\n\n".join(part.strip() for part in parts if part and part.strip())[:DESCRIPTION_LIMIT]
        jobs.append(_job(
            jobId=item.get("id"), title=item.get("text"), department=_clean(cats.get("department")),
            team=_clean(cats.get("team")), location=_clean(cats.get("location")),
            locations=cats.get("allLocations") or ([cats["location"]] if cats.get("location") else []),
            country=item.get("country"), workplaceType=_workplace(item.get("workplaceType")),
            employmentType=_clean(cats.get("commitment")),
            salary=_salary(salary.get("min"), salary.get("max"), salary.get("currency"), salary.get("interval")),
            postedAt=iso(item.get("createdAt")), jobUrl=item.get("hostedUrl"), applyUrl=item.get("applyUrl"),
            description=text))
    host = "jobs.eu.lever.co" if region else "jobs.lever.co"
    return BoardResult("", f"https://{host}/{ref.slug}", jobs)


async def read_ashby(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    data = await _json(net, f"https://api.ashbyhq.com/posting-api/job-board/{ref.slug}?includeCompensation=true", "Ashby")
    jobs = []
    for item in data.get("jobs") or []:
        if item.get("isListed") is False:
            continue
        locations = [item.get("location")] + [extra.get("location") for extra in item.get("secondaryLocations") or []]
        country = ((item.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        workplace = _workplace(item.get("workplaceType")) or ("remote" if item.get("isRemote") else None)
        pay = (item.get("compensation") or {})
        jobs.append(_job(
            jobId=item.get("id"), title=item.get("title"), department=_clean(item.get("department")),
            team=_clean(item.get("team")), location=_clean(item.get("location")), locations=locations, country=country,
            workplaceType=workplace, remote=bool(item.get("isRemote")) if item.get("isRemote") is not None else None,
            employmentType=_clean(re.sub(r"(?<=[a-z])(?=[A-Z])", "-", item.get("employmentType") or "")),
            salary=_clean(pay.get("compensationTierSummary") or pay.get("scrapeableCompensationSalarySummary")),
            postedAt=iso(item.get("publishedAt")), jobUrl=item.get("jobUrl"), applyUrl=item.get("applyUrl"),
            description=(item.get("descriptionPlain") or plain_text(item.get("descriptionHtml")))[:DESCRIPTION_LIMIT]
            if descriptions else None))
    return BoardResult("", f"https://jobs.ashbyhq.com/{ref.slug}", jobs)


async def read_workable(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    data = await _json(net, f"https://apply.workable.com/api/v1/widget/accounts/{ref.slug}"
                            + ("?details=true" if descriptions else ""), "Workable")
    jobs = []
    for item in data.get("jobs") or []:
        places = []
        for place in item.get("locations") or []:
            if place.get("hidden"):
                continue
            places.append(", ".join(part for part in (place.get("city"), place.get("region"), place.get("country")) if part))
        first = ", ".join(part for part in (item.get("city"), item.get("state"), item.get("country")) if part)
        jobs.append(_job(
            jobId=item.get("shortcode"), title=item.get("title"), department=_clean(item.get("department")),
            team=_clean(item.get("function")), location=first or None, locations=places or ([first] if first else []),
            country=_clean(item.get("country")), workplaceType="remote" if item.get("telecommuting") else None,
            remote=bool(item.get("telecommuting")), employmentType=_clean(item.get("employment_type")),
            postedAt=iso(item.get("published_on") or item.get("created_at")),
            jobUrl=item.get("url") or item.get("shortlink"), applyUrl=item.get("application_url"),
            description=plain_text(item.get("description")) if descriptions else None))
    return BoardResult(data.get("name") or "", f"https://apply.workable.com/{ref.slug}/", jobs)


async def read_recruitee(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    data = await _json(net, f"https://{ref.slug}.recruitee.com/api/offers/", "Recruitee")
    jobs, name = [], ""
    for item in data.get("offers") or []:
        if item.get("status") not in (None, "published"):
            continue
        name = name or item.get("company_name") or ""
        places = [", ".join(part for part in (loc.get("city"), loc.get("country")) if part) for loc in item.get("locations") or []]
        workplace = "remote" if item.get("remote") else "hybrid" if item.get("hybrid") else "on-site" if item.get("on_site") else None
        pay = item.get("salary") or {}
        text = None
        if descriptions:
            text = "\n\n".join(part for part in (plain_text(item.get("description")), plain_text(item.get("requirements"))) if part)
        jobs.append(_job(
            jobId=item.get("id"), title=item.get("title"), department=_clean(item.get("department")),
            location=_clean(item.get("location")), locations=places, country=_clean(item.get("country")),
            workplaceType=workplace, employmentType=_clean((item.get("employment_type_code") or "").replace("_", " ")),
            salary=_salary(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("period")),
            postedAt=iso(item.get("published_at") or item.get("created_at")), updatedAt=iso(item.get("updated_at")),
            jobUrl=item.get("careers_url"), applyUrl=item.get("careers_apply_url"), description=text))
    return BoardResult(name, f"https://{ref.slug}.recruitee.com/", jobs)


async def read_personio(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    page = None
    for tld in ("de", "com"):
        page = await net.get(f"https://{ref.slug}.jobs.personio.{tld}/xml?language=en", max_bytes=FEED_MAX_BYTES,
                             accept="application/xml,text/xml")
        if page.ok or page.status not in (404, 410):
            break
    if not page.ok:
        raise _problem(page, "Personio")
    try:
        root = ET.fromstring(page.text.encode("utf-8"))
    except ET.ParseError:
        raise BoardProblem("error", "The Personio feed did not answer with readable data.") from None
    base = page.url.split("/xml")[0]
    jobs, name = [], ""
    for item in root.iter("position"):
        get = lambda tag: (item.findtext(tag) or "").strip() or None      # noqa: E731
        name = name or get("subcompany") or ""
        offices = [get("office")] + [(node.text or "").strip() for node in item.findall("additionalOffices/office")]
        text = None
        if descriptions:
            parts = []
            for block in item.findall("jobDescriptions/jobDescription"):
                heading, body = (block.findtext("name") or "").strip(), plain_text(block.findtext("value"))
                parts.append(f"{heading}\n{body}".strip())
            text = "\n\n".join(part for part in parts if part)[:DESCRIPTION_LIMIT]
        schedule = " ".join(part for part in (get("schedule"), get("employmentType")) if part)
        jobs.append(_job(
            jobId=get("id"), title=get("name"), department=_clean(get("department")), team=_clean(get("recruitingCategory")),
            location=_clean(get("office")), locations=[office for office in offices if office],
            employmentType=_clean(schedule.replace("_", " ")), postedAt=iso(get("createdAt")),
            jobUrl=f"{base}/job/{get('id')}", applyUrl=f"{base}/job/{get('id')}#apply", description=text))
    return BoardResult(name, base + "/", jobs)


async def read_breezy(net: Net, ref: BoardRef, descriptions: bool) -> BoardResult:
    data = await _json(net, f"https://{ref.slug}.breezy.hr/json", "Breezy HR")
    jobs, name = [], ""
    for item in data if isinstance(data, list) else []:
        name = name or (item.get("company") or {}).get("name") or ""
        places = []
        for loc in item.get("locations") or [item.get("location") or {}]:
            places.append(", ".join(part for part in (loc.get("city"), (loc.get("state") or {}).get("name"),
                                                      (loc.get("country") or {}).get("name")) if part))
        loc = item.get("location") or {}
        jobs.append(_job(
            jobId=item.get("id"), title=item.get("name"), department=_clean(item.get("department")),
            location=_clean(loc.get("name")) or (places[0] if places else None), locations=places,
            country=_clean((loc.get("country") or {}).get("name")), workplaceType="remote" if loc.get("is_remote") else None,
            remote=bool(loc.get("is_remote")) if loc.get("is_remote") is not None else None,
            employmentType=_clean((item.get("type") or {}).get("name")), salary=_clean(item.get("salary")),
            postedAt=iso(item.get("published_date")), jobUrl=item.get("url"),
            applyUrl=(item.get("url") + "/apply") if item.get("url") else None))
    return BoardResult(name, f"https://{ref.slug}.breezy.hr/", jobs)


READERS = {"greenhouse": read_greenhouse, "lever": read_lever, "ashby": read_ashby, "workable": read_workable,
           "recruitee": read_recruitee, "personio": read_personio, "breezy": read_breezy}


async def read_board(net: Net, ref: BoardRef, descriptions: bool = True) -> BoardResult:
    return await READERS[ref.vendor](net, ref, descriptions)
