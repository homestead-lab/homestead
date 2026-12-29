"""Disable unused V2 and restore only recorded host memory reservations."""
import json
from pathlib import Path
import secrets
import time

import homestead_capacity_review as REVIEW
import homestead_hostrun as HOST
import homestead_kube as KUBE
import homestead_lhcapacity as CAP
import homestead_lhv2_setup as SETUP
import homestead_pod_resources as RESOURCES
import homestead_routes
import homestead_storage_conflicts as CONFLICTS

KIND = 'longhorn-v2-cleanup'
WORKER = Path(__file__).with_name('homestead_v2_memory_worker.py')


def pending():
    return next((i for i in SETUP.ops.stored() if i.get('kind') == KIND and i.get('ref', {}).get('phase') != 'complete'), None)


def require_idle():
    if pending(): raise ValueError('Finish the saved V2 resource cleanup before preparing or enabling V2')


def items(path):
    return KUBE.items(path, read=SETUP.kget)


def inventory(*, cleaning=False, live=True):
    """live=False: without the pods and V2 instance managers (pods and active
    come back empty), which the job reads again on every round anyway."""
    if KUBE.get_optional(CAP.HARVESTER_V2, read=SETUP.kget) is not None:
        raise ValueError('Harvester manages host memory. Use its V2 settings and maintenance tools.')
    setting = SETUP.kget(CAP.LH + '/settings/v2-data-engine')
    require = setting.get('metadata') or {}
    if not require.get('uid') or not require.get('resourceVersion') or setting.get('value') not in ('true', 'false'):
        raise ValueError('V2 setting identity or state is unavailable')
    lh_nodes = items(CAP.LH + '/nodes')
    if any(v.get('spec', {}).get('dataEngine') == 'v2' for v in items(CAP.LH + '/volumes')):
        raise ValueError('Move V2 volumes to V1 before disabling V2')
    if any(d.get('diskType') == 'block' for n in lh_nodes for d in (n.get('spec', {}).get('disks') or {}).values()):
        raise ValueError('Remove empty V2 disk registrations before disabling V2')
    if any(i.get('kind') in ('longhorn-v2-prepare', 'disk-v2-convert', 'longhorn-runtime', 'disk-allocation', 'host-os', 'platform-upgrade') + (() if cleaning else ('node-power',))
           and (i.get('status') not in SETUP.ops.TERMINAL or CONFLICTS.unresolved(i)) for i in SETUP.ops.stored()):
        raise ValueError('Finish active host, disk and component maintenance before disabling V2')
    nodes = items('/api/v1/nodes')
    if not live: return setting, nodes, [], []
    pods = items('/api/v1/pods')
    managers = items(CAP.LH + '/instancemanagers')
    names = [m['metadata']['name'] for m in managers if m.get('spec', {}).get('dataEngine') == 'v2']
    active = names + [p['metadata']['name'] for p in pods if p.get('metadata', {}).get('labels', {}).get('longhorn.io/data-engine') == 'v2']
    return setting, nodes, pods, active


def host(row, action='inspect', *, proof='', boot=''):
    source = WORKER.read_text(encoding='utf-8')
    expression = 'inspect(' + repr(row['uid']) + ')' if action == 'inspect' else 'stage(' + ','.join(map(repr, (row['uid'], proof, boot))) + ')'
    script = "python3 - <<'HOMESTEAD_MEMORY'\n" + source + '\nprint("RESULT " + json.dumps(' + expression + '))\nHOMESTEAD_MEMORY\n'
    out, err = HOST.run(row['node'], script, timeout=90, **({'change': 'Release V2 memory after restart'} if action == 'stage' else {}))
    try:
        return json.loads(next(line[7:] for line in out.splitlines() if line.startswith('RESULT ')))
    except (StopIteration, ValueError):
        import homestead_operations as OPS
        raise OPS.HostOutput(f"Host memory inspection did not finish on {row['node']}", (err or out)[-350:]) from None


def node_rows(nodes):
    result = []
    for n in nodes:
        meta, status = n.get('metadata', {}), n.get('status', {})
        if not meta.get('uid') or not status.get('nodeInfo', {}).get('bootID'):
            raise ValueError('Host identity is unavailable')
        result.append({'node': meta['name'], 'uid': meta['uid'], 'boot': status['nodeInfo']['bootID'],
                       'ready': any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in status.get('conditions', []))})
    return result


def review():
    existing = pending()
    if existing: return {'operation': public(existing)}
    context = _read_hosts()
    cfg = {'request_id': secrets.token_hex(12)}
    # Live free counters change as V2 works. Ownership, identity and policy are
    # pinned; live use is rechecked before any host policy write.
    return {**context, **cfg, 'capacity_token': REVIEW.issue(cfg, _context(context))}


def _read_hosts():
    """What a review shows and a start saves. It runs a script on each ready host
    (up to 90 s each), so never under the job store's lock."""
    setting, nodes, pods, active = inventory()
    rows = []
    for row in node_rows(nodes):
        try:
            if not row['ready']: raise ValueError('The host is unavailable, so its reservation is kept')
            memory = host(row)
            if memory['boot'] != row['boot']: raise ValueError('The host restarted while it was read')
            rows.append({**row, **memory})
        except (ValueError, OSError) as error:
            # A review the person asked for: its reason keeps what the host said.
            rows.append({**row, 'owned_pages': 0, 'phase': 'retained', 'reason': getattr(error, 'whole', str(error))})
    return {'setting_uid': setting['metadata']['uid'], 'enabled': setting['value'] == 'true', 'nodes': rows,
            'managers': active}


def _context(plan):
    return {'setting_uid': plan['setting_uid'], 'nodes': [{k: r.get(k) for k in ('node', 'uid', 'boot', 'proof', 'owned_pages', 'baseline', 'phase')} for r in plan['nodes']]}


def _already(body):
    """The saved clean-up, when this same approval started it; None without one."""
    existing = pending()
    if not existing: return None
    if existing['ref'].get('approval') != body.get('capacity_token'): raise ValueError('Open the saved V2 resource cleanup job')
    return public(existing)


def _require_unchanged(plan):
    """Refuse when what the start relies on changed while it read the hosts, by a
    fresh look at the cluster: five reads, none of a host."""
    setting, nodes, _, _ = inventory(live=False)
    changed = []
    if setting['metadata']['uid'] != plan['setting_uid']: changed.append('The V2 setting was replaced')
    elif (setting['value'] == 'true') != plan['enabled']:
        changed.append('V2 was turned ' + ('off' if plan['enabled'] else 'on'))
    read = {r['node']: r for r in plan['nodes']}
    now = {r['node']: r for r in node_rows(nodes)}
    for name in sorted({*read, *now}):
        if name not in now: changed.append(name + ' left the cluster')
        elif name not in read: changed.append(name + ' joined the cluster')
        elif now[name]['uid'] != read[name]['uid']: changed.append(name + ' was replaced')
        elif now[name]['boot'] != read[name]['boot']: changed.append(name + ' restarted')
    if changed: raise ValueError(', '.join(changed) + ' while Homestead read the hosts. Review it again.')


def start(body):
    if body.get('confirm_capacity') is not True: raise ValueError('Review and confirm V2 resource cleanup first')
    if saved := _already(body): return saved
    plan = _read_hosts()
    cfg = {'request_id': body.get('request_id'), 'capacity_token': body.get('capacity_token')}
    if not REVIEW.valid(cfg, _context(plan)):
        # The same request sent twice: the first may have saved its job meanwhile.
        if saved := _already(body): return saved
        if REVIEW.expired(cfg, _context(plan)):
            raise ValueError(f'The review is more than {REVIEW.TTL // 60} minutes old. Review it again.')
        unread = [f"{r['node']} ({r['reason'].rstrip('.')[:200]})" for r in plan['nodes'] if 'baseline' not in r]
        raise ValueError('The hosts or their memory changed since the review. '
                         + ('Not read this time: ' + '; '.join(unread) + '. ' if unread else '') + 'Review it again.')
    # Held from the checks until the job is saved, so nothing comes between them.
    # ops.start refuses a running disk change. A host's memory is compared with
    # the review again before the job changes that host.
    with SETUP.ops.transaction():
        if saved := _already(body): return saved
        _require_unchanged(plan)
        op = SETUP.ops.start(KIND, 'Turn off V2 and release its resources', {'kind': 'Cluster', 'name': 'longhorn'},
                            '/settings?tab=hardware', {**_context(plan), 'nodes': plan['nodes'], 'managers': plan['managers'],
                            'approval': body['capacity_token'], 'phase': 'stopping'}, 'Waiting for V2 to stop. Host memory is not changed.')
        return status(op['id'])


def public(item):
    return {**SETUP.ops._public(item), 'phase': item['ref']['phase'], 'nodes': item['ref']['nodes']}


def status(identity):
    item = next((i for i in SETUP.ops.stored() if i.get('id') == identity and i.get('kind') == KIND), None)
    if not item: raise ValueError('V2 cleanup job not found')
    return public(item)


class Refusal(ValueError):
    """A check that waiting can't clear: the job ends with it. Busy hosts, failed
    reads and host runs that didn't answer stay ordinary errors and are retried."""


STAGED = ('staging', 'restart-required')   # a host's RAM release may be on its next boot
# Set with this job's cordon, so a give-up only undoes a cordon that is still ours.
CORDONED_BY = 'homestead.io/cordoned-by'
_MARK = '/metadata/annotations/' + CORDONED_BY.replace('/', '~1')


# A host that has staged its RAM release can only move on after a restart: its worker
# says "complete" only once the boot differs (homestead_v2_memory_worker.inspect), and
# Kubernetes shows that boot here. So it is not asked again each round, for days,
# under the jobs lock, only now and then in case its receipt was changed by hand, and
# whenever a person presses Recheck (recheck).
INSPECT_EVERY = 600
_clock = time.time   # a seam for the tests


def _restart_awaited(row, boot):
    return (row.get('phase') == 'restart-required' and row.get('boot') == boot
            and _clock() - row.get('inspected_at', 0) < INSPECT_EVERY)


def _inspect(row):
    memory = host(row)
    row['inspected_at'] = _clock()
    return memory


def progress(item):
    if item.get('status') == 'failed': return 'failed', item.get('progress', 0), item.get('message', '')
    ref = item['ref']
    if ref.get('refused'): return _end_refused(item)
    setting, nodes, pods, active = inventory(cleaning=True)
    try:
        return _progress(item, setting, nodes, pods, active)
    except Refusal as error:
        # Retrying these kept V2 locked and the hosts cordoned for good.
        ref['refused'] = str(error); SETUP.ops.checkpoint(item)
        return _end_refused(item)


def _released(obj, memory):
    """The host restarted with the reviewed pool released, as kubelet reports it."""
    if not obj or obj.get('status', {}).get('nodeInfo', {}).get('bootID') != memory['boot']: return False
    capacity = RESOURCES.quantity(obj.get('status', {}).get('capacity', {}).get('hugepages-2Mi'), 'storage')
    return capacity == memory['baseline'] * 2097152


def _maintenance(node):
    return any(i.get('status') not in SETUP.ops.TERMINAL and (i.get('kind') == 'platform-upgrade' or
               i.get('kind') in ('host-os', 'node-power') and (i.get('ref') or {}).get('node') == node)
               for i in SETUP.ops.stored())


def _node(name):
    """The host's Node as it is now, or None when it no longer exists."""
    return next((n for n in items('/api/v1/nodes') if n['metadata']['name'] == name), None)


def _uncordon(item, row):
    """Undo this job's cordon on row's host, from a fresh read. None when that is
    settled (done, or the cordon is no longer ours); else why it is retried."""
    obj = _node(row['node'])
    meta = (obj or {}).get('metadata', {})
    if not obj or (meta.get('annotations') or {}).get(CORDONED_BY) != item['id']:
        row['cordoned'] = False
        if obj and obj.get('spec', {}).get('unschedulable'): row['left'] = 'cordoned again by something else'
        return None
    if obj.get('spec', {}).get('unschedulable') and _maintenance(row['node']):
        return 'host maintenance is active on it'
    try:
        SETUP.ksend('PATCH', '/api/v1/nodes/' + row['node'], [
            {'op': 'test', 'path': '/metadata/uid', 'value': row['uid']},
            {'op': 'test', 'path': '/metadata/resourceVersion', 'value': meta['resourceVersion']},
            {'op': 'test', 'path': _MARK, 'value': item['id']},
            {'op': 'remove', 'path': _MARK},
            # add, not replace: a host someone already uncordoned has no unschedulable field.
            {'op': 'add', 'path': '/spec/unschedulable', 'value': False}], ctype='application/json-patch+json')
    except (ValueError, OSError) as error:
        return 'allowing scheduling failed (' + str(error)[:120] + ')'
    row['cordoned'] = False
    return None


def _unmark(item, row):
    """After success the hosts stay cordoned for the person; only the mark goes."""
    try:
        obj = _node(row['node'])
        if obj and (obj['metadata'].get('annotations') or {}).get(CORDONED_BY) == item['id']:
            SETUP.ksend('PATCH', '/api/v1/nodes/' + row['node'], [
                {'op': 'test', 'path': '/metadata/uid', 'value': row['uid']},
                {'op': 'test', 'path': _MARK, 'value': item['id']},
                {'op': 'remove', 'path': _MARK}], ctype='application/json-patch+json')
    except (ValueError, OSError):
        pass   # a stale mark changes nothing: only this job reads its own mark


def _staged_note(row, obj, memory):
    """Why a staged host is still waited for, in words, or ''."""
    if memory['phase'] != 'complete': return ''
    boot = obj.get('status', {}).get('nodeInfo', {}).get('bootID')
    if boot != memory['boot']: return row['node'] + ': restarted, waiting for kubelet to report the new boot'
    pool = obj.get('status', {}).get('capacity', {}).get('hugepages-2Mi') or '0'
    return (row['node'] + ': restarted, but kubelet reports a different hugepage pool (' + pool + ') than reviewed ('
            + str(memory['baseline'] * 2) + 'Mi). Check the host\'s memory policy, restart it again, '
            'or uncordon it manually')


def _end_refused(item):
    """After a refusal: allow scheduling again on each host this job cordoned. A
    host whose RAM release is (or may be) staged keeps its cordon until an
    inspection shows it restarted and released, or that nothing was staged. The
    job fails with the refusal, letting go of V2, only once no host is staged
    and every cordon of its own is settled; until then it says what it waits for."""
    ref = item['ref']
    nodes = {n['metadata']['name']: n for n in items('/api/v1/nodes')}
    notes = []
    for row in ref['nodes']:
        if row.get('phase') not in STAGED: continue
        obj = nodes.get(row['node'])
        if obj is None:
            row.update(phase='complete', cordoned=False, left='no longer in the cluster, so there is nothing to release')
            continue
        if _restart_awaited(row, obj.get('status', {}).get('nodeInfo', {}).get('bootID')): continue
        try:
            memory = _inspect(row)
        except (ValueError, OSError) as error:
            import homestead_operations as OPS
            said = OPS.said_with_output(item, error)   # a host's output goes to the job's Log
            notes.append(said.rstrip('.')[:240] if getattr(error, 'output', None)
                         else f"{row['node']} was not inspected ({said[:200]})"); continue   # no receipt: it stays staged
        if memory['phase'] != 'complete' or _released(obj, memory):
            row.update(memory)
        else:
            notes.append(_staged_note(row, obj, memory))
    staged = [r['node'] for r in ref['nodes'] if r.get('phase') in STAGED]
    retried = []
    for row in ref['nodes']:
        if not row.get('cordoned') or row['node'] in staged: continue
        why = _uncordon(item, row)
        if why: retried.append(row['node'] + ' (' + why + ')')
    reason = ref['refused']
    if staged or retried:
        SETUP.ops.checkpoint(item)
        message = reason + '. Cleanup stopped'
        if staged: message += '. RAM release waits for a restart of ' + ', '.join(staged) + ', which stays cordoned until then'
        if notes: message += '. ' + '. '.join(n for n in notes if n)
        if retried: message += '. Uncordoning is retried on ' + '; '.join(retried)
        return 'running', item.get('progress', 0), message
    ref['phase'] = 'complete'; SETUP.ops.checkpoint(item)
    left = [r['node'] + ' (' + r['left'] + ')' for r in ref['nodes'] if r.get('left')]
    if left: reason += '. ' + '; '.join(left)
    return 'failed', item.get('progress', 0), reason


def _progress(item, setting, nodes, pods, active):
    ref = item['ref']
    if setting['metadata']['uid'] != ref['setting_uid']: raise Refusal('The V2 setting changed')
    if {(r['node'],r['uid']) for r in node_rows(nodes)} != {(r['node'],r['uid']) for r in ref['nodes']}:
        raise Refusal('The cluster hosts changed, so cleanup needs a new check')
    if setting['value'] == 'true':
        if ref['phase'] != 'stopping': raise Refusal('V2 was turned on again')
        ref['phase'] = 'waiting'; SETUP.ops.checkpoint(item)
        CAP.ksend('PATCH', CAP.LH + '/settings/v2-data-engine', [
            {'op': 'test', 'path': '/metadata/uid', 'value': setting['metadata']['uid']},
            {'op': 'test', 'path': '/metadata/resourceVersion', 'value': setting['metadata']['resourceVersion']},
            {'op': 'replace', 'path': '/value', 'value': 'false'}], ctype='application/json-patch+json')
        homestead_routes.forget('lhcap')
        return 'running', 10, 'V2 turned off. Waiting for its instance managers to stop.'
    live_pods = {p['metadata']['name'] for p in pods if p['metadata'].get('namespace') == 'longhorn-system'}
    if active or live_pods.intersection(ref['managers']):
        return 'running', 15, 'Waiting for the V2 instance managers to stop. The release of CPU and memory is not confirmed yet.'
    if any(not r['ready'] for r in node_rows(nodes)):
        return 'running', 20, 'Waiting for the hosts to return. Homestead does not assume an unavailable host released anything.'
    ref['phase'] = 'cleanup'
    current = {r['node']: r for r in node_rows(nodes)}
    waiting = False
    for row in ref['nodes']:
        if row.get('phase') in ('retained', 'complete') or not row.get('owned_pages'): continue
        node = current.get(row['node'])
        if not node or node['uid'] != row['uid']: raise Refusal('The host changed, so its memory is kept')
        if not node['ready']:
            waiting = True; continue
        if _restart_awaited(row, node['boot']):
            waiting = True; continue
        memory = _inspect(row)
        if memory['phase'] == 'complete':
            observed = next(n for n in nodes if n['metadata']['name'] == row['node'])
            capacity = RESOURCES.quantity(observed.get('status', {}).get('capacity', {}).get('hugepages-2Mi'), 'storage')
            if node['boot'] != memory['boot'] or capacity != memory['baseline'] * 2097152:
                waiting = True; continue
            row.update(memory); continue
        if memory['phase'] == 'restart-required':
            row.update(memory); waiting = True; continue
        if memory.get('proof') != row.get('proof') or memory['boot'] != row['boot']:
            raise Refusal('The host memory changed since the review, so the reservation is kept')
        requested = sum(RESOURCES.pod_request(p.get('spec', {}), 'hugepages-2Mi') for p in pods
                        if p.get('spec', {}).get('nodeName') == row['node'] and p.get('status', {}).get('phase') not in ('Succeeded', 'Failed'))
        if requested > row['baseline'] * 2097152:
            raise Refusal('Other apps request this host’s hugepages, so its reservation is kept')
        obj = next(n for n in nodes if n['metadata']['name'] == row['node'])
        # Prevent new placements while kubelet still advertises the old pool.
        if not obj.get('spec', {}).get('unschedulable'):
            row['cordoned'] = True; SETUP.ops.checkpoint(item)   # before the write: its answer can be lost
            SETUP.ksend('PATCH', '/api/v1/nodes/' + row['node'], [
                {'op': 'test', 'path': '/metadata/uid', 'value': row['uid']},
                {'op': 'test', 'path': '/metadata/resourceVersion', 'value': obj['metadata']['resourceVersion']},
                *([] if 'annotations' in obj['metadata'] else [{'op': 'add', 'path': '/metadata/annotations', 'value': {}}]),
                {'op': 'add', 'path': _MARK, 'value': item['id']},
                {'op': 'add', 'path': '/spec/unschedulable', 'value': True}], ctype='application/json-patch+json')
        # A workload can bind while the initial inventory is being read. Take
        # another complete read after cordoning, before changing boot policy.
        fresh = items('/api/v1/pods')
        if sum(RESOURCES.pod_request(p.get('spec', {}), 'hugepages-2Mi') for p in fresh
               if p.get('spec', {}).get('nodeName') == row['node'] and p.get('status', {}).get('phase') not in ('Succeeded', 'Failed')) > row['baseline'] * 2097152:
            raise Refusal('An app claimed hugepages during the review, so the memory is not changed')
        # An error from the stage run is no proof that nothing was staged.
        row['phase'] = 'staging'; SETUP.ops.checkpoint(item)
        row.update(host(row, 'stage', proof=row['proof'], boot=row['boot'])); waiting = True
        SETUP.ops.checkpoint(item)
        break
    if waiting:
        ref['phase'] = 'restart-required'; SETUP.ops.checkpoint(item)
        return 'running', 60, 'V2 stopped. Review a restart of each prepared host to release RAM. The hosts stay cordoned until they are uncordoned.'
    ref['phase'] = 'complete'; SETUP.ops.checkpoint(item)
    for row in ref['nodes']:
        if row.get('cordoned'): _unmark(item, row)
    retained = any(r.get('phase') == 'retained' or not r.get('owned_pages') for r in ref['nodes'])
    return 'succeeded', 100, 'V2 stopped. Its RAM was released' + ('. Reservations it did not make are kept (see the host details)' if retained else '')


def register(ops):
    # The hosts have their hugepages back once the job ends: the V2 engine on
    # Volumes shows it on its next refresh (#978).
    ops.RESOLVERS[KIND] = homestead_routes.drops_when_ended(progress, 'lhv2')
    ops.CANCEL_BLOCKS[KIND] = lambda item: 'Inspect saved V2 cleanup. A host may have memory changes awaiting restart.'


def recheck(identity):
    # It runs the job's own look: never beside the job's step, and without
    # the store's lock across its host scripts (#1734).
    with SETUP.ops.job_held(identity):
        item = next((i for i in SETUP.ops.stored() if i.get('id') == identity and i.get('kind') == KIND), None)
        if not item: raise ValueError('V2 cleanup job not found')
        # A person asked, and may just have changed something on a host: ask them all.
        for row in item['ref'].get('nodes', ()): row.pop('inspected_at', None)
        state, percent, message = progress(item)
        if state in homestead_routes.ENDED:
            homestead_routes.forget('lhv2')
        item.update(status=state, progress=percent, message=message)
        SETUP.ops.checkpoint(item)
        return public(item)


ROUTES = {
    ('GET', '/api/longhorn/v2/cleanup'): ('admin', lambda request: review()),
    ('POST', '/api/longhorn/v2/cleanup'): ('admin', lambda request: start(request.body)),
    ('POST', '/api/longhorn/v2/cleanup/recheck'): ('admin', lambda request: recheck(request.body.get('id'))),
    ('GET', '/api/longhorn/v2/cleanup/status'): ('admin', lambda request: status(request.query.get('id', [''])[0])),
}
