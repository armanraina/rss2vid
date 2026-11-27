# Speaker Portrait Presets Implementation Plan

> **For agentic workers:** Use executing-plans to implement this plan inline. Keep the approved visual study read-only. No uploads or PR.

**Goal:** Add the approved Studio Ring and Margin Notes looks, local speaker portraits and honest turn-driven lighting to both video formats.

**Architecture:** Keep the classic snapshot and renderer unchanged unless an episode selects a new look. Derive a canonical visible scene from fixed featured slots, confirmed names/photos, corrected speaker turns and cue overrides. Render a static portrait plate plus timed ASS outline/label layers and a quiet mixed-track waveform; no per-frame Python video generation.

**Tech Stack:** Existing Python/FastAPI/SQLite/Pillow/FFmpeg/libass and React/TypeScript. Bundled OFL Noto Serif for Margin Notes; no AI service, face generation or new account.

**Approved reference:** `speaker-portrait-study.pdf`, pages 1-4, in the visual-study session's files. Studio Ring: stable circles, mint rim, dark plate captions and line waveform. Margin Notes: warm paper, square ink frames, left-aligned serif captions and low bars. Vertical recomposes rather than crops; essential content stays within x=10-90%, y=15-80%.

## Task 1: Contracts and compatibility

Files: `models.py`, `store.py`, `pipeline.py`, `speakers.py`, `tests/test_visuals.py`.

- [x] Write focused tests for classic snapshot equality, confirmed/unknown/ambiguous activity, cue overrides, explicit overlap attribution, slot/photo visibility and intersecting-clip invalidation.
- [x] Run `.\.venv\Scripts\python -m pytest tests\test_visuals.py -q`; expect missing scene contracts/functions.
- [x] Add optional portrait/hash/crop/confirmation fields to `Speaker`, explicit attribution to `SpeakerTurn`, and an episode `Visual` contract:

```python
class Crop(Contract):
    x: float = Field(default=.5, ge=0, le=1)
    y: float = Field(default=.5, ge=0, le=1)
    zoom: float = Field(default=1, ge=1, le=3)

class Visual(Contract):
    preset: Literal["classic", "studio_ring", "margin_notes"] = "classic"
    background: str = Field(default="#101d27", pattern=r"^#[a-fA-F0-9]{6}$")
    accent: str = Field(default="#83e6c2", pattern=r"^#[a-fA-F0-9]{6}$")
    caption_size: Literal["standard", "large"] = "standard"
    effect: Literal["soft_rim", "outline"] = "soft_rim"
    waveform: bool = True
    featured: list[str] = Field(default_factory=list, max_length=2)
```

- [x] Validate palette contrast >=4.5:1, existing/different featured groups and managed portrait assets. A name/ownership change invalidates portrait confirmation. Merging never borrows a losing group's photo; conflicting ownership requires reconfirmation. Redirect merged featured IDs without duplicating a slot. Re-transcription clears featured IDs, preserving style choices and history.
- [x] Canonicalize visible scenes: include fixed slot names/visible portrait hashes/crops, style settings, selected font hash and relative activity intervals; exclude raw group IDs and invisible portraits. Preserve the exact classic snapshot shape.
- [x] Run focused tests, then the backend suite; expect all passing.

## Task 2: Layouts and encoded media

Files: new `visuals.py`; `media.py`; bundled `fonts/NotoSerif-Regular.ttf` and its OFL notice.

- [x] Implement circle/square portrait cropping with one normalized focal point/zoom for both formats. Draw initials or a neutral tile when no confirmed photo exists; keep faces/names stable and full brightness.
- [x] Use the study's landscape/vertical placements. Allocate two caption lines, wrap full names rather than shrink captions, and fail visibly if safe-area text cannot fit.
- [x] Partition corrected activity at turn/cue boundaries. Gaps and any Unknown/unconfirmed/ambiguous state light nobody. Solo confirmed groups can follow inferred turns; overlapping people light only when all overlapping turns are explicitly attributed. A cue override wins; nonfeatured confirmed guests get text only.
- [x] Draw hard rims/labels at the boundary and optional soft rim onset <=100ms, capped to the turn, without an outgoing hold/fade. Use ASS event files, not a huge command-line enable expression.
- [x] Reuse existing media verification/cache/export code. Studio uses line waves; Notes uses low bars; waveform off skips waveform preparation. Use the original mixed audio and existing AAC encoding. Include only actual output files in artifact hashes.
- [x] Render actual full-resolution landscape and vertical fixtures for both looks and inspect transitions/sidecars/stream profiles. Expect 1920x1080 and 1080x1920, 30fps H.264/AAC and matching duration.

## Task 3: Local asset and preview API

Files: `api.py`, `tests/test_visuals.py`.

- [x] Add revision-guarded portrait upload requiring explicit recording/image rights and speaker-photo confirmation. Reuse bounded PNG/JPEG validation; limit decode pixels/bytes and normalize to a bounded local PNG. Never trust the supplied filename.
- [x] Return checked portrait crop thumbnails and pure PNG layout/turn previews. Draft style previews do not save, queue work, transcribe or read/decode episode audio. Preview metadata explicitly says the actual waveform appears in an encoded sample.
- [x] Validate managed portrait checksums at render time; missing/changed assets must fail visibly. Keep existing Host/Origin/Fetch Metadata checks.
- [x] Test upload/confirmation/revision rejection and confirm hostile-origin requests cannot mutate anything.

## Task 4: Review controls

Files: `web/src/types.ts`, `web/src/main.tsx`, `web/src/style.css`.

- [x] Add Studio Ring and Margin Notes preset choices plus classic compatibility. Preset selection sets the study's palette; retain shared Standard/Large, Soft rim/Outline, waveform on/off controls.
- [x] Give the two featured slots explicit named-group selectors; default to the two largest confirmed groups only when the user first selects a look. Never reshuffle them with active speech.
- [x] Provide local per-group photo upload, ownership confirmation and shared crop sliders/thumbnails. Name edits reset photo confirmation. Provide targeted overlap attribution controls.
- [x] Show both-format previews with a Preview at playhead action and clear draft/save/sample distinctions. UI chrome uses existing Clawpilot theme variables; video colors are controlled image pixels, not a new UI theme.
- [x] Build with `Set-Location web; npm run build`; expect TypeScript/Vite success.

## Task 5: Acceptance and activation

Files: new `scripts/verify_visuals.py`, `web/visuals-smoke.mjs`, README and this plan.

- [x] Build a separate self-created synthetic speech fixture with fictional Ari/Bo/guest labels and geometric portrait test images. Include pause, solo handoff, Unknown, unresolved overlap, explicitly attributed overlap, guest and cue-override states.
- [x] Verify actual encoded transition frames, stable portraits, no wrongly lit known face, both-format composition, preset/crop switching, persistence, selective stale approvals and local export binding.
- [x] Run `.\.venv\Scripts\python -m pytest tests -q`, production build and `git diff --check`. Use fresh-browser acceptance on isolated data; never process user recordings as tests.
- [x] Activate only after the owned live launcher is idle; keep its old UI/API compatible until restart. Verify the ordinary local URL, portrait readiness and retained origin boundaries.
- [x] Update docs with real evidence/limits, commit with the required trailer, and hand off representative files for both looks. No push/PR.

**Self-review:** Both selected study looks and all four speaking states are covered. No automatic speaker names, borrowed ad faces, individual positioning, keyframes, intensity sliders, generated faces, hosted inference or uploads are introduced. Existing classic jobs/renders retain their snapshot keys and approvals.

**Acceptance evidence:** 62 backend tests; production TypeScript/Vite build; actual four-format H.264/AAC fixtures and nine state-frame checks per output; native encoded waveform-off/Large/Outline and missing-photo samples; fresh-browser upload/crop/name/overlap/reload/palette/playback/export workflow. The existing two live jobs retained their revisions, source hashes and all artifact keys/decisions/staleness after activation. The app's ordinary URL and hostile Host/Origin rejection were verified. Evidence and representative MP4/PNG files live under ignored `.rss2vid\visual-check`, `.rss2vid\visual-deliverables` and `.rss2vid\visual-activation.json`.

**Limits and fixes:** Draft PNG previews use saved title/captions/photos/crops and do not show the real waveform; encoded samples remain authoritative. Only two featured portraits are fixed; other guests use text. Caption subcue timing remains proportional, and lighting depends on reviewed speaker attribution. The actual waveform check caught FFmpeg's scaled-color accumulation and incorrect line/bar modes; portrait profiles now use `draw=full`, point-to-point Studio lines and spaced centered Notes bars, with a distinct cache profile. Identical uploads reuse verified immutable assets instead of replacing files held open by Windows browsers.
