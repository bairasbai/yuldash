"use strict";

const input = new URLSearchParams(location.hash.slice(1));
history.replaceState(null, "", location.pathname);

const copy = {
  ru: {
    title: "Тестовый реквизит",
    ready: "Передай тестовый реквизит и подтверди его в кабинете Юлдаша.",
    send: "Передать тестовый реквизит",
    retry: "Повторить передачу",
    busy: "Передаём реквизит…",
    done: "Реквизит передан. Вернись в Юлдаш, чтобы его подтвердить.",
    closed: "Открой окно заново через кабинет водителя в Юлдаше.",
    unknown: "Подтверждение передачи не пришло. Повтори или проверь статус в Юлдаше.",
  },
  ba: {
    title: "Һынау реквизиты",
    ready: "Һынау реквизитын тапшыр һәм Юлдаш кабинетында раҫла.",
    send: "Һынау реквизитын тапшырырға",
    retry: "Ҡабат тапшырырға",
    busy: "Реквизитты тапшырабыҙ…",
    done: "Реквизит тапшырылды. Раҫлау өсөн Юлдашҡа ҡайт.",
    closed: "Тәҙрәне Юлдашта водитель кабинеты аша яңынан ас.",
    unknown: "Тапшырыу тураһында раҫлау килмәне. Ҡабатла йәки Юлдашта торошон тикшер.",
  },
};
const lang = input.get("lang") === "ba" ? "ba" : "ru";
const text = copy[lang];
document.documentElement.lang = lang;
const theme = input.get("theme");
if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
document.title = text.title;
document.getElementById("heading").textContent = text.title;

const status = document.getElementById("status");
const button = document.getElementById("capture");
const id = input.get("id");
const ticket = input.get("ticket");
if (!/^[a-f0-9]{32}$/.test(id ?? "") || !/^[A-Za-z0-9_-]{32,2048}={0,2}$/.test(ticket ?? "")) {
  status.textContent = text.closed;
} else {
  const target = new URL("setup/" + id + "/widget-capture", location.href);
  const payload = JSON.stringify({ ticket, token: "synthetic-" + id });
  status.textContent = text.ready;
  button.textContent = text.send;
  button.hidden = false;
  button.addEventListener("click", async () => {
    if (button.disabled || button.hidden) return;
    button.disabled = true;
    status.textContent = text.busy;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(target, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: payload,
        cache: "no-store",
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
        signal: controller.signal,
      });
      if (response.status === 204) {
        status.textContent = text.done;
        button.hidden = true;
      } else if ([400, 401, 403, 404, 409, 422].includes(response.status)) {
        status.textContent = text.closed;
        button.hidden = true;
      } else {
        status.textContent = text.unknown;
        button.textContent = text.retry;
      }
    } catch {
      status.textContent = text.unknown;
      button.textContent = text.retry;
    } finally {
      clearTimeout(timeout);
      button.disabled = false;
    }
  });
}
