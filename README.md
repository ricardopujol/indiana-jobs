# Indiana Jobs

A command-line tool that tailors one master CV to a job posting with Claude and renders it as a Word file (and a PDF if you want one).
It also has an optional job hunt: it pulls postings from job boards every day, scores them against your profile and drafts a CV for the good ones. The command is still called `cv-pipeline`, its name from before the job hunt existed.

## What it does

You give it a job description. It reads the posting, picks the summary that fits, reorders your skills and bullets around what the job asks for, and writes a DOCX. The layout only uses simple borderless tables, which the common applicant tracking systems read fine.

It won't invent experience. Claude only gets to choose and lightly reword what's already in your master CV, and a validator checks the answer before anything is rendered. A made-up skill, a company that isn't in your CV or a bullet id that doesn't exist stops the run.

The job hunt is a second command, `cv-pipeline hunt run`. I run it on a small Linux server once a day. It fetches postings, drops duplicates and stale ones, scores what's left with Haiku, writes a note with the day's matches and can send them to Telegram.

## How it works

Four stages, each in its own file under `src/`:

1. Parse (`jd_parser.py`): Claude turns the posting into structured data: title, language, seniority, must-haves, keywords and an archetype (audio implementation, composition, AI/ML and so on).
2. Adapt (`cv_adapter.py`): Claude picks and orders items from the master CV by index and id. It can rewrite a bullet, but only within the facts of the original.
3. Validate (`validator.py`, `summary_guard.py`): plain Python checks the answer against the master CV. Errors block the render. Softer problems, like a rewrite that adds a number, go to a `.warnings.log` next to the DOCX.
4. Render (`renderer.py`): python-docx builds the file. LibreOffice makes the PDF if you pass `--pdf`.

Every run also saves an `adapted.json` next to the DOCX. You can edit it by hand and rebuild the file with `cv-pipeline rerender <folder>`, with no new API call.

## Quick start

You need Python 3.11 or newer. Clone this repo with the green Code button above, then run everything from its folder:

```bash
cd indiana-jobs
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e .
cv-pipeline init                   # creates .env, the schema and the Word template
```

### See it work without an API key

The repo has a finished example for a made-up person, Jamie Rivera. Copy it into `outputs/` and rebuild it:

```bash
cp -r examples/demo-job outputs/demo-job        # PowerShell: Copy-Item -Recurse examples/demo-job outputs/demo-job
cv-pipeline rerender outputs/demo-job
```

That writes `outputs/demo-job/Jamie Rivera CV - Senior Audio Programmer.docx`. Open it to see the layout.

You can try the job hunt the same way. This runs it on recorded board responses, with no network, no LLM calls and nothing saved:

```bash
cv-pipeline hunt run --dry-run --fixtures tests/fixtures/job_hunt --config tests/fixtures/job_hunt/hunt.yaml --now 2026-11-07T13:00:00-05:00
```

It prints the day's report and the note it would have written. `--now` matters: the recordings are from November 2026, and without it most of them are older than the 30-day window and get dropped.

### Tailor a CV for real

This part needs an Anthropic API key.

1. Put your key in `.env`: `ANTHROPIC_API_KEY=sk-ant-...` (`cv-pipeline init` copied `.env.example` there).
2. Copy the example CV to the default path: `cp tests/fixtures/sample_master_cv.json data/master_cv.json`
3. Run it on the example posting:

```bash
cv-pipeline validate-cv
cv-pipeline adapt --jd tests/fixtures/sample_jd.txt --company Lumenforge --role "Senior Audio Programmer"
```

The DOCX lands in `outputs/001 - Lumenforge - Senior Audio Programmer/`. Add `--pdf` if LibreOffice is installed, or `--dry-run` to print the result as Markdown without writing a file.

`validate-cv` will list warnings and exit with code 1 on the example CV. That's expected: `config.yaml` has skill rules written for my own CV, and the example doesn't have those skills. `adapt` only notes them in the warnings log. Once you swap in your CV, prune `content_policy` in `config.yaml` until `validate-cv` is clean.

## Your own CV

Write your master CV as JSON in the shape of `tests/fixtures/sample_master_cv.json`. The full schema is `data/master_cv.schema.json` (`cv-pipeline init` writes it from `src/schema.py`).

- `personal_info`: name, title, location and a `links` dict.
- `professional_summary`: `summary_text`, optional `variants` (one pitch per kind of job) and `locked_sentence`, the only sentence allowed to say how many years you've worked.
- `work_experience`: each company lists bullets directly, or groups them by project. You write bullets as plain strings; ids are generated from the company and project names.
- `technical_skills`, `soft_skills`, `education`, `certifications`, `languages`, `references`.

Keep your real data out of git. These paths are gitignored, and each has a made-up example next to it to copy:

| Your file (gitignored) | Copy it from |
|---|---|
| `config.local.yaml` (laid over `config.yaml`, key by key) | `config.local.example.yaml` |
| `data/master_cv.json` | `tests/fixtures/sample_master_cv.json` |
| `config/job_hunt/hunt.yaml` | `config/job_hunt/hunt.example.yaml` |
| `config/job_hunt/brief.md` | `config/job_hunt/brief.example.md` |
| `config/job_hunt/studios.yaml` | `config/job_hunt/studios.example.yaml` |
| `config/automation_wording.json` | `config/automation_wording.example.json` |

`data/supplemental_experience.json` is optional: extra credits and side projects the adapter can pull in. Without it the CV renders without them and the run says so. If one of the job-hunt files is missing, the run stops and names the example to copy. `config.local.yaml` can point `paths.master_cv` anywhere, so your CV can live in a notes folder outside the repo.

## Configuration

- `.env`: `ANTHROPIC_API_KEY` for everything. The job hunt also reads `JSEARCH_API_KEY` and `SERPER_API_KEY` (job search APIs, both optional) and `JOB_HUNT_TELEGRAM_BOT_TOKEN` with `JOB_HUNT_TELEGRAM_CHAT_ID` if you want the Telegram digest.
- `config.yaml`: the model (`claude-sonnet-5-5` by default), token limits, colours, fonts, margins, banned phrases and the skill rules. Change it here and the next run picks it up.
- `config/job_hunt/hunt.yaml`: the boards, keywords, score thresholds, the monthly spending cap (the example stops at USD 60 a month) and the Telegram settings.
- `CV_PIPELINE_SOFFICE`: the path to LibreOffice's `soffice` if it isn't on your PATH.

The Word layout uses IBM Plex Serif and Sans. They're free from <https://github.com/IBM/plex>; Word swaps in other fonts if you don't have them.

## Commands

```text
cv-pipeline init                 create .env, the schema and the template
cv-pipeline validate-cv          check the master CV
cv-pipeline list-variants        show the summary variants
cv-pipeline adapt --jd <file|text|-> --company <name> --role <name>
                  [--pdf] [--dry-run] [--language en|es] [--title "<text>"]
cv-pipeline rerender <job folder> [--pdf/--no-pdf]
cv-pipeline hunt run [--dry-run] [--fixtures <dir>] [--config <hunt.yaml>] [--now <ISO time>] [--json] [--telegram]
cv-pipeline hunt --help          the other job-hunt commands
```

## Limits

- It's built around my own job search. The archetypes, the prompts in `src/prompts/` and the skill rules in `config.yaml` fit game audio and AI work. For another field you'll want to rewrite the prompts and empty most of `content_policy`.
- English and Spanish only.
- The validator can't prove a rewrite is true. It catches new names, numbers and years, and it's noisy: most runs leave a few warnings that turn out to be fine.
- Cost: when I wrote the first version I estimated USD 0.05 to 0.12 per CV from the token counts. Models and prices have changed since, so check your own; every LLM call prints its token counts to stderr.
- The job hunt has more moving parts than the CV side. The `deploy/vps/` scripts and the Dockerfile are how I run it on a Linux server with systemd. They work for me, but they're not a polished installer, and a few helper scripts in `scripts/` are Windows PowerShell only.
- Four tests fail on my Windows laptop, the same on a fresh clone: two where a long temp path wraps the console output, one timing test for the server's shell script, and one that checks an exit message. I haven't fixed them yet.

## What didn't work

- An 8,192-token output cap cut Sonnet's JSON off halfway on long AI-job CVs. It's 12,000 now.
- Postings lie about being remote. Keyword rules weren't enough, so the job hunt opens the posting, and if needed clicks Apply in a headless browser, then has Haiku quote the location line word for word before it decides.
- I first sent a Telegram card for every match scoring 4/10 or more. That was up to 150 a day, which nobody reads. Now it's the top 10, and the rest go to a small dashboard.
- Search results from Serper with no company name, and a redirect link that changes every day, came back day after day as "new" jobs. Deduplication now matches those on their title words across days and boards. The cost is that a different job with the same title on the same kind of result gets hidden too.
- micro1 blocks requests from a server, so that one board gets fetched from a home PC.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

There are 3,242 tests. None of them need an API key; the LLM calls are stubbed. The browser tests skip unless you've run `playwright install chromium`.

## License

MIT. See [LICENSE](LICENSE).
