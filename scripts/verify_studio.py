"""Controlled local fixtures for Studio UX and encoded layout acceptance."""
import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageColor

from scripts.verify_visuals import prepare, A, B, G, PALETTES
from rss2vid_local.media import command, probe, render
from rss2vid_local.models import Speaker, Cue, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout, title_layout

ROOT = Path(".rss2vid") / "studio-check"
TITLE = "Community conversations examine practical municipal choices and the everyday tradeoffs behind decisions affecting us all"


def prepare_ui():
    store = Store(ROOT / "ui")
    with store.connection() as db:
        if db.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running')").fetchone():
            raise RuntimeError("Finish isolated fixture tasks before preparing Studio acceptance")
    job = prepare(store)
    directory = store.job_dir(job["id"])
    command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
             "-t", "20", "-y", "intro.wav"], cwd=directory)
    for name, duration in [("ari", 62), ("bo", 62), ("guest", 62), ("unknown", 60.001)]:
        command(["ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", f"{name}.wav",
                 "-t", str(duration), "-y", f"{name}-long.wav"], cwd=directory)
    (directory / "long.ffconcat").write_text("ffconcat version 1.0\n" +
        "\n".join(f"file '{name}'" for name in [
            "intro.wav", "ari-long.wav", "bo-long.wav", "guest-long.wav",
            "unknown-long.wav", "unknown-long.wav"]), encoding="utf-8")
    command(["ffmpeg", "-v", "error", "-f", "concat", "-safe", "1", "-i", "long.ffconcat",
             "-y", "studio-fixture.wav"], cwd=directory)
    job.update(source="studio-fixture.wav", source_hash=file_hash(directory/"studio-fixture.wav"),
               duration_us=probe(directory/"studio-fixture.wav")["duration_us"], title="Studio acceptance fixture")
    d, e = "d"*32, "e"*32
    job["speakers"] += [Speaker(id=d, label="Speaker 4").model_dump(),
                       Speaker(id=e, label="Speaker 5", not_main=True).model_dump()]
    intervals = [(20_000_000,82_000_000,A), (82_000_000,144_000_000,B),
                 (144_000_000,206_000_000,G), (206_000_000,266_000_000,d),
                 (266_000_000,326_000_001,e)]
    job["speaker_turns"] = [{"id":f"{i+1:032x}", "start_us":start, "end_us":end,
                            "speaker_id":identity, "confirmed":True}
                           for i,(start,end,identity) in enumerate(intervals)]
    job["speaker_turns"].append({"id":"f"*32,"start_us":40_000_000,"end_us":70_000_000,
                                "speaker_id":A,"confirmed":True})
    job["speaker_turns"].sort(key=lambda turn:(turn["start_us"],turn["end_us"],turn["id"]))
    job["cues"] = [Cue(start_us=start,end_us=end,text="Controlled synthetic speech fixture.",
                       speaker_id=identity).model_dump() for start,end,identity in intervals]
    job["clips"][0].update(start_us=144_000_000,end_us=159_000_000,title=TITLE)
    job["revision"] += 1
    store.save_pipeline(job)
    evidence = {"synthetic_fixture":True,"job_id":job["id"],"title":job["title"],
                "ids":[A,B,G,d,e],"duration_us":job["duration_us"]}
    (store.root/"studio-verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    return evidence


def main():
    ROOT.mkdir(parents=True,exist_ok=True)
    ui_evidence = ROOT/"ui"/"studio-verification.json"
    evidence = {"ui":json.loads(ui_evidence.read_text(encoding="utf-8")) if ui_evidence.is_file()
                else prepare_ui(),"encoded":[]}
    store = Store(ROOT/"media")
    value = prepare(store)
    frozen = Path(".rss2vid")/"ux-live-code"
    if frozen.is_dir():
        compatibility = (ROOT/"compat-input.json").resolve()
        old_value = copy.deepcopy(value)
        old_value["visual"]["preset"] = "classic"
        for group in old_value["speakers"]:
            group.pop("not_main",None)
        compatibility.write_text(json.dumps(old_value),encoding="utf-8")
        previous = subprocess.run([sys.executable,"-c",
            "import json,sys;from rss2vid_local.pipeline import snapshot;"
            "j=json.load(open(sys.argv[1]));print(json.dumps(snapshot(j,j['clips'][0]['id'],False)))",
            str(compatibility)],cwd=frozen,check=True,capture_output=True,text=True)
        assert snapshot(old_value,old_value["clips"][0]["id"],False) == json.loads(previous.stdout), "Classic clip snapshot changed"
        compatibility.unlink()
        evidence["unchanged_classic_clip_snapshot"] = True
    destination = ROOT/"deliverables"
    destination.mkdir(exist_ok=True)
    original_groups = copy.deepcopy(value["speakers"])
    for preset,(background,accent) in PALETTES.items():
        for count in (1,2,3):
            groups = copy.deepcopy(original_groups)
            for index,group in enumerate(groups):
                group["portrait_confirmed"] = index < count
            value = store.edit(value["id"],value["revision"],{
                "speakers":groups,
                "title":TITLE,"clips":[{**value["clips"][0],"title":TITLE}],
                "visual":{**value["visual"],"preset":preset,"background":background,
                          "accent":accent,"featured":[A,B,G][:count]}})
            for output,format_name in [("episode","landscape"),(value["clips"][0]["id"],"vertical")]:
                sample = count != 3 and not (count == 2 and format_name == "vertical")
                snap = snapshot(value,output,sample,11_000_000 if sample else None,2_000_000)
                artifact = render(store,value,snap,lambda p,m:None)
                folder = store.verified_dir(artifact)
                dimensions = ((540,960) if sample else (1080,1920)) if format_name=="vertical" else (
                    (960,540) if sample else (1920,1080))
                geo = layout(snap["scene"],*dimensions)
                font,words = title_layout(snap,geo)
                assert " ".join(words).casefold().split() == TITLE.casefold().split()
                frame = folder/"third-active.png"
                command(["ffmpeg","-v","error","-ss","1" if sample else "12","-i",str(folder/"video.mp4"),
                         "-frames:v","1","-y",str(frame)])
                image = Image.open(frame).convert("RGB")
                assert image.size == dimensions
                if count == 3:
                    x,y,size = geo["boxes"][2]
                    rgb = ImageColor.getrgb(accent)
                    distance = min(sum(abs(a-b) for a,b in zip(image.getpixel(
                        (x+size//2+dx,y+dy)),rgb)) for dx in range(-2,3) for dy in range(-2,3))
                    assert distance<65,(preset,format_name,distance)
                    name=f"{preset}-{format_name}"
                    shutil.copyfile(folder/"video.mp4",destination/f"{name}.mp4")
                    shutil.copyfile(frame,destination/f"{name}.png")
                frame.unlink()
                evidence["encoded"].append({"preset":preset,"count":count,"format":format_name,
                    "sample":sample,"dimensions":dimensions,"title_font":font.size,"all_title_words":True,
                    "third_active":count==3,"artifact_id":artifact["id"]})
                print(f"Verified {preset}/{format_name}/{count} people, {'sample' if sample else 'final'}",flush=True)
    (ROOT/"studio-media-verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    print("Studio fixtures and encoded layouts verified",flush=True)


if __name__ == "__main__":
    main()
