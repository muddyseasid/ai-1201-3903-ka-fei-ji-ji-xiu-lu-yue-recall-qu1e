from collections import Counter

from ..model import Conflict, ContractError, text
from .contracts import PartDemand, WaitlistRef


def load(policy):
    raw = policy.get('demand')
    return PartDemand.load(raw) if raw is not None else None


def validate(policy):
    return load(policy)


def part_of(row):
    value = row['attributes'].get('part')
    return value.strip() if isinstance(value, str) else ''


def classify(row, demand):
    """Return exact, substitute or '' for the revised demand.

    A withdrawn whole-valve entry can never support the revised core demand: it is
    neither the required core nor an allowed substitute, so it simply does not
    qualify.  When the demand is scoped to a machine fit, a row must carry the
    same fit; an unregistered fit cannot be confirmed and is therefore excluded.
    """
    if demand is None:
        return 'exact'
    if demand.fit:
        fit = row['attributes'].get('fit')
        if not isinstance(fit, str) or fit.strip() != demand.fit:
            return ''
    part = part_of(row)
    if part == demand.required:
        return 'exact'
    if part in demand.substitutes:
        return 'substitute'
    return ''


def classify_pool(candidates, demand):
    kinds = {}
    excluded = Counter()
    for hit in candidates:
        kind = classify(hit.row, demand)
        if kind:
            kinds[hit.key] = kind
        else:
            excluded['PART_DEMAND_UNMET'] += 1
    return kinds, dict(excluded)


def waitlist(candidates, shown, demand):
    """Every qualified piece that was not displayed becomes a waitlist entry.

    One qualified piece is enough to enter the waitlist, whether it is the exact
    core or an allowed substitute.  Tokens bind the demand digest and the row
    revision so a later revision (or a withdrawn whole-valve request) cannot
    silently reuse them.  Exact cores queue ahead of substitutes so a seal ring
    filling the display quota never pushes a core-capable entry to the back.
    """
    if demand is None:
        return []
    from ..repair_mix.contracts import canonical_order
    digest = demand.digest()
    visible = {item['key'] for item in shown}
    entries = []
    for order, hit in enumerate(canonical_order(candidates)):
        if hit.key in visible:
            continue
        kind = classify(hit.row, demand)
        if not kind:
            continue
        ref = WaitlistRef(digest, hit.key, hit.row['revision'], kind)
        entries.append(((0 if kind == 'exact' else 1, order),
                        {'token': ref.token(), 'key': hit.key, 'revision': hit.row['revision'],
                         'kind': kind, 'title': hit.row['title']}))
    entries.sort(key=lambda pair: pair[0])
    return [entry for _, entry in entries]


def redeem(value, demand, rows, holds=None):
    ref = WaitlistRef.parse(text(value, 'waitlist token', 400))
    if demand is None or ref.demand != demand.digest():
        # The revised demand replaced the whole-valve request or moved to a new
        # revision; tokens issued under it are no longer admissible.
        raise Conflict('WAITLIST_DEMAND_INVALIDATED')
    row = rows.get(ref.key)
    if row is None:
        raise Conflict('WAITLIST_ENTRY_WITHDRAWN')
    if (holds or {}).get(ref.key, {}).get('blocked'):
        raise Conflict('WAITLIST_ENTRY_WITHDRAWN')
    if row['revision'] != ref.revision:
        raise Conflict('STALE_WAITLIST')
    kind = classify(row, demand)
    if not kind:
        raise Conflict('WAITLIST_PART_WITHDRAWN')
    if kind != ref.kind:
        raise ContractError('waitlist', 'WAITLIST_KIND_CHANGED')
    return {'key': ref.key, 'revision': ref.revision, 'kind': kind,
            'demand': demand.id, 'part': part_of(row)}
