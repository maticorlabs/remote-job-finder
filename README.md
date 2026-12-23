# Remote job finder

Lists **fresh remote jobs that are open to India / South Asia**, taken straight from companies' own job boards
(Ashby, Greenhouse, Lever, Workable, SmartRecruiters, Recruitee - the same data their career pages show).
No LinkedIn / Indeed / Naukri. Python 3 only, **no pip install**. Windows, macOS and Linux.

## Run it

Double-click `run.bat`, or in a terminal in this folder:

```
python job_finder.py run
```

It takes about 3-5 minutes, then opens `output\latest.html` (also saves a dated `.html` and `.csv` in `output\`).
The page has a **New** section (not shown in an earlier report) and a collapsed **Seen before** section.
Use `--no-state` to run without marking jobs as seen (handy while testing).

Useful options:

| Command | What it does |
|---|---|
| `python job_finder.py run --stacks python,javascript` | pick stacks for this run |
| `python job_finder.py run --stacks all` | every stack in `config.json` |
| `python job_finder.py run --since-hours 168` | look back 7 days (use after the PC was off for a while) |
| `python job_finder.py run --accept india,south-asia` | only jobs that name India / South Asia explicitly |
| `python job_finder.py stacks` | list stacks (`*` = on by default) |

## Every 2 days

Run `schedule_every_2_days.ps1` **once** (right-click -> Run with PowerShell). It creates a Windows scheduled task
"RemoteJobFinder": every 2 days at 09:00, runs the finder and opens the report; if the PC was off it runs when it is next on.
Remove it with: `Unregister-ScheduledTask -TaskName RemoteJobFinder -Confirm:$false`.
The default look-back is 60 hours, so a 2-day rhythm has a little overlap and misses nothing.

## Adding tech stacks

Edit `config.json`:
- `stacks_enabled` - stacks used by default (now `python`, `genai`). Already defined: javascript, java, go, dotnet, rust,
  ruby, php, devops, data, mobile, qa, all_tech. Add your own block the same way.
- A job matches a stack when its **title** has a `title_any` word, or its title is a generic engineer title **and** the
  description repeats the stack words `desc_min_mentions` times (the report shows the evidence, e.g. `python x7`).
- `exclude_title_regex` drops sales / recruiting / support / manager-type titles; `exclude_companies` drops staffing
  marketplaces. `since_hours`, `eligibility_accept` and the Workable search locations live here too.

## Finding more companies

`data/boards.json` holds the ~1,200 company boards that exist (found from ~6,600 guessed names in
`data/candidate_slugs.txt`). To grow it:
- add names to `my_companies.txt` (`slug` to try everywhere, or `ashby:slug` / `lever:slug` / `greenhouse:slug` /
  `workable:slug` to add a board directly - the slug is the last part of the company's job-board URL), then
- `python job_finder.py discover` (slow, ~20-30 min for new names; only checks names not tried in the last 30 days).
- `python job_finder.py discover --himalayas` also pulls company names from the Himalayas remote-jobs feed to find new boards.

## How to read the results

- **Posted** = the job board's own publish timestamp (shown in IST). Reposted jobs can show a newer date than the original.
- **Open to**: `india` / `south-asia` / `apac` = named in the location; `worldwide` = "anywhere/global" wording;
  `uncertain` = remote but no region stated. A note appears when the text has US/EU-only wording. Always read the posting.
- Source `workable-search` links go to Workable's own page for that job (jobs.workable.com).

## Limits (be aware)

- Only companies whose board it knows (or finds via Workable search) are covered - not Workday, Zoho Recruit, Keka,
  Darwinbox or custom careers pages, and not every company that uses the supported systems.
- Location/stack matching is keyword-based: expect a few misses and a few false hits. The link is the source of truth.
- Weekends and holidays have far fewer new postings; a quiet report is normal then.
- Workable throttles heavy traffic. The tool goes slowly on Workable and backs off by itself; boards skipped that way are
  retried next run (the summary line says how many).
- It only reads public job-board data and never logs in, applies or submits anything.

Files: `job_finder.py` (the program), `config.json`, `my_companies.txt`, `data/` (boards + candidate names),
`state/seen.json` (what you've already been shown; delete it to reset), `output/` (reports).
