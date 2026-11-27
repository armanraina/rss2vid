"""Self-created synthetic speech and geometric portrait fixtures; no user media."""
import argparse
import copy
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageColor

from rss2vid_local.media import FONT, capabilities, command, probe, render
from rss2vid_local.models import Clip, Cue, Speaker, Visual, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout

A, B, G = "a" * 32, "b" * 32, "c" * 32
PALETTES = {"studio_ring": ("#101d27", "#83e6c2"), "margin_notes": ("#f4edd8", "#b14022")}


def prepare(store):
    job = store.create({"feed": "local-portrait-fixture", "guid": "portrait-fixture-v1",
                        "url": "local-portrait-fixture", "title": "Portrait preset fixture",
                        "show": "Field recordings", "description":
                        "Self-created synthetic test speech and geometric portrait tiles; not an episode or real people"})
    directory = store.job_dir(job["id"])
    assets = directory / "assets"
    assets.mkdir(exist_ok=True)
    groups = []
    for i, (identity, name, color) in enumerate([(A, "Ari", "#344a82"), (B, "Bo", "#684276"), (G, "Guest", "#39506b")], 1):
        image = Image.new("RGB", (600, 360), color)
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 180, 360), fill="#27324e")
        draw.rectangle((420, 0, 600, 360), fill="#8796b9")
        draw.text((300, 180), name[0], font=ImageFont.truetype(str(FONT), 130),
                  anchor="mm", fill="#ffffff")
        path = assets / "fixture-portrait.png"
        image.save(path)
        filename = file_hash(path) + ".png"
        path.replace(assets / filename)
        groups.append(Speaker(id=identity, label=f"Speaker {i}", name=name, confirmed=True,
                              portrait=filename, portrait_confirmed=True).model_dump())
    source = directory / "visual-fixture.wav"
    if not source.is_file():
        for filename, voice, text in [("ari.wav", "slt", "Listen to the room."),
                                       ("bo.wav", "kal", "Keep the portraits still."),
                                       ("guest.wav", "rms", "A guest is speaking."),
                                       ("unknown.wav", "slt", "An unknown voice speaks.")]:
            command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                     f"flite=text='{text}':voice={voice},apad,atrim=duration=2",
                     "-ar", "48000", "-y", filename], cwd=directory)
        command(["ffmpeg", "-v", "error", "-i", "ari.wav", "-i", "bo.wav", "-filter_complex",
                 "[0:a][1:a]amix=inputs=2:normalize=1", "-y", "both.wav"], cwd=directory)
        command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                 "-t", "1", "-y", "pause.wav"], cwd=directory)
        names = ["pause.wav", "ari.wav", "unknown.wav", "bo.wav", "both.wav", "both.wav",
                 "guest.wav", "ari.wav", "pause.wav"]
        (directory / "source.ffconcat").write_text("ffconcat version 1.0\n" +
                    "\n".join(f"file '{name}'" for name in names), encoding="utf-8")
        command(["ffmpeg", "-v", "error", "-f", "concat", "-safe", "1", "-i", "source.ffconcat",
                 "-ar", "48000", "-y", source.name], cwd=directory)
    turns = []
    for start, end, identities, confirmed in [
        (1, 3, [A], False), (3, 5, [""], False), (5, 7, [B], False),
        (7, 9, [A, B], False), (9, 11, [A, B], True), (11, 13, [G], False), (13, 15, [A], False)]:
        for identity in identities:
            turns.append({"id": f"{len(turns)+1:032x}", "start_us": start*1_000_000,
                          "end_us": end*1_000_000, "speaker_id": identity, "confirmed": confirmed})
    cues = [Cue(start_us=start*1_000_000, end_us=(start+2)*1_000_000, text=text,
                speaker_id=identity, speaker=next((g["name"] for g in groups if g["id"] == identity), ""),
                confirmed=bool(identity), speaker_override=override, speaker_warning=warning).model_dump()
            for start, text, identity, override, warning in [
                (1, "Listen to the room.", A, False, ""),
                (3, "An unknown voice speaks.", "", False, "Unknown voice"),
                (5, "Keep the portraits still.", B, False, ""),
                (7, "[overlapping speech]", "", False, "Mixed speech"),
                (9, "[overlapping speech]", "", False, "Mixed speech"),
                (11, "A guest is speaking.", G, False, ""),
                (13, "Listen to the room.", "", True, "Corrected to Unknown")]]
    clip = Clip(start_us=0, end_us=16_000_000, title="Room tone", selected=True).model_dump()
    if job["clips"]:
        clip["id"] = job["clips"][0]["id"]
    job.update(source=source.name, source_hash=file_hash(source), duration_us=probe(source)["duration_us"],
               stage="Editable", cues=cues, speakers=groups, speaker_turns=turns, clips=[clip],
               visual=Visual(preset="studio_ring", featured=[A, B]).model_dump(),
               tool_signature=json.dumps(capabilities(), sort_keys=True), title="Room tone")
    job["revision"] += 1
    store.save_pipeline(job)
    return job


def verify_frames(directory, snap, output):
    width, height = ((1080, 1920) if snap["output_id"] != "episode" else (1920, 1080))
    geometry = layout(snap["scene"], width, height)
    accent = ImageColor.getrgb(snap["scene"]["settings"]["accent"])
    samples = [(0.5, []), (2, [0]), (4, []), (6, [1]), (8, []), (10, [0, 1]),
               (12, []), (14, []), (15.5, [])]
    centers = []
    for number, (time, active) in enumerate(samples):
        frame = directory / f"state-{number}.png"
        command(["ffmpeg", "-v", "error", "-ss", str(time), "-i", str(directory/"video.mp4"),
                 "-frames:v", "1", "-y", str(frame)])
        image = Image.open(frame).convert("RGB")
        if time == 2 and snap["scene"]["settings"]["waveform"]:
            wx, wy, ww, wh = geometry["wave"]
            colors = image.crop((wx, wy, wx+ww, wy+wh)).get_flattened_data()
            # A one-pixel waveform is chroma-averaged by the required YUV420 encoding.
            assert any(sum(abs(a-b) for a,b in zip(pixel,accent)) < 100 for pixel in colors), "Waveform lost accent color"
        current_centers = []
        for index, (x, y, size) in enumerate(geometry["boxes"]):
            center = image.getpixel((x+size//2, y+size//2))
            current_centers.append(center)
            point = (x+size//2, y)
            distance = min(sum(abs(a-b) for a, b in zip(image.getpixel((point[0]+dx, point[1]+dy)), accent))
                           for dx in range(-2, 3) for dy in range(-2, 3))
            assert (distance < 65) == (index in active), (output, time, index, distance, active)
        if not centers:
            centers = current_centers
        else:
            assert all(sum(abs(a-b) for a,b in zip(previous,current)) < 55
                       for previous,current in zip(centers,current_centers)), "Portrait brightness/position changed"
        frame.unlink()
    print(f"Verified encoded handoffs/Unknown/overlap/guest/override/pause: {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path(".rss2vid") / "visual-check")
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    store = Store(args.data)
    with store.connection() as db:
        if db.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running')").fetchone():
            raise RuntimeError("Finish fixture work before media verification")
    job = prepare(store)
    original = [(c["start_us"],c["end_us"],c["text"]) for c in job["cues"]]
    evidence = {"job_id": job["id"], "title": job["title"], "synthetic_fixture": True,
                "source_hash": job["source_hash"], "duration_us": job["duration_us"], "outputs": []}
    if not args.prepare_only:
        deliverables = store.root.parent / "visual-deliverables"
        deliverables.mkdir(exist_ok=True)
        for preset, (background, accent) in PALETTES.items():
            job = store.edit(job["id"], job["revision"], {"visual":
                Visual(preset=preset, background=background, accent=accent, featured=[A,B]).model_dump()})
            for output_id, label in [("episode", "landscape"), (job["clips"][0]["id"], "vertical")]:
                snap = snapshot(job, output_id, False)
                artifact = render(store, job, snap, lambda p,m: None)
                directory = store.verified_dir(artifact)
                verify_frames(directory, snap, f"{preset}/{label}")
                destination = deliverables / f"{preset}-{label}.mp4"
                shutil.copyfile(directory/"video.mp4", destination)
                shutil.copyfile(directory/"preview.png", deliverables/f"{preset}-{label}.png")
                evidence["outputs"].append({"preset":preset,"format":label,"artifact_id":artifact["id"],
                                            "file":str(destination),"sha256":file_hash(destination)})
        assert file_hash(store.job_dir(job["id"])/job["source"]) == evidence["source_hash"]
        assert [(c["start_us"],c["end_us"],c["text"]) for c in store.get(job["id"])["cues"]] == original
        evidence["encoded_transitions_verified"] = True
    (store.root/"visual-verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    print(json.dumps(evidence,indent=2))


if __name__ == "__main__":
    main()
