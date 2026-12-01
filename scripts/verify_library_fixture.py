"""Isolated synthetic library and real encoded video for browser acceptance."""
import argparse
import json
import shutil
from pathlib import Path

from rss2vid_local.api import create_app
from rss2vid_local.catalog import remember
from rss2vid_local.library import remember_feed
from rss2vid_local.media import render
from rss2vid_local.pipeline import snapshot
from rss2vid_local.profiles import add_person, assign_person, confirm_rights
from rss2vid_local.store import Store
from scripts.verify_visuals import prepare

FEED = "https://example.org/studio-verification/rss"


def seed(root):
    root = Path(root)
    if (root/"evidence.json").is_file():
        result = json.loads((root/"evidence.json").read_text())
        if result.get("synthetic") is not True or result.get("feed") != FEED:
            raise ValueError("Refusing a data directory without this synthetic fixture's evidence")
        if "vertical_artifact" not in result:
            store = Store(root)
            job = store.get(result["approved_job"])
            artifact = render(store,job,snapshot(job,job["clips"][0]["id"],False),lambda *args:None)
            result["vertical_artifact"] = artifact["id"]
            (root/"evidence.json").write_text(json.dumps(result,indent=2))
        return result
    if root.is_dir() and any(root.iterdir()):
        raise ValueError("Choose a new empty synthetic-fixture directory, never your Studio data directory")
    store = Store(root)
    source_store = Store(root/"synthetic-seed")
    template = prepare(source_store)
    titles = ["Hosts-only conversation / synthetic fixture","A new guest needs a match",
              "Prepared episode awaiting full review","A recording ready to prepare",
              "Interrupted preparation / synthetic fixture","Preparing in background / synthetic fixture"]
    episodes = [{"feed":FEED,"guid":f"studio-{index}","title":title,"show":"Studio verification fixture",
                 "date":f"Mon, {index+20} Nov 2026 10:00:00 GMT","description":"Self-created speech and geometric portraits. No personal recordings.",
                 "url":f"https://example.org/synthetic-{index}.wav",
                 "enclosures":[{"url":f"https://example.org/synthetic-{index}.wav","type":"audio/wav","length":"100"}]}
                for index,title in enumerate(titles,1)]
    feed = {"show":"Studio verification fixture","language":"en","artwork":"","episodes":episodes}
    remember(store,FEED,feed)
    remember_feed(store,FEED,feed)
    confirm_rights(store,FEED)
    jobs = []
    for index,episode in enumerate(episodes):
        job = store.create(episode,inherit_defaults=True)
        if index<3:
            directory = store.job_dir(job["id"])
            shutil.copyfile(source_store.job_dir(template["id"])/template["source"],directory/template["source"])
            shutil.copytree(source_store.job_dir(template["id"])/"assets",directory/"assets",dirs_exist_ok=True)
            job.update({key:template[key] for key in ("source","source_hash","duration_us","cues","clips",
                "speakers","speaker_turns","visual","tool_signature")})
            job.update(workflow={"phase":"ready","auto_preview":True},stage="Prepared locally")
            if index==1:
                job["speakers"] = [{**person,"name":"","confirmed":False,"portrait":"","portrait_confirmed":False,
                                    "person_id":""} for person in job["speakers"]]
            store.save_pipeline(job)
        jobs.append(store.get(job["id"]))
    for group in jobs[0]["speakers"]:
        portrait = (store.job_dir(jobs[0]["id"])/"assets"/group["portrait"]).read_bytes()
        person = add_person(store,FEED,group["name"],portrait,True)
        jobs[0] = assign_person(store,jobs[0]["id"],jobs[0]["revision"],group["id"],person["id"])
    artifacts = {}
    for job,index in ((jobs[0],0),(jobs[1],1)):
        snap = snapshot(store.get(job["id"]),"episode",index!=0)
        artifact = render(store,store.get(job["id"]),snap,lambda *args:None)
        artifacts[job["id"]] = artifact["id"]
        if index==0:
            store.decide(artifact["id"],"approved","Synthetic exact-file acceptance fixture")
    for index,status,message in ((4,"failed","Synthetic interrupted task; original and edits preserved"),
                                 (5,"running","Preparing a synthetic background fixture")):
        task = store.enqueue(jobs[index]["id"],"workflow",{})
        with store.connection() as db:
            db.execute("UPDATE tasks SET status=?,message=?,progress=.4 WHERE id=?",(status,message,task))
    result = {"synthetic":True,"feed":FEED,"jobs":[job["id"] for job in jobs],"artifacts":artifacts,
              "approved_job":jobs[0]["id"],"held_job":jobs[1]["id"]}
    job = store.get(jobs[0]["id"])
    result["vertical_artifact"] = render(store,job,snapshot(job,job["clips"][0]["id"],False),
                                       lambda *args:None)["id"]
    (root/"evidence.json").write_text(json.dumps(result,indent=2))
    return result


def seed_artwork_cases(root):
    import io
    from PIL import Image,ImageDraw
    from rss2vid_local.cover import save_cover
    from rss2vid_local.images import save_image
    from rss2vid_local.models import Brand
    from rss2vid_local.profiles import _read,_write,profile_dir
    root = Path(root)
    evidence = json.loads((root/"evidence.json").read_text())
    if evidence.get("synthetic") is not True or evidence.get("feed")!=FEED:
        raise ValueError("Artwork cases require the marked synthetic fixture")
    store = Store(root)
    for suffix,title,color,mode in (("","Studio verification fixture","#b12f4b","auto"),
            ("/custom","Z custom icon fixture","#214775","custom"),
            ("/disabled","Z disabled icon fixture","#475621","none"),
            ("/missing","Z missing icon fixture","#214775","auto")):
        feed = FEED+suffix
        if suffix:
            remember_feed(store,feed,{"show":title,"artwork":""})
            confirm_rights(store,feed)
        if suffix=="/missing":
            continue
        directory = profile_dir(store,feed)
        directory.mkdir(parents=True,exist_ok=True)
        image = Image.new("RGB",(256,256),color)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((94,38,162,165),radius=34,fill="#f3eadb")
        draw.arc((65,60,191,205),0,180,fill="#f3eadb",width=12)
        draw.line((128,200,128,228),fill="#f3eadb",width=12)
        output = io.BytesIO()
        image.save(output,format="PNG")
        save_cover(directory,output.getvalue())
        if mode!="auto":
            with store.connection() as db:
                profile = _read(db,feed)
                profile.update(icon_mode=mode)
                if mode=="custom":
                    profile["brand"] = Brand(logo=save_image(directory/"assets",output.getvalue())).model_dump()
                _write(db,profile)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--static",type=Path)
    parser.add_argument("--port",type=int,default=8777)
    parser.add_argument("--serve",action="store_true")
    parser.add_argument("--artwork-cases",action="store_true")
    args = parser.parse_args()
    if args.serve and not args.static:
        parser.error("--serve requires the matching --static UI build")
    evidence = seed(args.root)
    if args.artwork_cases:
        seed_artwork_cases(args.root)
    if args.serve:
        import uvicorn
        from starlette.routing import Mount
        from fastapi.staticfiles import StaticFiles
        app = create_app(args.root,port=args.port,start_worker=False)
        @app.get("/api/verification-fixture")
        def fixture_marker():
            return {"synthetic_fixture":"rss2vid-library-v1"}
        if args.static:
            app.router.routes[:] = [route for route in app.router.routes if not isinstance(route,Mount)]
            app.mount("/",StaticFiles(directory=args.static,html=True),name="synthetic-ui")
        uvicorn.run(app,host="127.0.0.1",port=args.port,log_level="warning")
    else:
        print(json.dumps(evidence,indent=2))


if __name__=="__main__":
    main()
