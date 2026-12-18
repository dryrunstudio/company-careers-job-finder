<img src="docs/logo.png" width="72" align="right" alt="">

# Company Careers Job Finder

Give it a list of company websites. For each company it finds the job board behind the careers page and returns every open job as a clean row: title, team, location, remote or not, salary when the company publishes it, posting date, the link to the job and the full description.

It reads the official public job feeds that job-board companies publish for exactly this use. It doesn't read LinkedIn, Indeed or other job sites, and it needs no login.

**Don't want to run code?** Use the hosted version on [Apify](https://apify.com/dryrunstudio/company-careers-job-finder): paste your companies, press Start, put it on a weekly schedule. You pay per job listing, $2 per 1,000 on Apify's free plan and less on paid plans. Companies with no jobs, boards it can't read and blocked sites cost nothing.

![The job boards it reads](docs/screenshot.png)

## Job boards it reads

| Board | How |
|---|---|
| Greenhouse | official Job Board API |
| Lever | official Postings API (US and EU) |
| Ashby | official Job Postings API, salary included when published |
| Workable | official public jobs widget feed |
| Recruitee | official public offers feed |
| Personio | official XML job feed |
| Breezy HR | official public JSON feed |

Give it a website (`example.com`) or a board link (`jobs.lever.co/example`, `job-boards.greenhouse.io/example`). When a website doesn't name its board, a board is accepted only after checking that it belongs to that company:

- the board's job links point to the company's website; or
- the board's company name is the website's own name; or
- several of the board's job titles appear on the company's own careers page.

Every row from a matched board says so in its `note`.

Boards it **finds and names but doesn't read** (yet): Workday, iCIMS, Taleo, SuccessFactors, SmartRecruiters, Pinpoint, Rippling, ADP, Oracle, UKG, Paylocity, Dayforce and d.vinci. They get an `unsupported-board` row that names the system, so big companies aren't silently skipped. SmartRecruiters and Pinpoint ask robots not to read their feeds, and the tool respects that.

## What you get back

One row per open job (made-up example):

```json
{
  "input": "example.com",
  "status": "open-job",
  "companyName": "Example Inc",
  "companyWebsite": "https://www.example.com/",
  "board": "Greenhouse",
  "boardUrl": "https://job-boards.greenhouse.io/example",
  "jobKey": "greenhouse:example:4012345",
  "jobId": "4012345",
  "title": "Senior Account Executive",
  "department": "Sales",
  "location": "Berlin, Germany",
  "country": "Germany",
  "workplaceType": "hybrid",
  "remote": false,
  "employmentType": "Full-time",
  "salary": "EUR 80,000 - 95,000 per year",
  "postedAt": "2026-12-01T09:00:00Z",
  "jobUrl": "https://www.example.com/careers/4012345",
  "applyUrl": "https://www.example.com/careers/4012345#apply",
  "description": "About the role\n...",
  "note": null
}
```

Also in each row: `team`, `locations` (every office the job is open in), `updatedAt`, and `jobKey`, a stable id for removing duplicates.

Every company that gives no jobs still gets one row that says why:

| `status` | Meaning |
|---|---|
| `no-open-jobs` | the board is there but empty right now |
| `no-matching-jobs` | there are open jobs, but none matched your filters |
| `no-new-jobs` | every matching job was already delivered by this watchlist |
| `board-not-found` | no supported job board on the website or its careers page |
| `unsupported-board` | the jobs are on a board this tool doesn't read; the row names it |
| `robots-disallowed` | the site's robots.txt asks robots not to read that page |
| `blocked` | the site refused automated visitors |
| `unreachable` | the site didn't answer, or its certificate is broken |
| `not-a-web-address` | the line isn't a web address |
| `error` | something unexpected; the note says what |

On Apify, only `open-job` rows are charged.

## Input

```json
{
  "companies": ["huggingface.co", "jobs.lever.co/rover", "jobs.ashbyhq.com/linear"],
  "titleKeywords": ["engineer", "designer"],
  "locationKeywords": ["remote", "berlin"],
  "postedWithinDays": 7
}
```

| Setting | Default | What it does |
| --- | --- | --- |
| `companies` | required | Websites or job board links |
| `titleKeywords` | none | Keep jobs whose title contains one of these words |
| `locationKeywords` | none | Keep jobs whose location contains one of these words |
| `postedWithinDays` | 0 (any) | Keep jobs posted in the last N days |
| `onlyNewJobs` | false | Return only jobs that earlier runs of the same watchlist haven't returned |
| `watchlistName` | `default` | Which watchlist `onlyNewJobs` remembers |
| `includeDescriptions` | true | Include the full job description |
| `maxJobsPerCompany` | 1000 | Cap per company |
| `respectRobotsTxt` | true | Follow robots.txt, including crawl delays |
| `maxConcurrency` | 5 | Companies read at the same time |

## Good to know

- A careers page that loads its jobs only after a click may not reveal its board. Give the board link directly and it's read straight away.
- Companies that build their own job pages, with no board behind them, get `board-not-found`.
- Sites that list other companies' jobs (job boards, investor portfolios, "who's hiring" pages) also get `board-not-found`. A board linked from a website is read only when it is shown to be that company's own, so one company's jobs never come back under another's name.
- Dates are UTC, exactly as the board gives them. Workable gives a date without a time.
- Breezy HR's public feed has no job descriptions, so `description` is empty for Breezy jobs.

## How it behaves on other people's sites

- It introduces itself as `CompanyCareersJobFinder` and links back to its page.
- It obeys robots.txt by default, including crawl delays.
- It doesn't log in, solve CAPTCHAs or rotate proxies. A site that says no gets a `blocked` or `robots-disallowed` row.
- It opens a handful of pages per company at most: the home page, the careers page and the board's feed.

## Run it yourself

It's built and tested on Python 3.13.

```bash
git clone https://github.com/dryrunstudio/company-careers-job-finder
cd company-careers-job-finder
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Write your input to `storage/key_value_stores/default/INPUT.json`, for example `{"companies": ["jobs.ashbyhq.com/linear"]}`, then run:

```bash
python -m careers_jobs
```

The jobs are written to `storage/datasets/default/`, one JSON file per row. Locally the tool logs that it ignores charge events; that only matters on Apify. With the [Apify CLI](https://docs.apify.com/cli) you can also run `apify run --input '{"companies": ["jobs.ashbyhq.com/linear"]}'`.

Tests: `pip install -r requirements-dev.txt`, then `pytest`. They run offline.

## License

The source is available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): free for personal, research, educational and non-profit use. For business use, run the [hosted version on Apify](https://apify.com/dryrunstudio/company-careers-job-finder).

## More from Dry Run Studio

- [Company Website Contact Finder](https://github.com/dryrunstudio/company-website-contact-finder): the public email, phone number and social profiles for each website on a list. [Hosted on Apify](https://apify.com/dryrunstudio/company-website-contact-finder).
- [Document to Text (OCR)](https://github.com/dryrunstudio/document-to-text-ocr): text and Markdown from PDFs, scans, Office files and images. [Hosted on Apify](https://apify.com/dryrunstudio/document-to-text-ocr).
