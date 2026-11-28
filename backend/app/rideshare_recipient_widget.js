"use strict";

const input = new URLSearchParams(location.hash.slice(1));
history.replaceState(null, "", location.pathname);

const copy = {
  ru: {
    title: "Тестовый реквизит",
    ready: "Передай тестовый реквизит и подтверди его в кабинете Юлдаша.",
    send: "Передать тестовый реквизит",
    opening: "Проверяем тестовый магазин…",
    bankReady: "Введи тестовые данные в форму ЮKassa. Затем подтверди реквизит в кабинете.",
    bankUnavailable: "Не удалось открыть форму ЮKassa.",
    openAgain: "Открыть форму снова",
    frame: "Тестовая форма ЮKassa",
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
    opening: "Һынау магазинын тикшерәбеҙ…",
    bankReady: "Һынау мәғлүмәттәрен ЮKassa формаһына яҙ. Шунан реквизитты кабинетта раҫла.",
    bankUnavailable: "ЮKassa формаһын асып булманы.",
    openAgain: "Форманы яңынан асырға",
    frame: "ЮKassa һынау формаһы",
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
const mode = input.get("mode") ?? "synthetic";
const ticketPattern = /^[A-Za-z0-9_-]{32,2048}={0,2}$/;
const rejected = new Set([400, 401, 403, 404, 409, 422]);
let action = null;

function show(message, label = null, onClick = null) {
  status.textContent = message;
  button.hidden = label === null;
  if (label !== null) button.textContent = label;
  action = onClick;
}

button.addEventListener("click", () => {
  if (!button.hidden) action?.();
});

async function request(step, payload) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    return await fetch(new URL("setup/" + id + "/" + step, location.href), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timeout);
  }
}

async function capture(payload) {
  show(text.busy);
  try {
    const result = await request("widget-capture", payload);
    if (result.status === 204) return show(text.done);
    if (rejected.has(result.status)) return show(text.closed);
  } catch {
    // The server may already have saved the same token.
  }
  show(text.unknown, text.retry, () => capture(payload));
}

function mountBankFrame(shopId, captureTicket) {
  const frame = document.createElement("iframe");
  const channel = new MessageChannel();
  frame.title = text.frame;
  frame.className = "bank-widget";
  frame.setAttribute("sandbox", "allow-scripts allow-forms");
  frame.referrerPolicy = "no-referrer";
  frame.src = new URL("widget-assets/sdk-frame", location.href).href;
  let closed = false;
  const timeout = setTimeout(unavailable, 15000);

  function close() {
    closed = true;
    clearTimeout(timeout);
    channel.port1.close();
    frame.remove();
  }

  function unavailable() {
    if (closed) return;
    close();
    show(text.bankUnavailable, text.openAgain, openBankForm);
  }

  channel.port1.onmessage = ({ data }) => {
    if (closed) return;
    if (data?.type === "ready") {
      clearTimeout(timeout);
      show(text.bankReady);
      return;
    }
    if (data?.type === "unavailable") return unavailable();
    if (data?.type !== "token" || typeof data.token !== "string" || !/^[!-~]{1,2048}$/.test(data.token)) return;
    close();
    void capture({ ticket: captureTicket, token: data.token });
  };
  frame.addEventListener("load", () => {
    if (!closed) frame.contentWindow?.postMessage(
      { type: "init", shopId, theme: theme === "dark" ? "dark" : "light" }, "*", [channel.port2],
    );
  }, { once: true });
  document.querySelector("main").append(frame);
}

async function openBankForm() {
  show(text.opening);
  try {
    const result = await request("widget-open", { ticket });
    if (rejected.has(result.status)) return show(text.closed);
    if (result.ok) {
      const { shop_id, capture_ticket, capture_ready } = await result.json();
      if (capture_ready === true) return show(text.done);
      if (typeof shop_id === "string" && /^[0-9]{1,64}$/.test(shop_id)
          && typeof capture_ticket === "string" && ticketPattern.test(capture_ticket)) {
        return mountBankFrame(shop_id, capture_ticket);
      }
    }
  } catch {
    // A failed verification or fetch can be retried without sending any card data.
  }
  show(text.bankUnavailable, text.openAgain, openBankForm);
}

if (!/^[a-f0-9]{32}$/.test(id ?? "") || !ticketPattern.test(ticket ?? "")) {
  show(text.closed);
} else if (mode === "synthetic") {
  show(text.ready, text.send, () => capture({ ticket, token: "synthetic-" + id }));
} else if (mode === "yookassa_test") {
  void openBankForm();
} else {
  show(text.closed);
}
