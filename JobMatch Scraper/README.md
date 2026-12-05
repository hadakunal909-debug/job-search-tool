# JobMatch

A personal job-search app. Flask + a 1,192-board scrape pipeline across 38 applicant-tracking
systems + an offline résumé grader + a Chrome extension that fills application forms. ~38,800
jobs, three scrape runs a weekday. Live at **owlhire.org** on shared cPanel
(formerly jobmatch.astrochakra.co and stemjobs1.astrochakra.co, which now redirect).

<img src="docs/img/surfaces.svg" width="900" alt="Three runtime surfaces — the Flask app, the scrape pipeline and the Chrome extension — over a shared spine of core.py and db.py, and the four database backends db.py chooses between.">

*Generated from the source by `scripts/build_docs.py`. Four diagrams, offline and in colour:
[docs/map.html](docs/map.html).*

## Three things that will cost you an afternoon if you don't read them

> ⚠ **`git push` does not deploy.** Deploying is a zip: `python scripts/build_deploy_zip.py` →
> cPanel File Manager → Upload → Extract → `touch tmp/restart.txt`. `.cpanel.yml` exists and never
> runs, because cPanel only executes it for a repo hosted on cPanel. → [docs/OPERATIONS.md](docs/OPERATIONS.md)

> ⚠ **The feed filter exists three times** and all three must agree: `web.py::_filter_rows`
> (server), `static/app.js::matches()` (client), `core.py::prefs_match` (email digest).
> `scripts/feed_parity.py` is the only thing keeping them in step. → [docs/INDEX.md](docs/INDEX.md)

> ⚠ **`idf.json` is source-of-truth, not a cache.** A partial rebuild silently re-weights every
> match score in the corpus. → [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## I have a problem in…

| …this area | Start here |
|---|---|
| a page renders wrong, a route 404s | `web.py` — 87 routes, no blueprints → [docs/MAP.md](docs/MAP.md) |
| a job is missing from the feed | the intake funnel → [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| a board suddenly returns nothing | the ATS adapters in `scraper/__init__.py` → [docs/MAP.md](docs/MAP.md) |
| match scores look wrong | `core.py` scoring cluster + `scraper/score_jobs.py` |
| the résumé grader or Resume Brain | `resume_score.py`, `resume_brain/` |
| "the database isn't saving" | `db.py::_LazyHTTP` transport dispatch → [docs/INDEX.md](docs/INDEX.md) |

Full symptom → file:line lookup: **[docs/INDEX.md](docs/INDEX.md)**.

## Getting started

```bash
python web.py
```

Serves on :5000. Tests: `python scripts/run_tests.py`. See
[docs/OPERATIONS.md](docs/OPERATIONS.md) for environment variables, the schedule, and how to add a
board or a user.

`app.py` is the retired Streamlit UI — it still boots, which is the trap. Nothing imports it.

## The docs

| File | Answers |
|---|---|
| [CLAUDE.md](CLAUDE.md) | What must I know before touching anything? |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How does this work? Where do I start reading? |
| [docs/INDEX.md](docs/INDEX.md) | X is broken — which file? *(generated)* |
| [docs/MAP.md](docs/MAP.md) | Where is `_persist_derived`? *(generated)* |
| [docs/map.html](docs/map.html) | Show me the shape. Four diagrams, offline. *(generated)* |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | How do I deploy / what env var / what runs at 13:00? |
| [docs/SESSION_HANDOFF_PROMPT.md](docs/SESSION_HANDOFF_PROMPT.md) | What changed recently, what's still open? |

`docs/LOAD_SECURITY_QUALITY_REPORT.md` and `everify_insights.md` are dated measurement reports,
preserved as measured rather than kept current.

The generated docs are rebuilt by `python scripts/build_docs.py` and CI fails if they don't match
the source — so a line number in them is correct by construction, not by anyone's diligence.
