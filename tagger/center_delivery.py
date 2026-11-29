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
    return '文件已上传，逐图验收未通过：' + '；'.join(details) if details else ''


def partially_labeled(report, assigned):
    if not assigned or report.get('conflicts') or report.get('conflict_count'):
        return False
    counts = [report.get('parts', {}).get(part, {}) for part in assigned]
    return (all(c.get('missing') == 0 and c.get('success', 0) > 0 for c in counts)
            and any(c.get('failed', 0) > 0 for c in counts))


def deliver_with_retry(cfg, lease, out_dir, stop, *, artist_policy, log):
    from .center_runtime.delivery_state import failed

    delay = 1
    while not stop.is_set():
        try:
            return deliver(cfg, lease, out_dir, artist_policy=artist_policy)
        except BlobClientError as exc:
            if exc.permanent:
                raise
            failed(out_dir, lease, exc)
            log(f"[回传] 暂时无法回传：{exc}；{delay}s 后自动续传")
            stop.wait(delay)
            delay = min(delay * 2, 300)
    raise BlobClientError("当前租约已不可继续使用，未提交的产物保留在本地", code=409)


def deliver(cfg: dict, lease: dict, out_dir: Path, *, budget=None, source=None, artist_policy='pause', track=True):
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
        for path in prepare(lease, out_dir, source, failure_reasons=reasons):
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
