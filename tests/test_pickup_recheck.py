import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from dentroute.desk import CourierDesk
from dentroute.gateway import CONFLICTS
from dentroute.schema import ContractError, HandoffInquiry, RouteReview
from dentroute.courier_routes import service as inventory
from dentroute.courier_routes import retrieval as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data'
                   / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))


def same_hub_line():
    """A new dispatchable line at clinic-hub whose words never appear in the query."""
    return {
        'ref': 'replacement-e', 'label': '新开午间专线', 'group': 'north',
        'field': '全新走廊，旧词条完全没有的措辞', 'keywords': ['brand-new-corridor'],
        'location_code': 'focus-a', 'starts': 19700, 'ends': None, 'quality': 0.9,
        'hub': 'clinic-hub', 'pickup_starts': 20000, 'handoff_by': 20100,
        'custody': ['chain'], 'route_duration': 10.0, 'tray_positions': 3.0,
        'temperature_band': 21.0, 'signed_stops': 2.0, 'corridor_walk': 4.0,
        'vehicle_margin': 8.0, 'route_drift': 5.0, 'pack_time': 7.0,
        'release_clock': 4.0, 'remaining_handoff': 16.0, 'shuttle_wait': 5.0,
        'tamper_seals': 2.0, 'lab_gates': 3.0, 'turning_space': 40.0,
        'chain_grade': 3.0, 'freezer_pending': 0, 'handoff_agents': 2.0,
        'return_delay': 8.0, 'lockdown_reach': 2.0,
    }


class TestSamePointRecheck(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.desk = CourierDesk(Path(self.root.name) / 'recheck.sqlite')
        self.desk.publish(DATA['seed'])
        self.threaded = DATA['demand'] | {'thread': 'conv-1'}

    def test_recheck_carries_over_the_confirmed_pickup_point(self):
        first = self.desk.lookup(self.threaded)
        reply = self.desk.lookup(self.threaded | {'recheck': True, 'at': 20002})
        note = reply['context']['recheck']
        self.assertEqual(note['picks_up_request'], first['request'])
        self.assertEqual(note['pickup_point'], 'clinic-hub')
        self.assertEqual(note['at'], DATA['demand']['at'])
        self.assertEqual({item['ref'] for item in reply['result']}, {'replacement-a'})
        self.assertTrue(all(tuple(item['recall']) == ('pickup_point',) for item in reply['result']))

    def test_recheck_recalls_new_lines_from_the_live_catalogue(self):
        self.desk.lookup(self.threaded)
        self.desk.publish({'command': 'add-new-line', 'expected': 1, 'reason': '新增同点班次',
                           'operations': {'courier_routes': [same_hub_line()]}})
        reply = self.desk.lookup(self.threaded | {'recheck': True, 'at': 20003})
        self.assertIn('replacement-e', [item['ref'] for item in reply['result']])
        self.assertEqual(reply['context']['recall'], {'pickup_point': 'clinic-hub', 'same_point': 2})

    def test_recheck_does_not_follow_a_repointed_glossary(self):
        # TRAP-54 family: a glossary change may repoint ordinary words, but a same-point
        # recheck recalls by the confirmed hub rather than the rewritten query terms.
        self.desk.lookup(self.threaded)
        self.desk.publish({'command': 'add-new-line', 'expected': 1, 'reason': '新增同点班次',
                           'operations': {'courier_routes': [same_hub_line()]}})
        self.desk.publish({'command': 'repoint-lexicon', 'expected': 2, 'reason': '词典改指别处',
                           'operations': {'handoff_terms': [
                               dict(DATA['seed']['operations']['handoff_terms'][0],
                                    expansions=['auxiliary-routing'])]}})
        reply = self.desk.lookup(self.threaded | {'recheck': True, 'at': 20004})
        refs = {item['ref'] for item in reply['result']}
        self.assertEqual(refs, {'replacement-a', 'replacement-e'})
        self.assertNotIn('replacement-b', refs)

    def test_recheck_without_thread_is_rejected(self):
        with self.assertRaises(ContractError) as seen:
            self.desk.lookup(DATA['demand'] | {'recheck': True, 'thread': None})
        self.assertEqual(seen.exception.code, 'recheck_requires_thread')

    def test_thread_without_confirmed_point_asks_for_confirmation(self):
        orphan = DATA['demand'] | {'thread': 'conv-2', 'facts': {}, 'recheck': True}
        with self.assertRaises(ContractError) as seen:
            self.desk.lookup(orphan)
        self.assertEqual(seen.exception.code, 'pickup_confirmation_required')

    def test_empty_prior_inquiry_blocks_the_follow_up(self):
        # Looking elsewhere and finding no dispatchable shift means the next recheck
        # cannot carry the dead-end pickup point over silently.
        elsewhere = DATA['demand'] | {
            'thread': 'conv-3', 'at': 20005, 'query': 'unrelated wording',
            'facts': {'pickup_from': 'no-such-hub'}}
        self.assertEqual(self.desk.lookup(elsewhere)['result'], [])
        with self.assertRaises(ContractError) as seen:
            self.desk.lookup(elsewhere | {'recheck': True, 'at': 20006})
        self.assertEqual(seen.exception.code, 'pickup_confirmation_required')

    def test_naming_another_point_on_recheck_asks_for_confirmation(self):
        self.desk.lookup(self.threaded)
        redirected = self.threaded | {
            'recheck': True, 'at': 20006,
            'facts': dict(self.threaded['facts'], pickup_from='lab-b')}
        with self.assertRaises(ContractError) as seen:
            self.desk.lookup(redirected)
        self.assertEqual(seen.exception.code, 'pickup_confirmation_required')

    def test_recheck_anchors_corridors_to_the_inherited_point(self):
        self.desk.lookup(self.threaded)
        facts = {k: v for k, v in self.threaded['facts'].items() if k != 'pickup_from'}
        reply = self.desk.lookup(self.threaded | {'recheck': True, 'at': 20006, 'facts': facts})
        self.assertTrue(reply['result'])
        self.assertEqual(reply['context']['recheck']['pickup_point'], 'clinic-hub')

    def test_conversation_is_isolated_per_actor_and_scope(self):
        self.desk.lookup(self.threaded)
        for override in ({'actor': 'partner'}, {'scope': 'north-desk'}):
            with self.assertRaises(ContractError) as seen:
                self.desk.lookup(self.threaded | {'recheck': True, 'at': 20007} | override)
            self.assertEqual(seen.exception.code, 'pickup_confirmation_required')

    def test_confirmation_conflict_uses_409_semantics(self):
        self.assertIn('pickup_confirmation_required', CONFLICTS)


class TestSamePointRecallUnit(TestCase):
    def test_only_rows_serving_the_confirmed_hub_are_recalled(self):
        rows = DATA['seed']['operations']['courier_routes']
        request = DATA['demand'] | {'thread': 'conv-1', 'recheck': True}
        frame = RouteReview(HandoffInquiry.parse(request),
                            recheck={'pickup_point': 'clinic-hub'})
        inventory.evaluate(frame, rows)
        self.assertEqual(set(frame.relay_offers), {'replacement-a'})
        offer = next(iter(frame.relay_offers.values()))
        self.assertEqual(tuple(offer.custody_details['recall']), ('pickup_point',))
        self.assertIn('same_pickup_point', dict(offer.votes))
