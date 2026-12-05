"""当前派工的产物回传，沿用 worker 身份。"""
from pathlib import Path
import time
from urllib.parse import quote

from .artifacts import shard_stem
from .blob_client import BlobClient, BlobClientError


def incomplete_detail(report, assigned):
    complete = report.get('provisional_complete_parts', report.get('complete_parts', []))
    details = []
    for part in assigned:
        if part in complete:
            continue
        counts = report.get('parts', {}).get(part, {})
        conflicts = sum(f': {part} ' in message for message in report.get('conflicts', []))
        details.append(f"{part.upper()} 成功 {counts.get('success', 0)}，排除 {counts.get('excluded', 0)}，"
                       f"失败 {counts.get('failed', 0)}，缺项 {counts.get('missing', 0)}"
                       + (f"，有正文冲突（返回 {conflicts} 条）" if conflicts else ''))
        reasons = report.get('local_failure_reasons', {}).get(part, [])
        if counts.get('failed') and reasons:
            details[-1] += '。本机失败记录：' + '、'.join(f'{reason[:90]} ×{count}' for reason, count in reasons)
    tokens = report.get('nl_token_stats') or {}
    if 'nl' in assigned and tokens.get('pending_redo'):
        details.append(f"短描述占整片 {tokens['below_100_ratio']:.2%}，超过 {tokens['max_short_percent']}%；"
                       f"中心已安排 {tokens['pending_redo']} 张短描述重做，合格结果保留")
    return '文件已上传，逐图验收未通过：' + '；'.join(details) if details else ''


def requested_retry(report, assigned):
    retry = set(report.get('retry_parts', []))
    return bool(retry.intersection(assigned) and set(assigned).issubset(
        retry | set(report.get('complete_parts', []))))


def partially_labeled(report, assigned):
    if not assigned or report.get('conflicts') or report.get('conflict_count'):
        return False
    counts = [report.get('parts', {}).get(part, {}) for part in assigned]
    return (all(c.get('missing') == 0 and c.get('success', 0) > 0 for c in counts)
            and any(c.get('failed', 0) > 0 for c in counts))


def server_deferred_conflict(report, assigned):
    """A complete upload with only server-held variants is safe to leave for review."""
    if not assigned or not (report.get('conflicts') or report.get('conflict_count')):
        return False
    if any('源清单之外' in str(message) for message in report.get('conflicts', [])):
        return False
    expected = report.get('expected')
    if type(expected) is not int or expected <= 0:
        return False
    for part in assigned:
        counts = report.get('parts', {}).get(part, {})
        values = [counts.get(name) for name in ('success', 'excluded', 'failed', 'missing')]
        if (any(type(value) is not int for value in values)
                or counts['failed'] or counts['missing']
                or counts['success'] + counts['excluded'] != expected):
            return False
    return True


def _server_artist_conflict_parts(lease, report, missing, assigned):
    annotation = lease.get('annotation') or {}
    if not annotation.get('artist_table'):
        return set()
    expected = int(report.get('expected') or 0)
    if expected <= 0:
        return set()
    parts = set()
    for part, field in (('tag', 'artist_inject_tags'), ('nl', 'artist_inject')):
        if part not in assigned or part not in missing or not annotation.get(field):
            continue
        counts = report.get('parts', {}).get(part, {})
        if (counts.get('missing', 0) or counts.get('failed', 0)
                or counts.get('success', 0) + counts.get('excluded', 0) != expected):
            continue
        parts.add(part)
    return parts


def review_local_completion(lease, out_dir, assigned, source=None, *, defer_artist_conflicts=False):
    """确认当前租约要交付的分项已在本机逐图完成。"""
    assigned = list(dict.fromkeys(part for part in assigned if part in ('tag', 'nl')))
    try:
        from .center_runtime.artifacts import inspect
        inspection = inspect(lease, out_dir, source)
        _, digest, _, _, _, report = inspection
    except Exception as exc:
        report = {"complete_parts": [], "verification_error": f"{type(exc).__name__}: {exc}"}
        missing = assigned or ['tag', 'nl']
        inspection = None
    else:
        report = {**report, "source_sha256": digest}
        missing = [part for part in assigned if part not in report.get('complete_parts', [])]
        if defer_artist_conflicts:
            server_parts = _server_artist_conflict_parts(lease, report, missing, assigned)
            if server_parts:
                report['artist_server_reinject_parts'] = sorted(server_parts)
                missing = [part for part in missing if part not in server_parts]
        if not assigned:
            missing = ['tag', 'nl']
            report["verification_error"] = "没有可核对的租约分项"
    report["assigned_parts"] = assigned
    report["local_complete"] = not missing
    if report.get('center_accepted_nl_restored'):
        print(f"[history] 已将 {report['center_accepted_nl_restored']} 条中心已验收 NL 的纯追加副本"
              "按中心原文核验；本地文件未改动", flush=True)
    return report, missing, inspection


def local_incomplete_detail(report, missing):
    error = report.get('verification_error')
    if error:
        return f"本地完整性复核无法确认：{error}"
    details = []
    for part in missing:
        counts = report.get('parts', {}).get(part, {})
        conflicts = [message for message in report.get('conflicts', [])
                     if f': {part} 内容冲突' in message]
        conflict_detail = f"，正文冲突 {len(conflicts)} 条"
        if conflicts:
            image_ids = [message.split(': ', 1)[0] for message in conflicts[:5]]
            conflict_detail += '（示例 ID：' + '、'.join(image_ids) + '）'
        details.append(
            f"{part.upper()} 成功 {counts.get('success', 0)}，排除 {counts.get('excluded', 0)}，"
            f"失败 {counts.get('failed', 0)}，缺项 {counts.get('missing', 0)}"
            + (conflict_detail if conflicts else "")
        )
    return "本地完整性复核未通过：" + '；'.join(details)


def deliver_with_retry(cfg, lease, out_dir, stop, *, artist_policy, log, inspection=None):
    from .center_runtime.delivery_state import failed

    delay = 1
    while not stop.is_set():
        try:
            return deliver(cfg, lease, out_dir, artist_policy=artist_policy, inspection=inspection)
        except BlobClientError as exc:
            if exc.permanent:
                raise
            failed(out_dir, lease, exc)
            log(f"[回传] 暂时无法回传：{exc.diagnostic()}；{delay}s 后自动续传")
            stop.wait(delay)
            delay = min(delay * 2, 300)
    raise BlobClientError("当前租约已不可继续使用，未提交的产物保留在本地", code=409)


def deliver(cfg: dict, lease: dict, out_dir: Path, *, budget=None, source=None, artist_policy='pause',
            track=True, inspection=None):
    from .center_runtime.delivery_state import save
    if track:
        save(out_dir, lease, 'uploading')
    headers = {"X-Fox-User": quote(str(cfg["user_id"]), safe=""),
               "X-Fox-Device": str(cfg["device_id"]),
               "X-Fox-Secret": str(cfg.get("secret") or ""),
               "X-Fox-Lease": str(lease["lease_id"])}
    deadline = time.monotonic() + budget if budget is not None else None
    client = BlobClient(cfg["server"], headers=headers, timeout=300, deadline=deadline, network=cfg)
    if lease.get("resume_supported"):
        from .center_runtime.artifacts import prepare, request
        reasons = {}
        for path in prepare(lease, out_dir, source, failure_reasons=reasons, inspection=inspection):
            report = client.upload(path)
            if not report.ok:
                raise BlobClientError(report.error, code=report.error_code, report=report.error_report)
            print(report.line(), flush=True)
        remaining = deadline - time.monotonic() if deadline else 120
        if remaining <= 0:
            raise BlobClientError('回传等待时间已到，本机产物保留')
        if track:
            save(out_dir, lease, 'verifying')
        print('[回传] 文件已上传，正在等待中心逐图验收', flush=True)
        report = request(cfg, lease, "reconcile", {'artist_policy': artist_policy}, timeout=remaining)["report"]
        if reasons:
            report['local_failure_reasons'] = reasons
        if track:
            save(out_dir, lease, 'checked', report=report)
        print('[验收] 中心已接收检查结果，等待登记本轮完成分项', flush=True)
        return report
    stem = shard_stem(lease["package"])
    paths = sorted(p for p in out_dir.glob("artifacts-*.jsonl")
                   if p.name == f"artifacts-{stem}.jsonl"
                   or p.name.startswith(f"artifacts-{stem}-"))
    if not paths:
        raise BlobClientError(f"没有找到 {lease['package']} 的 JSONL 产物")
    for path in paths:
        report = client.upload(path)
        if not report.ok:
            raise BlobClientError(report.error, code=report.error_code, report=report.error_report)
        print(report.line(), flush=True)
