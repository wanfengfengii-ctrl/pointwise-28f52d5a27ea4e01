"""Archive (留样) handling: exclusive sample reservations between archive orders.

Only archive orders compete for samples.  An archive order stays flexible about
its register until it is actually started; at release time it only has to fit
into a joint assignment together with every other currently released archive
order.  Samples used by an already started archive order stay occupied even
after the order completes, and voiding or supplementing samples never releases
them.
"""
from dataclasses import dataclass
from itertools import combinations
import sqlite3

from release.orders import OrderStore
from release.qualification import WitnessPair
from setup.proof_sheet import ProofStore
from trials.conditions import resolve_trial_condition
from trials.evidence import TrialWitness, eligible_witnesses

# Unified arbitration rule for the whole workshop: when the already released but
# not yet started archive orders cannot all be kept, the earliest first-release
# order is protected first (优先保先放行单).
ARCHIVE_SHORTAGE_POLICY = 'protect_first'


@dataclass(frozen=True)
class ArchiveRecord:
    order_id: str
    request_id: str
    proof_id: str
    archive_register_id: str
    front_trial_id: str
    back_trial_id: str
    release_seq: int


class ArchiveStore:
    schema = '''CREATE TABLE IF NOT EXISTS archive_orders (
        order_id TEXT PRIMARY KEY NOT NULL REFERENCES print_orders(order_id),
        request_id TEXT NOT NULL UNIQUE REFERENCES release_requests(request_id),
        proof_id TEXT NOT NULL REFERENCES proof_sheets(proof_id),
        archive_register_id TEXT NOT NULL,
        front_trial_id TEXT NOT NULL REFERENCES trials(trial_id),
        back_trial_id TEXT NOT NULL REFERENCES trials(trial_id),
        release_seq TEXT NOT NULL CHECK (CAST(release_seq AS INTEGER) > 0),
        CHECK (front_trial_id <> back_trial_id)
    )'''
    columns = ('order_id, request_id, proof_id, archive_register_id, '
               'front_trial_id, back_trial_id, release_seq')

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    @staticmethod
    def _record(row) -> ArchiveRecord | None:
        if row is None:
            return None
        return ArchiveRecord(row[0], row[1], row[2], row[3], row[4], row[5], int(row[6]))

    def get(self, order_id: str) -> ArchiveRecord | None:
        row = self.db.execute(
            f'SELECT {self.columns} FROM archive_orders WHERE order_id = ?', (order_id,),
        ).fetchone()
        return self._record(row)

    def get_by_request(self, request_id: str) -> ArchiveRecord | None:
        row = self.db.execute(
            f'SELECT {self.columns} FROM archive_orders WHERE request_id = ?', (request_id,),
        ).fetchone()
        return self._record(row)

    def all(self) -> tuple[ArchiveRecord, ...]:
        rows = self.db.execute(
            f'SELECT {self.columns} FROM archive_orders ORDER BY CAST(release_seq AS INTEGER)',
        ).fetchall()
        return tuple(self._record(row) for row in rows)

    def next_seq(self) -> int:
        row = self.db.execute(
            'SELECT COALESCE(MAX(CAST(release_seq AS INTEGER)), 0) FROM archive_orders',
        ).fetchone()
        return int(row[0]) + 1

    def add(self, record: ArchiveRecord) -> ArchiveRecord:
        existing = self.get(record.order_id)
        if existing is not None:
            if existing != record:
                raise ValueError('order is already archived with different samples')
            return existing
        self.db.execute(
            'INSERT INTO archive_orders VALUES (?, ?, ?, ?, ?, ?, ?)',
            (record.order_id, record.request_id, record.proof_id, record.archive_register_id,
             record.front_trial_id, record.back_trial_id, str(record.release_seq)),
        )
        return record


def witness_ids(db, proof, face_id: str, register_id: str) -> tuple[str, ...]:
    """Placeable samples for one face at one register, in trial-id order."""
    if register_id not in proof.common_registers:
        return ()
    try:
        condition = resolve_trial_condition(proof, face_id, register_id)
    except ValueError:
        return ()
    return tuple(w.trial_id for w in eligible_witnesses(db, condition))


def register_options(db, proof, register_id: str):
    """(front sample ids, back sample ids) usable at this register."""
    return (witness_ids(db, proof, proof.front_id, register_id),
            witness_ids(db, proof, proof.back_id, register_id))


def option_map(db, proof, *, pinned_front=frozenset(), pinned_back=frozenset()):
    """Registers (in proof order) that still have a usable sample on both sides."""
    options = {}
    for register_id in proof.common_registers:
        fronts, backs = register_options(db, proof, register_id)
        fronts = tuple(t for t in fronts if t not in pinned_front)
        backs = tuple(t for t in backs if t not in pinned_back)
        if fronts and backs:
            options[register_id] = (fronts, backs)
    return options


@dataclass(frozen=True)
class ArchiveCandidate:
    order_id: str
    release_seq: int
    options: dict


def _has_sdr(sample_sets) -> bool:
    match = {}

    def augment(order, seen):
        for sample in sample_sets[order]:
            if sample in seen:
                continue
            seen.add(sample)
            if sample not in match or augment(match[sample], seen):
                match[sample] = order
                return True
        return False

    return all(augment(order, set()) for order in range(len(sample_sets)))


def options_feasible(option_maps) -> bool:
    """Can every order pick one register and get a distinct front and back sample?"""
    if any(not options for options in option_maps):
        return False
    order = sorted(range(len(option_maps)), key=lambda index: len(option_maps[index]))
    assignment = [None] * len(option_maps)

    def complete():
        groups = {}
        for index, register in enumerate(assignment):
            groups.setdefault(register, []).append(index)
        for register, indexes in groups.items():
            fronts = [option_maps[index][register][0] for index in indexes]
            backs = [option_maps[index][register][1] for index in indexes]
            if not _has_sdr(fronts) or not _has_sdr(backs):
                return False
        return True

    def search(position):
        if position == len(order):
            return complete()
        index = order[position]
        for register in option_maps[index]:
            assignment[index] = register
            if search(position + 1):
                return True
        assignment[index] = None
        return False

    return search(0)


def pinned_samples(db) -> tuple[frozenset[str], frozenset[str]]:
    """Samples held by started archive orders; they stay held after completion."""
    orders = OrderStore(db)
    receipts = _receipts(db)
    pinned_front, pinned_back = set(), set()
    for record in ArchiveStore(db).all():
        order = orders.get(record.order_id)
        if order is None:
            raise RuntimeError('archive record has no print order')
        if order.started:
            receipt = receipts.get_by_order(record.order_id)
            if receipt is None:
                raise RuntimeError('started archive order has no stored receipt')
            pinned_front.add(receipt.front_trial_id)
            pinned_back.add(receipt.back_trial_id)
    return frozenset(pinned_front), frozenset(pinned_back)


def archive_candidates(db) -> tuple[ArchiveCandidate, ...]:
    """Unstarted archive orders with their currently usable sample options."""
    pinned_front, pinned_back = pinned_samples(db)
    pending = [record for record in ArchiveStore(db).all()
               if not OrderStore(db).get(record.order_id).started]
    candidates = []
    for record in pending:
        proof = ProofStore(db).get(record.proof_id)
        if proof is None:
            raise RuntimeError('archive order has no frozen proof sheet')
        candidates.append(ArchiveCandidate(
            record.order_id, record.release_seq,
            option_map(db, proof, pinned_front=pinned_front, pinned_back=pinned_back)))
    return tuple(candidates)


def _receipts(db):
    from printing.receipts import ReceiptStore  # local import avoids an import cycle
    return ReceiptStore(db)


def protected_orders(candidates, policy: str = ARCHIVE_SHORTAGE_POLICY) -> frozenset[str]:
    """Order ids that may print under the workshop-wide arbitration rule."""
    if policy == 'protect_count':
        return _protect_count(candidates)
    chosen = []
    for candidate in candidates:
        trial = chosen + [candidate]
        if options_feasible([item.options for item in trial]):
            chosen = trial
    return frozenset(item.order_id for item in chosen)


def _protect_count(candidates) -> frozenset[str]:
    best_key, best = None, frozenset()
    identifiers = [candidate.order_id for candidate in candidates]
    for size in range(len(candidates), -1, -1):
        for subset in combinations(candidates, size):
            if not options_feasible([item.options for item in subset]):
                continue
            members = {item.order_id for item in subset}
            key = tuple(identifier in members for identifier in identifiers)
            if best_key is None or key > best_key:
                best_key, best = key, members
        if best_key is not None:
            return frozenset(best)
    return frozenset()


def _witness(proof, face_id, register_id, trial_id) -> TrialWitness:
    return TrialWitness(trial_id, resolve_trial_condition(proof, face_id, register_id))


def _options_without_pair(options, register_id, front, back):
    """Options left after taking ``front``/``back`` at ``register_id`` from a map."""
    leftovers = {}
    for register, (item_fronts, item_backs) in options.items():
        if register != register_id:
            leftovers[register] = (item_fronts, item_backs)
            continue
        kept = (tuple(t for t in item_fronts if t != front),
                tuple(t for t in item_backs if t != back))
        if kept[0] and kept[1]:
            leftovers[register] = kept
    return leftovers


def choose_pair(mine_options, others_options, preferred=None):
    """First (register, front, back) usable by ``mine`` that leaves ``others`` realizable.

    A recorded release-time pair is tried first; otherwise registers follow the
    proof order and samples follow trial-id order.
    """
    def keeps_others(register_id, front, back):
        return options_feasible([_options_without_pair(options, register_id, front, back)
                                 for options in others_options])

    candidates = []
    if preferred is not None:
        candidates.append(preferred)
    for register_id, (fronts, backs) in mine_options.items():
        for front in fronts:
            for back in backs:
                candidates.append((register_id, front, back))
    for register_id, front, back in candidates:
        if register_id not in mine_options:
            continue
        if front not in mine_options[register_id][0] or back not in mine_options[register_id][1]:
            continue
        if keeps_others(register_id, front, back):
            return register_id, front, back
    return None


def archive_start_pair(db, order, protected) -> WitnessPair | None:
    """Pick the first sample pair that keeps every other protected order realizable."""
    record = ArchiveStore(db).get(order.order_id)
    if record is None or order.order_id not in protected:
        return None
    candidates = archive_candidates(db)
    mine = next((item for item in candidates if item.order_id == order.order_id), None)
    if mine is None:
        return None
    others = tuple(item.options for item in candidates
                   if item.order_id != order.order_id and item.order_id in protected)
    preferred = (record.archive_register_id, record.front_trial_id, record.back_trial_id)
    chosen = choose_pair(mine.options, others, preferred)
    if chosen is None:
        return None
    proof = ProofStore(db).get(record.proof_id)
    if proof is None:
        raise RuntimeError('archive order has no frozen proof sheet')
    register_id, front, back = chosen
    return WitnessPair(register_id,
                       _witness(proof, proof.front_id, register_id, front),
                       _witness(proof, proof.back_id, register_id, back))


def archive_order_status(db, order) -> str:
    protected = protected_orders(archive_candidates(db))
    return 'released' if order.order_id in protected else 'recheck_required'
