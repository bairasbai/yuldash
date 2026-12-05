import type { Ride } from "../api/rides";
import { formatWhen, priceLabel } from "./format";

type ShareRide = Pick<Ride, "id" | "from_city" | "to_city" | "depart_at" | "price" | "seats_left" | "boarding_closed" | "only_trusted">;
type BrowserShare = Partial<Pick<Navigator, "share" | "clipboard">>;

export async function sharePublishedRide(ride: ShareRide, ru: boolean, browser: BrowserShare): Promise<boolean> {
  // Закрытая публикация не открывается по публичной ссылке.
  if (ride.only_trusted) return false;
  const when = formatWhen(ride.depart_at, ru);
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
