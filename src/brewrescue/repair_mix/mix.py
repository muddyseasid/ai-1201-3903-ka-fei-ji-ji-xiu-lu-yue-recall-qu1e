from collections import Counter
from dataclasses import dataclass

from ..model import ContractError, integer, mapping, number
from .contracts import canonical_order, render


@dataclass(frozen=True)
class Diversity:
    group_cap: int
    similarity: float
    urgency: float
    horizon: int
    reserves: dict
    exact_first: bool = True


def configure(rule):
    layout = rule.settings
    reserve = mapping(layout.get('reserves', {}), 'reserves')
    exact_first = layout.get('exact_first', True)
    if type(exact_first) is not bool:
        raise ContractError('exact_first', 'BOOLEAN_REQUIRED')
    return Diversity(integer(layout.get('group_cap', 2), 'group_cap', 1, 15),
                     number(layout.get('redundancy', .24), 'redundancy', 0, 2),
                     number(layout.get('urgency', .2), 'urgency', 0, 2),
                     integer(layout.get('horizon', 7200), 'horizon', 1, 86400),
                     {key: integer(slots,'reserved slots',1,10) for key,slots in reserve.items()},
                     exact_first)


def similarity(row, previous):
    tags = set(row['tags'])
    other = set(previous['tags'])
    shared = tags | other
    return len(tags & other)/len(shared) if shared else 0.0


def demand_tier(candidate):
    if candidate.demand == 'exact':
        return 0
    if candidate.demand == 'substitute':
        return 1
    return 2


def preferred(candidate, picks, at, rule):
    clock = max(0, candidate.row['ends']-at)
    time_value = max(0, 1-clock/rule.horizon)
    redundancy = max((similarity(candidate.row, chosen.row) for chosen in picks), default=0)
    return candidate.score + rule.urgency*time_value - rule.similarity*redundancy


def rank_key(candidate, picks, at, rule):
    """Exact core always precedes an allowed substitute when both are qualified.

    Keeping the exact piece ahead holds the revised reading, while substitutes
    still fill the remaining quota instead of being squeezed out entirely.
    """
    tier = demand_tier(candidate) if rule.exact_first else 0
    return (tier, -preferred(candidate, picks, at, rule), candidate.key)


def marginal_detail(hit, preceding, at, rule):
    elapsed = hit.row['ends'] - at
    strongest = max((similarity(hit.row, previous.row) for previous in preceding), default=0)
    return {'ranking_position':len(preceding)+1, 'similarity_to_shown':round(strongest,7),
            'remaining_seconds':max(0,elapsed), 'adjusted_rank_score':round(preferred(hit,preceding,at,rule),7),
            'demand_tier':demand_tier(hit)}


def reserve_report(available, displayed, spending, rule):
    state = Counter(hit.row['group'] for hit in available)
    target = set(state) | set(rule.reserves)
    metrics = {}
    for group in sorted(target):
        reserve = rule.reserves.get(group,0)
        present = state[group]
        observed = spending[group]
        expired_capacity = max(0,present-observed)
        gap = max(0,reserve-observed)
        if gap and not present:
            condition = 'NO_CANDIDATES'
        elif gap:
            condition = 'LIMITED_BY_REMAINING_SLOTS'
        else:
            condition = 'COVERED'
        metrics[group] = {'available':present,'shown':observed,'available_unshown':expired_capacity,
                          'reserve':reserve,'reserve_gap':gap,'state':condition}
    return {'groups':metrics,'returned':len(displayed),
            'coverage_fraction':round(len(spending)/len(state),7) if state else None,
            'concentration':round(sum(count**2 for count in spending.values())/len(displayed)**2,7) if displayed else None}


def constrained_order(allowed, counts, rule, left):
    deficits = {group for group,total in rule.reserves.items() if counts[group] < min(total,rule.group_cap)}
    quota = [member for member in allowed if member.row['group'] in deficits]
    held = sum(rule.reserves[group]-counts[group] for group in deficits)
    if not quota:
        return allowed
    if held < left:
        return allowed
    return quota


def decide(snapshot, request, cohort, pool, limit, rule):
    visible = canonical_order(pool)
    kept, history = [], []
    groups = Counter()
    while visible and len(kept) < limit:
        allowed = [hit for hit in visible if groups[hit.row['group']] < rule.group_cap]
        if not allowed:
            break
        allowed = constrained_order(allowed,groups,rule,limit-len(kept))
        chosen = min(allowed, key=lambda hit: rank_key(hit, kept, request.at, rule))
        trace = marginal_detail(chosen,kept,request.at,rule)
        history.append(render(chosen) | trace)
        kept.append(chosen)
        visible.remove(chosen)
        groups[chosen.row['group']] += 1
    unmet = {group: count-groups[group] for group,count in rule.reserves.items() if groups[group] < count}
    residual = Counter(hit.row['group'] for hit in visible)
    achievable = sum(min(n, max(0,rule.group_cap-groups[group])) for group,n in residual.items())
    reason = 'limit_reached' if len(kept)==limit else 'groups_exhausted' if visible else 'pool_exhausted'
    batch_left = {'available_slots':achievable,'stopped_by':reason}
    return {'items': history, 'group_counts': dict(groups), 'unfilled_reserves': unmet, 'remaining':batch_left, 'coverage':reserve_report(pool,kept,groups,rule),
            'omitted_by_group_limit': sum(groups[item.row['group']]>=rule.group_cap for item in visible)}
