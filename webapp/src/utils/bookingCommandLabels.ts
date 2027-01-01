import type { DetourKind } from "../api/bookingDetour";

export const BOOKING_TRAVELER_DETOUR_UNAVAILABLE = "booking_traveler_detour_unavailable";

export function shortfallJunctionLabel(appText: (ru: string, ba: string) => string, side?: DetourKind) {
  if (side === "pickup") return appText("Запасная остановка для посадки", "Ултырыу өсөн запас туҡталыш");
  if (side === "dropoff") return appText("Запасная остановка для высадки", "Төшөү өсөн запас туҡталыш");
  return appText("Запасная остановка", "Запас туҡталыш");
}

export function bookingRefusalMessage(appText: (ru: string, ba: string) => string, code?: string | null): string {
  if (code === "manual_booking_pickup_required") return appText("Выбери место посадки для заявки.", "Заявка өсөн ултырыу урынын һайла.");
  if (code === "manual_booking_pickup_time_missing") return appText("Водитель ещё не указал время посадки на этой остановке.",
    "Йөрөтөүсе был туҡталышта ултырыу ваҡытын әле күрһәтмәгән.");
  if (code === "manual_booking_window_closed") return appText("Срок ручного подтверждения этой заявки уже истёк.",
    "Был заявканы ҡулдан раҫлау ваҡыты үткән инде.");
  if (code === "manual_booking_ride_departed") return appText("Рейс уже выехал. Водитель больше не подтверждает заявки.",
    "Рейс юлға сыҡҡан инде. Йөрөтөүсе бүтән заявкаларҙы раҫламай.");
  if (code === "manual_booking_seats_taken") return appText("Свободных мест для этой заявки уже нет.",
    "Был заявка өсөн буш урындар юҡ инде.");
  switch (code) {
    case "roadway_pin_no_stops": return appText("Рядом нет проверенных точек. Передвинь карту и поищи ещё.",
      "Яҡында тикшерелгән нөктәләр юҡ. Картаны күсереп, тағы эҙләп ҡара.");
    case "roadway_pin_pair_unavailable": return appText("Эта пара точек не подходит. Выбери другие места посадки или высадки.",
      "Был нөктәләр пары тура килмәй. Башҡа ултырыу йәки төшөү урынын һайла.");
    case "roadway_pin_catalog_changed": return appText("Список безопасных точек изменился. Выбери точки заново.",
      "Хәүефһеҙ нөктәләр исемлеге үҙгәрҙе. Нөктәләрҙе яңынан һайла.");
    case "roadway_pin_terms_changed":
    case "roadway_pin_price_changed": return appText("Условия изменились. Проверь точки и цену заново.",
      "Шарттар үҙгәрҙе. Нөктәләрҙе һәм хаҡты яңынан тикшер.");
    case "roadway_pin_unavailable":
    case "roadway_pin_route_unavailable": return appText("Безопасные точки для этого рейса пока недоступны.",
      "Был рейс өсөн хәүефһеҙ нөктәләр әлегә юҡ.");
    case "roadway_pin_booking_conflict": return appText("У тебя уже есть действующая бронь на эту поездку.",
      "Һинең был сәфәргә ғәмәлдәге бронең бар инде.");
    case "price_changed": return appText("Цена поездки изменилась.", "Сәфәр хаҡы үҙгәрҙе.");
    case "booking_mode_changed":
    case "ride_terms_changed": return appText("Условия поездки изменились.", "Сәфәр шарттары үҙгәрҙе.");
    case "codriver_confirmation_required": return appText("Проверь, кто будет за рулём, и подтверди бронь снова.",
      "Кем йөрөтәсәген тикшер ҙә бронде ҡабат раҫла.");
    case "codriver_booking_unavailable": return appText("Бронь недоступна.", "Бронь мөмкин түгел.");
    case "roadway_pin_boarding_closed":
    case "ride_boarding_closed": return appText("Водитель закрыл посадку на этот рейс.", "Йөрөтөүсе был рейсҡа ултыртыуҙы япты.");
    case "seats_not_enough": return appText("На этом участке не хватило мест.", "Был участкала урындар етмәне.");
    case "pay_method_not_accepted": return appText("Водитель изменил способы оплаты. Выбери другой или договорись с ним.",
      "Йөрөтөүсе түләү ысулдарын үҙгәртте. Икенсеһен һайла йәки уның менән килеш.");
    case "front_seat_taken": return appText("Переднее место уже занято.", "Алғы урын инде алынған.");
    case "guardian_phone_invalid": return appText("Проверь номер телефона взрослого.", "Оло кешенең телефон номерын тикшер.");
    case "booking_traveler_women_only": return appText("В поездку «Только женщины» можно бронировать место только для себя.",
      "«Тик ҡатын-ҡыҙ» сәфәренә урынды үҙең өсөн генә бронларға була.");
    case "booking_traveler_no_minors": return appText("Только 18+", "Тик 18+");
    case "booking_minor_accompaniment_required": return appText(
      "Подтверди, что взрослый едет вместе с подростком. Нужно минимум два пассажирских места.",
      "Оло кешенең үҫмер менән бергә барғанын раҫла. Кәм тигәндә ике юлсы урыны кәрәк.");
    case BOOKING_TRAVELER_DETOUR_UNAVAILABLE: return appText("За другого пока можно забронировать только без заезда.",
      "Башҡа кеше өсөн әлегә юлдан ситкә инмәй генә бронларға була.");
    case "booking_traveler_count_unavailable": return appText("Указать число людей в этой брони пока нельзя.",
      "Был брондә кешеләр һанын әлегә күрһәтеп булмай.");
    case "child_restraint_driver_confirmation_unavailable": return appText("Запросить кресло водителя пока нельзя.",
      "Йөрөтөүсенең ултырғысын әлегә һорап булмай.");
    case "child_restraint_stock_unavailable": return appText("Водитель ещё не указал запас кресел для этой машины.",
      "Йөрөтөүсе был машина өсөн ултырғыстар запасын әлегә күрһәтмәгән.");
    case "child_restraint_capacity_taken": return appText("На этом участке не хватает нужных кресел или бустеров.",
      "Был участкала кәрәкле ултырғыстар йәки бустерҙар етмәй.");
    case "child_restraint_request_count": return appText("Укажи нужные кресла и бустеры по числу пассажиров.",
      "Кәрәкле ултырғыстарҙы һәм бустерҙарҙы юлсылар һанына ҡарап күрһәт.");
    case "booking_traveler_conflict": return appText("У тебя уже есть бронь с другими данными пассажира.",
      "Һинең юлсы мәғлүмәттәре икенсе булған бронең бар.");
    default: return appText("Сервер отклонил запрос на бронь.", "Сервер бронлау һорауын кире ҡаҡты.");
  }
}
