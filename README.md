# CV Builder

Repository: https://github.com/rroblf01/cvbuilder

A Django (ASGI) web app to write CVs that work for both human recruiters and the
ATS / AI screening tools that read them first.

- **Accounts**: sign up, log in, and keep a private list of CVs.
- **CV list**: create, edit, duplicate (to tailor a CV to each job offer) and delete.
- **PDF import**: upload an existing CV in PDF and get an editable draft,
  including the photo.
- **Optional photo**: upload it (resized in the browser) or import it from the
  PDF. It is stored in the database and only served to its owner.
- **Simple editor** generated from a section catalogue: personal data, summary,
  experience, education, skills, languages, projects, certifications and a free
  section. Sections can be renamed, reordered, hidden or removed.
- **Starting structures**: chronological, skills first, first job, technical and
  academic.
- **Autosave** while you type (debounced), with optimistic locking so two tabs
  cannot silently overwrite each other.
- **Recommendations** for the AI-recruiting era, recalculated on every save, with
  a 0-100 readiness score. They are suggestions: each one can be ignored.
- **"Fix with AI" for recommendations**: proposes concrete changes (add, remove
  or modify, shown as before/after). Nothing is applied automatically: each
  change can be edited, applied or discarded.
- **Job offer match**: paste an offer and see which of its keywords your CV
  covers.
- **AI review** with a small local model (Ollama) through `pydantic_ai`.
- **Designs**: five visual themes (classic, modern, elegant, compact and
  sidebar) and seven accent colours. The first four keep a single column of
  real text, which is what ATS parsers read most reliably; the sidebar theme
  puts photo, contact and languages in a side column (its HTML keeps a linear
  reading order). Colour, rules, icons and level bars are pure CSS decoration.
- **Public link**: optionally publish the CV at `/preview/<name>/` (name chosen
  by the user, unique) as a web page identical to the PDF, with a download
  button. It is marked `noindex` and can be unpublished at any time.
- **Exports**: printable page (print to PDF), plain text "as an ATS reads it",
  and JSON.

The interface is plain HTML, CSS and JavaScript (no build step, no frameworks)
and runs under a strict Content Security Policy.

## Requirements

- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- Optional: an [Ollama](https://ollama.com) server for the AI features

## Getting started

```bash
uv sync
uv run manage.py migrate
uv run manage.py createsuperuser   # optional, for /admin/
uv run manage.py runserver
```

Open http://127.0.0.1:8000, create an account and start writing.

Run the tests with:

```bash
uv run manage.py test
```

### Linting

The `lint` dependency group installs [ruff](https://docs.astral.sh/ruff/),
[ty](https://docs.astral.sh/ty/) and [djLint](https://djlint.com/):

```bash
uv sync --group lint
uv run ruff check .                 # Python lint
uv run ruff format --check .        # Python formatting
uv run ty check                     # type checking
uv run djlint templates accounts/templates cvs/templates --lint    # template lint
uv run djlint templates accounts/templates cvs/templates --check   # template formatting
```

Notes:

- ty does not understand Django model fields yet, so `cvs/models.py`
  annotates the value type of each field (with an ignore comment on the
  field definition). The rest of the code gets real types.
- A few lines of `cvs/templates/cvs/preview.html` are excluded from djLint
  formatting (`djlint:off`): whitespace between inline tags there ends up in
  the printed CV and in what ATS parsers read.

The tests live in `cvs/tests/`, one module per area (`test_import.py`, `test_views.py`…).
The suite includes browser tests (`cvs/tests/test_ui.py`) that drive a headless
Firefox through Marionette, the automation protocol built into Firefox, so no
extra package or driver is needed. They are skipped when Firefox is not
installed; set `CV_SKIP_UI_TESTS=1` to skip them explicitly.

## Configuration

All settings come from environment variables:

| Variable | Default | Description |
| --- | --- | --- |
| `DJANGO_DEBUG` | `1` | Set to `0` in production. |
| `DJANGO_SECRET_KEY` | dev-only key | **Required** when debug is off. |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | Comma separated. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | – | Comma separated, e.g. `https://cv.example.com`. |
| `DJANGO_DB_PATH` | `db.sqlite3` | SQLite database file. |
| `DJANGO_TIME_ZONE` | `Europe/Madrid` | |
| `OLLAMA_BASE_URL` | see `settings.py` | OpenAI-compatible endpoint of the Ollama server. |
| `OLLAMA_MODEL` | `ollama:granite4:350m` | `pydantic_ai` model name. |
| `OLLAMA_API_KEY` | – | Only if your Ollama server requires one. |
| `CV_AI_ENABLED` | `1` | Set to `0` to hide every AI feature. |
| `CV_AI_TIMEOUT` | `45` | Seconds allowed for a whole AI review. |
| `CV_AI_CONCURRENCY` | `4` | Parallel requests to the model per review. |
| `CV_ALLOW_SIGNUP` | `1` | Set to `0` to disable public registration. |
| `CV_MAX_CVS_PER_USER` | `3` | CVs per account. |
| `CV_MAX_CV_BYTES` | `153600` | Maximum size of one CV's content (JSON). |
| `CV_MAX_PHOTO_BYTES` | `1572864` | Maximum photo size (bytes). |
| `CV_MAX_PHOTO_SIDE` | `2000` | Maximum photo width/height (pixels). |
| `CV_MAX_PDF_BYTES` | `5242880` | Maximum PDF size for imports. |
| `CV_MAX_REQUEST_BYTES` | `262144` | Maximum body of any other request. |
| `CV_RATE_LIMITS` | `1` | Per IP / per user request limits (429). |
| `CV_AI_MAX_JOBS` | `3` | AI requests running at once in the whole server. |

## Production

```bash
export DJANGO_DEBUG=0 DJANGO_SECRET_KEY='…' DJANGO_ALLOWED_HOSTS=cv.example.com
uv run manage.py migrate
uv run manage.py collectstatic --noinput
uv run daphne --bind 0.0.0.0 --port 8000 --proxy-headers cvbuilder.asgi:application
```

The `Dockerfile` does the same (static files at build time, migrations at
start) and exposes a `/healthz` endpoint for health checks.


Static files are served by [WhiteSnout](https://pypi.org/project/whitesnout/)
from `staticfiles/static/`, with hashed file names (`ManifestStaticFilesStorage`)
so they can be cached by browsers and still update right after a deploy. Put a TLS-terminating reverse proxy in front.

## How it works

### Async all the way

The project only exposes an ASGI application. Every view is `async def` and uses
Django's native async APIs (`aauthenticate`, `alogin`, `alogout`, `aget`,
`aupdate`, `asave`, `adelete`, `async for`…). Where Django is still synchronous,
`cvbuilder/asyncutils.py` provides async wrappers that run the work in a thread:
template rendering, password validation and password hashing.

### Recommendations (`cvs/checks.py`)

Deterministic rules that run on every autosave: missing contact data, headline,
summary length, clichés, weak openers ("me encargaba de…"), achievements without
figures, dates, reverse-chronological order, skills not backed by experience,
non-standard section titles, emojis, personal data that may introduce bias…
plus a guide of general advice for AI-driven recruiting.

### AI review with a small model (`cvs/ai.py`)

The default model is tiny (350M parameters), so it is never asked for an open
opinion. The prompts were chosen by measuring them on a labelled set of CV lines:

- Direct yes/no classification was close to random, but **copying a span** of
  the text ("copy the result mentioned in this line, or answer NONE") was
  accurate. Every diagnostic is therefore an extraction, and an answer is only
  trusted when its words really appear in the CV (**grounding**).
- Few-shot examples are sent as previous chat turns, which works better than
  inline examples for small chat models.
- **Rewrites are hybrid**: the opening verb is fixed with deterministic rules
  (`cvs/verbs.py`, e.g. "programaba" → "Programé", "Gestión de" → "Gestioné")
  and the model only appends a result with a `[X]` placeholder. Several
  candidates are sampled, filtered (numbers kept, no invented names, no
  nonsense like "reducing customer satisfaction") and the most repeated one is
  suggested.
- Job offer keywords are extracted by the model, grounded in the offer text and
  merged with rule-based detection of technologies and acronyms.

All model calls are async, limited by a semaphore and a global timeout. If the
model is unavailable, the app keeps working without AI.

### Fix proposals (`cvs/fixes.py`)

Each recommendation that can be solved with the CV's own data gets a list of
changes. The model is only used where it proved reliable (hybrid rewrites of
achievement lines, grounded skill and profession extraction); the rest
(clichés, first person, duplicates, ordering, splitting long lines…) is
rule-based. Rewrites are rejected if they drop any content word of the
original. Recommendations that need information only the user has (phone,
dates…) do not offer a fix.

### Abuse protection (`cvbuilder/limits.py`)

- **Request size** is checked in an ASGI middleware *before* Django, which
  otherwise reads (and spools to disk) the whole body first. Oversized bodies
  get a 413 immediately, with or without `Content-Length`.
- **Quotas**: CVs per user (safe against concurrent requests), size of a CV,
  photo size and dimensions (read from the image header, never decoded).
- **Rate limits** per IP or user on login (also per username), sign-up, admin
  login, AI, import, saving, photo, sharing and public pages.
- **AI**: a global cap of concurrent AI jobs protects the model server.
- **PDF**: pypdf runs with much stricter decompression limits than its
  defaults (decompression bombs are rejected) and any parsing error becomes a
  user-facing message, never a server error.

### Not found pages (`cvbuilder/errors.py`)

The same policy applies with `DEBUG` on or off (a catch-all route handles
unknown URLs and a middleware handles `Http404` raised by views):

- `/preview/...` without a published CV: a "CV not available" page (404).
- Requests from the editor (JSON): a JSON 404.
- Static files and photos: a plain 404.
- Anything else: redirect to the home page with a message. A CV owned by
  someone else is treated exactly like a missing one.

### PDF import (`cvs/importer/`)

1. [pypdf](https://pypi.org/project/pypdf/) extracts the text in *layout* mode
   plus the links stored in the PDF annotations (`cvs/pdftext.py`), in a
   short-lived separate process with a time limit (`worker.py`). Two-column
   layouts are detected from the text positions and read column by column, so a
   sidebar is not mixed with the main content.
2. A deterministic parser (`parsing.py`) finds section titles, date ranges
   (which separate the entries of experience, education…), "Label: value"
   records (`cvs/labeled.py`), skill lists, languages with levels, email, phone
   and links.
3. The model only resolves what rules cannot, with small grounded questions
   (`tasks.py`, `builder.py`, `entries.py`): which header line is the job title
   and which the company, the degree, the name and the headline. Keywords take
   precedence and any model failure falls back to heuristics. CVs without
   recognisable headings are split at the lines with dates and each chunk is
   classified as a job or studies.
4. The result is checked (`review.py`): sentences, dates or labels in the
   title/company/degree/school fields are moved out, and a second round of
   questions fills what is still missing, within the same time budget.

The photo is taken from the images of the first page: roughly square, large
enough, without transparency and with many intermediate tones (which rules out
logos and QR codes). JPEG images are used as they are and raw pixels are
encoded as PNG by a small pure-Python encoder (`cvs/photos.py`), so no imaging
library is needed.

Only PDFs with selectable text can be imported (scanned CVs are rejected, and
an ATS could not read them either). The result is a draft for the user to
review.

### Editor (`static/js/editor/`)

Vanilla JavaScript split into native ES modules loaded from `main.js`, which
starts everything: `state.js` (the CV being edited), `autosave.js`, `form.js`
(the generated form), `review.js` (recommendations and AI review),
`proposals.js` (proposed changes), `preview.js`, `design.js`, `offer.js` and
`versions.js`. The modules do not import each other in cycles: autosave sends a
`cv:saved` event and the parts that show the result listen to it. That keeps
the hashed file names of `ManifestStaticFilesStorage` working inside `import`
statements (`cvbuilder/storage.py`).

Photos and logos are resized in the browser before uploading. SVG logos are
rasterised there too, so the server only ever stores PNG/JPEG/WebP (an SVG can
contain scripts).

## License

[MIT](LICENSE) © 2026 Ricardo Robles Fernández
