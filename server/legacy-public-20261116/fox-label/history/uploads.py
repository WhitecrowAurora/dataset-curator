"""复用分块通道接收历史检查产物，中心校验后再补登记。"""
import json
from pathlib import Path

from delivery.storage import save_local
from delivery.cache import upload_owner


def local_file(store, row):
    from delivery.uploads import local_file as received_file
    return received_file(store.delivery, row)


def publish(service, lease, device, body, publication):
    filename = str(body.get("name") or "")
    if filename not in ("artifacts-history.jsonl", "proof.json"):
        raise ValueError("历史检查只接收规范化产物及 proof.json")
    rel = f"history/{device['device_id']}/{lease['lease_id']}/{filename}"
    with service.publish_lock:
        replay = service.replay(rel, body, publication)
        if replay:
            service.cache.finish(upload_owner(lease, device), rel, body, replay, staged=False)
            return replay
        done = service.blobs.commit(rel, body.get("chunks") or [], total_bytes=int(body.get("bytes") or 0))
        source = service.blobs.files / rel
        if filename == "proof.json":
            proof = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(proof, dict) or not isinstance(proof.get("expected_ids"), list):
                raise ValueError("历史检查报告缺少图片清单")
        else:
            from verification.history import read_rows
            if not sum(1 for _ in read_rows([source])):
                raise ValueError("历史产物为空")
        cfg = service.config(True)
        dest = Path(service.default_dir) / rel
        if cfg["mode"] == "local":
            dest = Path(cfg["local_dir"]) / rel
        hf_repo, hf_path = "", ""
        if cfg["mode"] == "hf":
            hf_repo = cfg["hf_repo"]
            hf_path = "/".join(x for x in (cfg["hf_prefix"], rel) if x)
            with publication():
                pass
            service.hf(cfg["hf_token"]).upload_file(path_or_fileobj=str(source), path_in_repo=hf_path,
                                                    repo_id=hf_repo, repo_type=cfg["hf_type"])
        dest = save_local(source, dest, publication)
        with publication(), service.connect() as c:
            c.execute("INSERT OR REPLACE INTO files(name,repo,package,user_id,device_id,lease_id,sha256,size,local_path,hf_repo,hf_path) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (rel,lease["repo"],lease["pkg"],device["user_id"],device["device_id"],lease["lease_id"],done["sha256"],done["bytes"],str(dest),hf_repo,hf_path))
            c.execute('DELETE FROM file_archives WHERE name=?', (rel,))
        done["verify"] = {"ok": True}
        service.cache.finish(upload_owner(lease, device), rel, body, done)
        return done
