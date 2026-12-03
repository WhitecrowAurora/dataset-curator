"""普通回传和历史检查共用的逐图归并与续作快照。"""
import hashlib
import json
import os
from itertools import chain
from pathlib import Path

from verification.history import read_rows, reconcile
from . import uploads, conflicts
from .snapshot_rows import encode_rows


def ensure_schema(c):
    c.execute("CREATE TABLE IF NOT EXISTS lease_artist_reviews (lease_id TEXT PRIMARY KEY,"
              "status TEXT NOT NULL, report TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS package_artifacts (repo TEXT NOT NULL,pkg TEXT NOT NULL,"
              "source_sha256 TEXT NOT NULL,ids_sha256 TEXT NOT NULL,expected_json TEXT NOT NULL,"
              "rows_json TEXT NOT NULL,report_json TEXT NOT NULL,updated_at REAL NOT NULL,"
              "PRIMARY KEY(repo,pkg,source_sha256))")
    # 调度只读摘要；从同一行几十 MB 正文之后取 report_json 也会遍历溢出页。
    c.execute("CREATE INDEX IF NOT EXISTS idx_artifact_report ON package_artifacts"
              "(repo,pkg,source_sha256,report_json)")
    from source_catalog.store import ensure_schema as ensure_sources
    ensure_sources(c)
    conflicts.ensure_schema(c)
    from nl_language.store import ensure_schema as ensure_languages
    ensure_languages(c)


def snapshot(c, repo, pkg, sha, *, encoded=False):
    row = c.execute("SELECT CAST(rows_json AS BLOB),report_json FROM package_artifacts WHERE repo=? AND pkg=? AND source_sha256=?",
                     (repo, pkg, sha)).fetchone()
    if not row:
        return {"ok": True, "rows": b"[]" if encoded else [], "report": None,
                "source_sha256": sha, "append_contexts": [], "resolutions": []}
    raw, report = row
    if b'\x00' in raw[:2]:  # 旧 SQLite 库也可能使用 UTF-16 存储文本。
        raw = raw.decode(c.execute("PRAGMA encoding").fetchone()[0]).encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    decisions = conflicts.records(c, repo, pkg, sha)
    append_contexts = []
    for conflict in decisions:
        if (conflict['part'] != 'nl' or conflict['state'] != 'redone'
                or conflict['actor'] != 'nl_token_quality'):
            continue
        variants = json.loads(conflict['variants_json'])
        payload = conflicts.variant_value(variants[-1]) if variants else None
        if isinstance(payload, dict) and isinstance(payload.get('caption'), str):
            append_contexts.append({'image_id': conflict['image_id'], 'payload': payload})
    return {"ok": True, "rows": raw if encoded else json.loads(raw), "report": json.loads(report),
            "source_sha256": sha, "sha256": digest,
            "append_contexts": append_contexts,
            "resolutions": [{**{k: r[k] for k in ('image_id', 'part', 'state', 'updated_at')},
                              'value': json.loads(r['variants_json'])[r['chosen']] if r['state'] == 'resolved' else ''}
                             for r in decisions if r['state'] != 'pending']}


def merge(c, repo, pkg, sha, expected, rows, submitted_at=None, *, artist_normalized=False, annotation=None, artist_policy='pause'):
    import time
    from source_catalog.revalidation import expected as authority, decorate
    expected, source = authority(c, repo, pkg, sha, expected)
    artist_review = {}
    if artist_policy not in ('pause', 'ignore', 'force'):
        raise ValueError('画师冲突处理方式不正确')
    if not artist_normalized:
        from annotation.maintenance import cached
        rows = cached(c, repo, pkg, sha, rows, annotation=annotation,
                      artist_policy=artist_policy, review_report=artist_review)
    old = c.execute("SELECT ids_sha256,rows_json,report_json FROM package_artifacts WHERE repo=? AND pkg=? AND source_sha256=?",
                    (repo, pkg, sha)).fetchone()
    old = dict(old) if old else None
    old_rows = json.loads(old.pop('rows_json')) if old else []
    previous = json.loads(old['report_json']) if old else {}
    incoming = rows
    if source['state'] == 'ready':
        known = set(expected)
        rejected = [r for r in chain(old_rows, rows) if r.get('image_id') not in known]
        old_rows = [r for r in old_rows if r.get('image_id') in known]
        incoming = [r for r in rows if r.get('image_id') in known]
        if rejected:
            c.execute('INSERT OR REPLACE INTO source_rejections VALUES(?,?,?,?)',
                      (repo, pkg, sha, json.dumps(rejected, ensure_ascii=False)))
    else:
        rejected = []
    normalized, current = reconcile(expected, conflicts.prepare(c, repo, pkg, sha, old_rows, incoming, expected, submitted_at))
    if source['state'] != 'ready':
        known = set(expected)
    if old:
        if old["ids_sha256"] != current["ids_sha256"] and source["state"] != "ready":
            raise ValueError("源分片图片清单与已有验收不一致")
        # 老版本仅存冲突文字；保留无法恢复第二结果的冲突，允许明确重做。
        saved_keys = {(r['image_id'], r['part']) for r in conflicts.records(c, repo, pkg, sha)}
        for message in previous.get('conflicts', []):
            for part in ('tag', 'nl'):
                suffix = ': ' + part + ' 内容冲突'
                if message.endswith(suffix):
                    iid = message[:-len(suffix)]
                    if iid in known and (iid, part) not in saved_keys:
                        value = next((r.get(part) for r in old_rows if r['image_id'] == iid), '')
                        c.execute('INSERT OR IGNORE INTO artifact_conflicts VALUES(?,?,?,?,?,?,?,NULL,?,?)',
                                  (repo, pkg, sha, iid, part, json.dumps([value]), 'pending', '', time.time()))
    # 大分片在计数及落盘前释放旧正文，只保留后续撤回完成状态所需的分项。
    observed = {part for row in chain(old_rows, incoming) for part in ('tag', 'nl')
                if row.get(part) or part in (row.get('outcomes') or {})}
    del old_rows, incoming, rows, rejected
    evidence = conflicts.records(c, repo, pkg, sha)
    pending = [r for r in evidence if r['state'] == 'pending' and r['image_id'] in known]
    rejection = c.execute('SELECT rows_json FROM source_rejections WHERE repo=? AND pkg=? AND source_sha256=?', (repo, pkg, sha)).fetchone()
    foreign = json.loads(rejection[0]) if rejection else []
    problems = [r['image_id'] + ': ' + r['part'] + ' 内容冲突' for r in pending]
    problems += [r['image_id'] + ': ' + p + ' 内容冲突（源清单之外）' for r in foreign for p in ('tag', 'nl')]
    current['conflicts'] = list(dict.fromkeys([*current['conflicts'], *problems]))[:100]
    current['conflict_count'] = len(pending) + len(foreign) * 2
    blocked = {r['part'] for r in pending} | ({'tag', 'nl'} if foreign else set())
    current['complete_parts'] = [p for p in current['complete_parts'] if p not in blocked]
    current['ok'] = len(current['complete_parts']) == 2
    decorate(current, source)
    from annotation.review import current_issues
    current['artist_issues'] = current_issues(previous, artist_review)
    current['artist_checks'] = dict(previous.get('artist_checks') or {})
    current['artist_checks'].update({p: artist_review['reviewed_at'] for p in artist_review.get('parts', [])})
    if artist_review:
        current['artist_reinject'] = artist_review
    from .nl_tokens import apply as review_nl_tokens
    review_nl_tokens(c, repo, pkg, sha, normalized, current, evidence, previous.get('nl_token_stats'))
    updated_at = time.time()
    c.execute("INSERT INTO package_artifacts VALUES(?,?,?,?,?,CAST(? AS TEXT),?,?) ON CONFLICT(repo,pkg,source_sha256)"
              " DO UPDATE SET ids_sha256=excluded.ids_sha256,expected_json=excluded.expected_json,"
              " rows_json=excluded.rows_json,report_json=excluded.report_json,updated_at=excluded.updated_at",
              (repo, pkg, sha, current["ids_sha256"], json.dumps(expected), encode_rows(c, normalized),
               json.dumps(current, ensure_ascii=False), updated_at))
    from nl_language.statistics import pending_ids, replace_snapshot
    replace_snapshot(c, repo, pkg, sha, expected, normalized,
                     pending_ids([r['image_id'] for r in pending if r['part'] == 'nl'], current), updated_at)
    # 补传冲突或管理员重做会撤回已完成侧；仅等待源清单不等于产物缺失。
    complete = current.get('provisional_complete_parts', current['complete_parts'])
    # 旧版允许仅申报完成而不上传正文；首次补传另一侧不能凭缺少快照撤回它。
    observed.update(blocked)
    observed.update(r['part'] for r in evidence if r['image_id'] in known)
    changed = False
    for part in ('tag', 'nl'):
        if part in observed and part not in complete:
            changed |= c.execute(
                f"UPDATE packages SET {part}_status='',{part}_by=NULL WHERE repo=? AND id=?"
                f" AND sha256=? AND {part}_status='done'", (repo, pkg, sha)).rowcount > 0
    if changed:
        from scheduling.leases import refresh
        refresh(c, repo, pkg)
    return current


def accept(store, dispatch, c, lease, device, *, artist_policy='pause'):
    from scheduling.lifetime import expired
    if expired(lease):
        raise dispatch.LeaseError('租约已连续 48 小时未上报而过期，请重新领取后续做')
    with store.delivery.connect() as d:
        files = d.execute("SELECT * FROM files WHERE lease_id=?", (lease["lease_id"],)).fetchall()
        is_archived = d.execute('SELECT 1 FROM file_archives a JOIN files f ON f.name=a.name AND f.sha256=a.sha256'
                                ' WHERE f.lease_id=? LIMIT 1', (lease['lease_id'],)).fetchone()
    if lease['status'] == 'done' and is_archived:
        saved = c.execute('SELECT a.report_json FROM package_artifacts a JOIN packages p ON'
                          ' p.repo=a.repo AND p.id=a.pkg AND p.sha256=a.source_sha256 WHERE p.repo=? AND p.id=?',
                          (lease['repo'], lease['pkg'])).fetchone()
        if saved:
            return dict(ok=True, replay=True, storage_status='archived', report=json.loads(saved['report_json']))
    proof_file = next((r for r in files if Path(r["name"]).name == 'proof.json'), None)
    if not proof_file:
        raise ValueError("尚未回传逐图检查报告")
    proof = json.loads(uploads.local_file(store.delivery, proof_file).read_text(encoding="utf-8"))
    rows = read_rows([uploads.local_file(store.delivery, r) for r in files if r['name'].endswith('.jsonl')])
    result = accept_rows(dispatch, c, lease, proof, rows, artist_policy=artist_policy)
    if artist_policy != 'pause':
        store.event(c, 'artist_review', lease['repo'], lease['pkg'], device['user_id'],
                    json.dumps(dict(policy=artist_policy, lease_id=lease['lease_id'],
                                    review=result['report'].get('artist_reinject', {})), ensure_ascii=False))
    return result


def accept_rows(dispatch, c, lease, proof, rows, *, artist_policy='pause'):
    """普通回传与管理员离线导入使用相同的源校验、分项过滤和归并。"""
    from scheduling.lifetime import expired
    if expired(lease):
        raise dispatch.LeaseError('租约已连续 48 小时未上报而过期，请重新领取后续做')
    if not isinstance(proof, dict):
        raise ValueError('回传检查报告和产物记录必须是 JSON 对象')
    pkg = dispatch._row(c, "SELECT * FROM packages WHERE repo=? AND id=?", (lease["repo"], lease["pkg"]))
    if not pkg or proof.get("source_sha256") != pkg["sha256"] or proof.get("source_bytes") != pkg["size"]:
        raise ValueError("回传源分片与租约不一致")
    expected = proof.get("expected_ids")
    from scheduling.leases import parts
    assigned = set(parts(lease))
    filtered = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('回传检查报告和产物记录必须是 JSON 对象')
        if (not isinstance(row.get('image_id'), str) or not row['image_id']
                or not isinstance(row.get('outcomes') or {}, dict)
                or not isinstance(row.get('excluded') or {}, dict)):
            raise ValueError('回传产物缺少有效 image_id 或逐项结果格式错误')
        filtered.append({"image_id": row["image_id"], **{k: row.get(k, "") for k in assigned},
                         "outcomes": {k: v for k, v in (row.get("outcomes") or {}).items() if k in assigned},
                         **({"outcomes": {k: {"status": "excluded", "reason": row["excluded"].get("reason", "")}
                                         for k in assigned}} if row.get("excluded", {}).get("kind") in
                            ("excluded", "excused", "artist", "skipped") and row["excluded"].get("reason") else {})})
    if not filtered:
        raise ValueError("尚未回传打标产物")
    options = json.loads(lease.get('annotation_json') or '{}')
    if 'tag' not in assigned:
        options['artist_inject_tags'] = False
    if 'nl' not in assigned:
        options['artist_inject'] = False
    result = merge(c, lease["repo"], lease["pkg"], pkg["sha256"], expected, filtered, lease['issued_at'],
                   annotation=options, artist_policy=artist_policy)
    return {"ok": True, "report": result}


def reports(c):
    return {(r["repo"], r["pkg"]): json.loads(r["report_json"]) for r in c.execute(
        "SELECT a.repo,a.pkg,a.report_json FROM package_artifacts a INDEXED BY idx_artifact_report JOIN packages p"
        " ON p.repo=a.repo AND p.id=a.pkg AND p.sha256=a.source_sha256")}
