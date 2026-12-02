# RSS2Vid Studio
A local podcast video review application, with the original batch GUI preserved below.

## New local review app

Open **RSS2Vid Studio**, add a podcast, select one or several episodes in its saved library and **Prepare selected locally**. The app downloads,
transcribes and groups voices locally, then renders a speech-first preview using
saved podcast settings. Match detected voices to saved photos while it encodes.
Script editing and technical controls are optional. Local review and export
need no account. [Connect YouTube on Windows](docs/windows-studio.md#optional-youtube-connection)
only if you want to send reviewed videos or explicitly enroll a feed for private uploads.
Only explicitly approved, current, checksum-verified files can be copied by the
approved-export action. Changing video inputs makes older versions stale.

Transcription automatically uses confirmed names and episode topics as spelling hints.
An opted-in, bounded draft refresh preserves voice choices and caption timing; optional
text-only proofreading uses existing GitHub Copilot access, never another AI provider.
Every accepted correction is visible and undoable in **Edit script → Spelling changes**.
[Transcript refresh and optional proofreading](docs/windows-studio.md#transcript-spellings).

Have camera footage too? **Add camera recording** in the podcast library links a
local MOV/MP4 without copying or uploading it. Confirm the suggested episode,
then verify sync in **Camera edition**. This creates a second landscape output
with RSS audio; your regular waveform edition and Reels stay available.
Selecting a recording remains available during an unrelated library refresh;
attaching it still waits for pending changes and your explicit episode choice.
[Camera matching, manual sync checks, and moved-file recovery](docs/windows-studio.md#optional-camera-edition).

To use a different recording for just one episode, open **Episode adjustments
→ Audio source** (also available in that library row's details). Compare the
filenames and durations, then confirm **Use local audio**. The feed and its
other episodes are unchanged. [Switch, restore or repair episode audio](docs/windows-studio.md#episode-audio-source).

### Setup (Windows / Python 3.11)

**Windows desktop users:** [Extract and launch the standalone Studio](docs/windows-studio.md).
The portable ZIP includes the built UI and private Python runtime. The instructions
below are for running from a development checkout instead.

Install a current FFmpeg/ffprobe build on PATH with libx264, AAC, libass and
showwaves. The new app deliberately ignores the legacy executable in this checkout.
Use Node 22 for the frontend build. From this repository's worktree:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-local.lock
.\.venv\Scripts\python -m pip install -e . --no-deps
Set-Location web
npm ci
npm run build
Set-Location ..
.\.venv\Scripts\python -m rss2vid_local doctor
```

First-time preparation needs public speech/voice models (approximately 533 MB total).
Consent to their download once when preparing an episode, or install them with the commands
below. This downloads weights, **not** hosted inference; no recording is sent:

```powershell
.\.venv\Scripts\python -m rss2vid_local model-download --consent
.\.venv\Scripts\python -m rss2vid_local speaker-model-download --consent
.\.venv\Scripts\python -m rss2vid_local serve
```

Open **http://127.0.0.1:8765/** in your normal browser. No private launch URL,
token or sign-in cookie is required. The app binds only to `127.0.0.1`, validates
Host/Origin and browser Fetch Metadata, and does not support remote hosting.
Other local users/programs can access the app; use it on a trusted computer.
Mutations require the exact local Origin or browser-provided `Sec-Fetch-Site:
same-origin`; requests from other websites are rejected, including media reads
identified as cross-site. Ordinary browser navigation and local reads without
an Origin header work normally.
The library opens without waiting for local setup checks.
Those load independently; failures show explicit retry controls
instead of blocking the application. Most local reads time out after 15 seconds.
The saved catalog has a bounded 60-second wait; Retry joins the existing request
instead of starting duplicate work, and transient errors retain the last loaded list.
An unavailable catalog is not displayed as an empty podcast.
Project polling uses lightweight library summaries and never starts a render.
Large legacy project and episode-detail reads serialize persisted JSON in their
worker thread rather than recursively blocking the server's event loop.
Saved videos are marked for version checking when opened, not optimistically called
current or approved. Episode review/export and transfer preflight still check the
exact current render and approval independently.
Episode actions reflect current work rather than superseded queue failures.
Interrupted preparation can continue from saved progress; current audio,
preparation and transfer failures have specific review actions.
Open **Local setup and diagnostics** to measure **Studio data** beside **Drive free**.
This on-demand, briefly cached logical-size estimate counts the managed data folder
(including media, models, imports, renders and exports), not external recordings
or installation/runtime files outside it. Hard links count once; links/junctions
are not followed. Unreadable/changing files and scan limits show an explicit partial
or unavailable result rather than zero. Files being written can change the estimate.
Closing the launcher stops its worker and owned child processes; restart it to
retry an interrupted stage. Only one launcher can use a data directory.

**Batch and daily processing:** multiselect episodes in the same podcast library to queue local
full-episode videos for review. Preparation never uploads. To send a reviewed
backlog, confirm the exact eligible full videos and private channel separately.
A substantial unresolved voice holds only its episode. Daily private delivery
requires separate, explicit enrollment for each feed and channel. See
[standalone setup and recovery](docs/windows-studio.md#batch-and-daily-processing).
For a development checkout, use the same interpreter and **absolute `--data` directory**
as Studio: `python -m rss2vid_local.daily --data "<directory>" scan` scans once without
starting a UI. Substitute `status` to inspect outcomes or `retry <item-id>` to retry
a failed item. On Windows `install --at 09:00` and `remove` install/remove that
directory's daily task. On Unix, configure cron yourself if desired, for example
`0 9 * * * cd "/path/to/checkout" && "/path/to/venv/bin/python" -m rss2vid_local.daily --data "/path/to/studio-data" scan`.
No schedule is created by installation, startup, enrollment, or running `scan`.

Windows CTranslate2 needs the Visual C++ runtime. Budget about 8 GB RAM and at least
10 GB working disk space; actual episode/model/render requirements vary. CPU INT8
is the baseline; no GPU setup or extra AI account is required. Dependencies are
isolated from the old application; the lock records the verified Python environment.
The bundled Noto Sans and Noto Serif fonts include their OFL notices. FFmpeg itself is not redistributed.

### Review workflow

1. **Add podcast** with a public HTTPS RSS feed. The saved library has one row per episode,
   including existing projects, with clear preparation, attention, review and transfer states.
   Select one or several episodes and **Prepare selected locally**.
   The first use asks for recording/artwork rights and any missing-model download
   consent; later episodes of that feed reuse saved rights and installed models.
2. Listen to a detected voice and click the matching saved person. New people/photos
   can be saved here for this podcast. Unmapped voices have no graphic. Group numbers
   never identify the same person in later episodes. Mapping is available before
   the first sample finishes. Consecutive edits replace obsolete automatic samples;
   manual full renders, approvals, exports and uploads are not cancelled by this mechanism.
3. Open an episode on its **actual encoded** current preview. **Edit script** opens speaker-attributed
   paragraphs only when wanted; text edits retain IDs, attribution and timing.
   **Episode adjustments** contains optional settings; **Rendered version history** preserves old files.
4. Choose **Prepare full video for review**, watch the exact landscape result and approve/reject that
   version. Export copies approved files locally; optional YouTube upload has a
   separate confirmation. Samples cannot be approved. No Instagram uploader exists.

**Settings inheritance:** **App defaults → podcast Settings → Episode adjustments**.
Every production field shows its source and has a scoped reset. New library episodes inherit
defaults; explicit existing choices remain pinned until reset. Podcast settings include
audio, RSS icon, look/accent, numbering offset and verified YouTube destination.
Opening an existing prepared episode can refresh its short preview, never a full render.

**Reels:** The separate **Reels / Instagram / 9:16 export** output offers up to three
non-overlapping 30–60-second local candidates during preparation where speech permits.
They are distributed sentence-based suggestions, **not semantic highlight rankings**.
Opening does not regenerate them or replace manual, edited or skipped clips.
Use **Keep / Trim / Skip** or **Pick from script**, play the actual vertical preview,
then render, review and export that exact Reel independently. **Reels to review** spans
saved episodes. A full-video approval/export never approves or includes its Reels.
Script selections show the seconds still needed below 15 seconds, or the excess above
90 seconds, before **Keep selection as reel** becomes available.
There is **no Instagram connection or posting**.

**People:** Reusable portraits and recurring-host preferences belong to the podcast.
Every confirmed episode person with a photo gets one tile, without placeholders or a
separate featured-person step. Removing a saved person does not rewrite old recordings.

With saved artwork-use permission, a podcast without a chosen icon automatically
uses its channel-level RSS artwork (iTunes first, then standard RSS image), cached
locally and reused across episodes. This never changes the accent. Custom icons,
**Remove logo** and episode-only overrides take precedence; **Use RSS icon
automatically** restores the feed default. Missing/bad artwork gives a notice and
a clean no-icon preview, not a blocked job. Historical empty icons have no recorded
remove intent; choose Remove logo once to explicitly retain no icon.
The library header follows the podcast's same custom/RSS/no-icon choice, including
older saved shows. It reuses local artwork; selected-feed resolution and explicit RSS
refresh can cache permitted RSS artwork without preparing an episode. Library polling
does not download images, and switching podcasts never retains the previous icon.

Matching multiple fragments to the same saved **person** groups them into one video
tile; each fragment still has its own audition, change/separate selector and undo.
Confirmed people occupy one compact row each. Open **Edit** for fragment corrections;
portrait crop and save-to-People controls appear once per person.
Overlapping fragments of that person activate the same tile, and duplicate legacy
selections no longer crowd out a third selected person. Names or identical photos
alone never merge people. Both photo presets reserve measured title and portrait
areas in landscape and vertical output.

**Optional same-podcast host recognition:** In **People**, enable **Recognize hosts
automatically** once to permit local fingerprint storage, comparison and clear-best-match
reuse across this podcast. Older, narrower permissions remain unchanged until that
explicit action. Hosts show one useful voice status; guests and person creation are
secondary. Role changes, voice troubleshooting and forgetting an example live in **Edit**.

No sample selection or upload is needed. With permission, Studio automatically chooses
already human-identified, rights-confirmed recurring-host speech from bounded metadata
in the latest 100 episodes, trying at most three suitable examples per host. A poor or
stale example falls back to another; unchanged rejected evidence is not decoded on
every preparation. Queued learning is deduplicated. Normal preparation and later
human assignments can learn missing references under the same saved permission;
inferred matches, guests, names and photos never enroll a voice. Missing suitable
speech shows **Waiting for confirmed speech**. Fingerprints remain in the local database.

New preparation reuses current references. After capture, the normal worker also
catches up already-held/prepared unresolved episodes under the same saved consent,
including on upgrade when current references already exist. Each reference generation
is bounded to 32 prepared episodes from the latest 100, four queued per reconciliation,
and at most 32 unresolved groups per episode/source generation. Busy episodes defer;
unchanged successes, abstentions and failures are not repeatedly queued. No capture
or matching starts on GET/open, and no blanket reprocess or render is requested.
**Retry host matching** and **People / Advanced** remain deliberate recovery paths
for failures, changed permissions or work outside these bounds.
With competing saved voices, host reuse requires a mean cosine similarity of at
least .48, a .20 advantage over the next person, at least .35 in every clean window,
and the same winning person in every window. These are acoustic comparisons, not
identity probabilities. A single available person's reference retains the stricter
.88 mean/.82 window gates rather than inventing a margin against a missing voice.
Clear same-show host matches apply the saved name and photo without another
Listen/confirm step. Saved former guests compete but cannot be assigned automatically
unless already confirmed in this episode. Confirmed episode people also provide local
comparison evidence; no guest is enrolled as a reusable host.
The largest substantial unfamiliar voice becomes **Likely guest**. Clearly matching
fragments join it as one reversible name/photo decision, without inventing an identity.
Short groups with no close voice default to **Not a main speaker**, outside review
counts and graphics. A bounded announced break can support that default, but never
overrides a clear known-voice match or a near tie; competing or mixed voices stay for
review. **Review separately** and **Review as speaker** undo these defaults.
Policy upgrades reconsider cached abstentions once. Query-only comparisons can pool
bounded disjoint clean turns into two to three windows when no long clean turn exists;
reference enrollment retains its stricter clean-window requirements. Previously
insufficient short-turn evidence gets one bounded retry, not a loop on every open.
Corrections, exclusions and upload review remain independent of recognition.
Brief uncovered speech uses the timeline first: the same voice on both sides
absorbs a gap; a bounded changeover splits at a caption boundary or a local audio
pause; a short one-sided tail joins its nearest known voice. Unsupported tiny
speech becomes other audio, never a separate review chore. Where timeline context
cannot help, local acoustic comparison assigns a clear current voice, excludes low
similarity, and groups genuine multi-second ties into ordinary voice review.
**Edit speakers > Automatic voice decisions** lets you listen and move any choice
back into review. Raw diarization and reference-training windows are unchanged;
inferred gap audio is never enrolled. Caption text and times stay intact, and
source/timing changes invalidate derived coverage. Browsing does no analysis.
**Ad, clip or other audio** saves an explicit exclusion immediately, including
linked likely-guest fragments, and offers the next-largest unresolved voice.
This does not depend on a later refresh and automatic matching cannot undo it.
Reuse retains its explanation and correction/undo actions; names, frequency and
anonymous group IDs are never attendance evidence. Forgetting an example pauses
that host's learning until explicitly restored in **Edit**. Disabling recognition
clears comparison caches; deleting a saved person removes their references. Neither
recognition nor matching creates render, approval or upload authority.
Uncertain guests, noisy or absent hosts cause abstention; unresolved substantial speech
holds only its episode, with Listen, match-person/photo or **Not a main speaker** resolution.
Conservative TitaNet similarity checks require six seconds in two
clean windows and may abstain on guests, overlap or changed recording conditions.
In a two-public-voice check, clean held-out speech matched; telephone, added noise
and room effects abstained. This is not a calibrated identity probability or a
real-podcast accuracy claim. No extra model, external service or account is used.

Captions are cue-based, not fabricated word highlighting. Long cues are split for
two-line display using approximate proportional timing; sidecars match the burned-in
display cues. Vertical safe-area guides are conservative layout margins, not a
guarantee about platform overlays. Original voices and timing are preserved; optional
render cleanup, AAC encoding and resampling mean output is not bit-identical.

There is no embedded Copilot SDK, undocumented endpoint, audio API, paid provider
or automatic cloud call. Local clip suggestions require no AI account.

### Show audio defaults and episode overrides

**Settings / Original audio** shows the persisted show default, the episode choice and its
effective value. The Arman and Akhil Show's Spreaker feed (show **5817649**) initially
uses **Light noise reduction and leveling**, as selected after the recent-episode
auditions. Other feeds initially use **Original audio**. The initial setting ships
with Studio, including fresh standalone data; updates do not reset later choices.

Use **Episode adjustments / Audio cleanup** for a per-episode cleanup override, or reset
that field to the podcast default. Change podcast **Settings / Original audio**
to change the show. The effective choice applies to landscape videos, Reels and samples. Explicit episode choices survive
show-default changes. These settings save locally; no account or model is needed.
Changing effective audio makes affected versions stale and requires a new final
render and approval. The currently active automatic short preview refreshes after
an edit; other episodes do not rerender. Existing exports, files and decisions are
never rewritten.

Light cleanup is the auditioned non-neural FFmpeg chain: `afftdn` (6 dB reduction,
-45 dB fixed noise floor), gentle `dynaudnorm` leveling (250 ms frames, 21-frame
smoothing, maximum 1.8x boost), 1.6:1 RMS compression, and peak limiting without
automatic makeup gain. It is not RNNoise, an AI model, a fixed loudness target,
or the constant gain used solely to volume-match blind auditions. Music, breaths
and quiet speech can change; review an encoded sample rather than assuming every
passage improves.

Cleanup reads the unchanged source once per render, uses bounded neighboring
context for excerpts, compensates denoiser latency and retains the end of the
recording. Reels are not derived from an already-cleaned episode. Source playback,
speaker auditions, transcription and diarization always use the original file.
Caption times/sidecars stay unchanged. The render manifest records the effective
audio profile; temporary cleaned audio is removed from completed output versions.

### Name speakers once

Install the public speaker models once, with explicit download consent:

```powershell
.\.venv\Scripts\python -m rss2vid_local speaker-model-download --consent
```

This downloads approximately 47 MB of verified pyannote segmentation ONNX and
NVIDIA TitaNet-S embedding weights, with MIT/Apache-2.0 licenses. No additional
account is needed; no audio or transcript leaves the computer.

The automatic preparation flow detects voices when missing.
Existing recordings are never retranscribed or redetected just by opening or upgrading the app.
Progress and failures appear with the other local tasks. Anonymous cards are ranked
by speaking time and offer up to three short original-audio samples. Listen and enter
a name: it saves automatically and applies to every assigned cue,
including later appearances. Without a name, a group remains `Speaker N`.
Each sample plays with one click in an independent, bounded local audio player.
Loading, Stop and errors stay beside the card; auditions never move the main
playhead or the visual sample window. The app decodes at most 30 seconds, retains
up to 32 excerpts in memory and leaves the source/job untouched.

Every episode person with a named, confirmed photo appears once in the normal list and
the video automatically. There is no separate main-speaker checkbox or three-person
limit. Readiness-relevant unmatched voices appear alongside the correction actions; shorter
voices can stay under **Other voices**. The duration threshold only organizes unmatched cards, never graphics. Choose
**Separate / no photo** or remove the local portrait to omit it; saved library
people without an episode mapping never appear.

In **Episode adjustments / Precise timing and voice correction**, merge duplicate
groups, or add an anonymous group and reassign selected turns when
different voices were combined. Optional caption timing controls stay there,
not in normal transcript editing. These actions
preserve source audio, caption text and timings. Identity changes invalidate only
affected rendered versions and their approvals. Legacy manual labels survive.
Ad voices stay distinct; the app does not guess names or combine all ads into one
speaker.

This is learned local diarization, not guaranteed speaker recognition. Overlap,
music and similar voices can cause incorrect or extra groups; ambiguous captions
remain Unknown until corrected. A one-hour **repeated test fixture**, not a real
podcast accuracy test, took 321.86 seconds and peaked at 742.1 MiB with four CPU
threads. It produced three groups from two repeated voices, so sample review and
corrections still matter. ASR runs separately; real-episode runtime/quality varies.
The new detection default uses complete-link cosine **distance** threshold 0.93
(previously 0.75): increasing it permits more merges, reducing fragmentation.
Three controlled recurring two-voice fixtures showed 16.9% less fragmented speech
overall; one varied-room voice improved 50.2%, while telephone-condition errors
remained. Cross-voice merged time did not increase in those fixtures, but other
recordings can incur extra false merges. This is separate from the 60-second list
filter. It applies only to future explicit detections; existing identities/names
are not reset or rerun. Use **Merge a duplicate voice** for existing detections.

### Speaker portraits and selectable looks

Open podcast **Settings** or **Episode adjustments / Video look**.
Choose **Studio Ring** (fixed circles, turn-lit rims and a speech-peaked
waveform) or **Margin Notes** (square portrait rail, larger left-aligned serif
captions and spaced waveform bars). Vertical output is recomposed, not cropped.
Existing jobs keep **Classic waveform** until you explicitly choose another look;
upgrading does not invalidate their classic renders or approvals.

Match the episode's speakers to photos as needed. Enter each name after listening,
then open **Local portrait / shared crop**, acknowledge image rights/ownership
and attach a local PNG/JPEG. One focal point and zoom are shared by both formats.
Photos are never fetched or generated. Every episode person with a usable,
rights-confirmed photo appears, even while silent. Fragments mapped to the same
confirmed person share one tile and its activity. More than three people use a
compact grid; a composition that cannot fit legibly reports an error instead of
silently dropping anyone. Missing/unconfirmed photos produce no initials,
question mark, guest label or empty slot; zero photos gives a clean caption-first
composition. An unreadable previously confirmed selected photo is an explicit
repair/removal error, not a silent omission.
Episode headers and the episode picker show the number and RSS publication date
together, for example **Episode 47 · Nov 28, 2026**. A positive 1–9-digit publisher
`itunes:episode` value in the standard iTunes namespace takes priority. Otherwise,
the first complete available feed catalog is numbered chronologically, oldest first;
exact instant ties use stable identity, with undated items after dated items.
These are **local catalog numbers**, not an official lifetime count: an RSS feed
may omit older episodes. Mixed feeds retain their explicit publisher numbers and
use the independent local ordinal only where a publisher number is absent/invalid.
Known GUID/enclosure identities retain their ordinal across reordered/rolling feeds.
Newly discovered entries, including older ones, append without renumbering history.
Ambiguous identities are not guessed. Dates retain the RSS calendar day, without
machine-timezone conversion; missing/invalid dates explicitly say **Date unavailable**.

The optional **Episode numbering → Local counting offset** is a persisted per-show
adjustment to local ordinals only. The Arman and Akhil Show (Spreaker **5817649**)
initially uses **+2**, from the user-confirmed Tom Davidoff anchor **45 + 2 = 47**;
other feeds start at zero. Explicit later choices, including zero, survive restarts
and upgrades. Publisher numbers never shift, and the original ordinal is stored
separately so an offset cannot be applied twice. The setting rejects adjustments
that would put known local numbers outside 1–999999999.

Old selected episodes resolve verifiable cached metadata by GUID/enclosure without
rewriting mapping, audio, approved files or export history. Opening an automatic
preview or requesting an episode render can fetch missing feed metadata once; it
does not download episode audio or repeatedly fetch on every render. A feed failure
is nonblocking, visible, and retried after ten minutes or an explicit feed reload.
Snapshots/cache keys include the displayed metadata, so new previews/finals agree;
existing exports remain immutable. Clip metadata/header behavior is unchanged.
Changing a name hides its photo until you explicitly reconfirm ownership.
Merging conflicting groups never copies the losing group's portrait.

Customize the solid background, shared accent, Standard/Large captions,
Soft rim/Outline and waveform on/off. Low-contrast palettes are rejected.
Beside the manual accent picker, **Suggest cover colors** reads the podcast/show
cover locally and offers up to six representative swatches. Cached **Cover colors**
appear directly; one click applies the existing shared video accent. Swatches below
4.5:1 contrast on the chosen background explain why they are unavailable.
Fetching suggestions never replaces your accent, logo, captions or background and
does not invalidate approvals. Selecting a color saves normally and makes affected
renders stale. Missing/unreadable/monochrome artwork never blocks the manual picker;
colors are not invented. Cover downloads use the same public-HTTPS safeguards and
10 MiB/16-megapixel limits, then palette processing uses a 256-pixel thumbnail.
**Preview layouts at sample start** shows both styles at the chosen source moment,
flushing pending edits first, without processing episode audio. Encoded samples are
authoritative for the actual waveform, glow and caption transitions.
Enabled portrait waveforms have taller, bounded speech peaks with visualization-only
gain and soft limiting. Silence stays quiet; the output audio and Off option are
unchanged. Classic rendering is unchanged.

The source player, layout preview and encoded sample share the chosen source time.
Windows are 1-30 seconds, bounded by the episode or selected clip. Changing only
sample navigation never changes final output ranges or invalidates approvals.
If no speech is found, the app says so instead of silently sampling zero; explicitly
choose a moment. Ordinary long vertical titles fit their header with bounded,
readable typography; caption words and caption size are not reduced to make room.

Lighting follows corrected speaker turns, not loudness. Pauses, Unknown and
unresolved mixed speech light neither named portrait. Only explicitly attributable
overlapping turns light both; use the overlap confirmation controls after listening.
Voices without confirmed photos add no identity graphic. All ad voices
retain their own identities. Caption corrections/Unknown overrides win.

Visible style, name, photo, crop and activity changes make relevant renders and
approvals stale. Every confirmed photo affects even silent portions; an unconfirmed
photo does not. These edits never upload a file or rerender the full recording.
The photo-only/speech-peaks render profile supersedes old portrait output eligibility:
old media and decisions remain stored, but affected final versions need a deliberate
new render and approval before export. Opening an episode with automatic preview
already enabled revalidates its short sample against the current render key/version.
An obsolete sample is hidden while the latest-only replacement is pending, or an
explicit error/retry is shown. Unsaved edits hide the old player immediately.
This never starts transcription, detection, a full render or an upload.
Classic versions remain eligible.

### Local data, limits and recovery

Jobs, raw ASR/edit history, source audio, rendered versions and exports live in
`.rss2vid` (ignored by Git). Use `--data <folder>` **before** the subcommand to select
another local location. Back up that directory if you want to preserve reviews.

Autosave is serialized and preserves typing that arrives during a save. Render,
preview and export flush pending edits. Errors stay visible; a revision conflict
does not overwrite another browser's edits. Download the unsaved draft or explicitly
reload the saved version to resolve it. Browser draft recovery and an unsaved-page
warning provide additional protection. Image-rights confirmation and final-file
approval remain explicit actions, separate from saving.
No media is placed in source control.

Intake supports public HTTPS/443 only, validated redirects and pinned public IPs.
Feeds are capped at 10 MiB/5,000 items, media at 1 GiB/four decoded hours, logos at
10 MiB/16 megapixels (the same limits apply to portraits). XML DTD/entities, playlists, network media references and
unsupported containers are refused. Network timeouts and byte caps also apply when
servers omit or lie about length. The app preserves a 1 GiB disk reserve.

Completed stages are reused. Downloads, ASR and an individual interrupted render
restart at their stage boundaries; there is no unreliable partial HTTP/model resume.
Worker errors and retry controls are visible. Source/ASR/speaker preparation blocks saves;
rendering permits editing, but an old snapshot completes as a stale version.
Another browser tab's edit cannot silently overwrite a newer saved revision.

Cleanup is manual: stop the launcher first, then remove only specific unwanted job
directories under `.rss2vid\jobs` after backing them up. Do not remove active inputs.
To repair a corrupted cached render, remove its specific `outputs\<render-key>`
directory and rerender; the export guard refuses missing or changed checksums.
Export errors do not produce a completed folder; `.partial` folders are not exports.

### Development / verification

The existing suite covers review state, intake boundaries, timelines, speaker
corrections and photo layouts. Additional isolated tests cover audition bounds,
cache/source integrity, cover-color discovery and output codec/timing guardrails.
Show-audio tests cover fresh/reopened defaults, feed scope, overrides, conflicts
and approval/export invalidation. Native audio tests exercise the exact cleanup
chain, retained start/tail timing, and real landscape/Reel/sample AAC output.
Run offline unit and in-process API tests without FFmpeg, speech models or AI accounts
after setup:

```powershell
.\.venv\Scripts\python -m pytest -m "not integration" -q
```

With FFmpeg available, run the focused audio integration cases using
`.\.venv\Scripts\python -m pytest tests\test_audio_render.py -q`.

For a lightweight clean test environment, install `pytest`, `httpx`, `numpy`,
`fastapi`, `uvicorn`, `pydantic`, `feedparser`, `defusedxml`, `Pillow`, `psutil` and
`python-multipart`, then `python -m pip install -e . --no-deps`.
The CI workflow records matching version bounds, runs those offline tests and
separately builds/types-checks Studio. `integration`-marked cases require local
FFmpeg or the native speaker runtime; model/FFmpeg/browser acceptance scripts below
are separate from unit CI. Installing test dependencies can use the network;
executing the offline suite does not fetch media or model weights.

Final output is 1920x1080 landscape or 1080x1920 vertical, 30 fps H.264/YUV420,
CRF 20/medium, and 48 kHz AAC at a 192 kb/s target. Samples deliberately use half
resolution and are not exportable finals. Output checks reject wrong stream
settings, non-finite timing and over-100-ms start/duration drift; container duration
allows only frame/AAC padding. Quality inspection of synthetic finals also checks
caption words, readable 48-72-pixel caption sizes, waveform motion and zero-offset
audio agreement, not a claim about a real episode's editorial quality.

```powershell
.\.venv\Scripts\python -m pytest tests -q
Set-Location web
npm run build
Set-Location ..
.\.venv\Scripts\python -m scripts.verify_milestone
.\.venv\Scripts\python -m scripts.verify_worker
```

The milestone script uses self-created **synthetic test speech** from FFmpeg's local
flite filter only as a fixture, never as a podcast host or app feature. It exercises
actual CPU transcription, corrected speaker/caption data, 1920x1080 landscape and
1080x1920 vertical rendering, sidecars, approval/export and invalidation. The worker
script verifies actual cancellation, interruption and stage retry. The fixture
videos are not evidence of a real episode's editorial or transcription quality.

Current library-first browser acceptance uses isolated synthetic speech and geometric
portraits, never user recordings. Build into a separate directory so a running source
app's UI/backend pairing is not changed:

```powershell
npm --prefix web run build -- --outDir ..\.rss2vid\library-ui --emptyOutDir
.\.venv\Scripts\python -m scripts.verify_library_fixture --root .rss2vid\library-check --static .rss2vid\library-ui --port 8777 --serve
```

In another terminal:

```powershell
node scripts\verify_library.mjs http://127.0.0.1:8777 .rss2vid\library-evidence
node scripts\verify_compact_voices.mjs http://127.0.0.1:8777 .rss2vid\voice-evidence
```

Add `--artwork-cases` to the synthetic server command to exercise selected podcast
icons, then run `node scripts\verify_library_artwork.mjs http://127.0.0.1:8777 .rss2vid\icon-evidence`.

Stop the fixture server with Ctrl+C afterward. The browser verifier refuses a server
without its synthetic-fixture marker. It checks stable rows, one/many preparation,
actual landscape/vertical playback, independent exact-file exports, wrong-channel blocks,
host permissions without scans, held-voice correction, concurrent settings conflicts,
scoped publishing policy, optional timing controls, mobile/keyboard access and pending startup.
The older isolated portrait checks cover both presets and formats,
one/two/three-person layouts, a third active portrait and long vertical titles.
`scripts.verify_visuals` retains the detailed nine-state portrait/waveform checks;
`scripts.verify_speakers` retains consent-based model-fixture verification.
`python scripts\verify_person_matching.py --visuals-only` checks confirmed-photo
membership independently of legacy slots, including four people, both presets,
formats and output scales. Third portraits are checked in actual encoded frames
while silent and active. `scripts\verify_preview_first.mjs` accepts its
`photo-inclusion-report.json` as a second argument to load the real synthetic
three-person video in the primary player and exercise stale/pending/error/reload states.
`python -m scripts.verify_speaker_followup` checks 32 encoded photo-only sample/final
cases (zero through three photos, both presets/formats), preview parity and identical-
passage before/after waveform audio integrity. `node audition-smoke.mjs` uses the
same synthetic-only `STUDIO_DATA`/`REVIEW_URL` setup for bounded playback, loading,
stop/switch, errors, focus and unchanged source navigation. Hour-long CBR/VBR
fixture checks additionally confirmed accurate late seeking; these are resource/
transport checks, not diarization accuracy guarantees.
The earlier `studio-smoke.mjs`, `smoke.mjs`, `speakers-smoke.mjs`, `visuals-smoke.mjs`
and `verify_preview_first.mjs` target superseded UI shells; use
`scripts\verify_library.mjs` for the current UI.
Final video quality still depends on human-corrected transcription/turn attribution
and supplied photos; the fixtures do not establish real-podcast diarization accuracy.

## Legacy batch GUI

A GUI app for batch converting podcasts to videos for social media.
## installation
### portable Windows installation
1. Download and unzip [package](https://github.com/armanraina/rss2vid/releases/download/v1.0.1-alpha/rss2vid-1.0.1.zip)
2. Run rss2vidsimple.exe
### from source code
1. Install Python (at least 3.7) https://www.python.org/downloads/release/python-379/
2. `python -m pip install --upgrade pip`
3. Download the source, if you have git installed you can clone using:
`git clone https://github.com/armanraina/rss2vid.git`
4. `cd <INSTALL_DIR>/rss2vid'
5. `pip install -r requirements.txt`
6. `python main.py`
## usage

1. Get the RSS link of your podcast 

![alt text](https://github.com/armanraina/rss2vid/blob/master/assets/Capture2.PNG "Step One")

2. Set conversion options

![alt text](https://github.com/armanraina/rss2vid/blob/master/assets/Capture3.PNG "Step One")


3. Process batch conversion

![alt text](https://github.com/armanraina/rss2vid/blob/master/assets/Capture4.PNG "Step One")

## support project


[![paypal](https://www.paypalobjects.com/en_US/i/btn/btn_donateCC_LG.gif)](https://www.paypal.com/cgi-bin/webscr?cmd=_s-xclick&hosted_button_id=TJ36BT8CWWEFN&source=url)
