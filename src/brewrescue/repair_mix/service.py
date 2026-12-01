from dataclasses import replace

from ..model import ContractError
from ..part_demand.service import classify_pool, load as load_demand, waitlist as build_waitlist
from .contracts import DisplayPolicy, demand_limit, surviving
from .mix import configure, decide


def validate(policy):
    return configure(DisplayPolicy.load(policy))


def tagged(candidates, demand):
    """Attach the revised-demand reading to each candidate and drop unqualified rows."""
    kinds, excluded = classify_pool(candidates, demand)
    if demand is None:
        return [replace(hit, demand='exact') for hit in candidates], excluded
    kept = []
    for hit in candidates:
        kind = kinds.get(hit.key)
        if not kind:
            continue
        note = {'type': 'part_demand', 'demand': demand.id, 'kind': kind, 'part': hit.row['attributes'].get('part')}
        kept.append(replace(hit, demand=kind, evidence=(*hit.evidence, note)))
    return kept, excluded


def choose(snapshot, request, cohort, candidates):
    plan = DisplayPolicy.load(snapshot.policy)
    policy = configure(plan)
    demand = load_demand(snapshot.policy)
    qualified, unmet = tagged(candidates, demand)
    eligible = surviving(qualified, plan)
    limit = demand_limit(request, plan)
    if request.cursor and not getattr(policy, 'pageable', False):
        raise ContractError('PAGING_UNSUPPORTED')
    out = decide(snapshot, request, cohort, eligible, limit, policy)
    out['below_floor'] = len(qualified)-len(eligible)
    out['demand_filtered'] = unmet
    if demand is not None:
        out['demand'] = {'id': demand.id, 'revision': demand.revision,
                         'required': demand.required, 'substitutes': list(demand.substitutes)}
        out['waitlist'] = build_waitlist(qualified, out['items'], demand)
    else:
        out['waitlist'] = []
    out.setdefault('status', 'ready' if out['items'] else 'no_match')
    return out


def choose_with_metrics(snapshot, request, cohort, candidates):
    from .contracts import selection_metrics
    decision = choose(snapshot, request, cohort, candidates)
    demand = load_demand(snapshot.policy)
    qualified, _ = tagged(candidates, demand)
    pool = surviving(qualified, DisplayPolicy.load(snapshot.policy))
    groups = selection_metrics(pool, decision['items']) | {
        'exact_eligible': sum(hit.demand == 'exact' for hit in pool),
        'substitute_eligible': sum(hit.demand == 'substitute' for hit in pool)}
    return decision | {'selection_metrics': groups}
