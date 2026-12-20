from datetime import timedelta
from types import SimpleNamespace

from sqlmodel import Session

from app import account, instant_service
from app.db import engine
from app.models import (
    Booking,
    BookingStatus,
    InstantOrder,
    InstantOrderStatus,
    Payment,
    Ride,
    RideStatus,
    User,
    UserRole,
)
from app.timeutil import utcnow


def test_deleting_driver_removes_other_payers_linked_payments(user_factory, monkeypatch):
    """Удаление брони и заказа удаляет связанные платежи другого плательщика."""
    storage = SimpleNamespace(iter_owned=lambda *_: (), delete=lambda _key: None)
    monkeypatch.setattr(account, "get_storage", lambda: storage)
    monkeypatch.setattr(instant_service, "presence_offline", lambda _user_id: None)
    driver_id = user_factory("Водитель", role=UserRole.driver, taxi_approved=False)["id"]
    payer_id = user_factory("Плательщик")["id"]

    with Session(engine) as session:
        ride = Ride(
            driver_id=driver_id, from_city="Сибай", to_city="Акъяр",
            depart_at=utcnow() - timedelta(days=1), status=RideStatus.done,
        )
        order = InstantOrder(passenger_id=payer_id, driver_id=driver_id, status=InstantOrderStatus.done)
        session.add_all([ride, order])
        session.flush()
        booking = Booking(ride_id=ride.id, passenger_id=payer_id, status=BookingStatus.done)
        session.add(booking)
        session.flush()
        booking_id, order_id = booking.id, order.id

        booking_payment = Payment(
            user_id=payer_id, booking_id=booking_id, purpose="booking",
            method="sbp", amount_kop=1_000, status="succeeded",
        )
        taxi_payment = Payment(
            user_id=payer_id, order_id=order_id, purpose="ride",
            method="sbp", amount_kop=2_000, status="succeeded",
        )
        unrelated_payment = Payment(
            user_id=payer_id, purpose="donate", method="sbp", amount_kop=500, status="succeeded",
        )
        session.add_all([booking_payment, taxi_payment, unrelated_payment])
        session.flush()
        booking_payment_id, taxi_payment_id, unrelated_payment_id = (
            booking_payment.id, taxi_payment.id, unrelated_payment.id
        )
        session.commit()

    with Session(engine) as session:
        driver = session.get(User, driver_id)
        assert driver is not None
        account.delete_user_account(session, driver)

    with Session(engine) as session:
        assert session.get(User, driver_id) is None
        assert session.get(User, payer_id) is not None
        assert session.get(Booking, booking_id) is None
        assert session.get(InstantOrder, order_id) is None
        assert session.get(Payment, booking_payment_id) is None
        assert session.get(Payment, taxi_payment_id) is None
        remaining = session.get(Payment, unrelated_payment_id)
        assert remaining is not None
        assert (remaining.user_id, remaining.purpose, remaining.amount_kop, remaining.status) == (
            payer_id, "donate", 500, "succeeded",
        )
