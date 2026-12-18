"""Find a company's job board: from a board link given directly, or from the company's website and careers page."""
from __future__ import annotations

import html as htmllib
import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlsplit

import tldextract
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .net import Net, Page

_TLD = tldextract.TLDExtract(suffix_list_urls=())          # the bundled list; no download at run time

# Board software we read, with the official public feed each one offers.
READABLE = ("greenhouse", "lever", "ashby", "workable", "recruitee", "personio", "breezy")
NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable", "recruitee": "Recruitee",
         "personio": "Personio", "breezy": "Breezy HR", "smartrecruiters": "SmartRecruiters", "pinpoint": "Pinpoint",
         "workday": "Workday", "icims": "iCIMS", "taleo": "Oracle Taleo", "successfactors": "SAP SuccessFactors",
         "jobvite": "Jobvite", "bamboohr": "BambooHR", "teamtailor": "Teamtailor", "jazzhr": "JazzHR",
         "rippling": "Rippling", "adp": "ADP", "oracle": "Oracle Recruiting Cloud", "ukg": "UKG", "paylocity": "Paylocity",
         "dayforce": "Dayforce", "join": "JOIN", "homerun": "Homerun", "factorial": "Factorial", "comeet": "Comeet",
         "freshteam": "Freshteam", "gem": "Gem", "dover": "Dover", "welcomekit": "Welcome to the Jungle",
         "softgarden": "softgarden", "dvinci": "d.vinci", "jobylon": "Jobylon", "manatal": "Manatal", "zoho": "Zoho Recruit"}

_SLUG = r"([A-Za-z0-9][A-Za-z0-9_.\-]{0,80})"
_NOT_SLUGS = {"embed", "api", "j", "jobs", "job", "v1", "v0", "assets", "static", "careers", "search", "favicon.ico",
              "robots.txt", "en", "de", "fr", "es", "posting-api", "job-board", "apply", "www"}
# (vendor, host pattern, path pattern or None). The slug is in group 1 of whichever pattern holds it.
_HOST_SLUG = [
    ("recruitee", re.compile(r"^" + _SLUG + r"\.recruitee\.com$")),
    ("personio", re.compile(r"^" + _SLUG + r"\.jobs\.personio\.(?:de|com)$")),
    ("breezy", re.compile(r"^" + _SLUG + r"\.breezy\.hr$")),
    ("workable", re.compile(r"^" + _SLUG + r"\.workable\.com$")),
    ("pinpoint", re.compile(r"^" + _SLUG + r"\.pinpointhq\.com$")),
    ("bamboohr", re.compile(r"^" + _SLUG + r"\.bamboohr\.com$")),
    ("teamtailor", re.compile(r"^" + _SLUG + r"\.teamtailor\.com$")),
    ("jazzhr", re.compile(r"^" + _SLUG + r"\.applytojob\.com$")),
    ("homerun", re.compile(r"^" + _SLUG + r"\.homerun\.co$")),
    ("factorial", re.compile(r"^" + _SLUG + r"\.factorialhr\.com$")),
    ("freshteam", re.compile(r"^" + _SLUG + r"\.freshteam\.com$")),
    ("softgarden", re.compile(r"^" + _SLUG + r"\.softgarden\.io$")),
    ("manatal", re.compile(r"^" + _SLUG + r"\.careers-page\.com$")),
    ("zoho", re.compile(r"^" + _SLUG + r"\.zohorecruit\.(?:com|eu|in)$")),
]
_HOST_PATH_SLUG = [
    ("greenhouse", re.compile(r"^(?:boards|job-boards)(\.eu)?\.greenhouse\.io$"), re.compile(r"^/" + _SLUG)),
    ("greenhouse", re.compile(r"^(?:boards-)?api(\.eu)?\.greenhouse\.io$"), re.compile(r"^/v1/boards/" + _SLUG)),
    ("lever", re.compile(r"^jobs(\.eu)?\.lever\.co$"), re.compile(r"^/" + _SLUG)),
    ("lever", re.compile(r"^api(\.eu)?\.lever\.co$"), re.compile(r"^/v0/postings/" + _SLUG)),
    ("ashby", re.compile(r"^jobs\.ashbyhq\.com$"), re.compile(r"^/" + _SLUG)),
    ("ashby", re.compile(r"^api\.ashbyhq\.com$"), re.compile(r"^/posting-api/job-board/" + _SLUG)),
    ("workable", re.compile(r"^apply\.workable\.com$"), re.compile(r"^/" + _SLUG)),
    ("workable", re.compile(r"^(?:www\.)?workable\.com$"), re.compile(r"^/api/accounts/" + _SLUG)),
    ("smartrecruiters", re.compile(r"^(?:jobs|careers)\.smartrecruiters\.com$"), re.compile(r"^/" + _SLUG)),
    ("jobvite", re.compile(r"^jobs\.jobvite\.com$"), re.compile(r"^/" + _SLUG)),
    ("join", re.compile(r"^join\.com$"), re.compile(r"^/companies/" + _SLUG)),
    ("comeet", re.compile(r"^(?:www\.)?comeet\.com$"), re.compile(r"^/jobs/" + _SLUG)),
    ("gem", re.compile(r"^jobs\.gem\.com$"), re.compile(r"^/" + _SLUG)),
    ("dover", re.compile(r"^app\.dover\.com$"), re.compile(r"^/jobs/" + _SLUG)),
    ("welcomekit", re.compile(r"^(?:www\.)?welcometothejungle\.com$"), re.compile(r"^/[a-z]{2}/companies/" + _SLUG)),
    ("jobylon", re.compile(r"^emp\.jobylon\.com$"), re.compile(r"^/companies/" + _SLUG)),
]
# Board software we recognise but do not read (no official public feed, or no slug in the address).
_HOST_ONLY = [
    ("workday", re.compile(r"\.(?:myworkdayjobs|myworkdaysite)\.com$|^wd\d+\.myworkday")),
    ("icims", re.compile(r"\.icims\.com$")),
    ("taleo", re.compile(r"\.taleo\.net$")),
    ("successfactors", re.compile(r"\.successfactors\.(?:com|eu)$|^jobs\.sap\.com$|\.sapsf\.(?:com|eu)$")),
    ("rippling", re.compile(r"^ats\.rippling\.com$")),
    ("adp", re.compile(r"^(?:workforcenow|myjobs|recruiting)\.adp\.com$")),
    ("oracle", re.compile(r"\.oraclecloud\.com$")),
    ("ukg", re.compile(r"\.ultipro\.com$|\.ukg\.net$")),
    ("paylocity", re.compile(r"^recruiting\.paylocity\.com$")),
    ("dayforce", re.compile(r"^jobs\.dayforcehcm\.com$")),
    ("dvinci", re.compile(r"\.dvinci-hr\.com$|\.dvinci\.de$")),
]
_URL_IN_TEXT = re.compile(r"(?:https?:)?//[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?::\d+)?(?:/[^\s\"'<>()\\\]\[{}|^`]*)?")
_GH_FOR = re.compile(r"greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s<>]*?&)?for=([A-Za-z0-9_\-]+)", re.I)

CAREER_WORDS = ("careers", "career", "jobs", "job openings", "open positions", "open roles", "openings", "vacancies",
                "join us", "join our team", "join the team", "work with us", "work for us", "we're hiring", "we are hiring",
                "hiring", "karriere", "stellenangebote", "offene stellen", "stellen", "jobs & karriere", "emplois",
                "carrières", "carrieres", "recrutement", "rejoignez-nous", "nous rejoindre", "empleo", "trabaja con nosotros",
                "open positions", "view open positions", "view all jobs", "see all jobs", "all jobs", "search jobs", "view jobs", "see open roles", "view open roles", "explore roles", "browse jobs", "current openings", "see openings", "view openings", "find your role", "carreras", "lavora con noi", "carriere", "posizioni aperte", "vacatures", "werken bij", "vagas",
                "trabalhe conosco", "kariera", "praca", "jobb", "karriär", "lediga jobb", "job", "työpaikat", "ura")
_PATH_MARKS = re.compile(r"/(?:careers?|jobs?|positions|roles|listings|join(?:-us)?|vacanc(?:y|ies)|karriere|stellen(?:angebote)?|emplois?|"
                         r"carrieres?|empleos?|vacatures|werken-bij|work-with-us|hiring|open-positions|openings|"
                         r"opportunities|recruitment|trabaja-con-nosotros|lavora-con-noi|vagas)(?:[/?#._\-]|$)", re.I)
FALLBACK_PATHS = ("/careers", "/jobs")
# A site's own menu link to its jobs reads like this. "Apply", a job title or another company's name does not.
NAV_WORDS = {"careers", "career", "jobs", "join us", "join our team", "join the team", "we're hiring", "we are hiring",
             "we’re hiring", "open positions", "open roles", "work with us", "work for us", "hiring", "karriere",
             "stellenangebote", "emplois", "carrières", "carrieres", "vacatures", "werken bij", "lavora con noi"}


def nav_board_keys(page_html: str) -> set[str]:
    """Readable boards a page links to from a menu-style link labelled "Careers", "Jobs", "Join us" and the like."""
    try:
        tree = HTMLParser(page_html)
    except Exception:
        return set()
    keys = set()
    for anchor in tree.css("a[href]"):
        ref = board_from_url((anchor.attributes.get("href") or "").strip())
        if ref is None or not ref.readable:
            continue
        label = " ".join((anchor.text(separator=" ") or "").split()).casefold().rstrip(" →›>»")
        label = label or (anchor.attributes.get("aria-label") or "").casefold().strip()
        if label in NAV_WORDS:
            keys.add(ref.key)
    return keys


@dataclass
class BoardRef:
    vendor: str
    slug: str = ""
    region: str = ""          # "eu" for the European Greenhouse and Lever hosts
    url: str = ""
    matched: bool = False     # True when the website does not link to the board and it was matched instead

    @property
    def readable(self) -> bool:
        return self.vendor in READABLE and bool(self.slug)

    @property
    def key(self) -> str:
        return f"{self.vendor}:{self.region + ':' if self.region else ''}{self.slug.lower()}"

    @property
    def name(self) -> str:
        return NAMES.get(self.vendor, self.vendor)


@dataclass
class Found:
    board: BoardRef | None = None
    status: str = ""                     # set when no board could be read: see main.STATUSES
    note: str = ""
    website: str = ""                    # the company website that was read, when the input was one
    company_name: str = ""
    careers_page: str = ""
    others: list[str] = field(default_factory=list)


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def registered_domain(host: str) -> str:
    parts = _TLD(host)
    return f"{parts.domain}.{parts.suffix}" if parts.suffix else parts.domain


def board_from_url(url: str) -> BoardRef | None:
    """The job board an address points to, or None when it is not a board address we know."""
    if url.startswith("//"):
        url = "https:" + url
    host = host_of(url)
    if not host:
        return None
    path = urlsplit(url).path or "/"
    if host.endswith("greenhouse.io") and "for=" in url:
        found = _GH_FOR.search(url)
        if found:
            return BoardRef("greenhouse", found.group(1), "eu" if ".eu." in host else "", url)
    for vendor, pattern in _HOST_SLUG:
        found = pattern.match(host)
        if found and found.group(1).lower() not in ("www", "api", "jobs", "careers", "app", "apply"):
            return BoardRef(vendor, found.group(1), "", url)
    for vendor, host_pattern, path_pattern in _HOST_PATH_SLUG:
        host_found = host_pattern.match(host)
        if not host_found:
            continue
        found = path_pattern.match(path)
        region = "eu" if host_found.groups() and host_found.group(1) else ""
        if found and found.group(1).lower() not in _NOT_SLUGS:
            return BoardRef(vendor, found.group(1), region, url)
        return BoardRef(vendor, "", region, url)        # a board host with no company in the address
    for vendor, pattern in _HOST_ONLY:
        if pattern.search(host):
            return BoardRef(vendor, "", "", url)
    return None


def boards_in_html(text: str, base_url: str = "") -> list[BoardRef]:
    """Every job-board address written in a page: links, frames, embed scripts and plain text. Most mentioned first."""
    text = htmllib.unescape(text.replace("\\/", "/"))
    refs: list[BoardRef] = []
    for found in _GH_FOR.finditer(text):
        refs.append(BoardRef("greenhouse", found.group(1), "", "https://boards.greenhouse.io/" + found.group(1)))
    for raw in _URL_IN_TEXT.findall(text):
        ref = board_from_url(urljoin(base_url or "https://x.invalid/", raw))
        if ref is not None:
            refs.append(ref)
    counts = Counter((ref.vendor, ref.slug.lower(), ref.region) for ref in refs)
    best: dict[tuple, BoardRef] = {}
    for ref in refs:
        best.setdefault((ref.vendor, ref.slug.lower(), ref.region), ref)
    # Boards we can read, with a company in the address, come first; then the most mentioned.
    return sorted(best.values(), key=lambda ref: (not ref.readable, not ref.slug,
                                                  -counts[(ref.vendor, ref.slug.lower(), ref.region)]))


def mentions_greenhouse_ids(text: str) -> bool:
    """Job links like /jobs?gh_jid=123 mean the site shows Greenhouse jobs on its own pages."""
    return "gh_jid=" in text


def careers_links(page_html: str, page_url: str) -> list[str]:
    """Links on a page that most likely lead to the careers page, best first. Same company only."""
    try:
        tree = HTMLParser(page_html)
    except Exception:
        return []
    site = registered_domain(host_of(page_url))
    scored: dict[str, int] = {}
    for anchor in tree.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urljoin(page_url, href).split("#")[0]
        host = host_of(url)
        if not host or registered_domain(host) != site:
            if board_from_url(url) is None:
                continue
        label = " ".join((anchor.text(separator=" ") or "").split()).lower()
        label = label or (anchor.attributes.get("aria-label") or anchor.attributes.get("title") or "").lower()
        score = 0
        if label in CAREER_WORDS:
            score += 10
        elif any(word in label for word in CAREER_WORDS if len(word) > 3):
            score += 5
        if _PATH_MARKS.search(urlsplit(url).path or ""):
            score += 6
        if host.split(".")[0] in ("careers", "jobs", "karriere", "career", "join", "work"):
            score += 6
        if board_from_url(url) is not None:
            score += 12
        if score and len(label) < 60:
            scored[url] = max(scored.get(url, 0), score)
    return [url for url, _ in sorted(scored.items(), key=lambda item: -item[1])]


def site_name(page_html: str) -> str:
    try:
        tree = HTMLParser(page_html)
    except Exception:
        return ""
    node = tree.css_first('meta[property="og:site_name"]')
    if node and (node.attributes.get("content") or "").strip():
        return node.attributes["content"].strip()[:120]
    title = tree.css_first("title")
    text = " ".join((title.text() if title else "").split())
    parts = [part.strip() for part in re.split(r"\s[|\-–—:·•]\s|:\s", text) if part.strip()]
    if not parts:
        return ""
    generic = ("home", "homepage", "welcome", "startseite", "accueil", "inicio")
    parts = [part for part in parts if part.lower() not in generic] or parts
    return min(parts, key=len)[:120] if len(parts) > 1 else parts[0][:120]


def guess_slugs(website_host: str) -> list[str]:
    label = _TLD(website_host).domain.lower()
    if not label:
        return []
    out = [label]
    if "-" in label:
        out.append(label.replace("-", ""))
    return out


def _page_problem(page: Page) -> tuple[str, str]:
    if page.error == "robots":
        return "robots-disallowed", "The website's robots.txt asks automated visitors to stay out of this page."
    if page.blocked:
        return "blocked", f"The website refused automated visitors (HTTP {page.status})."
    if page.error:
        return "unreachable", f"The website could not be opened ({page.error})."
    return "unreachable", f"The website answered with HTTP {page.status}."


def page_texts_match(titles: list[str], texts: list[str]) -> bool:
    """True when enough of a board's job titles are written on the company's own pages to be sure it is theirs."""
    wanted = sorted({" ".join(title.split()).casefold() for title in titles if title and len(title.strip()) >= 10})
    if not wanted:
        return False
    blob = " ".join(htmllib.unescape(text.replace("\\u0026", "&").replace("\\/", "/")) for text in texts)
    blob = " ".join(blob.split()).casefold()
    hits = sum(1 for title in wanted if title in blob)
    return hits >= 3 or (hits >= 2 and hits * 2 >= len(wanted)) or (len(wanted) <= 2 and hits == len(wanted))


async def find_board(net: Net, raw: str, verify=None) -> Found:
    """Work out which job board one input points to.

    `verify(ref, texts, site_domain)` is an async check, from boards.py, that a guessed board really belongs to the
    company: its jobs link back to the website, or its job titles are written on the company's own careers pages.
    Guessing is used only when the careers pages show jobs but do not name the board.
    """
    text = (raw or "").strip().strip("\"'<> ")
    url = text if re.match(r"^https?://", text, re.I) else "https://" + text.lstrip("/")
    host = host_of(url)
    if not host or "." not in host or " " in text:
        return Found(status="not-a-web-address", note="This line is not a web address.")
    direct = board_from_url(url)
    if direct is not None:
        if direct.readable:
            return Found(board=direct)
        return Found(board=direct, status="unsupported-board", note=_unsupported_note(direct))
    found = Found(website=url)
    home = await net.get(url)
    if not home.ok and home.error in ("no connection", "certificate problem") and host.count(".") == 1:
        home = await net.get(url.replace("://" + host, "://www." + host, 1))
    if not home.ok:
        found.status, found.note = _page_problem(home)
        return found
    found.website = home.url
    found.company_name = site_name(home.text)
    pages = [home]
    refs = boards_in_html(home.text, home.url)
    opened = {home.url.rstrip("/")}
    site = registered_domain(host_of(home.url))
    trusted = nav_board_keys(home.text)          # boards the site's own menu calls "Careers" / "Jobs", or redirects to

    async def open_page(link: str) -> Page | None:
        if link.rstrip("/") in opened or len(opened) >= 7:
            return None
        opened.add(link.rstrip("/"))
        ref = board_from_url(link)
        if ref is not None:                       # a link straight to a board: no need to open it
            refs.insert(0, ref)
            return None
        page = await net.get(link)
        if not page.ok:
            return None
        opened.add(page.url.rstrip("/"))
        ref = board_from_url(page.url)            # the link redirected straight to a board
        if ref is not None:
            refs.insert(0, ref)
            if registered_domain(host_of(link)) == site and ref.readable:
                trusted.add(ref.key)              # the company's own address sends visitors to this board
        pages.append(page)
        refs.extend(boards_in_html(page.text, page.url))
        trusted.update(nav_board_keys(page.text))
        return page

    if not any(ref.readable for ref in refs):
        for link in careers_links(home.text, home.url) + [urljoin(home.url, path) for path in FALLBACK_PATHS]:
            if any(ref.readable for ref in refs) or len(pages) >= 3:
                break
            page = await open_page(link)
            if page is not None:
                found.careers_page = found.careers_page or page.url
    if not any(ref.readable for ref in refs) and len(pages) > 1:
        for link in careers_links(pages[1].text, pages[1].url)[:3]:       # one level further: "See open roles"
            if any(ref.readable for ref in refs):
                break
            await open_page(link)
    readable = [ref for ref in refs if ref.readable]
    texts = [page.text for page in pages]
    if readable:
        primary = await _pick_linked(found, readable, trusted, texts, verify, site)
        if primary is not None:
            found.board = primary
            found.others = sorted({ref.key for ref in readable} - {primary.key})
            return found
        distinct = sorted({ref.key for ref in readable})
        found.status = "board-not-found"
        if len(distinct) > 1:
            found.note = (f"The website links to {len(distinct)} job boards of other companies (it lists other "
                          "companies' jobs), and none of them is shown to be its own.")
        else:
            found.note = (f"The website links to the {readable[0].name} board \"{readable[0].slug}\", but nothing shows it "
                          "is this company's own board, so it was not read.")
        return found
    if verify is not None and (len(pages) > 1 or any(mentions_greenhouse_ids(t) for t in texts)):
        guessed = await _guess(found, texts, verify)
        if guessed is not None:
            found.board = guessed
            return found
    known = [ref for ref in refs if ref.vendor]
    if known:
        found.board = known[0]
        found.status, found.note = "unsupported-board", _unsupported_note(known[0])
        return found
    found.status = "board-not-found"
    found.note = ("No job board found on the website or its careers page. The company may list jobs only on its own "
                  "pages, on a job site, or not at all.")
    return found


async def _pick_linked(found: Found, readable: list[BoardRef], trusted: set[str], texts: list[str], verify,
                       site: str) -> BoardRef | None:
    """Which of the boards the company's pages link to is the company's own, or None.

    A board named after the company is its own. So is the one board its menu calls "Careers" or "Jobs", or its own
    careers address redirects to. Any other linked board must pass `verify` (its jobs link to the website, its
    company name is the website's, or its job titles are on the careers pages). A page linking to several boards
    lists other companies' jobs: those links prove nothing, and only a board named after the company can win there.
    """
    own_slugs = _slugs(found)
    primary = next((ref for ref in readable if ref.slug.lower() in own_slugs), None)
    if primary is not None:
        return primary
    by_key = {ref.key: ref for ref in readable}
    menu = [key for key in trusted if key in by_key]
    if len(menu) == 1:
        return by_key[menu[0]]
    if len(by_key) == 1:
        only = readable[0]
        if verify is None or await verify(only, texts, site, found.company_name):
            return only
        return await _guess(found, texts, verify, vendors=[only.vendor])
    if verify is None:
        return None
    return await _guess(found, texts, verify, aggregator=True)


def _slugs(found: Found) -> list[str]:
    slugs = guess_slugs(host_of(found.website))
    name_slug = re.sub(r"[^a-z0-9]+", "", (found.company_name or "").casefold())
    if name_slug and name_slug not in slugs and len(name_slug) <= 40:
        slugs.append(name_slug)
    return slugs


def same_company(board_name: str, site_title: str, site_host: str) -> bool:
    """True when the name a board gives for its company is the website's own name (legal endings ignored)."""
    def norm(text: str) -> str:
        text = re.sub(r"\b(inc|llc|ltd|limited|gmbh|corp|corporation|co|company|sa|ag|bv|plc|the|se|sas|srl|oy|ab)\b\.?",
                      "", (text or "").casefold())
        return re.sub(r"[^a-z0-9]+", "", text)
    board = norm(board_name)
    return bool(board) and len(board) >= 3 and board in {norm(site_title), norm(_TLD(site_host).domain)}


async def _guess(found: Found, texts: list[str], verify, vendors: list[str] | None = None,
                 aggregator: bool = False) -> BoardRef | None:
    site_host = host_of(found.website)
    slugs = _slugs(found)
    blob = " ".join(texts).casefold()
    if aggregator:
        # The pages list other companies' jobs, so job titles written on them prove nothing about a guessed board.
        texts, blob = [], ""
    if vendors is None:
        vendors = ["greenhouse", "ashby", "lever"]
        vendors.sort(key=lambda vendor: {"greenhouse": "greenhouse" not in blob and "gh_jid" not in blob,
                                         "ashby": "ashby" not in blob, "lever": "lever" not in blob}[vendor])
    site = registered_domain(site_host)
    for vendor in vendors:
        if vendor not in ("greenhouse", "ashby", "lever"):
            continue
        for slug in slugs[:2]:
            ref = BoardRef(vendor, slug, "", "")
            if await verify(ref, texts, site, found.company_name):
                ref.matched = True
                ref.url = {"greenhouse": f"https://job-boards.greenhouse.io/{slug}", "ashby": f"https://jobs.ashbyhq.com/{slug}",
                           "lever": f"https://jobs.lever.co/{slug}"}[vendor]
                return ref
    return None


def _unsupported_note(ref: BoardRef) -> str:
    if ref.vendor in ("smartrecruiters", "pinpoint"):
        return f"Jobs are on {ref.name}. Its robots.txt asks automated visitors to stay out, so they are not read."
    if ref.vendor in READABLE:
        return f"Jobs are on {ref.name}, but the address does not say which company's board it is."
    return f"Jobs are on {ref.name}, which this tool does not read yet."
