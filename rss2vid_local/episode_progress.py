"""One concise episode presentation, with measured rather than invented estimates."""
import json
import time


STAGES = {"models":"Preparing speech models","download":"Downloading audio","transcribe":"Transcribing",
          "diarize":"Grouping voices","preview":"Rendering preview","final":"Rendering full video",
          "render":"Rendering video","workflow":"Preparing episode","batch_render":"Preparing episode",
          "voice-reference":"Saving host voices","voice-match":"Matching voices",
          "transcript-refresh":"Refreshing transcript","camera-align":"Aligning camera",
          "camera-positions":"Placing camera names",
          "youtube-upload":"Uploading privately","batch_private":"Uploading privately"}


def task_phase(task, phase=""):
    return phase if phase and task["kind"] in ("workflow","batch_render") else task["kind"]


def record(db, task, progress, *, claimed=False):
    row = db.execute("SELECT json_extract(data,'$.workflow_phase') FROM episode_status WHERE job_id=?",
                     (task["job_id"],)).fetchone()
    phase = task_phase(task, row[0] if row else "")
    now = time.time()
    old = db.execute("SELECT * FROM task_progress WHERE task_id=?", (task["id"],)).fetchone()
    reset = not old or claimed or old["phase"] != phase or progress < old["last_progress"]
    db.execute("INSERT INTO task_progress VALUES(?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET "
               "phase=excluded.phase,started=excluded.started,initial_progress=excluded.initial_progress,"
               "last_progress=excluded.last_progress,updated=excluded.updated",
               (task["id"],phase,now if reset else old["started"],
                progress if reset else old["initial_progress"],progress,now))


def context(db):
    jobs = {row["job_id"]:json.loads(row["data"]) for row in db.execute("SELECT job_id,data FROM episode_status")}
    tasks = db.execute("SELECT id,job_id,kind,status,progress,message,created,task_lane(kind,input) AS lane FROM tasks "
                       "WHERE status IN ('queued','running') ORDER BY created,rowid").fetchall()
    timings = {row["task_id"]:dict(row) for row in db.execute(
        "SELECT p.* FROM task_progress p JOIN tasks t ON t.id=p.task_id WHERE t.status IN ('queued','running')")}
    active, positions = {}, {}
    position = {}
    for row in tasks:
        task = dict(row)
        if task["status"] == "queued":
            name = task["lane"]
            position[name] = position.get(name,0)+1
            positions[task["id"]] = position[name]
        if task["job_id"] not in active or task["status"] == "running":
            active[task["job_id"]] = task
    return jobs, active, timings, positions


def present(row, task=None, *, phase="", timing=None, queue_position=None, now=None):
    state = {"progress_percent":None,"eta_seconds":None,"queue_position":None}
    if task:
        queued = task["status"] == "queued"
        phase = task_phase(task, phase)
        stage = "Queued" if queued else STAGES.get(phase, STAGES.get(task["kind"],"Preparing episode"))
        progress = max(0, min(1, task["progress"] or 0))
        estimate = None
        if not queued and timing and timing["phase"] == phase:
            elapsed = (time.time() if now is None else now) - timing["started"]
            advanced = progress - timing["initial_progress"]
            if elapsed >= 2 and advanced >= .02:
                estimate = max(0, round(elapsed * (1-progress) / advanced))
        return {**state,"category":"working","stage":stage,"progress_percent":None if queued else round(progress*100),
                "eta_seconds":estimate,"queue_position":queue_position if queued else None,
                "next_action":"Open progress","message":task["message"] or stage}
    status = row["status"]
    values = {
        "new":("needs_you","Not prepared","Prepare","Select this episode to prepare it locally."),
        "held":("needs_you","Needs your input","Match voices","Review the remaining voices."),
        "failed":("needs_you","Needs attention","Review episode issue","Open the episode to resolve the issue."),
        "review":("review","Draft ready","Review draft","Review voices and captions, then prepare the full video."),
        "ready":("needs_you","Approved","Open approved video","Upload the approved video privately or export it."),
        "uploaded":("done","Uploaded privately","View episode","Private upload accepted."),
        "preparing":("working","Queued","Open progress","Waiting for local preparation."),
        "uploading":("working","Queued for private upload","View transfer","Waiting for the local transfer worker."),
    }
    category, stage, action, message = values[status]
    if status == "review":
        if row.get("artifact_id"):
            stage, action, message = "Full video saved","Open review","Review the saved full video against your current edits."
        elif row.get("has_transcript") is False:
            category, stage, action, message = "needs_you","Audio saved","Continue preparation","Continue transcription from the saved audio."
    if row.get("continue_preparation"):
        category, stage, action = "needs_you","Preparation paused","Continue preparation"
    if status == "failed":
        action = {"source":"Repair episode audio","transfer":"Review transfer issue",
                  "preparation":"Review preparation error"}.get(row.get("failure_kind"),action)
    message = ("Check the saved video and captions." if status == "review" and row.get("artifact_id")
               else row.get("message") or message)
    return {**state,"category":category,"stage":stage,"next_action":action,"message":message}


def apply(rows, db):
    jobs, active, timings, positions = context(db)
    now = time.time()
    for row in rows:
        compact = jobs.get(row["job_id"],{})
        task = active.get(row["job_id"])
        row["state"] = present({**row,"has_transcript":compact.get("has_transcript",False)},task,
                              phase=compact.get("workflow_phase",""),now=now,
                              timing=timings.get(task["id"]) if task else None,
                              queue_position=positions.get(task["id"]) if task else None)
