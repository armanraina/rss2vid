"""Optional, human-selected guest photo candidates; never identity recognition."""
import json
import re
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

from .intake import stream_download, validate_url
from .models import digest
from .photo_credits import PhotoCredit
from .profiles import add_person, assign_person
from .store import Conflict

_DAY = 86400
_IMAGE_HOSTS = {"upload.wikimedia.org","thumb.wikimedia.org"}
_LICENSES = {
    **{f"/licenses/{kind}/{version}/":f"CC {kind.upper()} {version}"
       for kind in ("by","by-sa") for version in ("1.0","2.0","2.5","3.0","4.0")},
    "/publicdomain/zero/1.0/":"CC0 1.0",
    "/publicdomain/mark/1.0/":"Public domain",
}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(value):
    if not isinstance(value,str):
        raise ValueError("Wikimedia returned invalid photo attribution")
    parser = _Text()
    parser.feed(str(value))
    return " ".join(" ".join(parser.parts).replace("<","").replace(">","").split())


def _image_url(value):
    if not isinstance(value,str):
        return ""
    try:
        parsed = validate_url(value)
        if parsed.hostname not in _IMAGE_HOSTS:
            return ""
        return urlunsplit((parsed.scheme,parsed.netloc,parsed.path,"",""))
    except ValueError:
        return ""


def commons_candidates(payload):
    result, seen = [], set()
    query = payload.get("query", {}) if isinstance(payload,dict) else None
    if not isinstance(query,dict) or not isinstance(query.get("pages",[]),list):
        raise ValueError("Wikimedia returned invalid photo search data")
    for page in query.get("pages", []):
        if not isinstance(page,dict):
            raise ValueError("Wikimedia returned invalid photo search data")
        infos = page.get("imageinfo", [])
        if not isinstance(infos,list):
            raise ValueError("Wikimedia returned invalid photo search data")
        if not infos or not isinstance(infos[0],dict):
            continue
        info = infos[0]
        if info.get("mime") not in ("image/jpeg","image/png"):
            continue
        image = _image_url(info.get("thumburl", info.get("url","")))
        original = _image_url(info.get("url",""))
        source = info.get("descriptionurl","")
        if not isinstance(source,str):
            continue
        parsed = urlsplit(source)
        if (not image or not original or parsed.scheme != "https"
                or parsed.netloc != "commons.wikimedia.org" or not parsed.path.startswith("/wiki/File:")):
            continue
        metadata = info.get("extmetadata", {})
        if not isinstance(metadata,dict) or any(
                not isinstance(metadata.get(key,{}),dict) for key in ("Artist","LicenseUrl")):
            raise ValueError("Wikimedia returned invalid photo attribution")
        author = _plain(metadata.get("Artist", {}).get("value",""))
        license_url = metadata.get("LicenseUrl", {}).get("value","")
        if not isinstance(license_url,str):
            raise ValueError("Wikimedia returned invalid photo attribution")
        link = urlsplit(license_url)
        path = link.path.rstrip("/") + "/"
        license_name = _LICENSES.get(path) if link.hostname == "creativecommons.org" else None
        if not license_name or (not author and path.startswith("/licenses/")):
            continue
        title = _plain(page.get("title","")).removeprefix("File:")
        if len(author) > 300 or len(title) > 300 or source in seen:
            continue
        if isinstance(page.get("pageid"),int) and page["pageid"] > 0:
            source = f"https://commons.wikimedia.org/?curid={page['pageid']}"
        credit = PhotoCredit(title=title,author=author,license=license_name,source_url=source,
                             license_url=f"https://creativecommons.org{path}").model_dump()
        result.append({"kind":"commons","image_url":image,"thumbnail":image,**credit})
        seen.add(info["descriptionurl"])
        if len(result) == 3:
            break
    return result


def _download(root, url, limit, deadline):
    with tempfile.TemporaryDirectory(dir=root,prefix="photo-") as directory:
        target = Path(directory)/"download"
        stream_download(url,target,limit,deadline)
        return target.read_bytes()


def commons_lookup(root, name):
    name = " ".join(re.sub(r'["\\]'," ",name).split())
    query = urlencode({"action":"query","generator":"search","gsrsearch":f'"{name}" filetype:bitmap',
                       "gsrnamespace":6,"gsrlimit":6,"prop":"imageinfo","iiprop":"url|extmetadata|mime",
                       "iiurlwidth":640,"format":"json","formatversion":2})
    data = json.loads(_download(root,f"https://commons.wikimedia.org/w/api.php?{query}",1_048_576,20))
    if "error" in data:
        raise ValueError("Wikimedia photo search is unavailable; use a different photo source or retry.")
    return data


def download_image(root, url):
    return _download(root,url,10*1024*1024,30)


def _context(job, name, speaker_id):
    camera = job.get("camera", {})
    return digest({"job_id":job["id"],"name":name.strip().casefold(),"speaker_id":speaker_id,
                   "source_hash":job.get("source_hash",""),"artwork":job["episode"].get("item_artwork",""),
                   "recording":camera.get("recording"),"alignment":camera.get("alignment"),
                   "camera_state":camera.get("state")})


def _check_group(job, speaker_id):
    group = next((g for g in job.get("speakers",[]) if g["id"] == speaker_id),None)
    if not group:
        raise ValueError("Choose a current voice before selecting a photo")
    return group


def suggest(store, job_id, name, speaker_id, *, refresh=False):
    job = store.get(job_id,history=False)
    group = _check_group(job,speaker_id)
    name = name.strip()
    if not name or name.casefold() == "unknown":
        raise ValueError("Enter the guest's name before finding photos")
    key = _context(job,name,speaker_id)
    with store.connection() as db:
        row = db.execute("SELECT created,data FROM photo_queries WHERE key=?", (key,)).fetchone()
    if not refresh and row and row["created"] > time.time()-_DAY:
        return json.loads(row["data"])
    message = ""
    try:
        items = commons_candidates(commons_lookup(store.root,name))
    except (ValueError,OSError) as error:
        import logging
        logging.getLogger(__name__).warning("Optional photo lookup unavailable for job %s: %s",job_id,error)
        items = []
        message = f"Photo search unavailable: {error}. You can still upload a photo."
    artwork = job["episode"].get("item_artwork","")
    if artwork and artwork != job["episode"].get("artwork"):
        try:
            validate_url(artwork)
        except ValueError as error:
            message = (message+" " if message else "")+f"Episode artwork unavailable: {error}."
        else:
            items.append({"kind":"artwork","title":"Episode artwork","author":"","license":"User-confirmed rights",
                          "license_url":"","source_url":artwork,"image_url":artwork})
    camera = job.get("camera", {})
    if camera.get("state") == "ready" and camera.get("recording"):
        info = camera["recording"]
        start, end = info["video_start_us"],info["video_end_us"]
        at = (start+end)//2
        sync = camera.get("alignment")
        spans = [s for s in job.get("speaker_turns",[]) if s["speaker_id"] == group["id"]]
        if sync and spans:
            longest = max(spans,key=lambda s:s["end_us"]-s["start_us"])
            rss = (longest["start_us"]+longest["end_us"])//2
            at = rss+sync["offset_us"]+(rss*sync.get("rate_ppm",0)+500_000)//1_000_000
            at = max(start,min(end-1,at))
        items.append({"kind":"camera","title":"Camera frame","author":"","license":"User-confirmed rights",
                      "license_url":"","source_url":"","recording_id":info["id"],"at_us":at})
    for item in items:
        item["id"] = digest({"context":key,"item":item})
        if item["kind"] != "commons":
            query = urlencode({"name":name,"speaker_id":speaker_id})
            item["thumbnail"] = f"/api/jobs/{job_id}/photos/{item['id']}/preview?{query}"
    value = {"items":items,"message":message}
    with store.connection() as db:
        db.execute("INSERT INTO photo_queries VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                   "created=excluded.created,data=excluded.data",(key,job_id,time.time(),json.dumps(value)))
        db.execute("DELETE FROM photo_queries WHERE created<?",(time.time()-7*_DAY,))
    return value


def _candidate(store, job_id, name, speaker_id, candidate_id):
    key = _context(store.get(job_id,history=False),name,speaker_id)
    with store.connection() as db:
        row = db.execute("SELECT data FROM photo_queries WHERE key=? AND job_id=?", (key,job_id)).fetchone()
    item = next((i for i in json.loads(row["data"])["items"] if i["id"] == candidate_id),None) if row else None
    if not item:
        raise ValueError("Photo choices changed; find photos for this guest again")
    return item


def camera_frame(store, job_id, item):
    from .camera import resolve_file
    from .media import camera_fit, command
    path, info = resolve_file(store,job_id,item["recording_id"])
    if not info["video_start_us"] <= item["at_us"] < info["video_end_us"]:
        raise ValueError("Choose a frame inside the selected recording")
    with tempfile.TemporaryDirectory(dir=store.root,prefix="photo-frame-") as directory:
        target = Path(directory)/"frame.png"
        command(["ffmpeg","-nostdin","-v","error","-protocol_whitelist","file","-format_whitelist","mov",
                 "-ss",str(item["at_us"]/1e6),"-threads","2","-i",str(path),"-map","0:v:0",
                 "-frames:v","1","-vf",camera_fit(640,360),"-threads","2",str(target)],
                timeout=20,guard_path=Path(directory))
        resolve_file(store,job_id,item["recording_id"])
        return target.read_bytes()


def preview(store, job_id, name, speaker_id, candidate_id):
    item = _candidate(store,job_id,name,speaker_id,candidate_id)
    if item["kind"] == "camera":
        return camera_frame(store,job_id,item)
    if item["kind"] == "artwork":
        from .images import save_image
        with tempfile.TemporaryDirectory(dir=store.root,prefix="photo-preview-") as directory:
            root = Path(directory)
            name = save_image(root,download_image(store.root,item["image_url"]))
            return (root/name).read_bytes()
    raise ValueError("Choose an episode-artwork or camera-frame photo")


def select(store, job_id, payload):
    job = store.get(job_id,history=False)
    if job["revision"] != payload.revision:
        raise Conflict("Episode changed; reload before choosing this photo")
    _check_group(job,payload.speaker_id)
    if not payload.rights_confirmed:
        raise ValueError("Confirm this is the guest and you may use this photo")
    item = _candidate(store,job_id,payload.name,payload.speaker_id,payload.candidate_id)
    data = (camera_frame(store,job_id,item) if item["kind"] == "camera"
            else download_image(store.root,item["image_url"]))
    credit = PhotoCredit(**{key:item[key] for key in PhotoCredit.model_fields}).model_dump()
    person = add_person(store,job["episode"]["feed"],payload.name.strip(),data,True,photo_credit=credit)
    return assign_person(store,job_id,payload.revision,payload.speaker_id,person["id"])
