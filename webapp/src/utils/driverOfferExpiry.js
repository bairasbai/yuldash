/**
 * Один координатор для кнопки «Взять» и таймера одного предложения.
 * Он откладывает локальное закрытие, пока результат принятия ещё неизвестен.
 */
export class DriverOfferExpiry {
  constructor(orderId) {
    this.orderId = orderId;
    this.accepting = false;
    this.expired = false;
    this.dismissed = false;
    this.settled = false;
  }

  beginAccept(orderId) {
    if (orderId !== this.orderId || this.accepting || this.dismissed || this.settled) {
      return false;
    }
    this.accepting = true;
    return true;
  }

  /** accepted=true также используется, когда сервер уже закрыл оффер (409/410). */
  finishAccept(orderId, accepted) {
    if (orderId !== this.orderId || this.settled) return false;
    this.accepting = false;
    if (accepted) {
      this.settled = true;
      return false;
    }
    return this.#takeExpiredDismissal();
  }

  expire(orderId) {
    if (orderId !== this.orderId || this.settled) return false;
    this.expired = true;
    return this.#takeExpiredDismissal();
  }

  manualDecline(orderId) {
    if (
      orderId !== this.orderId ||
      this.accepting ||
      this.dismissed ||
      this.settled
    ) {
      return false;
    }
    this.dismissed = true;
    return true;
  }

  #takeExpiredDismissal() {
    if (!this.expired || this.accepting || this.dismissed) return false;
    this.dismissed = true;
    return true;
  }
}
