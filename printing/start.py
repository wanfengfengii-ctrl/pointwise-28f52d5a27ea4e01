from dataclasses import dataclass

from artwork.face import require_text
from printing.receipts import ReceiptStore, StartReceipt
from release.archive import ArchiveStore, archive_start_pair, protected_orders, archive_candidates
from release.orders import OrderStore, mark_order_started, publish_register
from release.recheck import recheck_order


@dataclass(frozen=True)
class StartResult:
    status: str
    order_id: str
    receipt: StartReceipt | None = None


def _archive_pair(db, order):
    protected = protected_orders(archive_candidates(db))
    return archive_start_pair(db, order, protected)


def confirm_start(db, *, order_id, confirmation_id) -> StartResult:
    require_text(order_id, 'order_id')
    require_text(confirmation_id, 'confirmation_id')
    order = OrderStore(db).get(order_id)
    if order is None:
        return StartResult('not_found', order_id)
    receipts = ReceiptStore(db)
    existing = receipts.get_by_order(order_id)
    if existing is not None:
        if existing.confirmation_id != confirmation_id:
            raise ValueError('order has already started under a different confirmation')
        return StartResult('started', order_id, existing)
    if order.started:
        raise RuntimeError('started order has no stored receipt')
    if receipts.get_by_confirmation(confirmation_id) is not None:
        raise ValueError('confirmation_id already belongs to another order')

    if ArchiveStore(db).get(order.order_id) is not None:
        pair = _archive_pair(db, order)
        if pair is None:
            return StartResult('recheck_required', order_id)
        publish_register(db, order.order_id, pair.register_id)
        order = OrderStore(db).get(order_id)
    else:
        eligibility = recheck_order(db, order)
        if eligibility.pair is None:
            return StartResult(eligibility.status, order_id)
        pair = eligibility.pair
    receipt = receipts.add(order, confirmation_id, pair)
    mark_order_started(db, order_id)
    return StartResult('started', order_id, receipt)
