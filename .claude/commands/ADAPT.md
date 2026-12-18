You are running the cv-pipeline adaptation workflow for the owner's resume (the master CV named in the config).

The user has invoked: /ADAPT $ARGUMENTS

Your job is to run the full pipeline end to end. Follow these steps:

## Step 1 — Identify inputs

Parse `$ARGUMENTS` to extract:
- **JD source**: a file path, a URL, or inline text pasted directly
- **Company name**: look for it in the arguments or read it from the JD text
- **Role name**: look for it in the arguments or read it from the JD text

If the JD is inline text (not a file path), write it to a temp file under `outputs/_tmp_jd.txt` before proceeding.

If company or role cannot be determined from the arguments, read the JD content and infer them. If still ambiguous, ask the user before continuing.

## Step 2 — Run the pipeline

Execute:

```
python -m src.cli adapt \
  --jd <jd_path> \
  --company "<Company Name>" \
  --role "<Role Name>" \
  --pdf
```

Run from the project root (the folder that holds `config.yaml`). The virtual environment must be active — use `python` from the project's `.venv` if available.

## Step 3 — Report results

After the command completes, tell the user:
- The output folder path
- The DOCX and PDF file names
- Any validation warnings that appeared
- Any skill gaps flagged in the diff log

If the command fails, show the error and suggest a fix.

## Notes

- Output always goes to `outputs/<###> - <Company> - <Role>/` where `###` is the next sequential number (001, 002, 003…)
- File names inside the folder follow the pattern: `<Name> CV - <Title>.docx / .pdf` (`<Name>` from the master CV), where `<Title>` is the title rendered under the name
- Report any notices written to the `.warnings.log` next to the DOCX (missing supplemental file, title replaced by the content policy, AI job with no AI projects)
- Never add `--dry-run` unless the user explicitly asks to preview only
- Never edit the master CV or supplemental experience (paths in `config.yaml` / `config.local.yaml`) as part of this command
- For AI/ML job postings the CV title is "Audio Engineer" automatically; pass `--title "..."` only if the user asks for a different one
