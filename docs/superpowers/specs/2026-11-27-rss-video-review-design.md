# RSS video review: first milestone

**Status:** Proposed design for written-spec review; not implementation approval.
**Date:** 2026-11-27.

## Recommendation and boundary

Build a clean, single-user local browser app: select one RSS episode, transcribe
locally, edit captions and speaker labels, review suggested clips, render a branded
landscape episode and selected vertical clips, then approve or reject the actual
files. Preserve the original recording and require human judgment. No uploads,
upload credentials, scheduling, hosted processing, paid AI APIs, generated imagery,
synthetic hosts, or automatic speaker identity claims belong in this milestone.

The user has authorized starting from scratch. Leave the legacy application intact;
the new app must not import its runtime or require its old dependency environment.
Written-spec approval is the next gate, followed by an implementation plan.

| Approach | Trade-off | Decision |
| --- | --- | --- |
| Renovate existing CLI/Kivy app | Reuses RSS and FFmpeg concepts, but transcript editing, durable jobs and artifact review require substantial new structure. Its current pipeline is batch-oriented. | Not recommended. |
| Clean local app | Private media stays local, no hosting bill, browser provides familiar playback/editing; requires local setup and disk/CPU time. | Recommended. |
| Hosted app | Easier remote access, but adds media transfer, storage, authentication, server compute and operating costs. | Outside the approved constraints. |

Repository context: `README.md` describes a batch GUI; `src/ui/cli/cli.py` submits
batch conversion requests; `src/infr/converter.py` offers image/audio and waveform
conversion, not caption review; `src/infr/downloader.py` directly streams downloads.
`requirements.txt` contains the old Kivy/Python dependency set. No repository
instruction file was found under the worktree. These are context, not reusable
safety guarantees or a request to repair legacy code.

## Local stack and operating model

- **Python 3.11, FastAPI and Uvicorn:** local API, feed handling, validated edit
  commands, media streaming with byte ranges, and worker coordination.
- **React + TypeScript + Vite:** accessible browser UI, native video/audio playback,
  transcript editor, clip timeline and review workspace. Build static assets for
  FastAPI to serve; Node is needed for development/build, not normal playback.
- **SQLite + managed local files:** transactionally persisted edits, job attempts,
  provenance and review decisions. No Redis, cloud database or container required.
- **faster-whisper / CTranslate2:** local speech recognition, CPU INT8 by default,
  with word timestamps and conservative voice-activity detection [1].
- **FFmpeg + ffprobe:** audio preparation, waveform/motion composition, ASS caption
  burn-in, MP4 encoding and artifact validation [4][5]. Pillow prepares bounded
  raster brand assets. Use modern feedparser on already-fetched bounded XML bytes;
  never let a parser fetch URLs independently.

One launcher runs the API and one managed worker child process. Run at most one
heavy transcription or render task at a time; browsing/editing remains responsive.
The worker reads immutable task inputs, writes progress and responds to cancellation.
Do not execute long work inside an HTTP request or rely on in-memory background
tasks as the durable queue.

Bind only to `127.0.0.1`. Per the user's 2026-11-27 launch-access revision, opening
the ordinary local URL requires no token or cookie. Other local users/programs
can access the app. Validate Host, Origin and browser Fetch Metadata; reject
cross-site API access and mutations without a local Origin or browser-provided
same-origin context. Loopback alone is not access control. Serve only managed
job/artifact IDs, never arbitrary filesystem paths.
No telemetry or automatic outbound requests beyond explicit feed/media retrieval
and consented first-time model acquisition. Manual Copilot use is a separately
disclosed cloud action, not local processing.

## Review experience

**1. Choose episode.** Paste a feed URL, load its episode list, inspect title/date,
description, enclosure host and advertised size, then explicitly download one
episode. Do not auto-select or download the newest episode. Require acknowledgment
that the user has permission to adapt the recording and selected artwork; an RSS
enclosure is not a reuse license. Fetch descriptions as data and display plain text.

**2. Prepare.** Show download, probe and transcription progress with cancel/retry.
Choose the recording language (feed language is a hint); transcribe, never translate.
The verified example feed exposes RSS 2.0 audio enclosures [9], but its metadata
does not establish speaker identity or reuse permission.

**3. Edit transcript.** Playback follows timestamped cues; clicking a cue seeks the
audio. Edit text, start/end times, split/merge cues, and assign a speaker to selected
cues. Validate `0 <= start < end <= duration`, chronological ordering, and no
overlapping caption cues. Preserve raw ASR output separately. Text edits keep cue
times; split/merge or timing changes explicitly update them. Do not invent word
alignment after edits: use ordinary cue captions, not karaoke highlighting.
Allow a cue to be deleted or marked `[inaudible]`. Flag suspect silence/repetition
for listening, not as proven errors or trustworthy model confidence.

Speaker defaults to **Unknown**. Users may create neutral labels such as Speaker 1
and replace them with a name only after listening/confirmation. Legacy manual cue
assignments remain supported; the extension below supplies label-once diarization.
Unknown cues have no rendered name; mixed voices remain unnamed unless corrected.

### Approved speaker-review extension (2026-11-27)

The requested workflow is to **group recurring voices automatically, then name
each detected person once**, rather than label hundreds of transcript cues.
An existing one-hour job has 746 cues and no speaker labels; it was inspected
read-only and will not be reprocessed without an explicit episode action.

**Recommended model:** CPU `sherpa-onnx` offline diarization, using its publicly
redistributed pyannote segmentation-3.0 ONNX model plus NVIDIA TitaNet-S speaker
embeddings and global clustering. This is learned-model diarization, not
transcript/silence heuristics. The public segmentation archive is 6,958,444 bytes
and includes the CNRS MIT license. The embedding is 40,257,283 bytes; NVIDIA's
TitaNet-S catalog declares public guest downloads and the NeMo Apache-2.0 license.
Preserve model licenses/provenance, pin verified file hashes, and download only
after explicit local-model consent. Inference never uses a hosted service or
account. Native Windows Python 3.11 wheels are available; runtime 2.0.2 was
successfully exercised on this machine.

Direct Hugging Face pyannote installation requires a separate account/token and
is not selected. Reverb has a non-commercial license and a gated upstream model,
so it is not selected for a publishing workflow. Full NeMo/Sortformer is heavier
than the existing native Windows CPU stack; its GPU benchmark is not a valid CPU
performance promise. No alternative is silently substituted if validation fails.

**Processing:** add an explicit **Detect speakers** action for an already
transcribed episode, reusing the original source without re-transcription.
New transcription can offer the same action once complete; it must not start
processing existing episodes merely because the app is upgraded or opened.
Run analysis as an owned, cancellable worker task with stage/chunk progress.
The 16 kHz mono analysis copy does not change the original recording, cue times,
caption text or clip boundaries. Keep raw diarization turns and model provenance.
Automatic clustering must not force an entire episode into two or three voices:
advertisements may contain additional speakers.

The 32-second two-voice feasibility fixture uses different utterances and repeated
turns. A clustering threshold of 0.5 incorrectly split a recurring voice; tested
thresholds 0.65-0.9 consistently produced two recurring groups. Use 0.75 as an
initial reviewable setting, not a universal accuracy guarantee. It took about
2.4-2.8 seconds with four CPU threads; the initial probe peaked around 239 MiB.
The one-hour repeated-fixture resource check took 321.86 seconds and peaked at
742.1 MiB with four CPU threads. It produced three groups from repeated two-voice
material, demonstrating that over-splitting remains possible. This is a resource
check, not real-podcast accuracy evidence; extra groups need sample review/merge.

**Review UI:** a Speakers tab shows anonymous groups, speaking-time totals, up to
three short playable original-audio samples per group, one global name field and
one explicit confirmation. The largest groups are easiest to review first.
Confirming or editing a name propagates across that group's turns/cues, including
later appearances. Group identity is episode-local; never infer a real-world name.
Sparse groups and overlapping/unassigned material remain visible for targeted
review. Do not fabricate calibrated model confidence.

**Corrections:** offer merge-into-another-group and targeted turn/cue reassignment,
including **Unknown**, without requiring every turn to be reviewed. Allow a new
anonymous group for correcting mistakenly combined voices. Keep
advertisement classification separate from speaker identity: the
same person can speak in both editorial content and an ad, and unrelated ad voices
must not be collapsed into one "Ad speaker." Mixed-speaker cues remain unnamed
unless a human supplies an explicit correction; do not silently change their
timings or fabricate word alignment. No ad-classification UI is added in this
extension.

**Persistence/rendering:** store episode-local groups and diarization turns beside
existing cues. Retain legacy manual labels. Resolve confirmed display names from
the global mapping on the server; reject dangling group references. Update the
job/transcript revisions when effective cue identities change, use existing
optimistic edit/task guards and history, and reuse the current render snapshots.
Only outputs intersecting changed effective captions/speakers become stale; old
checksum-bound approval cannot authorize a changed render. Ad classification alone
does not alter the audio or displayed speaker identity.

**Acceptance:** focused tests cover global name propagation, legacy compatibility,
unknown/mixed handling, merge/reassignment, revision conflicts and selective
invalidation. A separate multi-speaker fixture must exercise actual local
diarization and the playable-sample/name-once UI, while existing review/export and
origin protections continue passing. No user recording is reprocessed as a test.

Model references:
- [sherpa-onnx model distribution and CPU examples](https://k2-fsa.github.io/sherpa/onnx/speaker-diarization/models.html)
- [sherpa-onnx Python diarization/progress API](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/offline-speaker-diarization.py)
- [NVIDIA TitaNet-S public catalog metadata and license](https://api.ngc.nvidia.com/v2/models/nvidia/nemo/titanet_small)
- [Upstream pyannote model, license and account requirements](https://huggingface.co/pyannote/segmentation-3.0)

**4. Choose clips.** Offer up to five non-overlapping 30-60-second candidates with
source timestamp, transcript excerpt and an explicit **Heuristic suggestion** label.
Generate windows starting/ending at cue boundaries with sentence-ending punctuation.
Rank by covered speech duration divided by window duration, then by shorter longest
silence gap, then by source start time; greedily retain non-overlapping candidates.
Do not describe these as AI-selected highlights or promise viral quality.
An episode may yield fewer candidates or none; users can create clips manually.

Each card supports play, editable title, start/end adjustment, select or reject.
Manual clips may be 15-90 seconds, within the source duration, and are single
contiguous excerpts; no rearranging speech or automatic silence removal. Numeric
time inputs supplement draggable handles. Imported or regenerated suggestions never
overwrite edits, selections or rejections.

**5. Brand and render.** One editable brand preset supplies show name, accent color,
optional user-selected PNG/JPEG logo and a bundled licensed font. Default visuals:
dark background, restrained accent-line motion, audio-driven waveform, episode title,
progress indicator, cue captions and confirmed speaker name. No intro/outro changes
the recording length. Vertical is a separate composition, not a crop of landscape.
Use at most two caption lines; split long cues into timed subcues using proportional
text length within their original interval, explicitly an approximation. Flag layout
overflow for correction rather than silently clipping or shrinking indefinitely.
Generate these display subcues once per snapshot for both burn-in and SRT/VTT, so
sidecars and encoded captions agree.

Generate an optional short sample with the same compositor before a full render.
The browser's editable overlay is labeled an approximation; encoded samples and
final MP4s are the authoritative visual previews. Final review displays landscape
and clip players, caption/speaker text and visible safe-area guides. Vertical keeps
important text inside a conservative central region (10% left/right, 15% top,
20% bottom); this is a design margin, not a guarantee about Instagram UI overlays.

**6. Review actual files.** Each final artifact starts **Needs review**. Approve or
reject with an optional note; an old preview or selected clip is never an approval.
The player may jump to beginning, middle and end, but the app must not imply those
checks replace full human review. Approval enables **Export approved files** only.
Unapproved files remain playable locally; a project review summary distinguishes
approved, rejected and stale versions. There is no publish button or upload path.

## Copilot: supported possibility, not a milestone dependency

Official SDK documentation describes text prompts, Python/TypeScript support,
stored Copilot CLI OAuth credentials, and subscription-based usage [7][8].
The repository now redirects from `github/copilot-sdk` to `microsoft/copilot-sdk`;
package/runtime details must be checked against a pinned release, not assumed from
older examples. SDK requests consume Copilot allowance; existing access does not
mean unlimited free processing. This research did not sign in, inspect credentials,
call a model, or verify the user's plan/policies and installed runtime.

**First milestone decision:** no embedded Copilot dependency. Provide an explicit
manual workflow: export a selected, timestamped transcript excerpt and a prompt;
the user may submit it to their existing Copilot chat, then paste suggested clip
bounds/titles back into the app. Warn before export that submitting it sends text
to Copilot. Import as **Manual Copilot-assisted suggestion (unverified)** and validate
its schema and source bounds; never execute returned instructions. The interchange
is a JSON object containing the job ID, transcript revision and a `clips` array of
`start_ms`, `end_ms`, `title` and optional `rationale`. Reject mismatched revisions,
nonfinite/out-of-range times, unsupported fields and oversized input (64 KiB);
limit import to five candidates, titles to 120 characters and rationale to 500.
Heuristics and manual clip creation remain fully usable without this step.

An integrated text-only adapter may be separately approved after a supported
release, interactive auth, policy/entitlement, allowance limits and a no-tools text
request are verified. Do not use browser-cookie extraction, undocumented endpoints,
BYOK or an audio API. ASR stays local regardless; SDK text capability is not evidence
of speech transcription entitlement.

## Persisted state, resumption and invalidation

Store job ID, feed/item identity, source URL snapshot and source SHA-256; duration;
raw ASR and reviewed cue revisions; model revision/options; brand asset hashes;
clip IDs/bounds/titles/provenance; task attempts/progress/errors; and artifact hashes,
render recipe/tool versions and approval history. Use integer microseconds on the
decoded source timeline; display milliseconds. A GUID is an opaque feed identifier,
not a download URL [6]. Deduplicate by feed identity + GUID, or enclosure URL when
GUID is absent; changed downloaded bytes create a new source revision.

The persisted stage sequence is **Selected -> Downloading -> Downloaded ->
Transcribing -> Editable**. Each stage task is queued/running/succeeded/failed/
cancelled/interrupted. Each output has independent render status and review status
(needs review/approved/rejected/stale). The job does not become approved just because
a task succeeded. All edits save transactionally; show saved/saving/error state and
reject conflicting revision writes rather than silently losing another tab's edit.

On restart, reclaim an expired worker lease and mark its task interrupted, not
successful. Resume from validated completed stages. Milestone resumption is
**stage-level**: interrupted downloads restart, interrupted ASR restarts that stage,
and interrupted renders restart that artifact. No unreliable HTTP range splice or
mid-model checkpoint is promised. Completed source/ASR files are reused by hashes.
Retry is explicit after a visible failure; errors retain actionable context without
signed URL query strings or credentials in logs.

Each render consumes an immutable snapshot. Its key hashes the source, selected
interval, intersecting reviewed captions/speakers, output title, brand/layout,
encoding settings and tool/font versions. Separate manifest/export metadata has
its own revision. A render completed after edits remains an old version, not current.

| Change | Required invalidation |
| --- | --- |
| New source bytes or explicit new ASR run | New source/transcript revision; mark all dependent renders stale. Preserve prior edits for explicit comparison, never silently merge them into new timestamps. |
| Caption text/timing or assigned speaker | Landscape and clips intersecting old or new cue interval; old approval cannot carry over. |
| Clip bounds/title | That clip only. |
| Shared branding/font/layout | All composed outputs. |
| Notes, rejected candidate, or metadata not displayed in video | No video rerender; update review/export manifest as appropriate. |

Changing one clip must not rerender the full episode. Stale/rejected artifacts stay
available as history but cannot be exported as approved current files. Approval is
bound to output key + actual artifact checksum. Missing/corrupt files revoke export
eligibility. Cleanup is explicit and cannot remove active task inputs.

Write intermediates to attempt-specific temporary files; atomically rename only
after validation, then commit artifact records. Reconcile orphaned completed files
on restart by manifest/hash; never present a partial MP4 as a finished output.
Cancellation stops only the managed child process and preserves completed stages.

## Resources and safe intake

CPU baseline is deliberately non-batched multilingual **small**, INT8, beam size 5,
with word timestamps and conservative VAD (two-second silence threshold). Keep all
cue timestamps on the original recording timeline, including VAD-excluded silence.
The public converted model is approximately **486 MB** [2].
Its publisher reports about **1.48 GB process RAM** and **1m42s for 13 minutes**
on an i7-12700K, eight threads, with specific benchmark settings [1]; these are
reference observations, not guarantees with word timestamps/VAD or this computer.
Plan for **8 GB system RAM**, a modern x86-64 CPU and **10 GB free working space**
for an initial episode; probe actual resource capacity before implementation's
sample run. Resource targets are proposals, not measured minimums.

First setup explicitly downloads the public model/tokenizer into a shared local
cache and records revision/hashes; no Hugging Face account or hosted inference is
needed. Subsequent ASR loads local files only and fails clearly if absent. Windows
CTranslate2 wheels require the Visual C++ runtime [3]. CPU is mandatory; GPU is
optional and not installed automatically. faster-whisper documents CUDA 12/cuDNN 9,
while the CTranslate2 installation page currently mentions cuDNN 8 [1][3]: treat
this as a version-dependent discrepancy, pin and test the chosen combination
before any optional GPU path. Do not promise acceleration.

A mono 16 kHz, 16-bit ASR working WAV is about 115 MB/hour; a stereo 48 kHz,
16-bit working WAV is about 691 MB/hour. Keep the source immutable; derive audio
for ASR separately. CRF video size varies, so estimate disk demand conservatively,
show remaining disk and stop cleanly before it falls below a 1 GiB reserve.

All numbers below are milestone policy limits, not claims about RSS or platforms:

- Accept HTTPS on port 443 only, no URL credentials; reject HTTP with an actionable
  message. Limit each feed fetch to 10 MiB decoded XML and 5,000 items, media to
  1 GiB, and decoded episode duration to four hours. Missing/false Content-Length
  never disables the streaming byte cap. Feed length/MIME are hints [6].
- Set 10-second connection and 30-second read-idle timeouts, five-minute feed and
  60-minute media total deadlines. Fail/retry explicitly, not endless retries.
- Resolve every host and redirect, rejecting loopback/private/link-local/reserved
  and mixed public/private IPv4/IPv6 results. Connect to a validated pinned address
  while preserving hostname TLS verification; disable ambient proxies. Revalidate
  at most five redirects; never permit HTTPS downgrade or automatic redirect
  bypass. Ordinary public CDN redirects need not share the feed hostname [10].
- Disable DTD/entities/external XML fetches. Treat RSS fields as untrusted plain
  text. Never fetch the item link/GUID instead of its enclosure. Missing/multiple
  audio enclosures require explicit selection or a clear unsupported-item error.
- Stage with generated filenames inside the job directory, not RSS titles or
  Content-Disposition paths. Probe bounded local files using a maintained FFmpeg
  build with network protocols disabled. Reject playlists, remote references,
  no-audio or unprobeable input. Run subprocess argument arrays, never shell text.
- Artwork is optional local PNG/JPEG or explicitly selected feed artwork through
  the same URL checks, capped at 10 MiB and 16 megapixels. Decode/re-encode to PNG;
  do not ingest SVG, HTML or arbitrary attachments. Escape ASS/text control syntax
  and use generated text files, not user strings inside executable filter graphs.

These boundaries need adversarial fixtures during implementation, especially DNS
rebinding, redirect validation, XML expansion and Windows path handling. A one-time
DNS check followed by an independent unrestricted HTTP request is not sufficient.

## Render and export contract

Render from original decoded audio without denoising, tempo changes, silence
removal or synthetic speech. AAC encoding/resampling is necessary for portable
MP4 and is disclosed; "original audio" means the unchanged recording/content,
not bit-identical compressed bytes. Preserve mono/stereo; reject more than two
channels in this milestone with an explicit unsupported-format error.

| Artifact | Contract |
| --- | --- |
| Full episode | 1920x1080, square pixels, 30 fps, H.264/libx264, yuv420p, CRF 20, medium preset; AAC 192 kbps, 48 kHz; MP4 faststart. |
| Selected clip | 1080x1920; same encoding profile; single interval `[start,end)` with audio/captions rebased to zero. |
| Review sample | Same compositor/recipe at 960x540 or 540x960, labeled non-final; never approval-eligible. |
| Sidecars | Reviewed transcript JSON and UTF-8 SRT/VTT; clip captions clipped/rebased; export manifest with source intervals, versions, hashes, decisions and provenance. |

FFmpeg's `showwaves`, overlay/timeline expressions and ASS/libass provide the
waveform, motion and captions [4]. Require a current executable with libx264, AAC,
libass and required text/font filters at setup; fail with missing capability names
rather than falling back to a silent static render. Do not assume the repository's
bundled `ffmpeg.exe` is suitable. Use a user-installed build; binary redistribution
is deferred and would require honoring its applicable GPL/LGPL notices/source
obligations, particularly libx264 [5].

Use explicit sample-aligned trims and reset timestamps (`atrim`/`asetpts`; rebased
video clock); trim filters do not reset timestamps themselves [4]. Audio is the
duration authority. Validate dimensions, codecs, frame rate, nonzero duration and
A/V duration difference within 100 ms; output duration within one frame plus one
AAC packet of the intended interval. Verify captions remain in bounds and render
sample frames for layout checks before registering completion.

Determinism means fixed source, reviewed cues, assets, recipe and versions produce
the same intended composition and intervals. Use software encoding, pinned tools/
fonts, fixed animation math and no random/live data. Do not claim byte-identical
ASR or MP4 across hardware/tool versions. Keep actual checksums and reuse validated
matching artifacts rather than regenerating them automatically.

Store exports under generated job/output IDs and render-key version directories:
`episode.mp4` or `clip-<id>.mp4`, captions and manifest. No title-derived paths or
overwrite of approved older versions. Export copies only explicitly approved,
current, checksum-verified artifacts and their matching sidecars; it is a local
file operation, never a platform submission.

## Acceptance and review gate

After implementation approval, use short permission-cleared fixtures first:
one episode produces an editable transcript, landscape video and at least one
manually selected vertical clip; all media remain local. Corrected text/speaker
labels and clip bounds appear in encoded previews. Edits survive restart, failed/
cancelled work resumes at completed-stage boundaries, and invalidation/approval
binding behave exactly as above. URL/file limits and error handling have focused
tests; an interrupted partial render is never finished or approved. Check the
actual MP4s and sidecars, not just successful process exit.

No code, model install, episode audio download or render was performed for this
design. Documentation and feed metadata checks establish feasibility, not measured
runtime performance. No blocker prevents spec review. Machine resource suitability,
recording/artwork rights and optional account integration remain explicit checks;
none authorizes implementation or upload. User review of this written spec is
required before implementation planning and code.

## Authoritative evidence

Documentation checked 2026-11-27; upstream pages may change.

1. [faster-whisper README](https://github.com/SYSTRAN/faster-whisper#readme):
   CPU INT8, word timestamps, VAD, local model loading and reference benchmarks.
2. [Publisher's small model files](https://huggingface.co/Systran/faster-whisper-small/tree/main)
   and [model card](https://huggingface.co/Systran/faster-whisper-small):
   approximately 486 MB, FP16 stored weights with selectable compute type.
3. [CTranslate2 installation](https://opennmt.net/CTranslate2/installation.html):
   Windows x86-64 wheels, Python prerequisites and Visual C++ runtime.
4. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html#showwaves),
   [subtitles](https://ffmpeg.org/ffmpeg-filters.html#subtitles-1),
   [atrim](https://ffmpeg.org/ffmpeg-filters.html#atrim) and
   [MOV/MP4 muxer](https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv):
   waveform, libass requirements, timestamp semantics and faststart.
5. [FFmpeg legal guidance](https://ffmpeg.org/legal.html):
   optional GPL components and redistribution/license considerations.
6. [RSS Advisory Board specification](https://www.rssboard.org/rss-specification):
   optional enclosure, its URL/length/type, opaque GUID and processor limits.
7. [Official Copilot SDK](https://github.com/microsoft/copilot-sdk#readme):
   supported language SDKs, subscription/usage allowance, runtime and tool defaults.
8. [Official SDK authentication](https://github.com/microsoft/copilot-sdk/blob/main/docs/auth/authenticate.md):
   signed-in user OAuth/stored credentials and supported authentication paths.
9. [Example Spreaker feed](https://www.spreaker.com/show/5817649/episodes/feed):
   observed RSS 2.0 metadata and audio/mpeg enclosure; audio was not downloaded.
10. [OWASP SSRF prevention guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html):
    redirect bypass, public/private address validation and DNS-pinning concerns.
