import * as P from "./pwa-flows.mjs";
import { A, AF, q1, sleep, userIdOf, wireFrom, wireSince } from "./stand.mjs";

const mukasovo = "Мукасово 1-е (Баймакский р-н)";
const mukasovoBranch = "Мукасово 2-е (Баймакский р-н)";
const akhmerovo = "Ахмерово (Баймакский р-н)";
const turkmenevo = "1-е Туркменево (Баймакский р-н)";
const turkmenevoBranch = "2-е Туркменево (Баймакский р-н)";
const bolshebasaevo = "Большебасаево (Баймакский р-н)";
const isyanbetovo = "Исянбетово (Баймакский р-н)";
const kuseevo = "Кусеево (Баймакский р-н)";

export function pilotCorridorRoute(pair, direction) {
  if (!["A", "B"].includes(pair) || !["outbound", "inbound"].includes(direction)) {
    throw new Error("Choose pair A/B and outbound (Sibay to Kuseevo) or inbound");
  }
  const outbound = direction === "outbound";
  // Across the two pairs, both sets of branches are booked in each direction.
  const nearSibay = (pair === "A" && outbound) || (pair === "B" && !outbound);
  const stops = nearSibay ? [mukasovoBranch, akhmerovo] : [turkmenevoBranch, isyanbetovo];
  return outbound
    ? { from: "Сибай", to: "Кусеево", stops }
    : { from: "Кусеево", to: "Сибай", stops: stops.reverse() };
}

export function checkPilotCorridorStand(sc, stand) {
  const ranks = stand.json?.pilot_stop_order;
  const axis = ["Сибай", mukasovo, akhmerovo, turkmenevo, bolshebasaevo, kuseevo];
  sc.check(stand.status === 200 && stand.json?.external === "blocked" && stand.json?.pilot_second_enabled === false &&
    ranks && axis.every((place, index) => Number.isInteger(ranks[place]) &&
      (index === 0 || ranks[axis[index - 1]] < ranks[place])) &&
    ranks[mukasovoBranch] === ranks[mukasovo] && ranks[turkmenevoBranch] === ranks[turkmenevo] &&
    ranks[isyanbetovo] === ranks[bolshebasaevo],
  "the isolated stand enforces the first corridor and its branch order with the second corridor closed",
  { run_id: stand.json?.run_id, ranks });

  const tunnels = A.adb(["reverse", "--list"], { quiet: true }).trim().split(/\r?\n/);
  sc.check(/^emulator-\d+$/.test(A.SERIAL) && A.SERIAL === process.env.ANDROID_SERIAL &&
    tunnels.length === 1 && /\btcp:8000 tcp:8000$/.test(tunnels[0]) &&
    A.sh("settings get global airplane_mode_on", { quiet: true }).trim() === "1" &&
    A.sh("settings get global wifi_on", { quiet: true }).trim() === "0" &&
    !A.sh("ip route show default", { quiet: true }).trim() &&
    !A.sh("ip -6 route show default", { quiet: true }).trim(),
  "the selected emulator has no default route and only the local API tunnel");
}

export async function verifyPilotAndroidApi(sc, offset) {
  for (let attempt = 0; attempt < 10; attempt++) {
    const requests = await wireSince(offset);
    const config = requests.find(request => request.client === "android" && request.method === "GET" &&
      /^(?:\/api\/v1)?\/config\/(?:login-methods|features)$/.test(request.path) && request.status === 200);
    if (config) {
      sc.check(true, "Android loaded public configuration through the local proxy before entering account data", { path: config.path });
      return;
    }
    await sleep(500);
  }
  sc.check(false, "Android did not load public configuration through the local proxy before entering account data");
}

async function androidFormState(stops) {
  const render = { fields: [], departure: "", stops: [] };
  for (const label of ["Откуда", "Куда", "Мест", "Цена, ₽"]) {
    const fieldLabel = await A.scrollTo(label, { inScrollable: true });
    let field = fieldLabel;
    while (field && field.class !== "android.widget.EditText") field = field.parent;
    if (!field?.text) throw new Error("No editable value for " + label);
    render.fields.push(field.text);
  }
  const departure = await A.scrollTo(/^Дата и время: /, { inScrollable: true });
  render.departure = departure["content-desc"];
  await A.scrollTo(stops.at(-1) ?? "Добавить остановку", {
    inScrollable: true, accepts: node => !stops.length || node.class === "android.widget.EditText",
  });
  const nodes = A.dump();
  const remove = nodes.filter(node => node["content-desc"] === "Убрать остановку" && node.box);
  render.stops = nodes.filter(node => node.class === "android.widget.EditText" && node.box &&
    remove.some(button => node.box[2] <= button.box[0] && node.box[1] < button.box[3] && node.box[3] > button.box[1]))
    .sort((a, b) => a.box[1] - b.box[1]).map(node => node.text);
  return render;
}

export async function verifyPilotPublicationRefusals(sc, { pair, page, route, depart, driver, price }) {
  const driverId = userIdOf(driver);
  const driverState = q1('SELECT role, verified FROM "user" WHERE id = ?', driverId ?? 0);
  sc.check(driverState?.role === "driver" && [true, 1].includes(driverState.verified),
    "the signed-in synthetic account has the verified driver role");
  const state = () => ({
    rides: q1("SELECT COUNT(*) n FROM ride WHERE driver_id = ?", driverId).n,
    bookings: q1("SELECT COUNT(*) n FROM booking").n,
  });
  const cases = [
    {
      ...route, stops: [...route.stops].reverse(), status: 400, kind: "backtracking",
      message: "Расставь остановки по ходу поездки, без повторов и возврата назад.",
    },
    {
      ...route, stops: ["Ахмерово (Бакалинский р-н)"], status: 400, kind: "wrong namesake",
      message: "Выбери остановку этого маршрута и уточни район, если есть тёзки.",
    },
    {
      from: "Уфа", to: "Сибай", stops: [], status: 403, kind: "closed second corridor",
      message: "Этот маршрут пока не открыт в Попутке. Выбери остановки пилотного маршрута.",
    },
  ];
  for (const { from, to, stops, status, kind, message } of cases) {
    await sc.step(`refuse publication: ${kind}`, async () => {
      const before = state();
      const offset = await wireFrom();
      if (pair === "A") {
        const inputValues = selector => page.locator(selector).evaluateAll(inputs => inputs.map(input => input.value));
        const readInputs = async () => ({
          endpoints: await inputValues("input[placeholder='Город или село']"),
          departures: await inputValues("input[type=datetime-local]"),
          price: await page.locator("input[type=number]").inputValue(),
          stops: await inputValues("input[placeholder='Например, Темясово']"),
          seats: await page.locator("button[aria-label='Меньше'] + b").innerText(),
        });
        let valuesBefore;
        await P.publishRide(page, { from, to, departAt: depart.date, seats: 3, price, stops,
          beforePublish: async () => { valuesBefore = await readInputs(); },
          afterSubmit: async () => {
            await page.getByText(message, { exact: true }).waitFor({ state: "visible" });
            const after = await readInputs();
            sc.check(valuesBefore.endpoints.length === 2 && valuesBefore.seats === "3" &&
              valuesBefore.departures[0] === P.localInput(depart.date) && valuesBefore.price === String(price) &&
              JSON.stringify(valuesBefore.stops) === JSON.stringify(stops) &&
              JSON.stringify(after) === JSON.stringify(valuesBefore),
            "PWA retains the endpoints, departure, seats, price and ordered stop inputs", { before: valuesBefore, after });
            const startNew = page.getByRole("button", { name: "Начать новую публикацию", exact: true });
            await startNew.click();
            await startNew.waitFor({ state: "hidden" });
          } });
      } else {
        let valuesBefore;
        await AF.publishRide({ from, to, hh: depart.hh, mm: depart.mm, day: depart.day, seats: 3, price, stops,
          beforePublish: async () => { valuesBefore = await androidFormState(stops); },
          afterSubmit: async () => {
            await A.scrollTo(message, { inScrollable: true });
            const after = await androidFormState(stops);
            sc.check(JSON.stringify(valuesBefore.stops) === JSON.stringify(stops) &&
              JSON.stringify(after) === JSON.stringify(valuesBefore),
            "Android retains the endpoints, departure, seats, price and ordered stop inputs", { before: valuesBefore, after });
          } });
      }
      const client = pair === "A" ? "browser" : "android";
      const writes = (await wireSince(offset)).filter(e => e.client === client && e.method === "POST" &&
        /^(?:\/api\/v1)?\/rides\/commands\/v1$/.test(e.path));
      sc.check(writes.length === 1 && writes[0].status === status, "the driver client received the expected server rejection",
        { status, kind });
      const after = state();
      sc.check(after.rides === before.rides && after.bookings === before.bookings,
        "the refused route created no ride or booking", { before, after });
    });
  }
}
