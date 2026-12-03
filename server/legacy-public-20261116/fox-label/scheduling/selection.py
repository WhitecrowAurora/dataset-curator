"""先筛选可做分项，再按指定、仓库优先级和倾向选择。"""
import json
import time

from . import leases, policies


def eligible(dispatch, device, row, held, assignments, target_user=None, queued_device=None,
             *, only_assigned=False):
    """自动派工和手动列表共用能力、指定及占用判定。"""
    if target_user and target_user != device['user_id'] or queued_device and queued_device != device['device_id']:
        return [], False
    package_specified = queued_device == device['device_id'] or target_user == device['user_id']
    specified = package_specified
    available = []
    for part in dispatch.missing_parts(row):
        if part not in (dispatch._wanted_parts(device) or dispatch.PARTS) or part in held:
            continue
        target = assignments.get(part)
        if target:
            who = device['device_id'] if target['target_type'] == 'device' else device['user_id']
            if target['target_id'] != who:
                continue
            specified = True
        if (only_assigned or device.get('queue_only')) and not (package_specified or target):
            continue
        available.append(part)
    return available, specified


def pick(c, dispatch, device, p=None, exclude=None, allow_tuning=False):
    leases.release_offline(c)
    busy = leases.held(c)
    from delivery.conflicts import blocked
    for key, parts in blocked(c).items():
        busy.setdefault(key, set()).update(parts)
    ws = dispatch.workspace_of(c, device)
    from .workspace_dispatch import restricted_repos
    assigned_repos = restricted_repos(c)
    order = policies.repo_order(c, device, ws)
    allowed = set(order)
    own_packages = {(r['repo'],r['pkg']) for r in c.execute(
        "SELECT repo,pkg FROM leases WHERE device_id=? AND status='open'", (device['device_id'],))}
    preference = dispatch._device_pref(device)
    from assignments.plans import scope
    plan_scope = scope(c, device)
    assignments = {}
    for r in c.execute("SELECT * FROM part_assignments"):
        assignments[(r["repo"], r["pkg"], r["part"])] = dict(r)
    from managed.store import current
    session = current(c, device['device_id'])
    configuration = json.loads(session['config']) if session else {}
    from . import task_models
    caps = json.loads(session['capabilities']) if session and not session['released'] else {}
    from nl_language.allocation import (compatible, estimate, external_package_model,
                                       package_ratio, package_seed, policy_models,
                                       required_models, required_policy)
    from nl_language.user_modes import effective
    language_policies = {repo: effective(c, repo, device['user_id']) for repo in allowed}
    language_stats = {}
    from managed.parallel import permissions
    allowed_tuning=permissions(json.loads(session['capabilities'])) if allow_tuning and session and not session['released'] else {}
    from assignments.preassignment import center_controls_model, mismatch
    from .repository_settings import configurations
    repository_configs = configurations(c)
    rows = c.execute("SELECT p.*,t.user_id target_user,q.device_id queued_device,q.actor queued_actor"
                     " FROM packages p JOIN repos r ON r.repo=p.repo"
                     " LEFT JOIN package_targets t ON t.repo=p.repo AND t.pkg=p.id"
                     " LEFT JOIN package_queue q ON q.repo=p.repo AND q.pkg=p.id"
                     " WHERE r.enabled=1 AND p.status IN ('available','claimed')")
    candidates = []
    for row in rows:
        row = dict(row)
        key = row["repo"], row["id"]
        if row["repo"] not in allowed or key in (exclude or ()) or key in own_packages:
            continue
        mine, specified = eligible(dispatch, device, row, busy.get(key, ()),
                                   {part: assignments.get((*key, part)) for part in dispatch.PARTS},
                                   row['target_user'], row['queued_device'], only_assigned=row['repo'] in assigned_repos)
        if 'nl' in mine:
            cfg = language_policies[row['repo']]
            settings = (task_models.requested(
                {'nl': assignments.get((*key, 'nl'), {})}, repository_configs.get(row['repo']), ['nl'])
                if caps.get('follow_task_models') else {})
            candidate_session = session
            if settings:
                candidate_session = {**dict(session), 'config': json.dumps({**configuration, **settings})}
            model_requirements = None
            external_nl_model = None
            if cfg['strategy'] == 'package' and required_policy(cfg):
                stats = language_stats.get(row['repo'])
                if stats is None:
                    from nl_language.statistics import summary
                    stats = language_stats[row['repo']] = summary(c, row['repo'])
                count, _, _ = estimate(c, row, stats)
                ratio = package_ratio(c, row, cfg['target_zh_ratio'], package_seed(row),
                                      stats=stats, count=count)
                model_requirements = required_models(policy_models(cfg), ratio)
                supported = compatible(c, device, candidate_session, row, cfg,
                                       package_ratio_value=ratio,
                                       preferred_precision=settings.get('nl_precision'))
                if supported:
                    external_nl_model = external_package_model(
                        device, dict(version=3, strategy='package', zh_ratio=ratio,
                                     models=policy_models(cfg)))
            else:
                image_ratio = None
                if cfg['strategy'] != 'package' and required_policy(cfg):
                    stats = language_stats.get(row['repo'])
                    if stats is None:
                        from nl_language.statistics import summary
                        stats = language_stats[row['repo']] = summary(c, row['repo'])
                    image_ratio = stats['next_zh_ratio']
                    model_requirements = required_models(policy_models(cfg), image_ratio)
                supported = compatible(c, device, candidate_session, row, cfg,
                                       image_ratio=image_ratio,
                                       preferred_precision=settings.get('nl_precision'))
            if not supported:
                mine = [part for part in mine if part != 'nl']
        if not mine:
            continue
        center_model = ('nl' in mine
                        and center_controls_model(language_policies[row['repo']], session,
                                                  model_requirements))
        targets = {part: assignments.get((*key, part), {}) for part in mine}
        settings = (task_models.requested(targets, repository_configs.get(row['repo']), mine)
                    if caps.get('follow_task_models') else {})
        actual = task_models.effective(configuration, caps, settings, center_model)
        if actual is None:
            continue
        mine = [part for part in mine if not mismatch(targets[part],
                actual, part, allowed_tuning, repository_configs.get(row['repo']),
                center_plan_controls_model=center_model,
                external_nl_model=external_nl_model if part == 'nl' else None)]
        if not mine:
            continue
        if plan_scope is not None:
            mine = [part for part in mine if (*key, part) in plan_scope]
            if not mine:
                continue
        row["dispatch_parts"] = mine
        if caps.get('follow_task_models'):
            row["task_models"] = task_models.requested(
                targets, repository_configs.get(row['repo']), mine)
            if center_model:
                row["task_models"].pop("nl_model", None)
        row["specified"] = specified
        candidates.append(row)
    if not candidates:
        return None
    cutoff = time.time() - (p or {}).get("fail_cooldown", 3600)
    cooled = {(r["repo"], r["pkg"]) for r in c.execute(
        "SELECT repo,pkg FROM leases WHERE device_id=? AND status='failed'"
        " AND COALESCE(last_progress_at,issued_at)>?",
        (device["device_id"], cutoff))}
    candidates = [r for r in candidates if (r["repo"], r["id"]) not in cooled]
    if not candidates:
        return None
    local = set(json.loads(device.get("local_pkgs") or "[]"))
    rank = {repo: i for i, repo in enumerate(order)}
    return min(candidates, key=lambda r: (not r["specified"], rank[r["repo"]],
        bool(preference and preference not in r["dispatch_parts"]),
        f"{r['repo']}/{r['id']}" not in local, r["id"]))


def valid_prelock(c, dispatch, device, lease, allow_tuning=False):
    from assignments.plans import scope
    plan_scope = scope(c, device)
    if plan_scope is not None and any((lease['repo'],lease['pkg'],part) not in plan_scope for part in leases.parts(lease)):
        return False
    package = dispatch._row(c, 'SELECT p.*,r.enabled FROM packages p JOIN repos r ON r.repo=p.repo'
                              ' WHERE p.repo=? AND p.id=?', (lease['repo'], lease['pkg']))
    if not package or not package['enabled'] or package['repo'] not in policies.repo_order(c, device, dispatch.workspace_of(c, device)):
        return False
    assignments = {r['part']: dict(r) for r in c.execute('SELECT * FROM part_assignments WHERE repo=? AND pkg=?',
                                                       (lease['repo'], lease['pkg']))}
    from managed.store import current
    from assignments.preassignment import mismatch
    session = current(c, device['device_id'])
    center_model = False
    if 'nl' in leases.parts(lease):
        from nl_language.allocation import (external_package_model, lease_plan,
                                            required_policy, supports_plan)
        from nl_language.user_modes import effective
        plan = lease_plan(c, lease['lease_id'])
        external_nl_model = None
        if plan and plan['version'] in (2, 3):
            if not supports_plan(device, session, plan):
                return False
            external_nl_model = external_package_model(device, plan)
            follows = bool(session and json.loads(session["capabilities"]).get("follow_task_models") is True)
            task_settings = json.loads(lease["task_models"]) if lease.get("task_models") else {}
            if follows and task_settings:
                session = {**dict(session), "config": json.dumps(
                    {**json.loads(session["config"]), **task_settings})}
            ratio = plan['zh_ratio']
            models = {language: model for language, model in plan['models'].items()
                      if ratio not in (0, 1) or language == ('zh' if ratio else 'en')}
            if external_nl_model is None:
                from nl_language.allocation import models_ready, supports_models
                if (not supports_models(session, models, version=plan['version'])
                        or not models_ready(session, models, lease['repo'], lease['pkg'],
                                            task_settings.get('nl_precision'))):
                    return False
                center_model = bool(plan.get('models'))
        elif required_policy(effective(c, lease['repo'], device['user_id'])):
            return False
    configuration = json.loads(session['config']) if session else {}
    if session and json.loads(session["capabilities"]).get("follow_task_models") is True and lease.get("task_models"):
        configuration.update(json.loads(lease["task_models"]))
    from managed.parallel import permissions
    tuning=permissions(json.loads(session['capabilities'])) if allow_tuning and session and not session['released'] else {}
    from .repository_settings import configurations
    expected = configurations(c).get(lease['repo'])
    if any(mismatch(assignments.get(part, {}), configuration, part, tuning, expected,
                    center_plan_controls_model=center_model,
                    external_nl_model=external_nl_model if part == 'nl' else None)
           for part in leases.parts(lease)):
        return False
    target = c.execute('SELECT user_id FROM package_targets WHERE repo=? AND pkg=?', (lease['repo'], lease['pkg'])).fetchone()
    queue = c.execute('SELECT device_id FROM package_queue WHERE repo=? AND pkg=?', (lease['repo'], lease['pkg'])).fetchone()
    from delivery.conflicts import blocked
    available, _ = eligible(dispatch, device, package, blocked(c).get((lease['repo'], lease['pkg']), ()), assignments, target['user_id'] if target else None,
                            queue['device_id'] if queue else None)
    return set(leases.parts(lease)).issubset(available)
