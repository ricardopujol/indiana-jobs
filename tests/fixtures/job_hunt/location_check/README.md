# Location-check page fixtures

Pages the location check (`src/job_hunt/page_check.py`) is tested on. The 2026-11-11 evidence is in the lane's design note.

Trimmed by hand on 2026-11-12 from public job pages recorded on 2026-11-11. Only the structure the tests read is kept (the site menu and footer, the job's own text, the Apply link, the JobPosting JSON-LD); the rest of the third-party text, the site owner's name and social links are gone:
- `christran_cdpr_warsaw.html`: a job-board page for CD PROJEKT RED "Senior Tech QA Analyst - Audio", Warsaw. It has a "Remote jobs" link in the site menu and the footer, a "Similar jobs" list, and JSON-LD with the Warsaw address.
- `smartrecruiters_cdpr.html`: the page that posting's Apply link leads to (title, location, the working-mode line).

Recorded with a plain HTTP GET on 2026-11-11:
- `startup_jobs_403.html`: https://startup.jobs/sound-designer-trueshort, the Cloudflare "Just a moment..." challenge served with HTTP 403. Its per-visit tokens and ray ids are replaced with `SCRUBBED`.

Rebuilt by hand from the quotes in the evidence (the original URLs aren't in the local data):
- `trass_remote_usa.html`: Trass Games, "🌎 Remote (USA) 🌎 Remote (Europe)".
- `sledgehammer_san_mateo.html`: Sledgehammer Games, "San Mateo, California… Remote Work is permitted".
- `vancouver_hybrid.html`: a hybrid posting in the example home area (Vancouver, as in hunt.example.yaml): the ok case.
- `js_only.html`: a page with no text until its script runs, and an Apply button that is JavaScript (hitmarker).
