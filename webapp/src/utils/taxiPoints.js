// Старый API может не прислать точку целиком. Половина пары не задаёт место.
function validPoint(lat, lng) {
  if ((lat === undefined && lng === undefined) || (lat === null && lng === null)) return true;
  return Number.isFinite(lat) && Math.abs(lat) <= 90 && Number.isFinite(lng) && Math.abs(lng) <= 180;
}

export function validTaxiPoints(order) {
  return validPoint(order.from_lat, order.from_lng) && validPoint(order.to_lat, order.to_lng);
}

// (0, 0) — прежнее серверное значение для отсутствующей точки.
export function taxiMapPoint(lat, lng) {
  if (lat == null || lng == null || (lat === 0 && lng === 0) || !validPoint(lat, lng)) return null;
  return { lat, lng };
}
