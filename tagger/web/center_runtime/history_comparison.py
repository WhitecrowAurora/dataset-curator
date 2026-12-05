"""比较当前本地产物与本设备在中心的回执。旧版普通回传按实际上传字节核对。"""
import hashlib
import json
from pathlib import Path

from ...center_runtime.network import config as network_config
from ...fox_worker import api
from ...storage.atomic import read_json


def compare(history, candidate_id=''):
    if not candidate_id:
        history.comparison = {}
    center = history.center
    items = [row for row in history.inventory.scan() if row['status'] == 'ready'
             and (not candidate_id or row['id'] == candidate_id)]
    if not items:
        return
    identity = json.loads(center.worker_cfg.read_text(encoding='utf-8'))
    identity.update(network_config(center.config()))
    saved = read_json(history.path) or {}
    comparison = {}
    for start in range(0, len(items), 50):
        batch = items[start:start + 50]
        wanted = []
        for row in batch:
            prior = saved.get(row['id'], {})
            item = {k: row[k] for k in ('id', 'repo', 'package', 'fingerprint')}
            if prior.get('fingerprint') == row['fingerprint']:
                item['check_id'] = prior.get('report', {}).get('check_id')
            wanted.append(item)
        remote = api(identity, '/api/v1/history/compare', {'items': wanted}, timeout=20, retries=1)['comparison']
        for row in batch:
            if history.cancel.is_set():
                raise ValueError('对账已取消')
            entry = remote[row['id']]
            status = entry['status']
            if entry.get('delivery_hashes'):
                from ...center_runtime.artifacts import inspect
                source = Path(row['source'])
                lease = {'package': row['package'], 'sha256': entry['source_sha256'], 'size': source.stat().st_size}
                try:
                    _, _, _, raw, normalized, _ = inspect(lease, Path(row['out_dir']), source)
                    lf, crlf = hashlib.sha256(), hashlib.sha256()
                    for value in raw or normalized:
                        encoded = json.dumps(value, ensure_ascii=False).encode()
                        lf.update(encoded + b'\n')
                        crlf.update(encoded + b'\r\n')
                    if {lf.hexdigest(), crlf.hexdigest()}.intersection(entry['delivery_hashes']):
                        status = 'uploaded' if status == 'unreported' else status
                except (ValueError, OSError):
                    status = 'unknown'
            comparison[row['id']] = (row['fingerprint'], status)
    if candidate_id:
        history.comparison.update(comparison)
    else:
        history.comparison = comparison
