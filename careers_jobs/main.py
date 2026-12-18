"""Apify entry point: read the input, find each company's job board, save one row per open job."""
from __future__ import annotations

import asyncio
import hashlib
import re
import zlib
from datetime import datetime, timedelta, timezone

from apify import Actor, Event

from . import __version__
from .boards import BoardProblem, board_belongs_to, job_pages_open, read_board
from .discover import find_board
from .net import Net

EVENT = "job-listing"                   # the pay-per-event name; its price is set in Apify Console
STATE_KEY = "STATE"
MEMORY_STORE = "careers-job-finder-memory"
MEMORY_SHARDS = 16
COMPANY_TIMEOUT = 240                   # seconds for one company, polite waits between requests included
STATUSES = ("open-job", "no-open-jobs", "no-matching-jobs", "no-new-jobs", "board-not-found", "unsupported-board",
            "robots-disallowed", "blocked", "unreachable", "not-a-web-address", "error")
JOB_FIELDS = ("jobId", "title", "department", "team", "location", "locations", "country", "workplaceType", "remote",
              "employmentType", "salary", "postedAt", "updatedAt", "jobUrl", "applyUrl", "description")


def site_key(text: str) -> str:
    """Two spellings of one address share a key: the scheme, a leading "www." and a trailing slash are ignored."""
    return re.sub(r"^(https?://)?(www\.)?", "", str(text).strip().lower()).rstrip("/")


def _is_address(text: str) -> bool:
    return "://" in text or "." in text.split("/")[0].strip(".")


def _addresses_in(line: str) -> list[str]:
    found = []
    for word in line.split():
        word = word.strip("\"'()<>")
        parts = [part for part in re.split(r"[,;]", word) if part]
        pieces = parts if len(parts) > 1 and all(_is_address(part) for part in parts) else [word.rstrip(".,;")]
        found += [piece for piece in pieces if _is_address(piece)]
    return found


def clean_inputs(raw) -> tuple[list[str], int]:
    """One entry per company, in the order given. Returns the list and how many repeats were dropped."""
    seen, out, repeats = set(), [], 0
    for item in ([raw] if isinstance(raw, str) else raw or []):
        if isinstance(item, dict):
            item = item.get("url") or item.get("website") or ""
        for line in re.split(r"[\r\n]+", str(item or "")):
            line = line.strip().strip("\"'")
            if not line:
                continue
            for text in _addresses_in(line) or [line]:
                key = site_key(text)
                if key in seen:
                    repeats += 1
                    continue
                seen.add(key)
                out.append(text)
    return out, repeats


def _number(value, default: int, low: int, high: int) -> int:
    try:
        return min(high, max(low, int(value)))
    except (TypeError, ValueError):
        return default


def _words(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    return [" ".join(str(word).split()).casefold() for word in value or [] if str(word).strip()]


class Filters:
    def __init__(self, titles: list[str], places: list[str], days: int, now: datetime | None = None) -> None:
        self.titles, self.places, self.days = titles, places, days
        self.since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y-%m-%d") if days else ""

    @property
    def active(self) -> bool:
        return bool(self.titles or self.places or self.days)

    def keep(self, job: dict) -> bool:
        if self.titles and not any(word in (job.get("title") or "").casefold() for word in self.titles):
            return False
        if self.places:
            where = " ".join([job.get("location") or "", *(job.get("locations") or []), job.get("country") or "",
                              job.get("workplaceType") or "", "remote" if job.get("remote") else ""]).casefold()
            if not any(word in where for word in self.places):
                return False
        if self.days and (not job.get("postedAt") or job["postedAt"][:10] < self.since):
            return False
        return True


def job_hash(job_key: str) -> str:
    return hashlib.sha1(job_key.encode("utf-8")).hexdigest()[:12]


class Memory:
    """Which jobs earlier runs already delivered, per watchlist, kept in a named key-value store of the user's."""

    def __init__(self, watchlist: str) -> None:
        self.prefix = re.sub(r"[^a-z0-9\-]+", "-", watchlist.lower()).strip("-")[:40] or "default"
        self.store = None
        self.shards: dict[str, dict[str, list[str]]] = {}
        self.dirty: set[str] = set()
        self.lock = asyncio.Lock()

    def _key(self, board_key: str) -> str:
        return f"{self.prefix}-{zlib.crc32(board_key.encode('utf-8')) % MEMORY_SHARDS:02d}"

    async def seen(self, board_key: str) -> set[str]:
        async with self.lock:
            if self.store is None:
                self.store = await Actor.open_key_value_store(name=MEMORY_STORE)
            key = self._key(board_key)
            if key not in self.shards:
                self.shards[key] = await self.store.get_value(key) or {}
            return set(self.shards[key].get(board_key) or [])

    async def add(self, board_key: str, hashes: set[str]) -> None:
        if not hashes:
            return
        async with self.lock:
            key = self._key(board_key)
            shard = self.shards.setdefault(key, {})
            shard[board_key] = sorted(set(shard.get(board_key) or []) | hashes)
            self.dirty.add(key)

    async def save(self) -> None:
        async with self.lock:
            for key in sorted(self.dirty):
                await self.store.set_value(key, self.shards[key])
            self.dirty.clear()


def base_row(raw: str, status: str, note: str = "", company: str = "", website: str = "", board: str = "",
             board_url: str = "") -> dict:
    row = {"input": raw, "status": status, "companyName": company or None, "companyWebsite": website or None,
           "board": board or None, "boardUrl": board_url or None, "jobKey": None}
    row.update({name: ([] if name == "locations" else None) for name in JOB_FIELDS})
    row["note"] = note or None
    return row


async def saved_rows() -> tuple[set[str], set[str]]:
    """What this run already saved: the job keys, and the companies that are finished. Empty for a new run."""
    dataset = await Actor.open_dataset()
    keys, finished = set(), set()
    async for item in dataset.iterate_items(fields=["input", "status", "jobKey"]):
        if item.get("jobKey"):
            keys.add(item["jobKey"])
        elif item.get("input"):
            finished.add(item["input"])
    return keys, finished


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}
        companies, repeats = clean_inputs(actor_input.get("companies"))
        if not companies:
            await Actor.fail(status_message="No companies given. Add at least one company website or job-board link.")
            return
        descriptions = bool(actor_input.get("includeDescriptions", True))
        only_new = bool(actor_input.get("onlyNewJobs", False))
        max_jobs = _number(actor_input.get("maxJobsPerCompany"), 1000, 1, 10_000)
        filters = Filters(_words(actor_input.get("titleKeywords")), _words(actor_input.get("locationKeywords")),
                          _number(actor_input.get("postedWithinDays"), 0, 0, 3650))
        concurrency = _number(actor_input.get("maxConcurrency"), 5, 1, 20)
        net = Net(respect_robots=bool(actor_input.get("respectRobotsTxt", True)), concurrency=concurrency)
        memory = Memory(str(actor_input.get("watchlistName") or "default")) if only_new else None

        state = await Actor.get_value(STATE_KEY) or {}
        finished = set(state.get("finished") or [])
        saved_keys, finished_rows = await saved_rows()
        finished |= finished_rows
        counts = {"companies": 0, "withJobs": 0, "jobsSaved": len(saved_keys), "notRead": 0, **(state.get("counts") or {})}
        counts["jobsSaved"] = len(saved_keys)
        todo = [company for company in companies if company not in finished]
        Actor.log.info("Company Careers Job Finder %s: %d companies (%d repeats dropped, %d already done).",
                       __version__, len(companies), repeats, len(companies) - len(todo))

        async def save_state(_event=None) -> None:
            await Actor.set_value(STATE_KEY, {"finished": sorted(finished), "counts": counts})
            if memory is not None:
                await memory.save()

        stop, moving = asyncio.Event(), False

        async def on_migrating(_event=None) -> None:
            nonlocal moving
            moving = True
            stop.set()
            await save_state()

        async def on_aborting(_event=None) -> None:
            stop.set()
            await save_state()

        Actor.on(Event.PERSIST_STATE, save_state)
        Actor.on(Event.MIGRATING, on_migrating)
        Actor.on(Event.ABORTING, on_aborting)
        charging = Actor.get_charging_manager()
        paid_row = asyncio.Lock()
        stopped_by_budget = False

        async def verify(ref, texts: list[str], site: str, name: str = "") -> bool:
            return await board_belongs_to(net, ref, texts, site, name)

        async def save_job(row: dict) -> bool:
            """Save one paid row. False when the spending limit is reached (then nothing more is saved)."""
            nonlocal stopped_by_budget
            async with paid_row:
                if row["jobKey"] in saved_keys:
                    return True                        # saved before a restart: never saved or charged twice
                if stopped_by_budget or charging.is_event_charge_limit_reached(EVENT):
                    stopped_by_budget = True
                    return False
                result = await Actor.push_data(row, charged_event_name=EVENT)
                saved_keys.add(row["jobKey"])
                counts["jobsSaved"] += 1
            if result.event_charge_limit_reached:
                stopped_by_budget = True
                return False
            return True

        async def handle(raw: str) -> None:
            found = await find_board(net, raw, verify)
            board = found.board
            label = board.name if board else ""
            if found.status:
                await Actor.push_data(base_row(raw, found.status, found.note, found.company_name, found.website, label,
                                               board.url if board else ""))
                counts["notRead"] += found.status not in ("no-open-jobs",)
                return
            try:
                result = await read_board(net, board, descriptions)
            except BoardProblem as problem:
                await Actor.push_data(base_row(raw, problem.status, problem.note, found.company_name, found.website,
                                               label, board.url))
                counts["notRead"] += 1
                return
            company = result.company_name or found.company_name
            jobs = [job for job in result.jobs if job.get("jobId")]
            jobs.sort(key=lambda job: job.get("postedAt") or "", reverse=True)
            kept = [job for job in jobs if filters.keep(job)]
            seen = await memory.seen(board.key) if memory is not None else set()
            fresh = [job for job in kept if job_hash(f"{board.key}:{job['jobId']}") not in seen]
            if not fresh:
                if not jobs:
                    status, note = "no-open-jobs", f"The {label} board has no open jobs right now."
                elif not kept:
                    status, note = "no-matching-jobs", f"{len(jobs)} open jobs on the {label} board, none matching your filters."
                else:
                    status, note = "no-new-jobs", f"{len(kept)} open jobs, all delivered in earlier runs of this watchlist."
                await Actor.push_data(base_row(raw, status, note, company, found.website, label, result.board_url))
                return
            counts["withJobs"] += 1
            delivered: set[str] = set()
            notes = []
            if board.matched:
                notes.append(f"The website does not link to this {label} board by name; it was matched by the company's "
                             "name, website or job titles.")
            if found.others:
                notes.append("The website also links to other job boards: " + ", ".join(found.others) + ".")
            board_url = result.board_url
            hidden = not await job_pages_open(net, board)
            if hidden:
                board_url = found.careers_page or found.website or board_url
                notes.append(f"The {label} board's own job pages are not public; links go to the company's careers page.")
            note = " ".join(notes) or None
            for job in fresh[:max_jobs]:
                row = base_row(raw, "open-job", "", company, found.website, label, board_url)
                row.update(job)
                if hidden:
                    row["jobUrl"], row["applyUrl"] = board_url, None
                row["jobKey"] = f"{board.key}:{job['jobId']}"
                row["note"] = note
                if not await save_job(row):
                    stop.set()
                    break
                delivered.add(job_hash(row["jobKey"]))
            if memory is not None:
                await memory.add(board.key, delivered)

        async def worker(queue: asyncio.Queue) -> None:
            while not queue.empty() and not stop.is_set():
                raw = queue.get_nowait()
                try:
                    await asyncio.wait_for(handle(raw), timeout=COMPANY_TIMEOUT)
                except asyncio.TimeoutError:
                    await Actor.push_data(base_row(raw, "error", f"Stopped after {COMPANY_TIMEOUT} seconds; this company was not finished."))
                except Exception as exc:          # one odd company must never stop the whole run
                    Actor.log.exception("Unexpected problem with %s", raw)
                    await Actor.push_data(base_row(raw, "error", f"Unexpected problem while reading this company ({type(exc).__name__})."))
                if stop.is_set() and stopped_by_budget:
                    break                          # cut off by the spending limit: this company is not finished
                finished.add(raw)
                counts["companies"] += 1
                if counts["companies"] % 10 == 0:
                    await Actor.set_status_message(
                        f"{counts['companies']} of {len(companies)} companies read, {counts['jobsSaved']} jobs saved")

        try:
            if todo and not charging.is_event_charge_limit_reached(EVENT):
                queue: asyncio.Queue = asyncio.Queue()
                for company in todo:
                    queue.put_nowait(company)
                await asyncio.gather(*(worker(queue) for _ in range(min(concurrency, len(todo)))))
            elif todo:
                stopped_by_budget = True
        finally:
            await net.close()
            await save_state()
        if moving and not stopped_by_budget and len(finished) < len(companies):
            Actor.log.info("The run is being moved to another server. It carries on there with the companies that are left.")
            await Actor.reboot()
            return
        left = len(companies) - len(finished)
        summary = {**counts, "companiesGiven": len(companies), "companiesNotFinished": left, "repeatsDropped": repeats,
                   "version": __version__}
        await Actor.set_value("SUMMARY", summary)
        jobs_word = "job" if counts["jobsSaved"] == 1 else "jobs"
        message = (f"{len(finished)} of {len(companies)} companies read, {counts['jobsSaved']} {jobs_word} saved "
                   f"from {counts['withJobs']} companies.")
        if stopped_by_budget:
            message += " Stopped at your spending limit for this run"
            message += f"; {left} {'company is' if left == 1 else 'companies are'} not finished." if left else "."
        Actor.log.info(message)
        await Actor.set_status_message(message, is_terminal=True)
