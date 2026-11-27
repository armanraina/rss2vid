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

- [x] Add `pyproject.toml` with runtime/test dependencies and an `rss2vid-local`
  entry point; use a dedicated `.venv`. Define strict Pydantic Cue, Clip, Brand,
  Edit and CopilotImport contracts. Source times are integer microseconds.
- [x] Write `tests/test_review.py` for non-overlapping/in-bounds cues, 15-90-second
  clips, stale edit rejection, independent clip invalidation and approval checks:

  ```python
  def test_rejects_stale_edits(store, job):
      store.edit(job["id"], 0, {"title": "first"})
      with pytest.raises(Conflict):
          store.edit(job["id"], 0, {"title": "lost"})
  ```

- [x] Run `.venv\Scripts\python -m pytest tests\test_review.py -q`; expect missing
  modules first. Implement SQLite jobs/tasks/artifacts, atomic CAS edit writes,
  immutable render snapshots and checksum-bound approvals. Invalidation compares
  output keys, not global job revision. Explicitly store source/raw ASR provenance.
- [x] Repeat the test command, expect pass; commit this foundation with the required
  Co-authored-by trailer.

## Task 2: Safe intake, model setup and durable worker

- [x] Write `tests/test_intake.py` for HTTP rejection, local/mixed DNS rejection,
  redirects, absent Content-Length byte caps, entity/DTD rejection and GUID handling:

  ```python
  def test_private_destination_is_rejected():
      with pytest.raises(ValueError, match="public"):
          validate_addresses(["127.0.0.1", "8.8.8.8"])
  ```

- [x] Implement an `http.client.HTTPSConnection` subclass connecting only to a
  prevalidated IP while retaining hostname TLS verification. Revalidate every
  redirect; enforce 443/HTTPS, five redirects, 10/30-second timeouts and bounded
  total deadlines/decoded byte limits. Reject compressed HTTP transfer encodings,
  XML entities and DTDs; parse fetched bytes only and select explicit enclosures.
- [x] Add local-only model loading. CLI `model-download --consent` acquires a pinned
  public small-model revision and records checksums; no implicit acquisition in ASR.
  Decode source to 16 kHz mono for ASR, retain original-time timestamps, save raw
  and reviewed cues separately. CPU INT8/beam 5/VAD is the baseline.
- [x] Implement persisted task enqueue/claim/retry, progress and cancellation.
  Worker executes one child task at a time; API owns the worker lifecycle.
  Restart reclaims interrupted tasks and reconciles completed artifact manifests.
  Stop only owned process IDs/descendants. Never treat interruption as completion.
- [x] Run `.venv\Scripts\python -m pytest tests\test_intake.py tests\test_review.py -q`;
  expect pass. Commit the intake/worker change.

## Task 3: Rendering and deterministic suggestions

- [x] Add `tests/test_pipeline.py` for heuristic labels/non-overlap, unchanged manual
  selections, strict manual Copilot JSON import, clipping/rebasing cues, and render
  keys that ignore unrelated clip edits:

  ```python
  def test_caption_intersection():
      assert relative_cues([Cue(start_us=0, end_us=2_000_000, text="Hi")],
                           1_000_000, 3_000_000)[0].start_us == 0
  ```

- [x] Implement 30-60-second sentence-boundary candidates, ranked by speech ratio,
  longest-gap and start time; no inferred meaning. Manual imports have exact job
  and transcript revisions, bounded fields and timestamps.
- [x] Add a licensed bundled Noto Sans font and its OFL notice. Pillow generates
  layout-safe brand plates; FFmpeg combines waveform, accent motion, progress,
  shared ASS/SRT/VTT display cues, explicit audio trim/rebasing and original audio.
  Final outputs use 1080p landscape/vertical, H.264 CRF20/medium, AAC192k/48k,
  30 fps/yuv420p/faststart; samples use half-resolution and cannot be approved.
- [x] Probe tool capabilities at setup. Validate duration, A/V alignment, dimensions,
  codec and fps; check caption bounds and layout before completion. Atomic output
  publication includes manifest/checksums. Export copies only approved current
  checksum-verified artifacts into generated version directories.
- [x] Run all backend tests, then a 15-second locally created speech-free test
  fixture through render/probe. No podcast download is needed for renderer tests.
  Commit passing rendering behavior.

## Task 4: Loopback API and review UI

- [x] Add API tests for invalid Host/Origin/browser context, revision conflicts,
  unauthorized decision/export, bounded upload/import, and managed-ID media paths.
  Expose jobs, explicit feed fetch/episode select/download, editing, tasks,
  suggestions, brand asset intake, source/artifact playback and decisions.
- [x] Implement direct local launch (user-requested revision), exact origin and browser-context checks,
  no broad CORS, bounded request bodies and byte-range media playback. Error paths
  return visible actionable messages without raw signed URLs or credentials.
- [x] Build responsive React workspace with Clawpilot theme, episode list, rights
  acknowledgment, language, status/cancel/retry, transcript seek/edit/split/merge,
  explicit labels, numeric and range clip boundaries, optional branding, preview/
  final render, actual artifact players, approve/reject notes and approved export.
  Persist whole-job edits with revision checks and visible unsaved/save-error states.
  Manual Copilot export warns about cloud submission; imported output is unverified.
- [x] Run `npm --prefix web run build` (includes TypeScript checking) and backend
  API tests. Build assets served by FastAPI; missing build yields a setup error,
  not an empty success page. Commit UI/API.

## Task 5: End-to-end acceptance and documentation

- [x] Create `scripts/verify_milestone.py` using a permission-cleared short fixture
  (self-created speech if a local recorder is unavailable; otherwise a public-domain
  source with documented permission). Run actual local ASR, correct a cue/name,
  choose a vertical clip, render both outputs, verify sidecars/probe and checksum
  approval/export. Do not present fixture output as a real podcast episode.
- [x] Test cancellation/restart recovery and artifact invalidation against the actual
  persisted database. Use Playwright on the local server to check edit/save/playback/
  review and capture a screenshot; stop self-contained test processes afterward.
- [x] Update README with install/build/model consent/run commands, resource and
  rights requirements, manual Copilot limitation, no-upload promise and local data
  cleanup behavior. Run full focused suite, production build and `git diff --check`.
- [x] Publish real verified media/screenshot or browser deliverables. Report any
  unverified environment-dependent capability plainly. Commit final verified work;
  no pull request. Keep current-request SQL todos up to date.

## Execution evidence

The final backend suite passes 41 tests, including the user-requested direct-launch
revision and hostile-origin/browser-context regressions. TypeScript and production
Vite builds pass. A fresh browser opens the bare local URL without a token/cookie
and completes caption editing, playback, approval, local export and rejection.
Real local small/CPU INT8 ASR produced six editable cues from a 33.365-second
self-created test recording. Final 1920x1080 landscape and a 20-second 1080x1920
vertical MP4 passed stream/duration checks, caption/name checks, checksum-bound
review/export and independent clip invalidation. A real worker subprocess passed
cancellation, interrupted-stage restart and successful sample retry.

Browser acceptance passed persisted caption edit/reload, both video dimensions and
actual playback, approve/export/reject, with no page errors. The example RSS feed
loaded through pinned HTTPS (44 episodes/audio enclosures); no real episode audio
was downloaded. The configured npm audit proxy failed, but the public registry
runtime audit reported zero vulnerabilities.

Execution adjustments: used `Set-Location web; npm ...` because relative npm
`--prefix` failed in this Windows extended-path worktree. Renderer verification used
the longer speech fixture rather than a silent 15-second proxy, covering actual ASR
as well as media. Split waveform generation into its own bounded local FFmpeg stage
after reproducing a shared-branch framesync EOF stall. Backend/frontend work beyond
the foundation is committed together after end-to-end validation.

## Self-review / coverage

All approved spec sections map to Tasks 1-5. Deliberate exclusions are uploads,
hosted AI, inferred real-world identities, binary FFmpeg redistribution and GPU installation.
Stage-level resumption is explicit. Review decisions are bound to actual artifact
hashes, not selected clips. Validation uses real encoded media and actual ASR where
feasible; fixture tests do not claim real-episode editorial quality.

## Task 6: Approved label-once speaker review

**Files:** `rss2vid_local/models.py` (speaker/turn contracts), new
`rss2vid_local/speakers.py` (verified model acquisition, native inference,
assignment, samples and corrections), `store.py` (transactional resolution),
`api.py`, `worker.py`, `__main__.py`, `pipeline.py`, `pyproject.toml`,
`requirements-local.lock`, `web/src/types.ts`, `web/src/main.tsx`,
`tests/test_speakers.py`, `tests/test_api.py`, and focused fixture/browser
verification scripts. Update README and the approved existing spec.

- [x] Add failing contract/store tests: a confirmed global name changes every
  assigned cue, legacy labels survive detection, mixed cues stay Unknown, merge
  and targeted reassignment preserve timings, dangling IDs and stale revisions
  fail, and only intersecting outputs become stale. Use original microseconds.
- [x] Implement episode-local group/turn contracts and server-authoritative
  name resolution. `Cue.speaker_id` is optional for legacy compatibility;
  `speaker_override` distinguishes a human correction from automatic assignment.
  A group's unconfirmed display label is `Speaker N`; a real name requires one
  group confirmation. Edit transactions validate group references and update
  effective cues before computing transcript revisions.
- [x] Implement `download_speaker_models(root)` using bounded HTTPS, exact
  verified SHA-256 hashes, allowlisted archive members and retained licenses;
  expose `speaker-model-download --consent`. Missing/corrupt models fail visibly.
  Add pinned native `sherpa-onnx==2.0.2` dependency after model feasibility.
- [x] Implement `diarize(store, job, progress)` with CPU/four threads,
  segmentation window shift 0.1, global clustering threshold 0.75, unknown/mixed
  handling and revisioned raw results. Reuse decoded 16 kHz audio, never change
  source/caption times. Use the owned worker's cancellation/recovery mechanism.
  An explicit Detect speakers action is required for every existing episode.
- [x] Expose group-name edits and revision-guarded merge/reassignment endpoints.
  Compute up to three non-overlapping representative sample intervals per group;
  use the original source player rather than generated voices. Keep short,
  overlapping and unassigned material visible and avoid invented confidence.
- [x] Build a Speakers tab with speaking-time-ranked sample cards, one name and
  confirmation per group, merge targets, and paged/filterable correction turns.
  Replace per-cue name confirmation with group reassignment when groups exist.
  Surface model setup, stage progress, failed/retry and quality caveats. Do not
  add an ad-classification UI or automatically combine advertisement voices.
- [x] Run `.\.venv\Scripts\python -m pytest tests -q` and
  `Set-Location web; npm run build`. Verify actual native inference on a separate
  public multi-speaker fixture, then exercise samples/global naming/persistence/
  merge/reassignment in a fresh browser. Do not reprocess the real one-hour job.
- [x] Restart only the owned idle launcher, verify the ordinary URL and retained
  Origin protections, commit passing changes and hand off results with measured
  limitations. The 321.86s/742.1MiB repeated-fixture hour check is a resource
  measurement only, not podcast accuracy evidence.

Speaker acceptance evidence: 52 backend tests passed and the production frontend
build passed. A separate 32.08-second public fixture produced two recurring voice
groups and 15 actual ASR cues. Fresh-browser acceptance clicked Detect speakers,
played/stopped bounded samples, saved global names, reloaded, corrected Unknown
turns, merged/added groups, and checked mixed-caption merge handling. The source
SHA-256 and restored caption text/timings remained identical. Fixture verification
used a separate data directory/port while the user's existing full render ran.
The old UI remained compatible with its running API until that render succeeded.
Only then was the owned idle main launcher restarted and the current UI built.
A fresh ordinary browser verified `http://127.0.0.1:8765/`, ready speaker detection,
and rejected hostile/missing-Origin mutations. The user's episode revision and
empty speaker-turn state remained unchanged; it was not reprocessed.
