import type { Ride } from "../api/rides";
import { priceLabel } from "./format";
import { serverDate } from "./serverTime";

type ShareRide = Pick<Ride, "id" | "from_city" | "to_city" | "depart_at" | "price" | "seats_left" | "boarding_closed" | "only_trusted">;
type BrowserShare = Partial<Pick<Navigator, "share" | "clipboard">>;

// Сообщение могут переслать позже и в другой пояс. Для коридора РБ
// показываем абсолютную дату и часы места отправления, а не часы телефона.
const pilotDeparture = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Yekaterinburg", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "shortOffset",
});

function shareDeparture(iso: ShareRide["depart_at"], ru: boolean): string {
  const date = iso && /[T ]\d{2}:\d{2}/.test(iso) ? serverDate(iso) : null;
  if (!date) return ru ? "Время уточняется" : "Ваҡыт асыҡлана";
  const parts = pilotDeparture.formatToParts(date);
  const value = (key: Intl.DateTimeFormatPartTypes) => parts.find(part => part.type === key)?.value;
  const offset = value("timeZoneName")?.replace(/^GMT/, "UTC");
  return `${value("day")}.${value("month")}.${value("year")}, ${value("hour")}:${value("minute")} (${offset})`;
}

export async function sharePublishedRide(ride: ShareRide, ru: boolean, browser: BrowserShare): Promise<boolean> {
  // Закрытая публикация не открывается по публичной ссылке.
  if (ride.only_trusted) return false;
  const when = shareDeparture(ride.depart_at, ru);
  const availability = ride.boarding_closed
    ? (ru ? "Посадка закрыта" : "Ултыртыу ябылған")
    : (ru ? `свободно мест: ${ride.seats_left}` : `буш урын: ${ride.seats_left}`);
  const url = `https://yulbash.ru/r/${ride.id}${ru ? "" : "?lang=ba"}`;
  const route = `${ride.from_city} → ${ride.to_city}`;
  const text = `${ru ? `Еду ${route}` : `${route} барам`}, ${when}. ${priceLabel(ride.price, ru)}, ${availability}. Юлдаш: ${url}`;

  if (browser.share) {
    try {
      await browser.share({ title: "Юлдаш", text });
      return false;
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return false;
    }
  }
  if (!browser.clipboard) return false;
  await browser.clipboard.writeText(text);
  return true; // Только фактическое копирование показывает уведомление на экране.
}
