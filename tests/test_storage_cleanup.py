import json
import os
import time
from pathlib import Path

import pytest

from rss2vid_local import storage_cleanup as cleanup
from rss2vid_local.models import digest
from rss2vid_local.store import Conflict, Store


@pytest.fixture
def drafts(tmp_path, monkeypatch):
    store = Store(tmp_path / "studio")
    job = store.create({"feed":"https://example.org/feed","guid":"one","title":"Episode",
                        "url":"https://example.org/audio.mp3"})
    items = []
    for index in range(5):
        key = digest(index)
        directory = store.job_dir(job["id"]) / "outputs" / key
        directory.mkdir(parents=True)
        movie = directory / "video.mp4"
        movie.write_bytes(b"synthetic-video")
        for path in (movie, directory):
            os.utime(path, (time.time()-9*86400,)*2)
        artifact = {"id":f"{index+1:032x}","job_id":job["id"],"key":key,
                    "directory":str(directory.relative_to(store.job_dir(job["id"]))),
                    "snapshot":{"output_id":"episode","sample":False},"history":[],
                    "decision":"needs review","hashes":{},"stale":index!=1}
        with store.connection() as db:
            db.execute("INSERT INTO artifacts VALUES(?,?,?)",
                       (artifact["id"],job["id"],json.dumps(artifact)))
        items.insert(0, artifact)
    monkeypatch.setattr(store, "artifacts", lambda _:items)
    return store,job,items


def choose(review, kind="draft"):
    return [item["id"] for item in review["items"] if item["kind"] == kind]


def test_staleness_preparation_does_not_consume_the_filesystem_scan_budget(drafts,monkeypatch):
    store,_,items=drafts
    experiment=store.root/"known-experiment"
    experiment.mkdir()
    (experiment/"result.json").write_text("{}")
    cleanup.register_experiments(store,["known-experiment"])
    clock=[100.]
    monkeypatch.setattr(cleanup.time,"monotonic",lambda:clock[0])
    def expensive_staleness(_):
        clock[0]+=7
        return items
    monkeypatch.setattr(store,"artifacts",expensive_staleness)
    review=cleanup.preview(store)
    assert len(choose(review))==2
    assert len(choose(review,"experiment"))==1


def test_retained_versions_need_no_expensive_current_render_plan(drafts,monkeypatch):
    store,job,items=drafts
    with store.connection() as db:
        db.execute("DELETE FROM artifacts WHERE id NOT IN (?,?)",(items[0]["id"],items[1]["id"]))
    def forbidden(_):
        pytest.fail("The newest two versions are protected without constructing current render plans")
    monkeypatch.setattr(store,"artifacts",forbidden)
    assert not choose(cleanup.preview(store))


def test_preview_is_read_only_and_preserves_current_newest_and_any_review(drafts):
    store,job,items = drafts
    items[-1]["history"] = [{"decision":"approved"}]
    with store.connection() as db:
        db.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(items[-1]),items[-1]["id"]))
    review = cleanup.preview(store)
    assert len(choose(review)) == 1
    assert review["items"][0]["artifact_id"] == items[2]["id"]
    assert all((store.job_dir(job["id"])/item["directory"]).is_dir() for item in items)
    assert not (store.root.parent/"studio-archive").exists()


def test_cleanup_requires_confirmed_selection_and_is_idempotent(drafts):
    store,job,items = drafts
    review = cleanup.preview(store)
    selected = choose(review)
    assert len(selected) == 2
    with pytest.raises(ValueError,match="confirm"):
        cleanup.apply(store, review["id"], selected, False)
    with pytest.raises(ValueError,match="select"):
        cleanup.apply(store, review["id"], [], True)
    result = cleanup.apply(store, review["id"], selected, True)
    assert result["state"] == "complete" and result["freed_bytes"] == 2*len(b"synthetic-video")
    assert cleanup.apply(store,review["id"],selected,True) == result
    assert (store.job_dir(job["id"])/items[1]["directory"]).exists()
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 3


@pytest.mark.parametrize("change", ["active","review","current","file","expiry"])
def test_changed_reviews_never_delete_anything(drafts, change):
    store,job,items = drafts
    review = cleanup.preview(store)
    selected = choose(review)
    target = store.job_dir(job["id"])/items[2]["directory"]/"video.mp4"
    if change == "active":
        store.enqueue(job["id"],"render",{})
    elif change == "review":
        items[2]["history"] = [{"decision":"rejected"}]
    elif change == "current":
        items[2]["stale"] = False
    elif change == "file":
        target.write_bytes(b"new content")
    else:
        with store.connection() as db:
            db.execute("UPDATE cleanup_reviews SET created=0 WHERE id=?", (review["id"],))
    with pytest.raises(Conflict):
        cleanup.apply(store,review["id"],selected,True)
    assert target.exists()
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 5


def test_old_intermediate_is_not_original_or_checkpoint(drafts):
    store,job,_ = drafts
    directory = store.job_dir(job["id"])
    for name in ("asr.wav","asr-checkpoint.json","context-asr-"+"a"*32+".json"):
        path = directory/name
        path.write_bytes(b"original-or-derived")
        os.utime(path,(time.time()-9*86400,)*2)
    review = cleanup.preview(store)
    assert len(choose(review,"intermediate")) == 1
    with store.connection() as db:
        raw=json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
        raw["source"]="asr.wav"
        from rss2vid_local.job_history import save_job
        save_job(db,raw)
    assert not choose(cleanup.preview(store),"intermediate")


def test_any_transfer_reference_protects_a_draft(drafts):
    store,_,items = drafts
    with store.connection() as db:
        db.execute("CREATE TABLE youtube_transfers(artifact_id TEXT,status TEXT)")
        db.execute("INSERT INTO youtube_transfers VALUES(?, 'failed')", (items[2]["id"],))
    assert len(choose(cleanup.preview(store))) == 1


def test_shared_directory_is_kept_even_when_one_artifact_alias_is_unreviewed(drafts):
    store,_,items=drafts
    items[0]["directory"]=items[2]["directory"]
    items[0]["history"]=[{"decision":"approved"}]
    with store.connection() as db:
        db.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(items[0]),items[0]["id"]))
    review=cleanup.preview(store)
    assert all(item.get("artifact_id")!=items[2]["id"] for item in review["items"])


def test_hardlinked_or_substituted_entries_are_never_removed(drafts, tmp_path):
    store,job,items = drafts
    target=store.job_dir(job["id"])/items[2]["directory"]/"video.mp4"
    external=tmp_path/"original.mp4"
    os.link(target,external)
    review=cleanup.preview(store)
    assert all(item.get("artifact_id")!=items[2]["id"] for item in review["items"])
    assert external.read_bytes()==b"synthetic-video"


def test_only_registered_experiments_are_archived_not_deleted(drafts):
    store,_,_=drafts
    experiment=store.root/"owned-experiment"
    experiment.mkdir()
    (experiment/"evidence.bin").write_bytes(b"preserve evidence")
    (store.root/"unknown-folder").mkdir()
    cleanup.register_experiments(store,["owned-experiment"])
    review=cleanup.preview(store)
    selected=choose(review,"experiment")
    assert len(selected)==1
    result=cleanup.apply(store,review["id"],selected,True)
    assert result["freed_bytes"]==0 and result["state"]=="complete"
    assert not experiment.exists() and (store.root/"unknown-folder").exists()
    archived=Path(result["archived"][0])
    assert not archived.is_relative_to(store.root)
    assert (archived/"evidence.bin").read_bytes()==b"preserve evidence"


def test_failed_move_restores_every_path_and_artifact(drafts, monkeypatch):
    store,job,items=drafts
    review=cleanup.preview(store)
    original=Path.rename
    moved=[]
    def fail_second(path,target):
        if path.is_relative_to(store.root):
            moved.append(path)
            if len(moved)==2:
                raise OSError("Synthetic locked file")
        return original(path,target)
    monkeypatch.setattr(Path,"rename",fail_second)
    with pytest.raises(OSError,match="locked"):
        cleanup.apply(store,review["id"],choose(review),True)
    assert all((store.job_dir(job["id"])/a["directory"]).exists() for a in items)
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0]==5


def test_failed_purge_is_visible_and_retry_deletes_only_remaining_known_files(drafts, monkeypatch):
    store,job,items=drafts
    review=cleanup.preview(store)
    original=Path.unlink
    def locked(path,*args,**kwargs):
        if path.name=="video.mp4":
            raise PermissionError("Synthetic purge lock")
        return original(path,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path,"unlink",locked)
        result=cleanup.apply(store,review["id"],choose(review),True)
    assert result["state"]=="pending_purge" and result["freed_bytes"]==0
    assert "lock" in result["message"]
    assert cleanup.preview(store)["pending"][0]["id"]==review["id"]
    result=cleanup.apply(store,review["id"],choose(review),True)
    assert result["state"]=="complete" and result["freed_bytes"]>0


class PowerLoss(BaseException):
    pass


@pytest.mark.parametrize("after_commit", [False, True])
def test_process_loss_can_be_explicitly_recovered_without_losing_derivatives(drafts, monkeypatch, after_commit):
    store,job,items=drafts
    review=cleanup.preview(store)
    selected=choose(review)
    original=Path.rename
    moves=[]
    def interrupted(path,target):
        if path.is_relative_to(store.root):
            moves.append(path)
            if len(moves)==2:
                raise PowerLoss()
        return original(path,target)
    with monkeypatch.context() as patch:
        if after_commit:
            patch.setattr(cleanup,"_purge",lambda *_: (_ for _ in ()).throw(PowerLoss()))
        else:
            patch.setattr(Path,"rename",interrupted)
        with pytest.raises(PowerLoss):
            cleanup.apply(store,review["id"],selected,True)
    pending=cleanup.preview(store)["pending"]
    assert pending[0]["id"]==review["id"]
    assert pending[0]["state"]==("pending_purge" if after_commit else "interrupted")
    result=cleanup.apply(store,review["id"],selected,True)
    assert result["state"]=="complete"
    assert result["freed_bytes"]==2*len(b"synthetic-video")
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0]==3


def test_same_cleanup_cannot_execute_concurrently(drafts):
    from rss2vid_local.worker import _try_lock
    store,_,_=drafts
    review=cleanup.preview(store)
    with (store.root/f"cleanup-{review['id']}.lock").open("a+b") as lock:
        assert _try_lock(lock)
        with pytest.raises(Conflict,match="already running"):
            cleanup.apply(store,review["id"],choose(review),True)


def test_substituted_junction_is_never_followed(drafts, tmp_path):
    store,job,items=drafts
    review=cleanup.preview(store)
    directory=store.job_dir(job["id"])/items[2]["directory"]
    preserved=directory.with_name("preserved")
    external=tmp_path/"original-footage"
    external.mkdir()
    (external/"video.mp4").write_bytes(b"never remove original footage")
    directory.rename(preserved)
    try:
        if os.name=="nt":
            import _winapi
            _winapi.CreateJunction(str(external),str(directory))
        else:
            directory.symlink_to(external,target_is_directory=True)
        with pytest.raises(Conflict):
            cleanup.apply(store,review["id"],choose(review),True)
        assert (external/"video.mp4").read_bytes()==b"never remove original footage"
    finally:
        if os.name=="nt":
            os.rmdir(directory)
        else:
            directory.unlink()
        preserved.rename(directory)


def test_original_source_inside_old_output_protects_the_entire_folder(drafts):
    store,job,items=drafts
    with store.connection() as db:
        raw=json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
        raw["source"]=str(Path(items[2]["directory"])/"video.mp4")
        from rss2vid_local.job_history import save_job
        save_job(db,raw)
    review=cleanup.preview(store)
    assert all(item.get("artifact_id")!=items[2]["id"] for item in review["items"])


def test_unexpected_quarantine_file_prevents_purging(drafts, monkeypatch):
    store,_,_=drafts
    review=cleanup.preview(store)
    with monkeypatch.context() as patch:
        patch.setattr(cleanup,"_purge",lambda *_: (_ for _ in ()).throw(PowerLoss()))
        with pytest.raises(PowerLoss):
            cleanup.apply(store,review["id"],choose(review),True)
    with store.connection() as db:
        record=json.loads(db.execute("SELECT result FROM cleanup_reviews WHERE id=?", (review["id"],)).fetchone()[0])
    folder=Path(record["removed"][0]["destination"])
    unexpected=folder/"unexpected.bin"
    unexpected.write_bytes(b"preserve unexpected content")
    result=cleanup.apply(store,review["id"],choose(review),True)
    assert result["state"]=="pending_purge" and result["freed_bytes"]==0
    assert unexpected.read_bytes()==b"preserve unexpected content"


def test_http_requires_strict_consent_and_no_cleanup_runs_during_startup(drafts, monkeypatch):
    from fastapi.testclient import TestClient
    from rss2vid_local import api
    store,_,_=drafts
    monkeypatch.setattr(api,"Store",lambda _:store)
    origin="http://127.0.0.1:8765"
    with TestClient(api.create_app(store.root,start_worker=False),base_url=origin,
                    headers={"Origin":origin}) as client:
        with store.connection() as db:
            assert db.execute("SELECT name FROM sqlite_master WHERE name='cleanup_reviews'").fetchone() is None
        review=client.get("/api/cleanup").json()
        selected=choose(review)
        assert client.post(f"/api/cleanup/{review['id']}",
                           json={"selected":selected,"confirmed":1}).status_code==422
        assert client.post(f"/api/cleanup/{review['id']}",
                           json={"selected":selected,"confirmed":False}).status_code==400
        assert client.post(f"/api/cleanup/{review['id']}",
                           json={"selected":["not-a-candidate"],"confirmed":True}).status_code==422
