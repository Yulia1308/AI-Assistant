"""Связи между наблюдениями из разных статей без переноса исходных строк."""

from collections import defaultdict
from itertools import combinations
import json

from .model_builder import regime_params


def _label(value):
    return ' '.join(str(value or '').casefold().split())


def compatible(left, right, a=None, b=None):
    for key in ('method', 'coating_material', 'substrate_material', 'layer'):
        x, y = (_label(row.get(key)) for row in (left, right))
        if x and y and x != y and 'не указано' not in (x, y):
            return False
    a = regime_params(left) if a is None else a
    b = regime_params(right) if b is None else b
    left_details, right_details = (_normalized_details(row) for row in (left, right))
    for key in a.keys() & b.keys():
        if a[key][1] != b[key][1] or round(a[key][0], 6) != round(b[key][0], 6):
            return False
        x, y = left_details.get(key, {}), right_details.get(key, {})
        for field in ('min', 'max', 'gas'):
            if x.get(field) is not None and y.get(field) is not None and x[field] != y[field]:
                return False
    return True


def _normalized_details(row):
    source = row.get('params_norm_json') or row.get('params_norm') or {}
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except ValueError:
            return {}
    return source if isinstance(source, dict) else {}


def candidates(rows):
    buckets = defaultdict(list)
    for row in rows:
        key = tuple(_label(row.get(k)) for k in ('method', 'coating_material'))
        if all(key) and row.get('doc_id') and row.get('source_kind') != 'own' and not row.get('rejected'):
            buckets[key].append((row, regime_params(row)))
    for bucket in buckets.values():
        for (left, a), (right, b) in combinations(bucket, 2):
            if left['doc_id'] == right['doc_id']:
                continue
            bases = [_label(row.get('substrate_material')) for row in (left, right)]
            if all(bases) and bases[0] != bases[1]:
                continue
            common = a.keys() & b.keys()
            if not common:
                continue
            if not compatible(left, right, a, b):
                continue
            complete = a.keys() == b.keys() and all(bases)
            yield left['regime_id'], right['regime_id'], bool(complete)


def groups(conn, *, same_experiment=False):
    condition = ' WHERE same_experiment = 1' if same_experiment else ''
    links = defaultdict(set)
    for a, b in conn.execute(
        'SELECT a.regime_id, b.regime_id FROM regime_source_links l '
        'JOIN spray_regimes a ON a.regime_id=l.left_id '
        'JOIN spray_regimes b ON b.regime_id=l.right_id' + condition
    ):
        links[a].add(b)
        links[b].add(a)
    result = {}
    for start in links:
        if start in result:
            continue
        members = set()
        pending = [start]
        while pending:
            item = pending.pop()
            if item not in members:
                members.add(item)
                pending.extend(links[item] - members)
        ordered = sorted(members)
        result.update((item, ordered) for item in ordered)
    return result


def mark_observations(conn, rows):
    linked = groups(conn)
    repeated = groups(conn, same_experiment=True)
    for row in rows:
        rid = row['regime_id']
        if rid in linked:
            row['related_regime_ids'] = linked[rid]
            row['experiment_id'] = repeated.get(rid, [rid])[0]
    return rows
