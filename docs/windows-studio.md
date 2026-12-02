# RSS2Vid Studio for Windows x64

1. Extract **all** of `RSS2Vid-Studio-Windows-x64.zip` to a short, writable local folder
   (for example `C:\Apps`, or your Downloads folder). Do not run it inside the ZIP.
   The ZIP is unsigned. Obtain it from a trusted distributor and verify its published
   SHA-256 with `Get-FileHash` before running it.
2. Provide **FFmpeg and ffprobe** with libx264, AAC, libass and showwaves.
   Get a current Windows x64 build via https://ffmpeg.org/download.html. Either put
   its `ffmpeg.exe` and `ffprobe.exe` (and any DLLs that build needs) in a `tools`
   folder beside `Start Studio.cmd`, or install them on PATH. The external Visual C++
   2015-2022 (or newer compatible) **x64 Redistributable** may also be needed for native
   libraries: https://aka.ms/vs/17/release/vc_redist.x64.exe. Restart Studio after installing.
3. Double-click **Setup Studio.cmd**. Choose **1** to install pinned processing libraries
   into this extracted copy, then **4** to check FFmpeg/fonts. Choose **2** for the public
   speech model (~486 MB, MIT); optionally choose **3** for local speaker detection
   (~47 MB, MIT segmentation + Apache-2.0 embedding). Choose **0** to exit.
   Nothing downloads merely by opening Studio. Setup sends no recording or transcript.
4. Double-click **Start Studio.cmd**. Your default browser opens **RSS2Vid Studio** at
   **http://127.0.0.1:8766/**; you can also open that address yourself. Leave the console
   open. To stop, wait for current tasks to finish, then press **Enter** in that console.
   Closing the browser alone does not stop jobs.
   Double-click Start again to resume. No GitHub account, Copilot, Git, Node, external
   Python, or development server is used.

Use **Add podcast** to save an RSS feed. One library row represents each episode,
including previously prepared projects. Open a row to review it, or use **Select episodes**
to deliberately select one or several and choose
**Prepare selected locally**. On first use, confirm
recording/artwork rights and allow any missing public speech/voice models to download.
Later episodes reuse that feed's rights and installed models. Download, transcription,
voice grouping and a real speech-first sample run without additional stage clicks.
Map detected voices to saved podcast people as soon as they appear; you need not wait
for the first sample to finish. Unmapped voices have no placeholder graphic.
Open an episode on its current actual preview. **Edit script** is closed initially
and presents speaker paragraphs, not timing rows. **Episode adjustments** contains
optional look/audio controls; **Rendered version history** keeps old files accessible.

### Storage cleanup

Open **Local setup and diagnostics → Storage cleanup → Review cleanup** when you
want to free space. Nothing is scanned or removed on library startup. Select items,
review their paths, and explicitly confirm before **Clean selected items**.
Only superseded, unreviewed drafts and known temporary files older than seven days
are offered; the newest two versions per output/sample class and the current exact
version are retained. Any review history or transfer reference protects a video.
Active episodes, original/imported recordings, camera footage, transcript baselines,
resume checkpoints, edit history and backups are never cleanup candidates.

Maintainer-registered experiment folders can be moved to a sibling
`<data-folder>-archive` directory. They are never deleted or counted as freed space;
unknown folders and linked/hard-linked entries remain untouched. Reviews expire
after 15 minutes and all choices/file identities are checked again on confirmation.
An interrupted move can be explicitly recovered, and an unfinished deletion stays
visible with a retry action. Completed cleanup keeps an audit receipt.

### Transcript spellings

The local transcriber automatically receives a bounded word list from the podcast's
confirmed people and each episode's title and description. No vocabulary setup is needed.
BC/Canadian context also supplies a curated Indigenous vocabulary, including
hən̓q̓əmin̓əm̓, Halkomelem, Hul’q’umi’num’, Halq’eméylem and Sḵwx̱wú7mesh sníchim.
Spellings and individual source URLs are maintained in
`rss2vid_local/indigenous_vocabulary.py`, using the Musqueam, Squamish,
Tsleil-Waututh and Stó:lō Nations, the First Peoples' Cultural Council, and Wikipedia.
The Tsleil-Waututh Nation's own currently published spelling is **səlilwətaɬ**.
Native orthography is preserved rather than translated; bundled Noto Sans and
Noto Serif cover the vocabulary's letters and combining marks.
**Podcast settings → Transcription words** is a collapsed optional list for additional
terms (up to 64, 80 characters each). Saving it changes future transcription context,
not any saved video. When preserving refresh is enabled, changed words make eligible
drafts due for a bounded refresh even if an earlier spelling refresh finished.
The installed model's tokenizer further limits hints to 64 tokens, keeping complete
terms and prioritizing hosts/current confirmed speakers over unrelated past guests.
This reserves decoder space for rolling conversation context: a byte limit alone
is insufficient for combining marks and native orthography.
**Edit script → Spelling changes** shows each accepted correction and lets you undo it.
Manual text edits and undone corrections are protected from later automatic changes.

Maintainers can opt an existing library into the preserving refresh by saving
`transcription.json` in Studio's data directory:

```json
{"refresh_existing": true, "copilot_if_available": true}
```

The worker refreshes one episode at a time, between background/batch jobs, using
two CPU threads. Camera alignment, sampled name placement and short explicit voice requests have their own
single interactive slot, so a long refresh cannot hold them up. Camera alignment can
also run while that same episode refreshes; replacing its recording or rendering
still waits. Queue positions count work in the same slot.

Transcription checkpoints completed segments approximately every 30 seconds of recording,
outside the editable job. After restart it continues the same task from the saved point,
keeping original word timestamps. Checkpoints are bound to the exact source, model,
language and likely words; changed context starts fresh. Completed preparation stages
and renders are reused; an unfinished encoder restarts only its encoding stage.
Failures stay held rather than retrying indefinitely. Manual uploads and interrupted
batch delivery still need their existing explicit confirmation/retry.
Only conservative word substitutions
are merged into drafts: cue IDs/times, human speaker choices, exclusions and clips
are retained. Approved/rendered files and upload records are never replaced or retried.
A narrowly allowed phrase correction repairs observed mishearings such as
“Hong Kong Minim” only beside an explicit Musqueam/Halkomelem language or speaking
reference. It never rewrites an unrelated mention of Hong Kong, a valid dialect name,
or a human-edited cue. These changes are labelled **Local vocabulary** and reversible.
The Arman and Akhil Show always supplies both host spellings before other hints.
Its word-level `Armand` → `Arman` repairs are labelled **Local host vocabulary**;
human-edited or reverted cues and saved videos remain untouched. Library voice
holds show only the current count; individual reasons stay inside the episode.
Episode descriptions, RSS content/show notes and the podcast description also supply
ranked proper-name phrases before generic topic words. The installed model's 64-token
limit still applies; the full bounded metadata name list remains available to local
correction checks and optional Copilot proofreading. Names in the episode's own
title or description support split/fused corrections and possessives, for example
`Pierpaula's` → `Pierre Poilievre's` and `peer polyevs` → `Pierre Poilievre's`.
These repairs are labelled **Description vocabulary** and reversible. A bundled,
local English dictionary protects ordinary words; correct name spans, plurals and
country/demonym changes are retained. Genuinely competing known names are not guessed.
Human-edited/reverted cues,
cue clocks, voices and existing video/upload versions remain unchanged.

Copilot proofreading is optional and off without this explicit setting. When enabled,
only caption text and episode context go to GitHub through existing authentication
already available to the launcher. Audio stays local. The isolated SDK has no agent
tools, arbitrary instructions, skills, extensions or repository configuration; no
other AI account/provider or extra spending is enabled. Mandatory enterprise policy
still applies. Existing Copilot allowance limits are respected; unavailable access,
invalid responses and limits leave local transcription intact with an explicit notice.
First use may provision the SDK's matching runtime. Set both flags to `false` to stop
new automatic work; an already running job can be cancelled normally.

**App defaults → podcast Settings → Episode adjustments** gives every production
field a visible source and reset. New library episodes inherit; existing explicit
choices stay pinned until reset. Podcast settings include RSS icon, look/accent,
audio, numbering offset and the verified YouTube destination. Portraits live in
podcast **People**. Map anonymous voices to people; the app never guesses a face
from a group number. An existing confirmed
photo can be saved for future use with the matching **Save ... for this podcast**
button. Consecutive edits coalesce short preview renders; they do not approve or
upload anything. Opening an episode only reads its current state; it does not
request a render, retranscribe or scan historical recordings.

With artwork permission saved, channel-level RSS artwork becomes the default icon
automatically and is cached across episodes, without changing your accent. Custom
icons, **Remove logo** and episode overrides are preserved. **Use RSS icon
automatically** switches back. Missing/unreadable artwork gives a notice and a
no-icon preview. For an older empty icon whose remove intent was never recorded,
choose Remove logo once to keep it explicitly empty.

Voice review lives in one place below the preview, not a second sidebar. Review
one outstanding item at a time: listen, match a person/photo or explicitly mark
**Not a main speaker**. Unassigned speech is reviewed in bounded passages; deciding
one does not identify or exclude the others. Listening alone is not a saved decision.
Quick choices contain this podcast's recurring hosts; deliberately search saved
people for a returning guest, or add someone new.

**Name guests** gathers the next unnamed guest from each prepared episode.
Obvious names in RSS introductions (for example Christine Boyle) prefill the
editable name field; they never confirm identity or image rights. A cleared or
edited name stays yours, and moving to another voice never carries its image-rights
checkbox across. Brief fragments with one clear, already-confirmed host neighbor
reuse that host reversibly; competing voices and explicit human choices are left
alone. Timing-only and other inferred matches never become voice references.

The name field also finds up to three free Wikimedia Commons photo suggestions.
Check the person and image rights, then choose **Use photo**; the photo and its
source, creator and licence are saved in People for reuse. Nothing identifies
faces or confirms a guest automatically. **Other photo sources** offers separate
RSS episode artwork or a frame from linked camera footage, when available.
Manual PNG/JPEG upload remains available if a source is unavailable or unsuitable.
Changing the name clears the image-rights confirmation.

Licensed-photo credits are bound to each new render, included in approved exports
as `photo-credits.txt`, and prefilled in the manual YouTube description. Keep those
credits when uploading. Existing saved/approved videos are not rewritten.

Choose the same saved person for duplicate voice fragments to group them directly.
One person gets one collapsed row and one video tile. Open that person's details
only when you need individual Listen, change/separate or Undo controls. Once
resolved, voice review becomes a small **Speakers matched** summary with optional
**Edit speakers**. Caption text, original timings and audio are not merged.
Both photo layouts keep wrapped titles separate from portraits and name/rim areas.

Local voice comparisons are optional and configured once for this podcast in
**People**, not enabled again in each episode. A clean, human-confirmed voice
example is needed for each host; a photo or previously played sample is not
automatically a reusable reference. References can be removed; disabling clears
comparison caches, and deleting a saved person removes their references.
Automatic reuse of designated recurring hosts has a **separate show-level opt-in**.
It requires strong current same-show acoustic evidence from explicitly saved references,
shows the reason and correction/undo, and abstains on uncertain guests, absent hosts
or noisy speech. Names, attendance frequency and anonymous IDs are never evidence.
Disable reuse or remove a reference to stop it. Enabling does not scan old recordings,
create upload approval or turn on a publishing policy. Unresolved substantial speech
holds only that episode; listen and match a person/photo or mark **Not a main speaker**.
People distinguishes current examples from missing or stale ones. For existing confirmed
host assignments, choose the offered examples and **Save host voice examples for this
podcast** once. Capture can reject unsuitable audio; it never learns from an inferred match.
The same People permission also allows a missing reference to be learned during a later
human-confirmed host assignment. Turn off automatic saving there to stop future capture.
For an older already-prepared episode, expand **Check hosts in an older prepared episode**
and deliberately compare that episode using the same saved permission. Merely opening
an episode or People does not start comparisons or scan historical audio.
The existing
installed TitaNet model needs six seconds in two clean windows; changed microphones,
remote calls, noise and new/absent guests can cause abstention. A small public two-voice
check is not a real-show accuracy guarantee. No external service/account is involved.
These controls require a refreshed ZIP; already-extracted copies do not self-update.

Choose **Prepare full video for review**, watch and approve the exact current final, then
export locally or separately confirm an upload. Long episode/Reel titles are fitted
to the header at draft time; the full title remains in the editable metadata. Classic,
portrait and camera headers can reduce their title size or wrap long words without
changing captions or hiding part of the title. Existing successfully fitted versions
keep their render identity.
Feed lookup
and episode downloads need internet; once provisioned, transcription, speaker detection,
caption/clip editing, rendering, review and approved export of downloaded audio run locally.
In podcast **Settings / Original audio**, The Arman and Akhil Show (Spreaker show 5817649) initially
inherits **Light noise reduction and leveling**; other feeds start with Original.
Use **Episode adjustments / Audio cleanup** for a reversible per-episode cleanup override,
or change the podcast setting. Updates preserve your later choices.
Cleanup uses local FFmpeg, not Copilot or a downloaded AI model. Original playback,
transcription and speaker detection are unchanged; only deliberate new renders use
the effective setting. Old files are not rewritten and changed final versions need
review and approval. An active automatic sample refreshes after edits, but other
episodes and existing full videos are not automatically rerendered. A ZIP built before these controls were added needs replacing
with an updated build; an existing extracted application does not update itself.
No Copilot or other AI account is needed for these steps. The app binds
only to loopback and checks Host/Origin; use it on a trusted PC. If port 8766 is occupied,
stop your own launcher or run `".\Start Studio.cmd" --port 8776` from cmd.exe.

**Data and updates.** Jobs, models, reviews and exports live under
`%LOCALAPPDATA%\rss2vid\Studio`, outside the installation. Back up that whole folder with
Studio stopped. Extract a new version into a **fresh** folder and run Setup option 1 again;
keep the same data folder to reuse models and projects. Do not copy one installation over
another, run two instances on the same data, or move just the model files. Removing the
extracted application does not remove this data. Interrupted jobs may need an explicit retry.
Budget at least 8 GB RAM and 10 GB free working disk; long recordings require more.

On the first upgrade, Studio backs up the database to
`backups\before-history-<timestamp>.sqlite3`, then moves edit snapshots into a
separate compressed, lossless history table. Leave space for that backup and
let the one-time migration finish; human edits, Undo, source-specific timelines
and saved outputs are retained. The library then reads indexed episode summaries
instead of historical transcripts. Unchanged library/editor polls return only a
change token; polling pauses while the tab is hidden, and the library stops
polling while an episode or another library tab is open.

Every library row shows its current stage and next action. Use **Needs you**,
**Working**, **Ready to review**, or **Done** to focus the list; Done means an
accepted private upload, not an unreviewed render. Running tasks show an explicit
percentage and a phase-based remaining-time estimate once enough progress has
been measured. Queued work shows its queue position instead of a made-up ETA.

### Episode audio source

Studio uses the podcast enclosure unless you choose otherwise. For two listings
with the same title, open **Details and actions** on the intended episode row
and check its duration and enclosure filename in **Audio source**. You can open
this before preparation. In an existing project it is under **Episode adjustments**.

Choose **Choose local audio…** to inspect an MP3, WAV, FLAC, M4A, AAC or Ogg on
this computer (mono or stereo, up to 1 GiB and four hours). Compare the current
and proposed names and durations, then confirm, or cancel without changing the
episode. On confirmation, Studio keeps a SHA-256-verified copy in that episode's
data folder. It works offline even if you subsequently move the original. A
missing/damaged managed copy is not silently replaced by the feed: **Verify
managed copy** can recheck unchanged bytes after restoring a Studio backup, or
reselect an intact, byte-identical file to repair it. Back up the Studio data folder.

Playback, voice detection, transcription, Reel timing, camera alignment and the
encoded soundtrack all use that episode's selected source. **Audio cleanup** is
a separate setting applied on render. Different bytes get a separate timeline:
Studio preserves the previous manual edits, voice assignments, clips, versions
and exports; it does not reuse their timestamps or grant the new source their
approvals. Prepare the replacement explicitly. Identical bytes retain current
work. The podcast URL, metadata, numbering, people, settings and other episodes
are not changed.

**Restore feed audio…** returns to the cached feed recording and its timeline.
If the feed was never prepared or its cache is missing or damaged, restoration
selects the feed without downloading anything. **Prepare locally** then fetches
the enclosure; its saved timeline returns only for matching bytes. **Previously imported
audio** lets you return to a saved local recording and its edits without finding
the external file. An old approval is current again only when all render inputs
still match. No source switch starts a download, render or transfer. Finish
pending episode work or resolve a pending upload before switching.

### Optional camera edition

1. In the saved podcast library, choose **Add camera recording** and select a
   local MOV/MP4 on this computer. Studio reads its metadata and small identity
   samples in place, not a browser upload or a second copy of the movie. Compare
   the suggested titles and reasons, or choose any episode of this show manually,
   then **Attach to selected episode**. A capture date without a timezone is not
   used to infer an instant. Capture and publication times are never a sync offset.
2. Prepare the episode's original RSS source if necessary, then **Auto-sync
   camera**. Local analysis compares the scratch mic with the **original** RSS
   audio (or the selected local episode audio), not its cleaned version. A verified interval is displayed in episode
   seconds; a positive offset means the same sound occurs later on the camera
   clock. Check sync at more than one position with **Render camera preview**.
3. If the match is weak, check the episode and scratch mic. In **Check sync
   manually**, enter the times of the same spoken moment on each clock and play
   a temporary camera-picture/RSS-audio check. Retry with that offset as a search
   hint. It does not override verification. Only intervals with supporting
   audio evidence use camera footage. Studio starts with a single offset; it can
   correct a small, steady clock difference (up to 1,500 parts per million) if
   at least three widely separated matches predict each other within 50 ms.
   It does not splice internal edits or generate a camera file with no match.
   Excessive or inconsistent drift may need a corrected source.
4. **Render full camera edition** keeps the full selected episode timeline and its
   audio cleanup. The output contains one episode soundtrack, never the camera mic.
   Matching passages (including live reads/ads) retain camera picture;
   uncovered passages use the episode's regular visuals. Camera-only preroll
   and postroll are omitted. The landscape file respects the recorded
   orientation and uses Studio's normal 30 fps output.
   In **Podcast settings → Camera style**, choose the logo, confirmed-speaker
   name labels, brief opening/closing titles and accent frame. These default
   to on, using the podcast icon and saved colours; **Episode adjustments**
   can override or reset each choice. Names follow confirmed voice timing,
   not face recognition. Titles overlay the existing picture without adding
   music or changing runtime. Audio uses the existing **Audio cleanup** setting.
   Style changes affect new camera renders only; saved versions and waveform
   choices remain unchanged.
   **Place speaker names** opens **Episode adjustments → Camera style → Who is where**.
   Confirm the detected boxes once; add or move a missed box when hats/profile views
   prevent detection. Names appear beside the person on first speech and after
   three quiet minutes, fading rather than blinking on every turn. Seating is
   remembered per podcast and remains correctable per episode.
   Local analysis uses at most twelve short windows / one minute total, never an
   episode-long identity scan. It uses packaged anonymous frontal/profile detection,
   geometric tracking and mouth-motion/audio timing, not face/photo matching.
   After three different recordings have genuine human confirmations, only
   high-confidence timing associations apply automatically; they never count as
   extra confirmations. A manual placement can carry into a nearby sample only
   through verified geometric tracking within 30 seconds. A label fades out early
   if that track is lost, rather than jumping to another person. Near ties,
   observed cuts/crossings, unsupported ranges and later windows without fresh
   speaking evidence use the corner label instead.
   Source/sync or speaker changes invalidate stale analysis; saved video files stay
   immutable. Position analysis never runs in library/editor polling.
5. Watch that exact camera final, check the review box, and select **Approve and
   upload privately** after checking its title, description and audience. Confirm
   the exact destination and bytes in the Windows prompt. To keep it on this PC,
   expand **Save locally instead → Approve for local export**. These reviews are separate from **Full episode** (waveform)
   and **Reels**. Batch preparation and scheduled private delivery do **not**
   produce or upload a second camera edition.

Keep the original disk available. If a recording moves, reconnect its disk or
select it again using **Replace camera recording**. Studio checks the file
identity, size, modification time and sampled bytes. A different file, including
a new copy on another disk, needs a new sync and review; older rendered files
remain in history. **Remove camera recording** forgets the episode link, not
the source file. None of these actions invalidate a waveform or Reel approval.

### Optional ad cuts

Prepared episodes can show **Suggested ad breaks** automatically when an
explicit break announcement, promotional calls to action, a changed voice and
a host return agree. This conservative local detector does not classify every
unmatched voice as an ad. Played-clip cues, host discussion and sponsor jokes
are not removal instructions; unannounced or ambiguous reads are left alone.

Each suggestion starts kept. **Play** previews the beginning and host return
with two seconds either side; **Remove** is the only cut decision. Uncheck it
to restore the break. New waveform and camera renders share the same source
cuts, including their audio, voice highlights, captions and embedded chapters.
A caption spanning an ad and the hosts' return is split using local word
timings. Editing a boundary paragraph requires reviewing that cut again rather
than silently dropping the edited words. Source audio, script, speaker choices,
Reels and existing rendered/approved/uploaded files are not changed.

### Independent Reels

The episode has distinct **Full episode / YouTube / 16:9** and
**Reels / Instagram / 9:16 export** outputs. Preparation offers up to three diverse,
non-overlapping 30–60-second sentence/speech candidates where available. These are
local heuristics, not semantic highlight rankings. Opening the panel does not regenerate
them; manual, trimmed and skipped clips survive. Use **Keep / Trim / Skip** or
**Pick from script**, play the actual vertical preview, then render and review the exact
vertical file. Approval and Instagram-ready MP4 export are independent of full-video
review and upload. **Reels to review** spans saved episodes.
There is **no Instagram connection or posting**.

### Optional YouTube connection

Local creation and export do not need an account. Uploads use the **YouTube Data
API v3** in your own Windows session, not Copilot. No Google client is bundled.

1. **One-time app setup:** In [Google Cloud](https://console.cloud.google.com/), select a
   project, enable **YouTube Data API v3**, configure the Google Auth Platform consent
   audience, and create an OAuth client of type **Desktop app** (not Web, API key or
   service account). Save its downloaded JSON as `%LOCALAPPDATA%\rss2vid\Studio\youtube-client.json`
   for both ZIP and source launches, including launches using a different `--data` folder.
   An explicit `RSS2VID_YOUTUBE_CLIENT` overrides discovery. Otherwise Studio checks
   `youtube-client.json` inside `--data`, then the standard path above. The existing client stays in place;
   restarts do not require copying it or restoring a launch-only environment variable.
   Alternatively set `RSS2VID_YOUTUBE_CLIENT` to its absolute path before starting.
   Keep this file and the data directory private. Never paste passwords or tokens into Studio.
   A [Personal audience](https://support.google.com/cloud/answer/15549945) is for the project
   creator alone. For External/Testing, add the channel owner's Google account as a test user;
   YouTube grants expire after seven days in Testing. A distributor providing its own client
   handles Google's OAuth consent/verification requirements; its users do not need Cloud projects.
2. **Channel owner:** Open podcast **Settings / YouTube account / Connect YouTube**, accept the data notice,
   choose the intended Google account/Brand channel in the system browser and confirm the
   displayed channel name and ID on the Windows desktop. Then use **Check connected channel**
   and explicitly select that verified destination for this podcast. No/wrong channel
   blocks transfer, never local preparation or export. Upload permission is for the video;
   read-only permission identifies the destination. Connect does not send media. For episodes
   [longer than 15 minutes](https://support.google.com/youtube/answer/71673), enable longer
   uploads on that channel. This channel check is distinct from OAuth app verification.
3. **Manual upload:** Open **Review full video**, watch the current exact final, and check
   its review box. Check the title/description and made-for-kids setting, then select
   **Approve and upload privately**. Confirm the destination, metadata and private
   visibility in the Windows prompt. Cancellation leaves an unapproved version
   unapproved and sends nothing. To approve without sending anything, expand
   **Save locally instead → Approve for local export**. An already-approved version
   remains locally exportable and has a separate manual **Upload privately** action.
   There is no public/unlisted option. Only that checksum-verified MP4 and metadata are sent;
   no source, transcript or sidecars. A receipt means YouTube accepted the transfer, **not**
   that processing is complete. Select **Review processing and visibility in YouTube Studio**
   to check it on YouTube. Keep RSS2Vid Studio's launcher open.
4. **Daily feeds:** Only a separately enabled, rights-confirmed feed can send new full episodes
   without per-file approval. Enrollment pins that feed, channel, audience and **Private**;
   turn it off to stop future transfers. A scheduled upload is not a human review decision.
   Disconnecting invalidates enrollment; reconnecting does not renew it.

The browser's **Return to RSS2Vid Studio** callback is not confirmation of a
connected channel: Studio still exchanges the code and looks up the channel.
Google failures identify that operation, HTTP status, recognized reason and one
next action. For `accessNotConfigured` / `SERVICE_DISABLED`, select the project
that owns the Desktop OAuth client in **Google Cloud → APIs & Services → Library
→ YouTube Data API v3 → Enable**; enabling a different project's API does not help.
`quotaExceeded` is a quota issue, not missing permission. An unrecognized 403
does not establish that the API is disabled. Diagnostic logs contain only the
operation, status and allowlisted reason, never Google's raw response or tokens.

Retry interrupted transfers from the video's YouTube panel using the same metadata. Studio
probes the existing upload session and resumes from Google's acknowledged byte, or recovers
the receipt. Expired sessions or uncertain outcomes require checking YouTube Studio first;
a new copy is never posted automatically. Only after verifying no copy exists on the
confirmed channel, choose **I checked YouTube Studio: no copy exists** to unlock a fresh manual
confirmation. Quota errors do not indicate success. Google's
[current quota](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits)
defaults to 100 `videos.insert` calls per project per day; extra quota requires a compliance
audit. **Unverified API projects no longer force uploads to private.**

**Privacy:** Tokens and session URLs are encrypted with Windows current-user DPAPI; no refresh
token is put in the browser or a job log. Use a trusted PC and a user-private data directory;
Windows encryption is not a defense against programs running as you. Disconnect in **YouTube
account** to disable future use, clear local grants and remote identifiers, and revoke Google's
authorization. Revocation affects other grants by that account to the same Google project.
If offline, also remove access in [Google Account connections](https://myaccount.google.com/connections).
Disconnecting or cancelling does not undo bytes already sent or delete videos on YouTube.
While running, Studio periodically rechecks a connected grant with Google; this does not
send media. On next use after 30 days without a verified grant, Studio clears local account
access. It drops remote receipt details after 30 days and retains local duplicate guards.

**Optional live acceptance, by the owner:** Use a short original test render on a test channel.
Verify the displayed channel ID, upload as Private, open its receipt and confirm channel,
visibility and playback after processing. Retry the same version and confirm there is no
second video. Disconnect and confirm uploads stop; remove the private test video yourself.
Automated development tests instead use an isolated store, test bytes and a fake Google transport.

**What ships and what downloads.** The x64 ZIP is about 14 MB (~30 MB extracted before
setup). The processing libraries download about 114 MiB and install about 330 MiB. The
ZIP includes the studio, compiled React UI, two Noto
fonts, official embedded CPython 3.13.17 and a private pip bootstrap, not the legacy app,
user data, media binaries, processing wheels or downloaded models. Application and UI
notices are in `licenses`; the fonts' OFL notices are beside the fonts, CPython's license
is `runtime\LICENSE.txt`, and pip and its vendored licenses are in `runtime\bootstrap`.
The exact wheel download size and SHA-256 pins are in `windows-requirements.lock`. Libraries
(including PyAV's upstream native dependencies and faster-whisper's bundled VAD) come
from their publishers via PyPI and keep their own licenses in
`runtime\Lib\site-packages`. The separate FFmpeg distribution has its own license
(often GPL with libx264) and size; allow several hundred MB for a full build. Obtain it
directly rather than copying the old repo binary. The Microsoft VC++ redistributable is
separately licensed and typically around 25 MB.
Speech weights come from `Systran/faster-whisper-small` on Hugging Face; optional speaker
weights come from the sherpa-onnx releases and NVIDIA NeMo. Neither requires sign-in.

If PyPI is unreachable, Setup option **5** explicitly uses Tsinghua University's public
PyPI mirror with the same official wheel hashes. For offline library setup, place the
matching wheels in a `wheels` folder beside `Setup Studio.cmd` before choosing 1; pip will
then use only that folder. On a connected Windows x64 PC, from the extracted folder run
`runtime\python.exe -m pip download --only-binary=:all: --require-hashes -r windows-requirements.lock -d wheels`
and transfer `wheels` privately. Models and feeds still need separate provisioning.

**For distributors only:** from a rebuild checkout on Windows x64 with official Python
3.13.17, Git and Node 22, run `py -3.13 scripts\build_windows_studio.py`. The builder
creates `dist\RSS2Vid-Studio-Windows-x64.zip`, printing its SHA-256. It builds from a fresh
copy of tracked Studio sources, contacts python.org, npm and PyPI for the build, and does
not package installed dependencies, models or any local `.rss2vid` workspace.
Maintainers can run `py -3.13 scripts\smoke_windows_studio.py dist\RSS2Vid-Studio-Windows-x64.zip --full`
to verify an isolated extraction (provisions both models and renders original Windows
synthetic speech). Omit `--full` to check launch/stop/relaunch without model downloads.

## Batch and daily processing

Select multiple episodes and confirm rights in the saved podcast library to queue full episodes.
Preparation stays local. A substantial unidentified voice holds only its episode:
match the voice to a confirmed photo or mark it **Not a main speaker**, then release
that episode. Other selected episodes continue. Releasing a hold does not approve
a render, enroll a feed, or add an episode to an earlier upload confirmation.

To send a reviewed backlog, select episodes and preview the **private** batch. The
destination channel, exact count, included versions and skipped episodes are shown
before the Windows confirmation. Only current, approved full episodes with verified
video bytes qualify. Clips/Reels, held, already delivered, pending and unreviewed
episodes are excluded. If an approval, channel, or eligible version changes, review
the selection again. A new review or release never expands old consent.
The batch queue survives closing Studio. Provision the speech and speaker models first;
unattended work never consents to model downloads for you.

Daily uploads require **both** feed enrollment and a clock to invoke the scanner:

1. Connect the intended YouTube channel, save a rights-confirmed show profile, load
   the feed, select its verified destination, then open **Settings / Private-publishing
   policy and recovery / Enroll this feed for private uploads**. Check the channel ID,
   audience, language, recording/artwork rights and private-upload consent. Confirm
   the native approval dialog. Existing feed history is recorded, not processed.
2. To run daily without Studio, open **Setup Studio.cmd**, choose **6** and enter a
   local time such as `09:00`. This creates or updates one Windows Task Scheduler task
   for this Windows account and data folder, not a cloud or Copilot automation.
   The extracted app and its `tools` folder must stay in place. After an app update,
   run option 6 from the new extracted folder to update the task's executable path.
   For a one-time scan instead, from the extracted folder run
   `runtime\python.exe studio.py scan`. Neither the UI nor a browser is needed.
3. Newly discovered, unambiguous episodes dated **after enrollment** are rendered
   using the saved show settings. Only a current full episode may be sent privately,
   under the original channel/rights approval. **Review and publish yourself in
   YouTube Studio.** There is no automatic public/unlisted publishing and a private
   upload never marks a Studio artifact approved. Previously seen GUIDs/enclosures
   are not uploaded again, even if a feed is reordered. Undated, ambiguous, or
   older newly listed items are shown as skipped; use manual processing if needed.
4. **Disable feed and stop pending uploads** stops future discovery and cancels that
   enrollment's pending work. It cannot retract bytes already sent or remove a
   completed private upload. Re-enabling creates a fresh baseline, not a backlog.
   Setup option **7** removes the Windows clock only; it does not erase the feed's
   consent or cancel already queued items. Disable feeds as well to revoke local rules.

The task runs as the same signed-in Windows user, never wakes the PC, and requests a
catch-up run when available. It cannot run while shut down, asleep, or signed out.
It can only discover episodes still listed by the feed when it next runs. Plain cron
does not normally make up missed runs. A running Studio worker and the headless
scanner share a queue and a process lock. Only one background task encodes or uploads
at a time; the separate interactive slot is reserved for camera sync and short voice requests.

Inspect the library's per-episode status and each enrollment's last scan/error. The queue retains only
the local transfer receipt and status, not Google's video ID or resumable upload URL.
**Uploaded** means YouTube accepted the private upload, not that video processing is finished. A failed scan
does not advance discovery. An interrupted or failed item needs explicit **Retry
after resolving error**. Revoked credentials, a channel mismatch, rights/profile
changes, missing models, network or disk errors do not fall back to another
account, public visibility, or unreviewed archive uploads. Reconnect in Studio for
credential errors; if the grant or saved profile changed, disable and re-enroll.
Check YouTube Studio before retrying an uncertain transfer. The app cannot safely
infer that an upload failed merely because its response was lost.
