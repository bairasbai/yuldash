import assert from "node:assert/strict";
import { A, AF, log } from "./stand.mjs";

const labels = {
  ru: {
    language: "Язык", cabinet: "Кабинет водителя",
    cabinetEntry: "Маршруты, проверка и поднятие", search: "Найти попутку",
    createRide: "Создать поездку", publish: "Опубликовать",
    requestTab: "Заявка", requestsFeed: "Заявки пассажиров", responses: "Посмотреть отклики",
    offerSent: "Отклик отправлен", acceptOffer: "Поехать с ним",
    trips: "Поездки", history: "История", archive: "Архив поездок", code: "Код посадки",
    depart: "Я выехал", openTrip: "Открыть поездку", openReceipt: /^Квитанция( поездки)?$/, share: "Поделиться",
    themeDialog: "Тема оформления", themes: { light: "Светлая", dark: "Тёмная", system: "Как в системе" },
    fontSetting: "Размер текста", fonts: { normal: "Обычный", large: "Крупный", xlarge: "Очень крупный" },
  },
  ba: {
    language: "Тел", cabinet: "Йөрөтөүсе кабинеты",
    cabinetEntry: "Маршруттар, тикшереү һәм күтәреү", search: "Юлдаш табыу",
    createRide: "Сәфәр булдырыу", publish: "Баҫтырыу",
    requestTab: "Ғариза", requestsFeed: "Пассажир заявкалары", responses: "Яуаптарҙы ҡарау",
    offerSent: "Яуап ебәрелде", acceptOffer: "Уның менән барырға",
    trips: "Сәфәрҙәр", history: "Тарих", archive: "Сәфәрҙәр архивы", code: "Ултырыу коды",
    depart: "Мин сыҡтым", openTrip: "Сәфәрҙе асыу", openReceipt: /^Сәфәр квитанцияһы$/, share: "Бүлешеү",
    themeDialog: "Биҙәлеш темаһы", themes: { light: "Яҡты", dark: "Ҡараңғы", system: "Системалағыса" },
    fontSetting: "Текст ҙурлығы", fonts: { normal: "Ғәҙәти", large: "Эре", xlarge: "Бик эре" },
  },
};

function bookingDestination({ bookingId, userId }, type) {
  A.adb(["shell", "am", "start", "-W", "-n", "com.yuldash.app/.MainActivity",
    "--es", "type", type, "--es", "id", bookingId, "--es", "recipient_user_id", userId], { quiet: true });
}

async function openAndroidSettings() {
  await AF.goHome();
  await AF.nav("Профиль");
  // The profile remembers its scroll position. An already visible settings row is sufficient.
  const languageLabel = /^(Язык|Тел)$/;
  const profileList = { max: 20, inScrollable: true };
  let language = await A.scrollTo(/^(Настройки|Көйләүҙәр|Язык|Тел)$/, profileList);
  if (!languageLabel.test(language.text || language["content-desc"])) {
    await A.tapText(/^(Настройки|Көйләүҙәр)$/);
    language = await A.scrollTo(languageLabel, profileList);
  }
  return (language.text || language["content-desc"]) === labels.ba.language ? "ba" : "ru";
}

async function selectedSetting(row, choices) {
  await A.scrollTo(row, { bottom: 0.78, swipeFrom: 0.6 });
  const nodes = A.dump();
  const selected = Object.entries(choices).filter(([, label]) => A.find(nodes, label));
  assert.equal(selected.length, 1, "The selected value must be visible for " + row);
  return selected[0][0];
}

async function readAndroidAppearance() {
  const lang = await openAndroidSettings();
  const copy = labels[lang];
  return {
    lang,
    theme: await selectedSetting("Тема", copy.themes),
    appFont: await selectedSetting(copy.fontSetting, copy.fonts),
  };
}

async function chooseAndroidTheme(profile) {
  const current = await openAndroidSettings();
  if (current !== profile.lang) {
    await A.scrollTap(labels[current].language);
    await A.waitFor(labels[profile.lang].language);
  }
  const copy = labels[profile.lang];
  if (await selectedSetting("Тема", copy.themes) === profile.theme) return;
  await A.scrollTap("Тема", { swipeFrom: 0.6 });
  await A.waitFor(copy.themeDialog);
  await A.tapText(copy.themes[profile.theme]);
  await A.waitFor(copy.themeDialog, { gone: true });
  assert.equal(await selectedSetting("Тема", copy.themes), profile.theme);
}

async function chooseAndroidFont(lang, appFont) {
  const copy = labels[lang];
  if (await selectedSetting(copy.fontSetting, copy.fonts) !== appFont) {
    await A.scrollTap(copy.fontSetting);
    await A.tapText(copy.fonts[appFont]);
  }
  assert.equal(await selectedSetting(copy.fontSetting, copy.fonts), appFont);
}

function readDisplay() {
  return {
    size: /Override size: (\d+x\d+)/.exec(A.sh("wm size", { quiet: true }))?.[1] ?? "reset",
    density: /Override density: (\d+)/.exec(A.sh("wm density", { quiet: true }))?.[1] ?? "reset",
    font: A.sh("settings get system font_scale", { quiet: true }).trim(),
  };
}

function prepareDisplay() {
  assert.equal(A.SERIAL, "emulator-5584", "The layout matrix requires the owned isolated emulator");
  assert.equal(A.sh("getprop ro.kernel.qemu", { quiet: true }).trim(), "1");
  const previous = readDisplay();
  assert.match(previous.font, /^(null|\d+(?:\.\d+)?)$/);
  return () => {
    const resetFont = previous.font === "null" ? "delete system font_scale" : `put system font_scale ${previous.font}`;
    const errors = [];
    for (const command of [`wm size ${previous.size}`, `wm density ${previous.density}`, `settings ${resetFont}`]) {
      try { A.sh(command, { quiet: true }); } catch (error) { errors.push(error); }
    }
    A.resetSizeCache();
    try { assert.deepEqual(readDisplay(), previous); } catch (error) { errors.push(error); }
    if (errors.length) throw new AggregateError(errors, "Android display settings could not be restored");
  };
}

async function observe(sc, profile, screen, label, { action = false, fixed = false, inScrollable = false } = {}) {
  const [width, height] = A.screenSize();
  const minActionSize = 48 * 420 / 160;
  function usable(node) {
    const bounds = node?.box;
    const fits = bounds && bounds[0] >= 0 && bounds[2] <= width &&
      bounds[1] >= 0 && bounds[3] <= height && bounds[2] > bounds[0] && bounds[3] > bounds[1];
    return fits && (!action || node.enabled === "true" &&
      bounds[2] - bounds[0] >= minActionSize && bounds[3] - bounds[1] >= minActionSize);
  }
  const visibleNode = node => action ? A.actionNode(node) : node;
  const node = fixed ? await A.waitFor(label) : await A.scrollTo(label, {
    bottom: 0.94, inScrollable, accepts: candidate => usable(visibleNode(candidate)),
  });
  const visible = visibleNode(node);
  const measured = action ? "enabled action" : "text";
  sc.check(usable(visible),
    `Android reports visible localized ${measured} bounds on the narrow screen`,
    { screen, measured, lang: profile.lang, theme: profile.theme, fontScale: profile.font, appFont: profile.appFont,
      bounds: visible?.box, width, height, ...(action && { minActionSize }) });
  A.screencap(`android-layout-${screen}-${profile.lang}-${profile.theme}-${profile.font}`);
}

async function visitAndroidScreens(sc, profile, fixture) {
  const copy = labels[profile.lang];
  const price = new RegExp(`\\b${fixture.price}\\s*₽`);
  const segment = AF.containsRe(fixture.segment);
  await AF.goHome();
  if (fixture.phase === "offered") {
    if (fixture.driver) {
      await AF.nav("Профиль");
      await A.scrollTap(copy.cabinetEntry);
      await A.scrollTap(copy.requestsFeed, { max: 16 });
      await observe(sc, profile, "requester", fixture.passengerName);
      await observe(sc, profile, "offer-sent", copy.offerSent);
    } else {
      await AF.nav(copy.requestTab);
      await observe(sc, profile, "request-responses", copy.responses, { action: true });
      await A.scrollTap(copy.responses);
      await observe(sc, profile, "offer-price", price);
      await observe(sc, profile, "offer-accept", copy.acceptOffer, { action: true });
    }
    return;
  }
  if (fixture.phase === "confirmed") {
    await observe(sc, profile, "search", copy.search, { action: true, inScrollable: true });
    if (fixture.driver) {
      await AF.nav("Профиль");
      await A.scrollTap(copy.cabinetEntry);
      await A.waitFor(copy.cabinetEntry, { gone: true });
      await observe(sc, profile, "driver-cabinet", copy.cabinet, { fixed: true });
      await A.scrollTap(copy.createRide, { max: 16 });
      await A.waitFor(copy.createRide);
      await observe(sc, profile, "publish-trip", copy.publish);
    }
    bookingDestination(fixture, "booking");
    if (!fixture.driver) {
      await observe(sc, profile, "booking-price", price);
      await observe(sc, profile, "booking-segment", segment);
      await observe(sc, profile, "booking", copy.openTrip, { action: true });
      await A.scrollTap(copy.openTrip, { bottom: 0.96 });
    }
    const tripBody = { inScrollable: true };
    await observe(sc, profile, "active-trip", fixture.driver ? copy.depart : copy.code,
      fixture.driver ? { action: true, fixed: true } : tripBody);
    // Start the gesture above the persistent decision bar on the narrow screen.
    await observe(sc, profile, "active-trip-segment", segment, tripBody);
    return;
  }
  bookingDestination(fixture, "booking_done");
  await A.scrollTap(copy.openReceipt, { bottom: 0.96 });
  await A.waitFor("Квитанция");
  await observe(sc, profile, "receipt-price", price);
  await observe(sc, profile, "receipt-segment", segment);
  await observe(sc, profile, "receipt", copy.share, { action: true });
  await AF.goHome();
  if (fixture.driver) {
    await AF.nav("Профиль");
    await A.scrollTap(copy.cabinetEntry);
    await A.scrollTo(copy.archive);
  } else {
    await AF.nav(copy.trips);
    await A.tapText(copy.history);
  }
  await observe(sc, profile, "history", fixture.route);
}

const profiles = [
  { lang: "ru", theme: "light", font: "1.35" },
  { lang: "ru", theme: "dark", font: "1.35" },
  { lang: "ba", theme: "dark", font: "1.35" },
  { lang: "ba", theme: "light", font: "1.35" },
  { lang: "ba", theme: "dark", font: "2.0" },
];

export async function runAndroidLayouts(selectedProfiles, visit, reopen) {
  const restoreDisplay = prepareDisplay();
  const previousAppearance = await readAndroidAppearance();
  const errors = [];
  let appearance;
  try {
    A.sh("wm density 420", { quiet: true });
    A.sh("wm size 840x1920", { quiet: true });
    A.resetSizeCache();
    for (const profile of selectedProfiles) {
      appearance = profile;
      A.sh(`settings put system font_scale ${profile.font}`, { quiet: true });
      assert.equal(Number(A.sh("settings get system font_scale", { quiet: true }).trim()), Number(profile.font));
      assert.deepEqual(A.screenSize(), [840, 1920]);
      await chooseAndroidTheme(profile);
      await chooseAndroidFont(profile.lang, "normal");
      await visit({ ...profile, appFont: "normal" });
    }
  } catch (error) {
    errors.push(error);
    log("android.layout.fail", { appearance, error: error.message });
    try { A.screencap("android-layout-before-restoration"); }
    catch (captureError) { log("android.layout.capture.fail", { error: captureError.message }); }
  }

  const restore = [
    ["system display", restoreDisplay],
    ["app language and theme", () => chooseAndroidTheme(previousAppearance)],
    ["app text size", async () => chooseAndroidFont(await openAndroidSettings(), previousAppearance.appFont)],
    ["app appearance verification", async () => assert.deepEqual(await readAndroidAppearance(), previousAppearance)],
  ];
  if (reopen) restore.push(["trip screen", () => reopen(previousAppearance)]);

  for (const [setting, step] of restore) {
    try { await step(); }
    catch (error) {
      errors.push(error);
      log("android.layout.restore.fail", { setting, error: error.message });
    }
  }
  if (errors.length === 1) throw errors[0];
  if (errors.length) throw new AggregateError(errors, "Android layout checks and restoration");
}

async function openDetourCabinet(copy) {
  await AF.goHome();
  await AF.nav("Профиль");
  await A.scrollTap(copy.cabinetEntry);
  await A.waitFor(copy.cabinet);
}

export function verifyAndroidDetourLayout(sc, { selectedProfiles, driver, bookingId, userId, textByLanguage, reopen }) {
  return runAndroidLayouts(selectedProfiles.map(profile => ({ ...profile, font: "1.35" })), async appearance => {
    const copy = labels[appearance.lang];
    const text = textByLanguage[appearance.lang];
    const options = { action: true, inScrollable: true };
    if (driver) {
      await openDetourCabinet(copy);
      await observe(sc, appearance, "detour-close-entry", text.closeRequests, options);
      await A.scrollTap(text.closeRequests, { inScrollable: true });
      await observe(sc, appearance, "detour-closure-warning", text.closeRequestsWarning, { fixed: true });
      await observe(sc, appearance, "detour-closure-confirm", text.confirmClose, { action: true, fixed: true });
    } else {
      bookingDestination({ bookingId, userId }, "booking");
      await A.scrollTap(copy.openTrip, { bottom: 0.96, inScrollable: true });
      await observe(sc, appearance, "detour-propose-entry", text.proposePickup, options);
      await A.scrollTap(text.proposePickup, { inScrollable: true });
      await observe(sc, appearance, "detour-picker-title", text.pickerTitle, { fixed: true });
      await A.scrollTap(text.landmark, { inScrollable: true });
      await observe(sc, appearance, "detour-send", text.propose, options);
    }
    A.back();
  }, previous => driver ? openDetourCabinet(labels[previous.lang]) : reopen());
}

export function verifyAndroidFallbackLayout(sc, { profiles, driver, bookingId, userId, controls }) {
  async function open(profile) {
    const copy = labels[profile.lang];
    if (driver) {
      await openDetourCabinet(copy);
    } else {
      bookingDestination({ bookingId, userId }, "booking");
      await A.scrollTap(copy.openTrip, { bottom: 0.96, inScrollable: true });
    }
  }
  return runAndroidLayouts(profiles.map(profile => ({ ...profile, font: "1.35" })), async profile => {
    await open(profile);
    for (const { name, label, action } of controls[profile.lang]) {
      await observe(sc, profile, name, label, { action, inScrollable: true });
    }
  }, open);
}

export function verifyAndroidLayoutPhase(sc, fixture) {
  const reopen = fixture.phase === "confirmed" && !fixture.driver ? async ({ lang }) => {
    bookingDestination(fixture, "booking");
    await A.scrollTap(labels[lang].openTrip, { bottom: 0.96 });
  } : undefined;
  return runAndroidLayouts(profiles, profile => visitAndroidScreens(sc, profile, fixture), reopen);
}

export function verifyAndroidRecoveryLayout(sc, { lang, theme }, run) {
  return runAndroidLayouts([{ lang, theme, font: "1.35" }], profile =>
    run({
      lang,
      inspectRecovery: label => observe(sc, profile, "offer-recovery", label, { action: true }),
    }));
}

export function verifyAndroidPublicationLayout(sc, { lang, theme }, publish) {
  return runAndroidLayouts([{ lang, theme, font: "1.35" }], profile =>
    publish(lang, () => observe(sc, profile, "publish-trip-filled", labels[lang].publish, { action: true })));
}
