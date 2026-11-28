"use strict";

const SDK = "https://yookassa.ru/payouts-data/3.1.0/widget.js";
const parentOrigin = new URL(location.href).origin;
let started = false;

window.addEventListener("message", async ({ source, origin, data, ports }) => {
  if (started || window.parent === window || source !== window.parent || origin !== parentOrigin
      || ports.length !== 1 || data?.type !== "init" || typeof data.shopId !== "string"
      || !/^[0-9]{1,64}$/.test(data.shopId)) return;
  started = true;
  const [port] = ports;
  const dark = data.theme === "dark";
  let finished = false;

  function finish(result) {
    if (finished) return;
    finished = true;
    port.postMessage(result);
    port.close();
  }

  try {
    await new Promise((resolve, reject) => {
      const sdk = document.createElement("script");
      sdk.src = SDK;
      sdk.referrerPolicy = "no-referrer";
      sdk.onload = resolve;
      sdk.onerror = reject;
      document.head.append(sdk);
    });
    const widget = new window.PayoutsData({
      type: "safedeal",
      account_id: data.shopId,
      lang: "ru_RU",
      customization: { colors: dark ? { background: "#1e2923", control_primary: "#a0d7bc" }
        : { background: "#ffffff", control_primary: "#185b44" } },
      success_callback(result) {
        if (typeof result?.payout_token === "string" && /^[!-~]{1,2048}$/.test(result.payout_token)) {
          finish({ type: "token", token: result.payout_token });
        } else {
          finish({ type: "unavailable" });
        }
      },
      error_callback() {
        finish({ type: "unavailable" });
      },
    });
    await widget.render("payout-form");
    if (!finished) port.postMessage({ type: "ready" });
  } catch {
    finish({ type: "unavailable" });
  }
});
