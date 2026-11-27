# rss2vid
A local podcast video review studio, with the original batch GUI preserved below.

## New local review app

Select one RSS episode, transcribe on CPU, correct captions and speaker labels,
choose vertical clips, then render and review the actual videos. **Nothing uploads.**
Only explicitly approved, current, checksum-verified files can be copied by the
approved-export action. Changing video inputs makes older versions stale.

### Setup (Windows / Python 3.11)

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

First-time speech recognition needs a public model download (approximately 486 MB).
This downloads weights, **not** hosted inference; no audio or transcript is sent:

```powershell
.\.venv\Scripts\python -m rss2vid_local model-download --consent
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
Closing the launcher stops its worker and owned child processes; restart it to
retry an interrupted stage. Only one launcher can use a data directory.

Windows CTranslate2 needs the Visual C++ runtime. Budget about 8 GB RAM and at least
10 GB working disk space; actual episode/model/render requirements vary. CPU INT8
is the baseline; no GPU setup or extra AI account is required. Dependencies are
isolated from the old application; the lock records the verified Python environment.
The bundled Noto Sans font includes its OFL notice. FFmpeg itself is not redistributed.

### Review workflow

1. Load a public HTTPS RSS feed, inspect its audio enclosures, acknowledge recording/
   artwork rights, and choose one episode. Download is a separate explicit action.
2. Transcribe locally. In **Speakers**, detect recurring voices, listen to samples,
   then name and confirm each group once. Correct captions or exceptional
   assignments as needed. **Unknown** stays unnamed.
3. Suggest heuristic sentence-boundary clips, or create/edit your own contiguous
   15-90-second clip. Heuristics are not semantic AI highlights. Select clips before
   rendering; rejected suggestions remain saved.
4. Save edits, choose branding, render a short sample or the landscape/vertical
   final files. Samples are non-final and cannot be approved.
5. Watch the actual encoded files and inspect captions. Approve/reject each version
   with a note. Export copies eligible files into a new local folder; it never
   submits anything to YouTube, Instagram or another service.

Captions are cue-based, not fabricated word highlighting. Long cues are split for
two-line display using approximate proportional timing; sidecars match the burned-in
display cues. Vertical safe-area guides are conservative layout margins, not a
guarantee about platform overlays. Audio content/timing is preserved; AAC encoding
and resampling for MP4 are disclosed, so compressed output is not bit-identical.

Optional manual Copilot assistance prepares a timestamped excerpt/prompt for you
to copy into your existing chat. Doing that sends text to Copilot and may consume
your allowance. Paste JSON back as unverified suggestions. There is no embedded
Copilot SDK, undocumented endpoint, audio API, paid provider or automatic cloud call.

### Name speakers once

Install the public speaker models once, with explicit download consent:

```powershell
.\.venv\Scripts\python -m rss2vid_local speaker-model-download --consent
```

This downloads approximately 47 MB of verified pyannote segmentation ONNX and
NVIDIA TitaNet-S embedding weights, with MIT/Apache-2.0 licenses. No additional
account is needed; no audio or transcript leaves the computer.

Open a transcribed episode's **Speakers** tab and click **Detect speakers locally**.
Existing recordings are never reprocessed just by opening or upgrading the app.
Progress and failures appear with the other local tasks. Anonymous cards are ranked
by speaking time and offer up to three short original-audio samples. Listen, enter
a name and confirm it, then **Save edits**: the name applies to every assigned cue,
including later appearances. Without a name, a group remains `Speaker N`.

Merge duplicate groups, or add an anonymous group and reassign selected turns when
different voices were combined. Brief, overlapping and Unknown turns have a
focused correction filter; caption-level overrides remain available. These actions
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

### Local data, limits and recovery

Jobs, raw ASR/edit history, source audio, rendered versions and exports live in
`.rss2vid` (ignored by Git). Use `--data <folder>` **before** the subcommand to select
another local location. Back up that directory if you want to preserve reviews.
No media is placed in source control.

Intake supports public HTTPS/443 only, validated redirects and pinned public IPs.
Feeds are capped at 10 MiB/5,000 items, media at 1 GiB/four decoded hours, logos at
10 MiB/16 megapixels. XML DTD/entities, playlists, network media references and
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

Browser acceptance against a running fixture project:

```powershell
$env:REVIEW_URL = 'http://127.0.0.1:8765'
$env:REVIEW_SCREENSHOT = '<absolute local screenshot path>'
Set-Location web
npx playwright install chromium
node smoke.mjs
```

The smoke script verifies persisted editing, actual video playback and test-fixture
review/export, then leaves the fixture rejected for real human review.

Speaker acceptance uses three short public model-verification recordings, never
an existing podcast. Run against an idle fixture app with installed local models:

```powershell
.\.venv\Scripts\python scripts\verify_speakers.py --consent-fixture-download --prepare-only
$env:REVIEW_URL = 'http://127.0.0.1:8765'
$env:SPEAKER_EVIDENCE = Join-Path (Get-Location).Path '.rss2vid\speaker-verification.json'
$env:SPEAKER_SCREENSHOT = Join-Path (Get-Location).Path '.rss2vid\speaker-review-ui.png'
Set-Location web
node speakers-smoke.mjs
```

The browser test clicks actual detection and checks recurring groups, bounded
sample playback, name-once propagation/reload, Unknown/reassignment and merge/add
corrections. Omit `--prepare-only` for worker-only detection verification.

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
