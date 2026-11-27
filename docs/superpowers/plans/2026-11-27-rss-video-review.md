# RSS Video Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task in this session.

**Goal:** Deliver a local RSS episode-to-video review app with editable captions,
explicit speaker labels, selected vertical clips and approval-bound local exports.

**Architecture:** A new Python package, independent of legacy `src`, serves a built
React UI and SQLite-backed jobs. One managed worker claims immutable task snapshots;
local ASR and FFmpeg produce validated, versioned artifacts.

**Tech Stack:** Python 3.11, FastAPI/Uvicorn, SQLite, feedparser, faster-whisper,
FFmpeg/ffprobe, Pillow, React/TypeScript/Vite, pytest and Playwright.

---

## File map

`rss2vid_local/` contains `models.py` (validated contracts), `store.py` (SQLite/CAS
and artifact decisions), `intake.py` (pinned HTTPS and RSS), `media.py` (probe,
subprocesses, captions and rendering), `pipeline.py` (ASR/suggestions/snapshots),
`worker.py` (durable task execution), `api.py` (loopback API) and `__main__.py`
(launcher/model setup). `web/` holds the independent frontend and lockfile.
`tests/` covers behavior; `scripts/verify_milestone.py` exercises local fixture media.
`pyproject.toml`, `.gitignore`, and `README.md` configure/document the new path.
Legacy modules/dependencies/binary are untouched. Job data is excluded from Git.

## Task 1: Contracts and durable storage

- [ ] Add `pyproject.toml` with runtime/test dependencies and an `rss2vid-local`
  entry point; use a dedicated `.venv`. Define strict Pydantic Cue, Clip, Brand,
  Edit and CopilotImport contracts. Source times are integer microseconds.
- [ ] Write `tests/test_review.py` for non-overlapping/in-bounds cues, 15-90-second
  clips, stale edit rejection, independent clip invalidation and approval checks:

  ```python
  def test_rejects_stale_edits(store, job):
      store.edit(job["id"], 0, {"title": "first"})
      with pytest.raises(Conflict):
          store.edit(job["id"], 0, {"title": "lost"})
  ```

- [ ] Run `.venv\Scripts\python -m pytest tests\test_review.py -q`; expect missing
  modules first. Implement SQLite jobs/tasks/artifacts, atomic CAS edit writes,
  immutable render snapshots and checksum-bound approvals. Invalidation compares
  output keys, not global job revision. Explicitly store source/raw ASR provenance.
- [ ] Repeat the test command, expect pass; commit this foundation with the required
  Co-authored-by trailer.

## Task 2: Safe intake, model setup and durable worker

- [ ] Write `tests/test_intake.py` for HTTP rejection, local/mixed DNS rejection,
  redirects, absent Content-Length byte caps, entity/DTD rejection and GUID handling:

  ```python
  def test_private_destination_is_rejected():
      with pytest.raises(ValueError, match="public"):
          validate_addresses(["127.0.0.1", "8.8.8.8"])
  ```

- [ ] Implement an `http.client.HTTPSConnection` subclass connecting only to a
  prevalidated IP while retaining hostname TLS verification. Revalidate every
  redirect; enforce 443/HTTPS, five redirects, 10/30-second timeouts and bounded
  total deadlines/decoded byte limits. Reject compressed HTTP transfer encodings,
  XML entities and DTDs; parse fetched bytes only and select explicit enclosures.
- [ ] Add local-only model loading. CLI `model-download --consent` acquires a pinned
  public small-model revision and records checksums; no implicit acquisition in ASR.
  Decode source to 16 kHz mono for ASR, retain original-time timestamps, save raw
  and reviewed cues separately. CPU INT8/beam 5/VAD is the baseline.
- [ ] Implement persisted task enqueue/claim/retry, progress and cancellation.
  Worker executes one child task at a time; API owns the worker lifecycle.
  Restart reclaims interrupted tasks and reconciles completed artifact manifests.
  Stop only owned process IDs/descendants. Never treat interruption as completion.
- [ ] Run `.venv\Scripts\python -m pytest tests\test_intake.py tests\test_review.py -q`;
  expect pass. Commit the intake/worker change.

## Task 3: Rendering and deterministic suggestions

- [ ] Add `tests/test_pipeline.py` for heuristic labels/non-overlap, unchanged manual
  selections, strict manual Copilot JSON import, clipping/rebasing cues, and render
  keys that ignore unrelated clip edits:

  ```python
  def test_caption_intersection():
      assert relative_cues([Cue(start_us=0, end_us=2_000_000, text="Hi")],
                           1_000_000, 3_000_000)[0].start_us == 0
  ```

- [ ] Implement 30-60-second sentence-boundary candidates, ranked by speech ratio,
  longest-gap and start time; no inferred meaning. Manual imports have exact job
  and transcript revisions, bounded fields and timestamps.
- [ ] Add a licensed bundled Noto Sans font and its OFL notice. Pillow generates
  layout-safe brand plates; FFmpeg combines waveform, accent motion, progress,
  shared ASS/SRT/VTT display cues, explicit audio trim/rebasing and original audio.
  Final outputs use 1080p landscape/vertical, H.264 CRF20/medium, AAC192k/48k,
  30 fps/yuv420p/faststart; samples use half-resolution and cannot be approved.
- [ ] Probe tool capabilities at setup. Validate duration, A/V alignment, dimensions,
  codec and fps; check caption bounds and layout before completion. Atomic output
  publication includes manifest/checksums. Export copies only approved current
  checksum-verified artifacts into generated version directories.
- [ ] Run all backend tests, then a 15-second locally created speech-free test
  fixture through render/probe. No podcast download is needed for renderer tests.
  Commit passing rendering behavior.

## Task 4: Loopback API and review UI

- [ ] Add API tests for invalid Host/Origin/session token, revision conflicts,
  unauthorized decision/export, bounded upload/import, and managed-ID media paths.
  Expose jobs, explicit feed fetch/episode select/download, editing, tasks,
  suggestions, brand asset intake, source/artifact playback and decisions.
- [ ] Implement token bootstrap to an HttpOnly SameSite cookie, exact origin checks,
  no broad CORS, bounded request bodies and byte-range media playback. Error paths
  return visible actionable messages without raw signed URLs or credentials.
- [ ] Build responsive React workspace with Clawpilot theme, episode list, rights
  acknowledgment, language, status/cancel/retry, transcript seek/edit/split/merge,
  explicit labels, numeric and range clip boundaries, optional branding, preview/
  final render, actual artifact players, approve/reject notes and approved export.
  Persist whole-job edits with revision checks and visible unsaved/save-error states.
  Manual Copilot export warns about cloud submission; imported output is unverified.
- [ ] Run `npm --prefix web run build` (includes TypeScript checking) and backend
  API tests. Build assets served by FastAPI; missing build yields a setup error,
  not an empty success page. Commit UI/API.

## Task 5: End-to-end acceptance and documentation

- [ ] Create `scripts/verify_milestone.py` using a permission-cleared short fixture
  (self-created speech if a local recorder is unavailable; otherwise a public-domain
  source with documented permission). Run actual local ASR, correct a cue/name,
  choose a vertical clip, render both outputs, verify sidecars/probe and checksum
  approval/export. Do not present fixture output as a real podcast episode.
- [ ] Test cancellation/restart recovery and artifact invalidation against the actual
  persisted database. Use Playwright on the local server to check edit/save/playback/
  review and capture a screenshot; stop self-contained test processes afterward.
- [ ] Update README with install/build/model consent/run commands, resource and
  rights requirements, manual Copilot limitation, no-upload promise and local data
  cleanup behavior. Run full focused suite, production build and `git diff --check`.
- [ ] Publish real verified media/screenshot or browser deliverables. Report any
  unverified environment-dependent capability plainly. Commit final verified work;
  no pull request. Keep current-request SQL todos up to date.

## Self-review / coverage

All approved spec sections map to Tasks 1-5. Deliberate exclusions are uploads,
hosted AI, automatic diarization, binary FFmpeg redistribution and GPU installation.
Stage-level resumption is explicit. Review decisions are bound to actual artifact
hashes, not selected clips. Validation uses real encoded media and actual ASR where
feasible; fixture tests do not claim real-episode editorial quality.
