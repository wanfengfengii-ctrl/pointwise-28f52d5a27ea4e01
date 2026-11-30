from dataclasses import dataclass

from release.archive import (ArchiveCandidate, ArchiveRecord, ArchiveStore, archive_candidates,
                             choose_pair, option_map, options_feasible, pinned_samples,
                             protected_orders)
from release.orders import OrderStore, PrintOrder, create_order
from release.qualification import eligible_registers
from release.requests import submit_request
from setup.proof_sheet import ProofStore


@dataclass(frozen=True)
class ReleaseResult:
    status: str
    request_id: str
    order: PrintOrder | None = None


def _issue_archive(db, request) -> ReleaseResult:
    existing = ArchiveStore(db).get_by_request(request.request_id)
    if existing is not None:
        return ReleaseResult('released', request.request_id,
                             OrderStore(db).get(existing.order_id))
    proof = ProofStore(db).get(request.proof_id)
    if proof is None:
        raise RuntimeError('release request has no frozen proof sheet')
    candidates = archive_candidates(db)
    pinned_front, pinned_back = pinned_samples(db)
    mine = ArchiveCandidate('O-' + request.request_id, 0,
                            option_map(db, proof, pinned_front=pinned_front,
                                       pinned_back=pinned_back))
    protected = protected_orders(candidates)
    others = tuple(item.options for item in candidates if item.order_id in protected)
    if not options_feasible([mine.options, *others]):
        return ReleaseResult('pending', request.request_id)
    chosen = choose_pair(mine.options, others)
    if chosen is None:
        return ReleaseResult('pending', request.request_id)
    register_id, front, back = chosen
    order = create_order(db, request, register_id)
    ArchiveStore(db).add(ArchiveRecord(order.order_id, request.request_id, request.proof_id,
                                       register_id, front, back, ArchiveStore(db).next_seq()))
    return ReleaseResult('released', request.request_id, order)


def issue_order(db, *, request_id, edition_id, proof_id, archive=False) -> ReleaseResult:
    request = submit_request(db, request_id=request_id, edition_id=edition_id,
                             proof_id=proof_id, archive=archive)
    if request.archive:
        return _issue_archive(db, request)
    existing = OrderStore(db).get_for_request(request_id)
    if existing is not None:
        return ReleaseResult('released', request_id, existing)
    proof = ProofStore(db).get(request.proof_id)
    if proof is None:
        raise RuntimeError('release request has no frozen proof sheet')
    pair = next(eligible_registers(db, proof), None)
    if pair is None:
        return ReleaseResult('pending', request_id)
    return ReleaseResult('released', request_id, create_order(db, request, pair.register_id))
