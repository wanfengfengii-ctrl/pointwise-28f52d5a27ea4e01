import json
import sqlite3

from archive_examples import stage_flexible_pair, stage_shortage
from tests.fixture import WorkbenchTestCase


class ArchiveTests(WorkbenchTestCase):
    def archive_release(self, proof, request, *, code=200):
        return self.post('/release', code=code, request_id=request,
                         edition_id=proof['edition_id'], proof_id=proof['proof_id'],
                         archive=True)

    def test_flexible_pair_starts_on_register_b(self):
        proofs = stage_flexible_pair(self)
        x = self.archive_release(proofs['X'], 'archive-X')
        y = self.archive_release(proofs['Y'], 'archive-Y')
        self.assertEqual('released', x['status'], x)
        self.assertEqual('released', y['status'], y)

        started_x = self.start_print(x['order'], confirmation='mount-X')
        self.assertEqual('started', started_x['status'], started_x)
        receipt_x = started_x['receipt']
        self.assertEqual(('B', 'FB', 'BX-B'), (receipt_x['register_id'],
                         receipt_x['front_trial_id'], receipt_x['back_trial_id']))
        self.assertEqual('B', self.get('/receipt', x['order']['order_id'])['order']['register_id'])

        started_y = self.start_print(y['order'], confirmation='mount-Y')
        receipt_y = started_y['receipt']
        self.assertEqual(('A', 'FA', 'BY-A'), (receipt_y['register_id'],
                         receipt_y['front_trial_id'], receipt_y['back_trial_id']))
        print(json.dumps({'archive_receipts': {'X': receipt_x, 'Y': receipt_y}}, sort_keys=True))

        again = self.archive_release(proofs['X'], 'archive-X-again')
        self.assertEqual({'status': 'pending', 'request_id': 'archive-X-again', 'order': None}, again)

        ordinary = self.release(proofs['X'], 'ordinary-X')
        self.assertEqual(('released', 'A'), (ordinary['status'], ordinary['order']['register_id']))

        self.void('FB')
        self.assertEqual(started_x, self.start_print(x['order'], confirmation='mount-X'))
        self.assertEqual(receipt_x, self.get('/receipt', x['order']['order_id'])['receipt'])

        self.trial(proofs['X'], 'FA2', 'L2', 'B')
        self.trial(proofs['X'], 'BX-B2', 'R2', 'B')
        resumed = self.archive_release(proofs['X'], 'archive-X-again')
        self.assertEqual('released', resumed['status'], resumed)

    def test_shortage_protects_first_release_order(self):
        proofs = stage_shortage(self)
        orders = {label: self.archive_release(proof, 'short-' + label)['order']
                  for label, proof in proofs.items()}
        statuses = {label: self.get('/receipt', order['order_id'])['status']
                    for label, order in orders.items()}
        self.assertEqual({'X': 'released', 'Y': 'released', 'Z': 'released'}, statuses)

        self.void('F1-2')
        statuses = {label: self.get('/receipt', order['order_id'])['status']
                    for label, order in orders.items()}
        self.assertEqual({'X': 'released', 'Y': 'recheck_required', 'Z': 'released'}, statuses)

        self.void('R1-2')
        statuses = {label: self.get('/receipt', order['order_id'])['status']
                    for label, order in orders.items()}
        self.assertEqual({'X': 'released', 'Y': 'recheck_required', 'Z': 'recheck_required'},
                         statuses)
        blocked = self.start_print(orders['Y'], confirmation='mount-Y')
        self.assertEqual({'status': 'recheck_required', 'order_id': orders['Y']['order_id'],
                          'receipt': None}, blocked)

        self.trial(proofs['X'], 'F1-new', 'L2')
        self.trial(proofs['X'], 'R2-new', 'R2')
        statuses = {label: self.get('/receipt', order['order_id'])['status']
                    for label, order in orders.items()}
        self.assertEqual({'X': 'released', 'Y': 'released', 'Z': 'released'}, statuses)

    def test_start_receipt_survives_loss_and_completion(self):
        proofs = stage_flexible_pair(self)
        x = self.archive_release(proofs['X'], 'keep-X')['order']
        y = self.archive_release(proofs['Y'], 'keep-Y')['order']
        first = self.start_print(x, confirmation='mount-X')['receipt']
        self.assertEqual(('B', 'FB', 'BX-B'), (first['register_id'], first['front_trial_id'],
                                               first['back_trial_id']))
        self.void('FB')
        self.void('BX-B')
        self.assertEqual(first, self.get('/receipt', x['order_id'])['receipt'])
        self.post('/finish', start_id=first['start_id'], good_count=9, waste_count=1)
        self.assertEqual('completed', self.get('/receipt', x['order_id'])['status'])
        self.assertEqual(first, self.get('/receipt', x['order_id'])['receipt'])
        still_held = self.archive_release(proofs['X'], 'after-complete')
        self.assertEqual('pending', still_held['status'], still_held)
        self.assertEqual('released', self.get('/receipt', y['order_id'])['status'])
        self.trial(proofs['X'], 'FB-new', 'L2', 'B')
        self.trial(proofs['X'], 'BX-B-new', 'R2', 'B')
        resumed = self.archive_release(proofs['X'], 'after-complete')
        self.assertEqual('released', resumed['status'], resumed)

    def test_archive_flag_and_parameter_conflicts(self):
        proofs = stage_flexible_pair(self)
        self.post('/release', code=400, request_id='bad', edition_id=proofs['X']['edition_id'],
                  proof_id=proofs['X']['proof_id'], archive='true')
        self.post('/release', code=400, request_id='bad', edition_id=proofs['X']['edition_id'],
                  proof_id=proofs['X']['proof_id'], archive=1)
        self.archive_release(proofs['X'], 'archive-X')
        self.post('/release', code=400, request_id='archive-X',
                  edition_id=proofs['X']['edition_id'], proof_id=proofs['X']['proof_id'])
        ordinary = self.release(proofs['Y'], 'ordinary-Y')['order']
        self.post('/release', code=400, request_id='ordinary-Y', archive=True,
                  edition_id=proofs['Y']['edition_id'], proof_id=proofs['Y']['proof_id'])
        self.assertEqual('A', ordinary['register_id'])

    def test_count_policy_prefers_more_orders(self):
        from release.archive import archive_candidates, protected_orders
        from printing.workbench import transaction

        proofs = stage_shortage(self)
        for label, proof in proofs.items():
            self.archive_release(proof, 'count-' + label)
        self.void('F1-2')
        self.void('R1-2')
        with transaction(self.database, write=False) as db:
            candidates = archive_candidates(db)
            protected = protected_orders(candidates, 'protect_count')
        self.assertEqual({'O-count-Y', 'O-count-Z'}, set(protected))

    def test_legacy_database_gains_archive_column(self):
        from artwork.edition import EditionStore
        from artwork.revisions import RevisionStore
        from printing.completion import CompletionStore
        from printing.receipts import ReceiptStore
        from printing.workbench import initialize_workbench, load_sample
        from release.orders import OrderStore
        from setup.paper import PaperStore
        from setup.proof_sheet import ProofStore
        from setup.registers import RegisterStore
        from trials.disposition import VoidStore
        from trials.record import TrialStore

        legacy = self.database.with_name('legacy.sqlite3')
        with sqlite3.connect(legacy) as db:
            for store in (RevisionStore, EditionStore, PaperStore, RegisterStore, ProofStore,
                          TrialStore, VoidStore, OrderStore, ReceiptStore, CompletionStore):
                db.execute(store.schema)
            db.execute('''CREATE TABLE release_requests (
                request_id TEXT PRIMARY KEY NOT NULL,
                edition_id TEXT NOT NULL,
                proof_id TEXT NOT NULL
            )''')
            db.execute('''CREATE TABLE sample_import (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1), version TEXT NOT NULL
            )''')
        self.assertEqual('songqiao-poster-v1', initialize_workbench(legacy, load_sample()))
        with sqlite3.connect(legacy) as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(release_requests)')]
        self.assertEqual(['request_id', 'edition_id', 'proof_id', 'archive'], columns)
