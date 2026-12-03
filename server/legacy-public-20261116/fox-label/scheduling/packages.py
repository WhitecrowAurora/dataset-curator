"""分片列表的分项占用与逐图计数，按页读取。"""
import json
from .leases import held
from .selection import eligible


def page(c, dispatch, device=None, ws_id=None, offset=0):
    offset = int(offset)
    if offset < 0:
        raise ValueError("分页位置不能为负数")
    ws = dispatch.workspace_of(c, device) if device else dispatch.ws_get(c, ws_id)
    from .workspace_dispatch import restricted_repos
    assigned_repos = restricted_repos(c) if device else set()
    repos = ws["repos"] if ws is not None else [r['repo'] for r in c.execute('SELECT repo FROM repos WHERE enabled=1')]
    if device:
        from .policies import repo_order
        repos = repo_order(c, device, ws)
    if not repos:
        return dict(ok=True, items=[], total=0, next_offset=None, workspace=dispatch.workspace_brief(ws),
                    allow_manual_claim=bool(ws and ws.get('allow_manual_claim')), queue_only=bool(device and device.get('queue_only')),
                    empty_reason='等待管理员分配' if ws and ws.get('allocation_mode') == 'manual' else '等待管理员配置')
    marks = ','.join('?' for _ in repos)
    query = f" FROM packages p JOIN repos r ON r.repo=p.repo WHERE p.repo IN ({marks}) AND r.enabled=1"
    # 管理员也需要看已完成分片的上传与验收状态。
    if device:
        query += " AND p.status<>'completed'"
    total = c.execute('SELECT COUNT(*)' + query, repos).fetchone()[0]
    rows = c.execute('SELECT p.*' + query + ' ORDER BY p.repo,p.id LIMIT 100 OFFSET ?', [*repos, offset]).fetchall()
    items = []
    busy = held(c)
    from assignments.preassignment import states
    page_keys = {(r['repo'], r['id']) for r in rows}
    page_assignments = [dict(a) for a in c.execute('SELECT * FROM part_assignments') if (a['repo'], a['pkg']) in page_keys]
    pending_states = states(c, dispatch, page_assignments) if not device else {}
    from .repository_settings import configurations
    repository_configs = configurations(c)
    configuration = {}
    if device:
        from managed.store import current
        session = current(c, device['device_id'])
        configuration = json.loads(session['config']) if session else {}
        from nl_language.user_modes import effective
        language_policies = {}
        language_stats = {}
    from delivery.conflicts import blocked
    for key, parts in blocked(c).items():
        busy.setdefault(key, set()).update(parts)
    for r in rows:
        item = dict(r)
        occupied = [dict(l) for l in c.execute("SELECT l.lease_id,l.device_id,l.kind,lp.part FROM lease_parts lp"
                   " JOIN leases l ON l.lease_id=lp.lease_id WHERE lp.repo=? AND lp.pkg=? AND lp.open=1", (r['repo'], r['id']))]
        item['leases'] = occupied
        item['pending_results']=[dict(x) for x in c.execute('SELECT device_id,parts_json,created_at FROM pending_local_results'
                                                          ' WHERE repo=? AND pkg=? AND source_sha256=?',(r['repo'],r['id'],r['sha256']))]
        item['missing_parts'] = dispatch.missing_parts(item)
        free = [p for p in item['missing_parts'] if p not in busy.get((r['repo'], r['id']), ())]
        assignments = [dict(a) for a in c.execute('SELECT * FROM part_assignments WHERE repo=? AND pkg=?', (r['repo'], r['id']))]
        q = c.execute('SELECT device_id FROM package_queue WHERE repo=? AND pkg=?', (r['repo'], r['id'])).fetchone()
        target = c.execute('SELECT user_id FROM package_targets WHERE repo=? AND pkg=?', (r['repo'], r['id'])).fetchone()
        item['unassigned_parts'] = ([part for part in free if not any(a['part'] == part for a in assignments)]
                                    if not q and not target else [])
        item['reserved_user'] = target['user_id'] if target else None
        if device:
            free, _ = eligible(dispatch, device, item, busy.get((r['repo'], r['id']), ()),
                               {a['part']: a for a in assignments}, target['user_id'] if target else None,
                               q['device_id'] if q else None, only_assigned=r['repo'] in assigned_repos)
            from assignments.preassignment import mismatch
            targets = {a['part']: a for a in assignments}
            from assignments.preassignment import center_controls_model
            center_model = False
            external_nl_model = None
            model_requirements = None
            if 'nl' in free:
                policy = language_policies.get(r['repo'])
                if policy is None:
                    policy = effective(c, r['repo'], device['user_id'])
                    language_policies[r['repo']] = policy
                from nl_language.allocation import (compatible, estimate, external_package_model,
                                                    package_ratio, package_seed, policy_models,
                                                    required_models, required_policy)
                if required_policy(policy):
                    stats = language_stats.get(r['repo'])
                    if stats is None:
                        from nl_language.statistics import summary
                        stats = language_stats[r['repo']] = summary(c, r['repo'])
                    task_settings = {}
                    if session and json.loads(session['capabilities']).get('follow_task_models') is True:
                        from . import task_models
                        task_settings = task_models.requested(
                            {'nl': targets.get('nl', {})}, repository_configs.get(r['repo']), ['nl'])
                    candidate_session = session
                    if task_settings:
                        candidate_session = {**dict(session), 'config': json.dumps(
                            {**configuration, **task_settings})}
                    if policy['strategy'] == 'package':
                        count, _, _ = estimate(c, item, stats)
                        ratio = package_ratio(c, item, policy['target_zh_ratio'],
                                              package_seed(item), stats=stats, count=count)
                        supported = compatible(c, device, candidate_session, item, policy,
                                               package_ratio_value=ratio,
                                               preferred_precision=task_settings.get('nl_precision'))
                    else:
                        ratio = stats['next_zh_ratio']
                        supported = compatible(c, device, candidate_session, item, policy,
                                               image_ratio=ratio,
                                               preferred_precision=task_settings.get('nl_precision'))
                    model_requirements = required_models(policy_models(policy), ratio)
                    if not supported:
                        free = [part for part in free if part != 'nl']
                    elif policy['strategy'] == 'package':
                        external_nl_model = external_package_model(
                            device, dict(version=3, strategy='package', zh_ratio=ratio,
                                         models=policy_models(policy)))
                center_model = center_controls_model(policy, session, model_requirements)
            item['configuration_mismatch'] = {part: different for part in free if (different := mismatch(
                targets.get(part, {}), configuration, part, requirements=repository_configs.get(r['repo']),
                center_plan_controls_model=center_model,
                external_nl_model=external_nl_model if part == 'nl' else None))}
            free = [part for part in free if part not in item['configuration_mismatch']]
        item['execution_config'] = repository_configs.get(r['repo'], {})
        item['assignments'] = assignments
        for target in assignments:
            target['state'] = '执行中' if any(l['part'] == target['part'] for l in occupied) else pending_states.get((r['repo'], r['id'], target['part']), '待领取')
        from assignments.annotation import for_package as annotation_for_package
        item['annotation'] = annotation_for_package(c, item, ('tag', 'nl'))
        item['claimable_parts'] = free
        item['claimable'] = bool(free) and (not device or ws is None or bool(ws.get('allow_manual_claim')))
        item['working_device'] = occupied[0]['device_id'] if occupied else None
        item['assigned_device'] = q['device_id'] if q else None
        proof = c.execute('SELECT report_json FROM package_artifacts INDEXED BY idx_artifact_report WHERE repo=? AND pkg=? AND source_sha256=?',
                          (r['repo'], r['id'], r['sha256'])).fetchone()
        item['verification'] = json.loads(proof['report_json']) if proof else None
        from source_catalog.store import status as source_status
        item['source_verification'] = source_status(c, r['repo'], r['id'], r['sha256'], r['size'])
        item['source_submitted'] = bool(c.execute("SELECT 1 FROM source_submissions WHERE repo=? AND pkg=? AND source_sha256=? AND state='pending'",
                                                  (r['repo'],r['id'],r['sha256'])).fetchone() or
                                        c.execute("SELECT 1 FROM history_checks WHERE repo=? AND package=? AND status='verifying'", (r['repo'],r['id'])).fetchone())
        items.append(item)
    return dict(ok=True, items=items, total=total, next_offset=offset + len(items) if offset + len(items) < total else None,
                workspace=dispatch.workspace_brief(ws), allow_manual_claim=ws is None or bool(ws.get('allow_manual_claim')),
                queue_only=bool(device and device.get('queue_only')), empty_reason='暂无分片' if not total else '')
