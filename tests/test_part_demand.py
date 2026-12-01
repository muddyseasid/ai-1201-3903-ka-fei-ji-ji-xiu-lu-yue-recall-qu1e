from dataclasses import replace
import json

from brewrescue.model import Candidate, Conflict, ContractError, Request, record
from brewrescue.part_demand.contracts import PartDemand, WaitlistRef
from brewrescue.part_demand.service import classify, redeem, waitlist
from brewrescue.repair_mix.service import choose_with_metrics
from brewrescue.technician_load.contracts import Cohort
from tests.fixture import Base, DATA, QUERY


def item(key, part, ends=15000, group='onsite', fit='duoboiler', revision=1):
    return record({
        'key': key, 'revision': revision, 'title': f'{part}到店更换', 'group': group,
        'tags': ['蒸汽阀'], 'facets': {'class': '急修'}, 'starts': 11000, 'ends': ends,
        'attributes': {'part': part, 'fit': fit, 'capacity': 2, 'arrival_minutes': 10,
                       'connectors': ['r12'], 'spare_adapters': ['coupler12']},
    })


DEMAND = PartDemand('svc-1', 2, '阀芯', ('密封圈',), 'duoboiler')


class TestDemandReading(Base):
    def test_core_and_seal_both_qualify_whole_valve_does_not(self):
        self.assertEqual(classify(item('c', '阀芯'), DEMAND), 'exact')
        self.assertEqual(classify(item('s', '密封圈'), DEMAND), 'substitute')
        self.assertEqual(classify(item('whole', '整阀'), DEMAND), '')
        self.assertEqual(classify(item('plain', ''), DEMAND), '')

    def test_withdrawn_whole_valve_cannot_support_selection(self):
        self.assertEqual(classify(item('first', '整阀'), DEMAND), '')

    def test_other_machine_fit_is_not_interchangeable(self):
        self.assertEqual(classify(item('c', '阀芯', fit='single'), DEMAND), '')

    def test_unregistered_machine_fit_cannot_be_confirmed(self):
        missing = record({'key': 'c', 'title': 't', 'starts': 0, 'ends': 20000,
                          'attributes': {'part': '阀芯', 'capacity': 1}})
        self.assertEqual(classify(missing, DEMAND), '')

    def test_one_qualified_kind_is_enough_for_waitlist(self):
        core = Candidate('core', item('core', '阀芯'), 1.0, source='fusion')
        seal = Candidate('seal', item('seal', '密封圈'), .5, source='fusion')
        whole = Candidate('whole', item('whole', '整阀'), .9, source='fusion')
        entries = waitlist([core, seal, whole], [], DEMAND)
        self.assertEqual([(entry['key'], entry['kind']) for entry in entries],
                         [('core', 'exact'), ('seal', 'substitute')])

    def test_only_a_seal_still_qualifies(self):
        seal = Candidate('seal', item('seal', '密封圈'), .4, source='fusion')
        entries = waitlist([seal], [], DEMAND)
        self.assertEqual([(entry['key'], entry['kind']) for entry in entries],
                         [('seal', 'substitute')])


class TestSelectionOrder(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        base = self.desk.catalog.read()
        policy = json.loads(json.dumps(base.policy))
        policy['demand'] = {'id': 'svc-1', 'revision': 2, 'required': '阀芯',
                            'substitutes': ['密封圈'], 'fit': 'duoboiler'}
        self.snapshot = replace(base, policy=policy)
        self.request = Request.parse({**QUERY, 'limit': 2})

    def hit(self, key, part, relevance=1.0, revision=1, group='onsite'):
        return Candidate(key, item(key, part, revision=revision, group=group), relevance, source='fusion')

    def test_exact_core_precedes_substitute(self):
        core = self.hit('core', '阀芯', .6)
        seal = self.hit('seal', '密封圈', 1.0, group='depot')
        out = choose_with_metrics(self.snapshot, self.request, Cohort(), [seal, core])
        self.assertEqual([row['key'] for row in out['items']], ['core', 'seal'])
        self.assertEqual([row['demand'] for row in out['items']], ['exact', 'substitute'])

    def test_quota_squeeze_waitlists_the_substitute(self):
        core = self.hit('core', '阀芯', .6)
        seal = self.hit('seal', '密封圈', 1.0)
        request = Request.parse({**QUERY, 'limit': 1})
        out = choose_with_metrics(self.snapshot, request, Cohort(), [seal, core])
        self.assertEqual([row['key'] for row in out['items']], ['core'])
        self.assertEqual([entry['key'] for entry in out['waitlist']], ['seal'])
        self.assertEqual(out['waitlist'][0]['kind'], 'substitute')

    def test_waitlist_keeps_core_ahead_of_seal(self):
        core = self.hit('core', '阀芯', .6, group='depot')
        spare = self.hit('spare', '阀芯', .4, group='bench')
        seal = self.hit('seal', '密封圈', 1.0)
        request = Request.parse({**QUERY, 'limit': 1})
        out = choose_with_metrics(self.snapshot, request, Cohort(), [seal, spare, core])
        self.assertEqual([row['key'] for row in out['items']], ['core'])
        self.assertEqual([entry['kind'] for entry in out['waitlist']], ['exact', 'substitute'])

    def test_unqualified_rows_are_counted_not_shown(self):
        out = choose_with_metrics(self.snapshot, self.request, Cohort(),
                                  [self.hit('core', '阀芯'), self.hit('whole', '整阀')])
        self.assertEqual([row['key'] for row in out['items']], ['core'])
        self.assertEqual(out['demand_filtered'], {'PART_DEMAND_UNMET': 1})
        self.assertEqual(out['selection_metrics']['exact_eligible'], 1)


class TestWaitlistToken(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        demand = json.loads(json.dumps(self.desk.catalog.read().policy))
        demand['demand'] = {'id': 'svc-1', 'revision': 1, 'required': '阀芯',
                            'substitutes': ['密封圈'], 'fit': 'duoboiler'}
        self.desk.catalog.promote({'expected_epoch': 1, 'policy': demand})
        self.view = self.desk.catalog.read()
        self.demand = PartDemand.load(self.view.policy['demand'])

    def token(self, kind='substitute', key='seal'):
        return WaitlistRef(self.demand.digest(), key, 1, kind).token()

    def test_current_token_redeems(self):
        rows = {'seal': item('seal', '密封圈')}
        self.assertEqual(redeem(self.token(), self.demand, rows)['kind'], 'substitute')

    def test_invalidated_demand_refuses_old_token(self):
        revised = replace(self.demand, revision=2)
        with self.assertRaisesRegex(Conflict, 'WAITLIST_DEMAND_INVALIDATED'):
            redeem(self.token(), revised, {'seal': item('seal', '密封圈')})

    def test_withdrawn_demand_refuses_old_token(self):
        with self.assertRaisesRegex(Conflict, 'WAITLIST_DEMAND_INVALIDATED'):
            redeem(self.token(), None, {'seal': item('seal', '密封圈')})

    def test_revised_row_is_stale(self):
        with self.assertRaisesRegex(Conflict, 'STALE_WAITLIST'):
            redeem(self.token(), self.demand, {'seal': item('seal', '密封圈', revision=2)})

    def test_live_hold_withdraws_waitlist_entry(self):
        with self.assertRaisesRegex(Conflict, 'WAITLIST_ENTRY_WITHDRAWN'):
            redeem(self.token(), self.demand, {'seal': item('seal', '密封圈')},
                   {'seal': {'blocked': True}})

    def test_malformed_token_is_rejected(self):
        with self.assertRaisesRegex(Exception, 'MALFORMED_WAITLIST'):
            redeem('not-a-token', self.demand, {})

    def test_token_of_other_reading_is_refused(self):
        # A token issued while the requirement was still an exact core must not be
        # redeemed once the demand is re-read as an allowed substitute.
        exact = WaitlistRef(self.demand.digest(), 'seal', 1, 'exact').token()
        with self.assertRaisesRegex(ContractError, 'WAITLIST_KIND_CHANGED'):
            redeem(exact, self.demand, {'seal': item('seal', '密封圈')})
