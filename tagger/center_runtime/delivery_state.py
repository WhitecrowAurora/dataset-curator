"""逐图验收结果随当前分片保存，供重启后的页面显示。"""
import json
import time
from pathlib import Path

from ..storage.atomic import write_json

NAME = '.fox-delivery.json'


def save(output, lease, status, *, error='', report=None):
    record = dict(
        lease_id=lease['lease_id'], repo=lease['repo'], package=lease['package'],
        status=status, error=error, report=report or {}, updated_at=time.time())
    if lease.get('assigned_parts'):
        record['assigned_parts'] = lease['assigned_parts']
    write_json(Path(output) / NAME, record)


def failed(output, lease, exc):
    from ..blob_client import BlobClientError
    permanent = isinstance(exc, BlobClientError) and exc.permanent
    status = 'rejected' if permanent else 'retrying'
    if permanent and exc.code in (401, 403):
        status = 'auth_failed'
    elif permanent and exc.code == 409:
        status = 'conflict'
    save(output, lease, status,
         error=str(exc), report=getattr(exc, 'report', None))
    return permanent


def _current(root):
    root = Path(root)
    try:
        current = json.loads((root / '.fox-current.json').read_text(encoding='utf-8'))
        directory = (root / current['directory']).resolve()
        directory.relative_to(root.resolve())
        value = json.loads((directory / NAME).read_text(encoding='utf-8'))
        if value['lease_id'] == current['lease_id']:
            return directory, value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, None


def snapshot(root):
    return _current(root)[1]


def update_current(root, lease_id, *, error, report):
    directory, current = _current(root)
    if current and current['lease_id'] == lease_id and current['status'] in ('artist_review', 'rejected', 'incomplete'):
        status = 'incomplete' if current['status'] == 'incomplete' else 'artist_review'
        save(directory, current, status, error=error, report=report)
