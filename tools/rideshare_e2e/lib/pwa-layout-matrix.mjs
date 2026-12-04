import assert from "node:assert/strict";
import { PWA, shot } from "./pwa.mjs";

const profiles = [["ru", "light"], ["ru", "dark"], ["ba", "dark"], ["ba", "light"]];
const settingsTitle = { ru: "Настройки", ba: "Көйләүҙәр" };
const themes = {
  ru: { light: "Светлая", dark: "Тёмная", system: "Как в системе" },
  ba: { light: "Яҡты", dark: "Ҡараңғы", system: "Системалағыса" },
};
const fontLabels = {
  ru: { normal: "Обычный", large: "Крупный", xlarge: "Очень крупный" },
  ba: { normal: "Ғәҙәти", large: "Ҙур", xlarge: "Бик ҙур" },
};

async function applyAppearance(page, { lang, theme, font }) {
  await page.goto(`${PWA}/settings`);
  await page.getByRole("heading", { name: /^(Настройки|Көйләүҙәр)$/ }).waitFor();
  const html = page.locator("html");
  if (await html.getAttribute("lang") !== lang) {
    await page.getByRole("button", { name: /^(Язык|Тел)(\s|$)/ }).click();
  }
  await page.getByRole("heading", { name: settingsTitle[lang], exact: true }).waitFor();
  if ((await html.getAttribute("data-theme") ?? "system") !== theme) {
    await page.getByRole("button", { name: /^Тема(\s|$)/ }).click();
    await page.getByRole("button", { name: themes[lang][theme], exact: true }).click();
    await page.waitForFunction(value => (document.documentElement.dataset.theme ?? "system") === value, theme);
  }
  if (await html.getAttribute("data-font-scale") !== font) {
    await page.getByRole("button", { name: /^(Размер текста|Текст ҙурлығы)(\s|$)/ }).click();
    await page.getByRole("button", { name: fontLabels[lang][font], exact: true }).click();
    await page.waitForFunction(value => document.documentElement.dataset.fontScale === value, font);
  }
}

function text(page, label) {
  return page.getByText(label, { exact: true }).first();
}

function button(page, label) {
  return page.getByRole("button", { name: label, exact: true }).first();
}

function confirmedScreens({ driver, bookingId, price, stopNames }) {
  const segment = stopNames.join(" → ");
  const home = {
    name: "search", path: "/map", action: true,
    open: (page, ru) => page.getByRole("button", { name: ru ? /^Откуда/ : /^Ҡайҙан/ }).first(),
  };
  const active = {
    name: "active-trip", path: `/trip/${bookingId}`, action: driver,
    details: page => [["segment", page.getByText(segment, { exact: false }).first()]],
    open(page, ru) {
      return driver
        ? button(page, ru ? "Выехал" : "Сыҡтым")
        : text(page, ru ? "Код посадки" : "Ултырыу коды");
    },
  };
  if (driver) {
    return [
      home,
      { name: "driver cabinet", path: "/driver", open: (page, ru) => text(page, ru ? "Кабинет водителя" : "Йөрөтөүсе кабинеты") },
      { name: "publish-trip", path: "/create-ride", open: (page, ru) => button(page, ru ? "Опубликовать" : "Баҫтырырға") },
      active,
    ];
  }
  return [
    home,
    {
      name: "booking", path: `/booking/${bookingId}`, action: true,
      details: page => [
        ["price", page.getByText(price, { exact: false }).first()],
        ["segment", page.getByText(segment, { exact: false }).first()],
      ],
      open(page, ru) {
        return button(page, ru ? "Открыть поездку" : "Сәфәрҙе асырға");
      },
    },
    active,
  ];
}

function completedScreens({ driver, bookingId, stopNames, price, route }) {
  return [
    {
      name: "receipt", path: `/receipt/${bookingId}`, action: true,
      details(page) {
        const receipt = page.locator(".receipt");
        return [
          ["price", receipt.getByText(price, { exact: false }).first()],
          ...stopNames.map((stop, index) => [`stop-${index + 1}`, receipt.getByText(stop, { exact: true }).first()]),
        ];
      },
      open(page, ru) {
        return button(page, ru ? "Поделиться квитанцией" : "Квитанция менән бүлешеү");
      },
    },
    ...(driver ? [{
      name: "driver-archive", path: "/driver",
      async open(page) {
        await page.getByText(route, { exact: true }).last().waitFor({ state: "visible" });
        return text(page, "Архив");
      },
    }] : [{
      name: "trip-history", path: "/rides", action: true,
      async open(page, ru) {
        const history = button(page, ru ? "История" : "Тарих");
        await history.click();
        const card = page.locator("article, .list-row, .card, li").filter({ hasText: route }).last();
        await card.getByText(price, { exact: false }).first().waitFor({ state: "visible" });
        return card.getByRole("button", { name: "Квитанция", exact: true });
      },
    }]),
  ];
}

export async function verifyPwaLayoutPhase(sc, { page, phase, bookingId, driver, price, stopNames, route }) {
  assert.equal(new URL(page.url()).origin, PWA, "A loopback PWA is required");
  const previous = await page.locator("html").evaluate(html => ({
    lang: html.lang, theme: html.dataset.theme ?? "system", font: html.dataset.fontScale ?? "normal",
  }));
  const previousUrl = page.url();
  const viewport = page.viewportSize();
  assert.ok(viewport, "An explicit viewport is required");
  const width = 320;
  const data = { driver, bookingId, price, stopNames, route };
  const screens = phase === "confirmed" ? confirmedScreens(data) : completedScreens(data);
  try {
    await page.setViewportSize({ width, height: 844 });
    for (const [lang, theme] of profiles) {
      await applyAppearance(page, { lang, theme, font: "xlarge" });
      for (const screen of screens) {
        await page.goto(PWA + screen.path);
        const control = await screen.open(page, lang === "ru");
        await control.waitFor({ state: "visible" });
        await control.scrollIntoViewIfNeeded();
        const state = await control.evaluate(element => {
          const html = document.documentElement;
          const rect = element.getBoundingClientRect();
          return {
            lang: html.lang, theme: html.dataset.theme, font: html.dataset.fontScale,
            zoom: Number(getComputedStyle(html).zoom),
            viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
            documentWidth: html.scrollWidth,
            left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
            width: rect.width, height: rect.height,
            scrollWidth: element.scrollWidth, clientWidth: element.clientWidth,
          };
        });
        const usable = !screen.action || await control.isEnabled() && state.width >= 48 && state.height >= 48;
        sc.check(state.lang === lang && state.theme === theme && state.font === "xlarge" &&
          state.viewportWidth === width && state.zoom === 1.3 && state.documentWidth <= width + 1 &&
          state.left >= -1 && state.right <= width + 1 && state.top >= -1 &&
          state.bottom <= state.viewportHeight + 1 && state.scrollWidth <= state.clientWidth + 1 && usable,
          "PWA reports usable localized control bounds in the narrow viewport with large text",
          { screen: screen.name, ...state });
        const prefix = `pwa-layout-${screen.name.replaceAll(" ", "-")}-${lang}-${theme}`;
        await shot(page, `${prefix}.png`);
        for (const [name, element] of screen.details?.(page) ?? []) {
          await element.waitFor({ state: "visible" });
          await element.scrollIntoViewIfNeeded();
          await shot(page, `${prefix}-${name}.png`);
        }
      }
    }
  } finally {
    await page.setViewportSize(viewport);
    await applyAppearance(page, previous);
    await page.goto(previousUrl);
  }
}
