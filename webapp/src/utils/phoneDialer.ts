/** Вызывает набор после явного нажатия. Номер не остаётся в DOM. */
export function openPhoneDialer(number: string): boolean {
  if (navigator.userActivation?.isActive !== true) return false;
  if (!/^\+?[0-9() .\u00a0\u202f-]+$/.test(number)) return false;
  const digits = number.replace(/[^0-9]/g, "");
  if (digits.length < 7 || digits.length > 15) return false;
  const link = document.createElement("a");
  link.href = "tel:" + (number.startsWith("+") ? "+" : "") + digits;
  document.body.append(link);
  try {
    link.click();
    return true;
  } finally {
    link.remove();
  }
}
