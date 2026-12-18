# syntax=docker/dockerfile:1
# Job-hunt image for the VPS. Built by deploy/vps/deploy.sh; run by deploy/vps/hunt.sh.
FROM python:3.14-slim

# LibreOffice (DOCX -> PDF) plus fallback fonts: Liberation, Carlito (Calibri) and Caladea (Cambria)
# cover a font the DOCX names but we lack. The CV itself is set in IBM Plex Sans (body, headings) and
# IBM Plex Serif (name, company lines), see config.yaml and src/renderer.py. Debian trixie has no
# fonts-ibm-plex package, so those come from IBM's release zips in the next step.
# libreoffice-writer-nogui exists on Debian 13 (trixie); older bases only have libreoffice-writer.
RUN apt-get update \
    && (apt-get install -y --no-install-recommends libreoffice-writer-nogui \
        || apt-get install -y --no-install-recommends libreoffice-writer) \
    && apt-get install -y --no-install-recommends \
        fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea tzdata \
    && rm -rf /var/lib/apt/lists/*

# IBM Plex (OFL-licensed) from the IBM/plex GitHub releases: Plex Sans 1.1.0, Plex Serif 2.0.0.
# The build fails if a download's sha256 differs. Only */fonts/complete/ttf/*.ttf is kept, flattened.
# The zips are read in memory, so none is left on disk.
ARG PLEX_SANS_URL=https://github.com/IBM/plex/releases/download/%40ibm/plex-sans%401.1.0/ibm-plex-sans.zip
ARG PLEX_SANS_SHA256=fb365d910566e6d199cc2c15579a7dd9a267128e18431a394ed81f1970c69200
ARG PLEX_SERIF_URL=https://github.com/IBM/plex/releases/download/%40ibm/plex-serif%402.0.0/ibm-plex-serif.zip
ARG PLEX_SERIF_SHA256=c006b095c47b919c6c8d78319e9e628745033f5db94507c1c9dfe4b35dd51f1e
RUN python - <<'PY'
import fnmatch, hashlib, io, os, urllib.request, zipfile

dest = "/usr/share/fonts/truetype/ibm-plex"
os.makedirs(dest, exist_ok=True)
for url, want in ((os.environ["PLEX_SANS_URL"], os.environ["PLEX_SANS_SHA256"]),
                  (os.environ["PLEX_SERIF_URL"], os.environ["PLEX_SERIF_SHA256"])):
    data = urllib.request.urlopen(url, timeout=120).read()
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise SystemExit(f"sha256 mismatch for {url}: got {got}, want {want}")
    kept = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            if fnmatch.fnmatch(name, "*/fonts/complete/ttf/*.ttf"):
                with open(os.path.join(dest, os.path.basename(name)), "wb") as f:
                    f.write(z.read(name))
                kept += 1
    if not kept:
        raise SystemExit(f"no TTF files found in {url}")
    print(f"installed {kept} fonts from {url}")
PY
RUN if command -v fc-cache >/dev/null 2>&1; then fc-cache -f; fi

ENV TZ=America/Toronto \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# The page check's browser fallback (src/job_hunt/browser.py): Playwright plus Chromium's headless shell and the
# system libraries it needs. Installed before the code is copied, so a code change doesn't re-download Chromium.
# Accepted risk: the job runs as root (no USER) because the mounted vault and state belong to the host and their
# owner isn't known from here; Chromium runs without its sandbox. hunt.sh drops every capability but CHOWN,
# DAC_OVERRIDE and FOWNER, blocks privilege gain and caps processes; the browser only reaches hosts whose names
# resolve to public addresses when checked, and never connects a WebSocket.
# Accepted risk: DNS rebinding between that check and the connection (a name that answers public, then private) is
# not closed; the real fix is an egress rule on the host (the hunt container on its own Docker network, DOCKER-USER
# drops toward private ranges). A rebind gets a cookieless GET of an unauthenticated internal page, nothing more.
COPY pyproject.toml /tmp/pyproject.toml
RUN pip install --no-cache-dir "$(python -c 'import tomllib; print(tomllib.load(open("/tmp/pyproject.toml", "rb"))["project"]["optional-dependencies"]["browser"][0])')" \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir ".[browser]"

# soffice lands on PATH as /usr/bin/soffice; src/pdf_export.py find_soffice() uses shutil.which.
CMD ["python", "-m", "src.cli", "hunt", "--help"]
