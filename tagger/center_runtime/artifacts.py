"""按源隔离目录、下载已归并产物、生成逐图回传。"""
import hashlib
import json
import time
from pathlib import Path

from ..artifacts import shard_stem
from ..verification.history import expand_exclusion, read_rows, reconcile
from ..storage.atomic import write_json


def directory(root, lease):
    key = hashlib.sha256((lease["repo"] + "\n" + lease["package"] + "\n" + str(lease.get("sha256") or "")).encode()).hexdigest()
    path = Path(root) / "sources" / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup_download(output, package, log):
    """Remove the cached source after successful delivery."""
    path = output / package
    try:
        # A source can be nested in the repository. Keep cleanup inside the
        # package output directory, including when a parent is a symlink.
        if path.is_symlink() or not path.resolve().is_relative_to(output.resolve()):
            return
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        log(f"[warn] 分片已交付，清理下载文件失败：{exc}")
    else:
        log(f"[清理] 已清理下载的源分片：{package}")


def headers(cfg, lease):
    from urllib.parse import quote
    result = {"X-Fox-User": quote(str(cfg["user_id"]), safe=""), "X-Fox-Device": cfg["device_id"],
              "X-Fox-Secret": cfg.get("secret") or ""}
    if lease.get('check_id'):
        result.update({'X-Fox-History': lease['check_id'], 'X-Fox-Session': lease['session_id']})
    else:
        result['X-Fox-Lease'] = lease['lease_id']
    return result


def request(cfg, lease, action, body=None, timeout=120):
    from ..blob_client import BlobClient
    client = BlobClient(cfg['server'], headers=headers(cfg, lease), network=cfg,
                        timeout=timeout, deadline=time.monotonic() + timeout)
    path = '/api/blob/' + action
    return client._retry(lambda: client._request('POST' if body is not None else 'GET', path,
        body=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type': 'application/json'}), '请求逐图产物')


def _payload_object(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _caption(raw):
    payload = _payload_object(raw)
    if payload is None:
        return None, None
    caption = payload.get('caption')
    key = 'caption' if isinstance(caption, str) and caption else 'nl'
    if key == 'nl' and not isinstance(payload.get('nl'), str) and isinstance(caption, str):
        key = 'caption'
    value = payload.get(key)
    return (value, (payload, key)) if isinstance(value, str) else (None, None)


def _restore_accepted_caption_extensions(rows, snapshot):
    """Use center text when a local row only appends to an accepted caption."""
    from .snapshot import accepted_ids

    accepted = accepted_ids(snapshot, 'nl')
    center_rows = {str(row.get('image_id')): row.get('nl')
                   for row in snapshot.get('rows', [])
                   if str(row.get('image_id')) in accepted and row.get('nl')}
    restored = set()
    for row in rows:
        image_id = str(row.get('image_id') or '')
        center_raw = center_rows.get(image_id)
        if center_raw is None:
            continue
        center_text, _ = _caption(center_raw)
        local_text, local_data = _caption(row.get('nl'))
        if not center_text or not local_text or not local_data:
            continue
        prefix = center_text.strip()
        if (not prefix or local_text == center_text
                or not local_text.startswith(prefix + '\n')):
            continue
        payload, key = local_data
        payload = dict(payload)
        payload[key] = center_text
        row['nl'] = payload
        restored.add(image_id)
    return len(restored)


def resume(cfg, lease, output, source):
    if not lease.get("resume_supported"):
        return
    data = request(cfg, lease, "resume")
    if data.get("source_sha256") != lease.get("sha256"):
        raise ValueError("续作产物源分片不匹配")
    rows = data.get("rows", [])
    from .snapshot import NAME, state
    previous = state(output).get('resolutions', [])
    prior = {(r['image_id'], r['part'], r['updated_at']): r for r in previous}
    decisions = data.get('resolutions', [])
    received_at = time.time()
    for decision in decisions:
        saved = prior.get((decision['image_id'], decision['part'], decision['updated_at']), {})
        decision['received_at'] = saved.get('received_at', received_at)
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    if (rows or data.get('sha256')) and hashlib.sha256(encoded.encode()).hexdigest() != data.get("sha256"):
        raise ValueError("续作产物 SHA256 不匹配")
    from ..verification.source import source_ids
    expected = source_ids(source)
    normalized, report = reconcile(expected, rows)
    if report["conflicts"]:
        raise ValueError("续作产物有内容冲突")
    assigned = lease.get('assigned_parts') or lease.get('missing_parts') or ['tag', 'nl']
    if any(': ' + part + ' 内容冲突' in problem for part in assigned
           for problem in (data.get('report') or {}).get('conflicts', [])):
        raise ValueError('中心产物有内容冲突，请管理员处理')
    append_contexts = {}
    for item in data.get('append_contexts', []):
        if not isinstance(item, dict):
            continue
        image_id = str(item.get('image_id') or '')
        payload = item.get('payload')
        if image_id and isinstance(payload, dict) and isinstance(payload.get('caption'), str):
            append_contexts[image_id] = payload
    done = {part: [r['image_id'] for r in normalized if r[part] or
                  r['outcomes'].get(part, {}).get('status') == 'excluded'] for part in ('tag', 'nl')}
    # 校验成功后一次替换两侧正文、决议和完成清单；空快照也覆盖旧快照。
    write_json(output / NAME, {'rows': normalized, 'resolutions': decisions,
                               'append_contexts': append_contexts, 'done': done})
    return expected


def inspect(lease, output, source=None):
    from ..verification.source import source_ids
    from ..fox_worker import _skip_rows
    source = Path(source) if source is not None else output / lease["package"]
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    if digest.hexdigest() != lease.get("sha256") or source.stat().st_size != lease.get("size"):
        raise ValueError("原始分片与租约的 SHA256／大小不匹配")
    expected = source_ids(source)
    known = set(expected)
    from ..verification.local import paths, rows as local_rows
    rows = list(local_rows(paths(output, lease['package'], isolated=True), expected))
    rows.extend({'image_id': r['image_id'], 'ts': r.get('ts', 0), 'outcomes': {p: {'status': 'excluded', 'reason': r['reason']}
                 for p in r['parts'] if p in ('tag','nl')}} for r in _skip_rows(output, lease['package'], per_part=True) if r['image_id'] in known)
    from ..verification.local import failure_rows
    rows.extend(failure_rows(output / 'failures.jsonl', lease['package'], expected))
    # 管理员决议优先于该设备旧产物；重做只接受决议之后新生成的记录。
    from .snapshot import state
    snapshot = state(output)
    restored_extensions = _restore_accepted_caption_extensions(rows, snapshot)
    resolutions = snapshot.get('resolutions', [])
    decisions = {(r['image_id'], r['part']): r for r in resolutions}
    for index, row in enumerate(rows):
        row = expand_exclusion(row)
        for part in ('tag', 'nl'):
            decision = decisions.get((row['image_id'], part))
            if decision and (decision['state'] == 'resolved' or float(row.get('ts') or 0) <= decision.get('received_at', decision['updated_at'])):
                row = dict(row)
                row[part] = decision['value'] if decision['state'] == 'resolved' else ''
                row['outcomes'] = {k: v for k, v in (row.get('outcomes') or {}).items() if k != part}
        rows[index] = row
    normalized, report = reconcile(expected, rows)
    if restored_extensions:
        report['center_accepted_nl_restored'] = restored_extensions
    return source, digest.hexdigest(), expected, rows, normalized, report


def prepare(lease, output, source=None, *, failure_reasons=None, inspection=None):
    source, digest, expected, rows, normalized, report = inspection or inspect(lease, output, source)
    if failure_reasons is not None:
        from collections import Counter
        for part in ('tag', 'nl'):
            if report['parts'][part]['failed']:
                reasons = Counter(v['reason'] for row in normalized
                                  if (v := row['outcomes'].get(part)) and v['status'] == 'failed')
                failure_reasons[part] = reasons.most_common(3)
    stem = shard_stem(lease['package'])
    # 固定文件完整覆盖本次快照；原业务产物保留。
    path = output / f"artifacts-{stem}-delivery.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (rows or normalized)), encoding="utf-8")
    proof = output / "proof.json"
    write_json(proof, {"source_sha256": digest, "source_bytes": source.stat().st_size, "expected_ids": expected})
    return [path, proof]
