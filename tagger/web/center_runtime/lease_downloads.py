"""将本机传输记录匹配到当前持有的租约，包括预锁转为当前片的间隔。"""


def _matches(record, lease):
    return record and all(record.get(key) == lease.get(key) for key in ('lease_id', 'repo', 'package'))


def for_leases(leases, progress, delivery, running):
    downloads = {}
    prefetch = progress.get('prefetch') or {}
    for lease in leases:
        if lease.get('kind') not in ('active', 'prelock'):
            continue
        if _matches(progress, lease) and 'download_done_bytes' in progress:
            record = progress
            stage = delivery.get('status') if _matches(delivery, lease) else None
            if progress.get('download_ready'):
                status = 'ready'
            elif stage == 'download_failed':
                status = 'failed'
            elif (stage in ('processing', 'waiting_model', 'uploading', 'verifying', 'checked', 'completed', 'incomplete')
                  and record['download_done_bytes'] == record.get('download_total_bytes')
                  and record['download_done_bytes'] > 0):
                # 旧版下载记录没有 ready 字段；仅在任务已离开下载阶段后判定完成。
                status = 'ready'
            else:
                status = 'downloading'
        elif _matches(prefetch, lease):
            record, status = prefetch, prefetch['status']
        else:
            continue
        downloads[lease['lease_id']] = {
            'status': 'interrupted' if status == 'downloading' and not running else status,
            'done_bytes': record.get('download_done_bytes'), 'total_bytes': record.get('download_total_bytes'),
        }
    return downloads
