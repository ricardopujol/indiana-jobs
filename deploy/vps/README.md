# Job hunt on the VPS

Two systemd timers on the host run `hunt.sh`, which pulls the vault, runs the job in a throwaway
container, then commits and pushes the notes. Deploy keys stay on the host, never in the image.
The PC picks the notes up through Obsidian Git.

| Timer | Schedule | Does |
|-------|----------|------|
| `job-hunt-run.timer` | daily 08:00 America/Toronto (`Persistent=true`) | `hunt.sh run`: `hunt run --telegram` |
| `job-hunt-pdf.timer` | every 10 minutes | `hunt.sh pdf`: `hunt pdf` for ticked drafts |

A third unit, `job-hunt-bot.service`, is always on and listens for Telegram button presses (see "Telegram
buttons" below); its work runs through `hunt.sh bot` under the same lock.

A `flock` on `/run/lock/job-hunt.lock` keeps the two from overlapping. `pdf` waits up to 15 minutes,
then skips quietly; `run` waits up to an hour and fails if still locked.

## Layout

| What | Where |
|------|-------|
| Code clone (this repo, branch `develop`) | `/opt/job-hunt/cv-pipeline` |
| Vault clone (`<your-vault-repo>`) | `/var/lib/job-hunt/vault` (mounted at `/vault`) |
| State (`state/job_hunt/hunt.db`) | `/var/lib/job-hunt/state` (mounted at `/app/state`) |
| Secrets | `/etc/job-hunt/job-hunt.env` (root, mode 600) |
| Private config (see below) | `/etc/job-hunt/private` (root, mode 700) |
| Image | `job-hunt:latest` |

## Private config

`hunt.yaml`, the scoring brief, the studio list, `config.local.yaml`, the CV wording file and any private prompts
are gitignored (the full list is `deploy/vps/private-config.list`; each file has a made-up `*.example.*` in git).
So `git pull` never brings them to the VPS. They reach it like this:

1. **On the PC** (Git Bash, in the checkout that holds your private files):

   ```bash
   export JOB_HUNT_VPS=root@<vps>          # or write that ssh target on one line in deploy/vps/vps.local (gitignored)
   deploy/vps/push-private-config.sh --dry-run   # lists what it would copy
   deploy/vps/push-private-config.sh
   ```

   Every listed entry must be in the checkout (it refuses and names the example to copy otherwise). It streams
   them (a `tar` over `ssh`) into a fresh folder on the VPS that then replaces `/etc/job-hunt/private`, by the
   same repo-relative paths: the VPS copy is a mirror, so a file you delete on the PC is gone there too.
2. **On the VPS:** `/opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh`. It copies `/etc/job-hunt/private` into the
   code clone before `docker build`, because the image bakes `/app` from the clone.

Run both after any change to a private file. **Edit private config on the PC and push it, never in the clone:**
each deploy replaces the clone's copies with `/etc/job-hunt/private`. (A quick fix made straight in
`/etc/job-hunt/private` lasts until the next push, which replaces that folder too; copy it back to the PC.)

`deploy.sh` stops before the build (the running image stays as it was) and says to run the push when any entry of
the list is missing, or when a `prompt_file`, `brief_file` or `studios_file` in `hunt.yaml` points at a file that
isn't there. An empty file or folder is fine for an entry you don't use. An entry with `..` or an absolute path is
refused.

**The first deploy after the config left git:** push from the PC first (`config.local.yaml` and the private
prompts were never on the VPS, and the VPS's tracked `hunt.yaml` is the old shared one, with the generic prompts,
no allowed links and no home area: the deploy refuses to keep it). Then run the NEW `deploy.sh`: the clone's own
copy is still the old one, which would pull (deleting the files git stops tracking) and build an image without
them. Run it from upstream, once:

```bash
git -C /opt/job-hunt/cv-pipeline fetch && git -C /opt/job-hunt/cv-pipeline show origin/develop:deploy/vps/deploy.sh | bash
```

Before the pull it saves any listed file git still tracks in the clone that the push didn't bring (not
`hunt.yaml`), so a VPS-only edit to the brief or the studio list isn't lost. From then on the clone's `deploy.sh`
is the new one. If the old one ran first by mistake, push from the PC and run the new one; a VPS-only copy can be
read back with `git -C /opt/job-hunt/cv-pipeline show HEAD@{1}:config/job_hunt/hunt.yaml`.

Timers run as root. The container gets `JOB_HUNT_VAULT_ROOT=/vault`, which `vault_root()` in
`src/job_hunt/config.py` prefers over `vault.root` in `hunt.yaml`. It runs with `--init`, a fixed name
(`job-hunt-run` / `job-hunt-pdf`), `--memory 2g` and `--cpus 1.5`; an orphan with that name is removed
before each start.

## The env file

`/etc/job-hunt/job-hunt.env` needs these names (one `NAME=value` per line; never commit values):

- `ANTHROPIC_API_KEY`
- `JSEARCH_API_KEY`
- `SERPER_API_KEY` (the game and audio job sites, see "Serper costs credits" below)
- `JOB_HUNT_TELEGRAM_BOT_TOKEN`
- `JOB_HUNT_TELEGRAM_CHAT_ID`

The file is mounted read-only into the container as `/app/.env` and read by python-dotenv (the CLI
calls `load_dotenv`), so quoted values work. It is not passed with `docker --env-file`, which would
keep quote characters literally. `notify-failure.sh` reads just the two Telegram lines from it.

The CV fonts (IBM Plex Sans 1.1.0 and Plex Serif 2.0.0, SIL OFL licensed) are downloaded from the
`IBM/plex` GitHub releases at image build time and checked against a pinned sha256 (Debian trixie has no package).

## Vault sync and conflicts

Before each job, `hunt.sh` runs `git pull --rebase -X ours` on the vault clone. In a rebase, `ours` is
the upstream side, so the owner's ticks and DOCX edits win any conflicting hunk; the hunt re-renders its
notes from the DB anyway. If the pull still fails, the rebase is aborted and the script exits 1, so the
clone is never left mid-rebase. The same pull is used between push retries (3 pushes, 2 pulls).

If the container exits with 125 or more (a Docker error, or killed/OOM), nothing is committed or pushed.
A normal failure (exit 1, for example Telegram down) still commits the notes.

## micro1 comes from the PC

micro1 answers 403 to this VPS's datacenter IP, so `micro1.mode: file` in `hunt.yaml` makes the run
read `Job Hunt/_sources/micro1.json` in the vault instead of calling the API. The owner's PC writes that
file daily at 14:00 local with `python -m src.cli hunt fetch-micro1`, and Obsidian Git carries it here.
If the file is missing or none of its items map, the run reports one `micro1:` source error; if it's
older than `micro1.max_file_age_hours` (48), it's still used and the run notice says how old it is.
The 08:00 Toronto run always sees a file at least 18 hours old, by design.

**On the PC** (one PC only: if several PCs share this vault, two tasks would write the same file and fight
over the Obsidian Git push):

```powershell
powershell -ExecutionPolicy Bypass -File scripts/register_micro1_task.ps1
Start-ScheduledTask -TaskName "job-hunt micro1 fetch"
Get-Content state/job_hunt/micro1-fetch.log -Tail 20
```

- The task runs `scripts/run_micro1_fetch.ps1` hidden in the checkout the registration script sits in
  (`-RepoPath` picks another), which **must be on `develop`**; on any other branch the run is
  skipped and the log says so.
- Registration refuses a missing repo, the Microsoft Store python stub, and a python that can't import
  `src.job_hunt.cli` from the repo (pass `-Python <path>` to pick another). Re-running replaces the task.
- It starts on battery, waits for the network, retries 3 times 10 minutes apart, and runs at the next
  opportunity if the PC was off at 14:00. Each run appends to `state/job_hunt/micro1-fetch.log` (the last
  500 lines are kept); `Get-ScheduledTaskInfo -TaskName "job-hunt micro1 fetch"` shows the last result.
- Obsidian Git only pushes while Obsidian is running, so the file reaches the VPS only if Obsidian runs
  after 14:00.

**On the VPS:** `hunt.yaml` is baked into the image, so run `deploy/vps/deploy.sh` once after this change
merges, or the VPS keeps calling the API (and gets 403).

## Serper costs credits

The `serper:` block in `hunt.yaml` searches 51 game and audio job sites through Google, one Serper credit
per site, so a daily run spends **about 51 credits (about 1,550 a month)**. The day's allowance
(`serper.daily_query_cap`, default: the number of sites) is counted in the database, so a re-run on the
same day, or a second machine on the same database, spends 0 more. The note shows "Serper: N searches
today (M this month)".

- **First run:** expect up to roughly 500 past-month results, which the filter and the scorer then work
  through (a score is one Haiku call each), so the first note is a big one.
- **Put the key in first:** add `SERPER_API_KEY` to `/etc/job-hunt/job-hunt.env`, then run
  `deploy/vps/deploy.sh` after the merge, because `hunt.yaml` is baked into the image. Until the key is
  there, every daily note carries "Serper: SERPER_API_KEY isn't set; skipped" and nothing is spent.
- A refusal (401/403/429) or an out-of-credits answer stops the rest of that day's searches, and the note
  says how far it got. Thin results (a Google snippet) are scored on the title and never get a CV draft
  until "draft anyway" is ticked.

## Upwork: the rate floor and the proposal tick

Upwork gigs arrive through JSearch (`upwork.com/freelance-jobs/...`). The engine never fetches upwork.com
and never submits anything there: Upwork's bot rules risk a permanent block, so the owner sends every
proposal himself.

- **Rate floor** (`upwork:` in `hunt.yaml`, applied in code by the gate): an *hourly* Upwork gig whose quoted
  USD/hr maximum is below its track's floor (`rate_floor_usd`, one per track, in your private `hunt.yaml`) loses
  `below_floor_penalty` points (2) and shows `⚠ below your rate floor ($N/hr): the posting says "..."`.
  Marked down, never hidden. A "$30+/hr" gig compares its minimum. Unknown pay gets `⚠ pay not stated`, another
  currency or period gets `⚠ pay not in USD/hr`, a fixed budget is ignored, and none of those is marked down. The
  scorer reads the pay (`pay_type`, `pay_min`, `pay_max`, `pay_quote`; a bad value is dropped to unknown and
  logged, it never fails a score); the gate only acts when the quote is in the posting and the figure is in the quote.
- **The tick:** an Upwork match at the show bar carries `- [ ] draft proposal (about $0.05)` under it. The bar
  is judged on the score *before* the floor penalty, so a marked-down gig keeps its box (and so does a
  favourite). Thin postings (a snippet) get no box. The $0.05 is an estimate (about 12k tokens in, a few hundred
  out): read the real cost off the spend ledger (`label = upwork_proposal`) after the first real use and put the
  measured number in `note.py`.
  Tick it in Obsidian. The daily run (or the next `hunt pdf`) queues it, and the **10-minute `hunt pdf`
  pass** drafts it: Sonnet 5.5 through the same spend guard and soft cap as the CV drafts, a 100 to 150 word
  proposal in the voice of the vault's `voice/Style Profile.md`. The line becomes
  `[x] proposal: [[...|Proposal]]`, a file `Proposal - Upwork.md` in the job's one folder under
  `Job Hunt/CV drafts/` (the CV draft's, or a new numbered one that a later CV draft then joins). It is never
  overwritten once it exists.
- **Rules a draft must pass** (`src/prompts/upwork_proposal.md`; `src/job_hunt/proposals.py` checks them):
  100 to 150 words (links don't count), only links from the allowed list (the master CV's portfolio link, the
  supplemental projects' links, and the pages in `hunt.yaml` `allowed_links` (a music page, a tools page); never LinkedIn, Discord or any contact
  profile), at least 2 different allowed links (1 for an automation gig) and one question, none of
  `content_policy.banned_phrases` (e.g. "AAA"), no email, phone number or messaging handle (Upwork keeps first
  contact on the platform), and every number or year must appear in the CV data or the posting. Tools, names and
  other claims are **not** checked in code, so read the draft before you send it. A missing contraction, a
  semicolon or a dash is only a `⚠` on the line.
- **Failures are final.** A bad draft is retried once inside the same pass (two Sonnet calls at most). If it
  still fails, the line becomes an unticked `- [ ] draft proposal (failed: ... tick to try again)` and nothing
  more is spent until you tick it again.
- **If the Style Profile is missing** from the vault, proposals are still drafted, with a notice in the
  `hunt pdf` log ("Style Profile not found ..."). Without LibreOffice, `hunt pdf` skips only the PDFs (exit 1
  only if one is waiting); ticks and proposals still run.
- `hunt status` shows how many proposals are queued. The proposal model needs a `pricing:` row in `hunt.yaml`
  (Sonnet 5.5 has one); without it proposals wait and the log says so.
- After this merges, run `deploy/vps/deploy.sh`: `hunt.yaml` and the prompt files are baked into the image.

## Telegram buttons

The daily digest is one Telegram message per top new match (score 4+ during the learning month, 6+ after it, before the Upwork rate-floor penalty,
at most 10 a day, best first; `telegram.button_min_score` and `telegram.max_match_messages` in `hunt.yaml`), each
with buttons, then one summary message ("+N more matches on the dashboard", the counts and the spend line).

| Button | What it does |
|--------|--------------|
| Draft CV | Runs the CV drafter for that posting (a thin posting is fine: he chose it), under the spend guard and soft cap. Sends the DOCX, then the gaps the adapter found, for a cover letter. A CV that already exists is sent again, never paid for twice. |
| Make PDF | Shown once a draft exists. Converts the DOCX as it is now (his vault edits included) and sends the PDF. |
| Draft cover letter | Sonnet 5.5 writes it in the Style Profile voice (about $0.05), saves `Cover Letter - <company>.md` in the job's folder and sends the file plus its text. Never overwrites an existing letter. |
| Applied / Not interested | Same as ticking `[x]` / `[-]` in the note (origin `telegram`, a label for the scorer). Written to the database **at the press** by the poller (no LLM, no vault, no work pass), then "Saved" is answered, a reply says what was saved with an **Undo** button (back to new, label dropped; each Undo is bound to the one label it was offered for and works once, so an older Undo after a newer label answers "That was changed since", a used one "Nothing to undo", and an Undo button from before this change is refused), and the card loses its two label buttons. The first choice stands. The day's note shows the tick after the next 10-minute `hunt pdf` pass. |

**Only the owner.** The listener acts only on presses from `JOB_HUNT_TELEGRAM_CHAT_ID`. For a private chat (a positive
id) both the chat and the person pressing must be that id. For a group or channel id (negative) the chat must match
and any member of that group may press, so keep it to a group that's only his. Anyone else is logged and ignored.
A revoked token (401, 403, 404) or a second reader of the bot (409) makes the poller exit non-zero, so the unit's
alert fires; network blinks back off from 5 s up to 60 s. Telegram allows one consumer of a bot's updates: "indiana jobs"
is the job hunt's own bot, so this service is its only `getUpdates` reader (a webhook on it would break the listener).

**How it runs** (so a press never races the daily run):

1. `job-hunt-bot.service` (always on, `Restart=always`, `OnFailure` sends the usual alert) runs `bot.sh`.
2. `bot.sh` loops over `hunt bot poll`, a small container (512 MB, no vault) that long-polls `getUpdates`
   (50 s), answers each press at once ("Drafting...", "Saved") and queues it in the database
   (`bot_actions`, one row per Telegram callback id, so a press runs at most once). It runs nothing. The offset
   is kept in the `meta` table.
3. When something is queued, `bot.sh` starts `hunt.sh bot` in the background (and carries on listening).
   `hunt.sh bot` takes the **same lock** as `run` and `pdf`, pulls the vault, runs `hunt bot work` in a container,
   then commits and pushes only `Job Hunt/`, exactly like the other modes. A press during the daily run just
   waits for the lock (up to an hour); the answer to the press has already gone out.
   `bot.sh` runs the poll and the work pass in the background and `wait`s on them, so listening never pauses while a
   pass runs or backs off, a press during a pass gets one follow-up pass right after it, and a TERM (every
   `systemctl stop` or `restart`) is handled at once: the poll container is stopped, `hunt.sh` stops its own
   container and keeps the lock until it has exited, and `bot.sh` exits 0, so a normal stop never sends the
   failure alert. Three polls or three passes failing in a row end it with exit 1: systemd restarts it, and a
   crash loop (5 in 10 minutes) reaches `OnFailure`. A poll that fails after queueing something still gets its pass.
   The loop is covered by `tests/job_hunt/test_bot_loop.py` (a fake `docker`, run for real under bash).
   Logs are `job-hunt[bot-poll]` (the loop) and `job-hunt[bot-work]` (`hunt.sh bot`).
4. `hunt bot work` first fails any press a dead worker left `running` for over `telegram.stale_action_minutes` (15)
   and tells him once ("That didn't finish (the server restarted). Tap again."): a paid action never re-runs by
   itself. Then it runs the queued actions once each, oldest first, re-reads his note ticks first so a re-render
   never undoes them, replies on Telegram, and re-renders the day notes. Every failure is one plain line in the
   chat (the spend cap says so). A press a crash left `running` is never run a second time.

The database gains `bot_actions`, `postings.dup_of`, `drafts.gaps` and the status origin `telegram` by itself the
first time the new code opens it (an old `status` table is rebuilt in place, rows kept).

**Never show a labelled job again.** A posting he marked applied or not interested is out of the matches, the
digest and the Matches section for good (it stays ticked in its own day's note). A new posting whose URL or
company + title (with a location both state and that fits: an unspecified location never hides other cities)
matches one he labelled, from any board, is stored but never scored (no money spent) and listed under "Below" as
`dup of labelled #id`. The company + title match lasts `labelled_hide_days` (90) from the label's date, the same for
Applied and Not interested; after that a re-post under a new URL is a new match. The labelled URL itself stays hidden.

**Cover-letter rules** (`src/prompts/cover_letter.md`, checked in `src/job_hunt/cover_letter.py` with the same
helpers as the Upwork proposals): links only from the allowed list, no email, phone, handle or messaging platform in
the body (the header carries his email and city only), none of `content_policy.banned_phrases`, and every number or
year must be in the CV data or the posting. A contraction, semicolon or dash slip is only a `⚠` on the file. A bad
draft is retried once; if it still fails, nothing is written and nothing more is spent. The letter is a `.md`
(no DOCX: the CV renderer is a template filler, not worth bending for a letter).

**Install** (after this merges; `hunt.yaml` and the prompt files are baked into the image, so `deploy.sh` rebuilds it first):

**First, back up the database.** The first run of the new image rebuilds the `status` table (one transaction, and a
half-done rebuild heals on the next open, but a copy costs nothing). Do it while no job is running:

```bash
systemctl stop job-hunt-pdf.timer job-hunt-run.timer   # nothing may hold the database during the copy
cp /var/lib/job-hunt/state/job_hunt/hunt.db /var/lib/job-hunt/state/job_hunt/hunt.db.$(date +%F).bak
```

Then deploy, and start the timers again after the bot is up (`systemctl start job-hunt-pdf.timer job-hunt-run.timer`).
Restart the bot after every later `deploy.sh` (`systemctl restart job-hunt-bot`): a running `bot.sh` doesn't notice a new image.

```bash
/opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-bot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now job-hunt-bot.service
journalctl -u job-hunt-bot -f
```

**Files on the PC.** The PC keeps a copy of the VPS folder `<vault>/Job Hunt/CV drafts/` (one folder per job) in
the repo's gitignored `applications\` folder. `scripts/sync_applications.ps1 -SshHost <vps>` copies it over: one
pax tar stream over ssh (`BatchMode`, so the ssh user needs a key and read access to the folder), extracted by
`scripts/extract_applications.py` (Windows `tar.exe` skips Cyrillic names; Python's `tarfile` doesn't, so it needs
Python 3.11.4 or newer: the repo's `.venv`, else `py -3`, or `-Python <exe>`). It never deletes and never overwrites
a file you edited on the PC: a file changed only on the VPS is replaced, one edited only here is kept, and one changed
on both sides is kept with the VPS version saved beside it as `<name> (VPS)<ext>`; it prints the counts. A file open
in Word is reported (exit 2) and the rest still syncs. One sync runs at a time, and a stalled ssh is stopped after
two minutes. It runs only when you run it (a Desktop shortcut, say); `-WhatIf` shows the ssh command.
The vault copy through Obsidian Git still works: `scripts/setup_job_applications_shortcut.ps1 -Target "<your vault>\Job Hunt\CV drafts"`
makes a Desktop shortcut "Job Applications" and a Quick Access pin for it (or set `JOB_HUNT_CV_DRAFTS`; idempotent, `-WhatIf` to preview).

## Dashboard

A private web page over the store: an inbox with the job beside it (tabs with counts, search, stars, Applied / Not
interested with reason chips and an Undo bar, keyboard keys), the CV PDF inside the page, an editable cover letter,
and live status for Draft CV / cover letter / PDF (the page polls while anything is queued or running). No login:
the container publishes 8090 on the host's `127.0.0.1` only, so reach it through a tunnel. Every write under `/api`
needs `Content-Type: application/json`, so another web page in your browser can't press the buttons.
Draft and PDF buttons queue the same `bot_actions` the Telegram buttons do; the bot's next work pass runs them
(within a minute), and a failed one shows its error on the page.

**Vault writes.** Saving a cover letter and "Redraft" (which moves the old file into the job folder's `.versions/`)
change files in the vault. The container has no git and no deploy key, so it does the file change under the same
lock `hunt.sh` takes (only that file is mounted: `-v /run/lock/job-hunt.lock:/job-hunt.lock`, `JOB_HUNT_LOCK=/job-hunt.lock` in the unit), then queues
a `vault_commit` action. The next `hunt.sh bot` pass (the queue timer starts one within a minute) pulls, commits only
`Job Hunt/` as `job-hunt: dashboard <what changed>` and pushes. A write made while a run holds the lock waits up to
20 seconds, then the page says to try again. Without `JOB_HUNT_LOCK` the dashboard refuses vault writes.
After pulling this version, copy the unit again (it gained the lock mount) before restarting the dashboard.

**CV editing renders in the dashboard.** The CV tab's Save and "Back to version" rebuild the DOCX and run LibreOffice
for the PDF inside the dashboard container, in the request, under the same lock. That's why the unit gives it
`--memory 768m --cpus 1` (it was `256m` / `0.5` when it only served pages): a cold `soffice` start needs a few hundred
MB and, at half a CPU, can get near the 60-second export timeout. If the PDF export still fails there, Save keeps the
new DOCX, says "PDF export failed", and the PDF pass remakes it. After pulling this version, copy the unit again (the
limits changed), then `systemctl daemon-reload` and restart the dashboard. Check one real Save with `docker stats
job-hunt-dashboard` and `dmesg | grep -i oom`.

```bash
/opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-dashboard.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now job-hunt-dashboard
```

On the PC: `ssh -L 8090:127.0.0.1:8090 <vps>`, then open http://localhost:8090. After a later `deploy.sh`,
`systemctl restart job-hunt-dashboard`.

**Open folder.** A job whose draft folder exists shows an "Open folder" link after its file links. A browser won't
open `file://` from a web page, so the link is `jobhunt://open/<job folder name>` (the name only, never a server
path), and `scripts/open_job_folder.ps1`, registered for your Windows user, opens `applications\<job folder name>` in
File Explorer. A missing folder triggers one sync first (at most one per 30 seconds from links); if it's still
missing, `applications\` opens instead. Any web page can start a `jobhunt://` link, so the handler refuses anything
but one plain name directly under `applications\` (no `..`, no `\ / : * ? " < > |`, no control characters, no
device names, at most 200 characters) and only ever opens a folder, never a file. The browser asks once whether to
open "Job Hunt folder" links. The link works only in the browser on the PC (the tunnelled `localhost:8090` page),
not on a phone.

One-time setup on the PC (current user only, no admin; `-Unregister` removes it):

1. Accept the VPS host key once by hand: `ssh <vps>`, answer yes, exit. The sync runs ssh with `BatchMode`, which
   fails on an unknown host key instead of asking.
2. Make sure Python 3.11.4 or newer is there (the repo's `.venv`, or `py -3`).
3. From the main checkout (not a worktree that will be deleted), sync once and register the link:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/sync_applications.ps1 -SshHost <vps>
powershell -ExecutionPolicy Bypass -File scripts/register_job_folder_link.ps1 -SshHost <vps> -WhatIf
powershell -ExecutionPolicy Bypass -File scripts/register_job_folder_link.ps1 -SshHost <vps>
```

After the repo moves, run `register_job_folder_link.ps1` again from its new place: it recognises its own handler by
the script name and updates the path (a `jobhunt` handler that runs anything else is left alone).

Check a link without opening anything: `scripts/open_job_folder.ps1 -Url "jobhunt://open/001%20-%20Acme" -Root <repo>\applications -WhatIf`.

## Failure alerts

All three services have `OnFailure=job-hunt-failure@%n.service`, which runs `notify-failure.sh <unit>` and
sends one Telegram message (`job-hunt: <unit> failed on <the host's hostname>. journalctl -u <unit>`). If the
token or chat id is missing it only logs.

## Install

1. Clone the code to `/opt/job-hunt/cv-pipeline` and the vault to `/var/lib/job-hunt/vault`
   (the root user needs push access to the vault through a deploy key). Create
   `/var/lib/job-hunt/state` and the env file above.
2. Push the private config from the PC (`deploy/vps/push-private-config.sh`, see "Private config").
3. Build the image: `/opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh`
4. Install the units:

```bash
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-run.service /etc/systemd/system/
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-pdf.service /etc/systemd/system/
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-failure@.service /etc/systemd/system/
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-run.timer /etc/systemd/system/
cp /opt/job-hunt/cv-pipeline/deploy/vps/systemd/job-hunt-pdf.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now job-hunt-run.timer job-hunt-pdf.timer
```

## Redeploy

```bash
/opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh
```

That fast-forwards the code clone, copies `/etc/job-hunt/private` into it and rebuilds `job-hunt:latest`. The next
timer tick uses it. After a change to a private file, run `deploy/vps/push-private-config.sh` on the PC first.

## Logs and checks

```bash
journalctl -u job-hunt-run -n 200
journalctl -u job-hunt-pdf -n 200
systemctl list-timers 'job-hunt-*'
systemctl start job-hunt-run.service   # run once by hand
```

A push that fails three times exits non-zero and leaves the commit local in the vault clone; the next
run retries.
