"""在线租约：成功回报续期 48 小时；离线派单不依赖在线心跳。"""
import time
from .client_version import upgrade

SECONDS = 48 * 3600
ONLINE_KINDS = ('active', 'prelock')


def ensure_schema(c):
    marker = 'online_lease_lifetime_v1'
    if c.execute('SELECT 1 FROM dispatch_settings WHERE key=?', (marker,)).fetchone():
        return
    # 首次升级给已有在线租约完整宽限，不因旧哨兵值回收正在执行的任务。
    now = time.time()
    c.execute("UPDATE leases SET expires_at=? WHERE status='open' AND kind IN ('active','prelock')",
              (now + SECONDS,))
    c.execute('INSERT INTO dispatch_settings VALUES(?,?)', (marker, str(now)))


def expired(lease, now=None):
    return (lease['status'] == 'open' and lease['kind'] in ONLINE_KINDS
            and lease['expires_at'] <= (time.time() if now is None else now))


def renew(c, device_id, now=None, lease_ids=None):
    now = time.time() if now is None else now
    query = ("UPDATE leases SET last_beat_at=?,expires_at=? WHERE device_id=?"
             " AND status='open' AND kind IN ('active','prelock') AND expires_at>?")
    args = [now, now + SECONDS, device_id, now]
    device = c.execute('SELECT client_ver FROM devices WHERE device_id=?', (device_id,)).fetchone()
    if device and upgrade(dict(device)):
        query += " AND kind='active'"
    if lease_ids is not None:
        if not lease_ids:
            return
        query += ' AND lease_id IN (' + ','.join('?' for _ in lease_ids) + ')'
        args.extend(lease_ids)
    c.execute(query, args)


def expire_history(c, now):
    checks = c.execute(
        "SELECT h.check_id FROM history_checks h JOIN managed_sessions s USING(session_id)"
        " WHERE h.status='pending' AND max(h.updated_at,s.last_seen)<=?",
        (now - SECONDS,),
    ).fetchall()
    if checks:
        updates = [(now, row["check_id"]) for row in checks]
        c.executemany("UPDATE history_checks SET status='canceled',updated_at=? WHERE check_id=?", updates)
        c.executemany("UPDATE managed_commands SET status='canceled',error='历史核对失联超时',updated_at=?"
                      " WHERE id=? AND action='check' AND status IN ('queued','accepted')", updates)


def expire(c, now=None):
    from .leases import refresh, release_targets
    now = time.time() if now is None else now
    expire_history(c, now)
    rows = c.execute("SELECT * FROM leases WHERE status='open'"
                     " AND kind IN ('active','prelock') AND expires_at<=?", (now,)).fetchall()
    if not rows:
        return []
    c.execute("UPDATE leases SET status='expired',closed_reason='heartbeat_timeout'"
              " WHERE status='open' AND kind IN ('active','prelock') AND expires_at<=?", (now,))
    for lease in rows:
        release_targets(c, dict(lease))
    for repo, pkg in {(r['repo'], r['pkg']) for r in rows}:
        refresh(c, repo, pkg)
    return [r['lease_id'] for r in rows]
