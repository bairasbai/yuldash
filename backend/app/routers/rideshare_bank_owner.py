"""Owner commands for the isolated rideshare test shop."""

from datetime import datetime, timezone
from hashlib import sha256
import hmac
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path as PathParam, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import User
from ..owner_switches import paid_owner
from ..rideshare_bank_accounting import BankSettlementUnavailable, verified_settlement_balance
from ..rideshare_bank_booking import BankCheckoutUnavailable, BankRuntime, BankSwitchRevision, bank_switches
from ..rideshare_bank_models import (
    BANK_ACTIVE_STATES, RideshareBankApproval, RideshareBankCheckout, RideshareBankOperation,
)
from ..rideshare_bank_provider import BankResource
from ..rideshare_bank_runtime import configure_rideshare_test_checkout
from ..rideshare_bank_settlement import (
    authorize_bank_settlement, cancel_unsent_bank_payout, payout_allows_reauthorization, payout_can_cancel_unsent,
    reauthorize_bank_payout, require_test_settlement_deal,
)
from ..security import bearer, require_telegram_admin


router = APIRouter(prefix="/admin/rideshare-bank", tags=["rideshare-bank-owner"])
Owner = Annotated[User, Depends(require_telegram_admin)]
Database = Annotated[Session, Depends(get_session)]
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]
_MAX_WIRE_INTEGER = 9_007_199_254_740_991
CheckoutId = Annotated[int, PathParam(gt=0, le=_MAX_WIRE_INTEGER)]
OperationId = Annotated[str, PathParam(pattern=r"^[a-f0-9]{32}$")]


def _test_shop_runtime(admin: Owner) -> BankRuntime:
    if not paid_owner(admin):
        raise herr(403, "Этот раздел доступен владельцу.", "Был бүлек хужаға ғына асыҡ.", code="bank_owner_required")
    config = configure_rideshare_test_checkout(settings)
    if config is None:
        raise herr(409, "Тестовая оплата недоступна.", "Һынау түләүе әлегә мөмкин түгел.", code="bank_project_unaccepted")
    return config.runtime


Runtime = Annotated[BankRuntime, Depends(_test_shop_runtime)]
ScopeHeader = Annotated[str, Header(alias="X-Yuldash-Bank-Scope", pattern=r"^[a-f0-9]{64}$")]


def _test_scope(owner: User, runtime: BankRuntime) -> str:
    identity = f"rideshare-owner-test-scope:v1:{owner.id}:{runtime.provider_account_id}"
    return hmac.new(settings.jwt_secret.encode(), identity.encode(), sha256).hexdigest()


def _check_scope(expected: str | None, owner: User, runtime: BankRuntime) -> str:
    current = _test_scope(owner, runtime)
    if expected is None or not hmac.compare_digest(expected, current):
        raise herr(409, "Тестовый магазин изменился. Обнови список.",
                   "Һынау магазины үҙгәргән. Исемлекте яңырт.", code="bank_test_scope_changed")
    return current


def _scoped_runtime(runtime: Runtime, owner: Owner, expected_scope: ScopeHeader) -> BankRuntime:
    _check_scope(expected_scope, owner, runtime)
    return runtime


ScopedRuntime = Annotated[BankRuntime, Depends(_scoped_runtime)]


class SwitchRevisions(BaseModel):
    paid_revision: Annotated[int, Field(strict=True, ge=0, le=_MAX_WIRE_INTEGER)]
    card_revision: Annotated[int, Field(strict=True, ge=0, le=_MAX_WIRE_INTEGER)]

    def domain(self) -> BankSwitchRevision:
        return BankSwitchRevision(self.paid_revision, self.card_revision)


class SettlementRequest(BaseModel):
    command_id: UUID
    amount_kop: Annotated[int, Field(strict=True, gt=0, le=_MAX_WIRE_INTEGER)]
    switches: SwitchRevisions | None = None


class SettlementView(BaseModel):
    id: str
    resource: str
    state: str
    amount_kop: int | None


class CheckoutView(BaseModel):
    id: int
    detached: bool
    deal_expires_at: datetime | None
    blocked_reason: str | None
    refundable_kop: int
    payable_kop: int
    active: SettlementView | None
    can_reauthorize: bool
    can_cancel_unsent: bool


class CheckoutPage(BaseModel):
    items: list[CheckoutView]
    before: int | None
    switches: SwitchRevisions | None
    test_scope: str


class CommandReceiptView(BaseModel):
    command_id: UUID
    checkout_id: int
    operation: SettlementView


def _operation_view(operation: RideshareBankOperation) -> SettlementView:
    return SettlementView(id=operation.id, resource=operation.resource, state=operation.state,
                          amount_kop=operation.amount_kop)


def _checkout_view(session: Session, checkout: RideshareBankCheckout, runtime: BankRuntime,
                   switches: SwitchRevisions | None) -> CheckoutView:
    reason = None
    if checkout.closed_at is not None:
        reason = "bank_deal_support_required"
    else:
        try:
            require_test_settlement_deal(checkout, runtime)
        except BankCheckoutUnavailable as unavailable:
            reason = unavailable.code
    active = session.exec(select(RideshareBankOperation).where(
        RideshareBankOperation.checkout_id == checkout.id, RideshareBankOperation.state.in_(BANK_ACTIVE_STATES),
    )).one_or_none()
    balance = verified_settlement_balance(session, checkout) if reason is None and active is None else None
    eligible_payout = checkout.booking_id is not None and not checkout.receipt_conflict
    approval = session.get(RideshareBankApproval, active.id) if active and active.resource == BankResource.payout.value else None
    return CheckoutView(
        id=checkout.id, detached=checkout.booking_id is None,
        deal_expires_at=checkout.deal_expires_at.replace(tzinfo=timezone.utc) if checkout.deal_expires_at else None,
        blocked_reason=reason, refundable_kop=balance.refundable if balance else 0,
        payable_kop=balance.payable if balance and eligible_payout else 0,
        active=_operation_view(active) if active else None,
        can_reauthorize=bool(active and switches and eligible_payout and reason is None
                             and payout_allows_reauthorization(active, approval)
                             and (approval.paid_revision, approval.card_revision) !=
                             (switches.paid_revision, switches.card_revision)),
        can_cancel_unsent=bool(active and checkout.closed_at is None and payout_can_cancel_unsent(active, approval)),
    )


@router.get("/checkouts", response_model=CheckoutPage)
def list_test_checkouts(response: Response, session: Database, runtime: Runtime,
                        owner: User = Depends(require_telegram_admin),
                        before: Annotated[int | None, Query(gt=0, le=_MAX_WIRE_INTEGER)] = None,
                        limit: Annotated[int, Query(ge=1, le=25)] = 20,
                        expected_scope: Annotated[str | None, Header(alias="X-Yuldash-Bank-Scope", pattern=r"^[a-f0-9]{64}$")] = None
                        ) -> CheckoutPage:
    scope = (_check_scope(expected_scope, owner, runtime)
             if before is not None or expected_scope is not None else _test_scope(owner, runtime))
    query = select(RideshareBankCheckout).where(
        RideshareBankCheckout.test_mode.is_(True),
        RideshareBankCheckout.provider_account_id == runtime.provider_account_id,
    )
    if before is not None:
        query = query.where(RideshareBankCheckout.id < before)
    rows = session.exec(query.order_by(RideshareBankCheckout.id.desc()).limit(limit + 1)).all()
    try:
        revisions = bank_switches(session)
        switches = SwitchRevisions(paid_revision=revisions.paid, card_revision=revisions.card)
    except BankCheckoutUnavailable:
        switches = None
    response.headers["Cache-Control"] = "no-store"
    return CheckoutPage(items=[_checkout_view(session, checkout, runtime, switches) for checkout in rows[:limit]],
                        before=rows[limit - 1].id if len(rows) > limit else None, switches=switches, test_scope=scope)


@router.get("/commands/{command_id}", response_model=CommandReceiptView)
def get_test_command(command_id: UUID, response: Response, session: Database, runtime: ScopedRuntime,
                     owner: User = Depends(require_telegram_admin)) -> CommandReceiptView:
    operation = session.exec(select(RideshareBankOperation)
        .join(RideshareBankApproval, RideshareBankApproval.operation_id == RideshareBankOperation.id)
        .join(RideshareBankCheckout, RideshareBankCheckout.id == RideshareBankOperation.checkout_id)
        .where(RideshareBankApproval.command_id == command_id.hex, RideshareBankApproval.approved_by == owner.id,
               RideshareBankCheckout.test_mode.is_(True),
               RideshareBankCheckout.provider_account_id == runtime.provider_account_id)).one_or_none()
    if operation is None:
        raise herr(404, "Квитанция пока не найдена.", "Квитанция әлегә табылманы.", code="bank_command_receipt_missing")
    response.headers["Cache-Control"] = "no-store"
    return CommandReceiptView(command_id=command_id, checkout_id=operation.checkout_id, operation=_operation_view(operation))


def _command_error(error: BankCheckoutUnavailable | BankSettlementUnavailable):
    code = error.code if isinstance(error, BankCheckoutUnavailable) else "bank_settlement_unavailable"
    if code == "bank_owner_required":
        return herr(403, "Этот раздел доступен владельцу.", "Был бүлек хужаға ғына асыҡ.", code=code)
    return herr(409, "Действие пока недоступно. Проверь состояние сделки.",
                "Әлегә башҡарып булмай. Килешеү торошон тикшер.", code=code)


@router.post("/checkouts/{checkout_id}/{resource}", response_model=SettlementView)
def reserve_test_settlement(checkout_id: CheckoutId, resource: Literal["refunds", "payouts"], body: SettlementRequest,
                            response: Response, credentials: Credentials, session: Database, runtime: ScopedRuntime,
                            owner: User = Depends(require_telegram_admin)) -> SettlementView:
    try:
        operation = authorize_bank_settlement(
            session, checkout_id, BankResource(resource), owner_id=owner.id, credentials=credentials,
            command_id=body.command_id, amount_kop=body.amount_kop, runtime=runtime,
            expected_switches=body.switches.domain() if body.switches else None,
        )
        result = _operation_view(operation)
        session.commit()
    except (BankCheckoutUnavailable, BankSettlementUnavailable) as error:
        raise _command_error(error) from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/checkouts/{checkout_id}/payouts/{operation_id}/reauthorize", response_model=SettlementView)
def reauthorize_test_payout(checkout_id: CheckoutId, operation_id: OperationId, body: SwitchRevisions,
                            response: Response, credentials: Credentials, session: Database, runtime: ScopedRuntime,
                            owner: User = Depends(require_telegram_admin)) -> SettlementView:
    try:
        operation = reauthorize_bank_payout(session, checkout_id, operation_id, owner_id=owner.id,
                                           credentials=credentials, runtime=runtime, expected_switches=body.domain())
        result = _operation_view(operation)
        session.commit()
    except (BankCheckoutUnavailable, BankSettlementUnavailable) as error:
        raise _command_error(error) from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/checkouts/{checkout_id}/payouts/{operation_id}/cancel-unsent", response_model=SettlementView)
def cancel_test_payout(checkout_id: CheckoutId, operation_id: OperationId, response: Response,
                       credentials: Credentials, session: Database, runtime: ScopedRuntime,
                       owner: User = Depends(require_telegram_admin)) -> SettlementView:
    try:
        operation = cancel_unsent_bank_payout(session, checkout_id, operation_id, owner_id=owner.id,
                                              credentials=credentials, runtime=runtime)
        result = _operation_view(operation)
        session.commit()
    except (BankCheckoutUnavailable, BankSettlementUnavailable) as error:
        raise _command_error(error) from None
    response.headers["Cache-Control"] = "no-store"
    return result
