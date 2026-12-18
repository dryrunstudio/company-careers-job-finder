"""Input cleaning, filters, the job memory, and the files Apify reads, kept in step with the code."""
import json
from datetime import datetime, timezone
from pathlib import Path

import jsonschema

from careers_jobs import main as m
from careers_jobs.boards import _job

ROOT = Path(__file__).resolve().parent.parent
DATASET = json.loads((ROOT / ".actor/dataset_schema.json").read_text(encoding="utf-8"))
INPUT = json.loads((ROOT / ".actor/input_schema.json").read_text(encoding="utf-8"))
ACTOR = json.loads((ROOT / ".actor/actor.json").read_text(encoding="utf-8"))
OUTPUT = json.loads((ROOT / ".actor/output_schema.json").read_text(encoding="utf-8"))


def test_every_row_fits_the_dataset_schema():
    described = set(DATASET["fields"]["properties"])
    status_row = m.base_row("example.com", "board-not-found", "No board.")
    assert set(status_row) == described
    jsonschema.validate(status_row, DATASET["fields"])
    job_row = m.base_row("example.com", "open-job", "", "Example", "https://example.com/", "Lever", "https://jobs.lever.co/example")
    job_row.update(_job(jobId=1, title="Engineer", location="Remote", workplaceType="remote", postedAt="2026-12-01"))
    job_row["jobKey"] = "lever:example:1"
    assert set(job_row) == described
    jsonschema.validate(job_row, DATASET["fields"])
    for view in DATASET["views"].values():
        assert set(view["transformation"]["fields"]) <= described
        assert set(view["display"]["properties"]) == set(view["transformation"]["fields"])


def test_statuses_are_all_described():
    text = DATASET["fields"]["properties"]["status"]["description"]
    assert all(status in text for status in m.STATUSES)


def test_input_schema_matches_the_code():
    assert INPUT["required"] == ["companies"] and INPUT["schemaVersion"] == 1
    assert set(INPUT["properties"]) == {"companies", "titleKeywords", "locationKeywords", "postedWithinDays",
                                        "onlyNewJobs", "watchlistName", "includeDescriptions", "maxJobsPerCompany",
                                        "respectRobotsTxt", "maxConcurrency"}
    for name, spec in INPUT["properties"].items():
        assert {"title", "type", "description"} <= set(spec), name
    assert m.EVENT == "job-listing"
    assert ACTOR["name"] == "company-careers-job-finder" and ACTOR["storages"]["dataset"] == "./dataset_schema.json"
    assert OUTPUT["properties"]["results"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"


def test_clean_inputs_drops_repeats_and_keeps_board_paths():
    items, repeats = m.clean_inputs(["Example.com", "https://www.example.com/", "jobs.lever.co/a\njobs.lever.co/b",
                                     {"url": "example.org"}, "", None])
    assert items == ["Example.com", "jobs.lever.co/a", "jobs.lever.co/b", "example.org"] and repeats == 1


def test_filters():
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    job = _job(jobId=1, title="Senior Sales Engineer", location="Berlin", postedAt="2026-12-10T08:00:00Z")
    assert m.Filters([], [], 0, now).keep(job)
    assert m.Filters(m._words(["sales"]), [], 0, now).keep(job)
    assert not m.Filters(m._words("designer, nurse"), [], 0, now).keep(job)
    assert m.Filters([], m._words(["berlin"]), 0, now).keep(job)
    assert not m.Filters([], m._words(["remote"]), 0, now).keep(job)
    assert m.Filters([], m._words(["remote"]), 0, now).keep(_job(jobId=2, title="x", workplaceType="remote"))
    assert m.Filters([], [], 14, now).keep(job) and not m.Filters([], [], 7, now).keep(job)
    assert not m.Filters([], [], 7, now).keep(_job(jobId=3, title="no date"))


def test_memory_keys_are_valid_store_keys():
    memory = m.Memory("Sales Leads / Q1!")
    assert memory.prefix == "sales-leads-q1"
    key = memory._key("greenhouse:examplecorp")
    assert key.startswith("sales-leads-q1-") and len(key) == len("sales-leads-q1-00")
    assert m.Memory("").prefix == "default"
    assert m.job_hash("lever:a:1") == m.job_hash("lever:a:1") != m.job_hash("lever:a:2")
