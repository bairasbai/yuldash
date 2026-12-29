// VITE_API_BASE=/__taxi_wait_phase npm run build
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { preview } from "vite";
const { chromium } = createRequire(import.meta.url)("playwright");
const root = fileURLToPath(new URL("../../", import.meta.url));
const server = await preview({ root, configFile:false, preview:{ host:"127.0.0.1", port:0 }, logLevel:"error" });
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
const key = "yuldash.draft.taxi-route-v1";
const api = "/__taxi_wait_phase";
let browser;
try {
  browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_PATH,
    args:["--disable-background-networking","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  for (const lang of ["ru","ba"]) for (const theme of ["light","dark"]) {
    // Маршрут задаём вручную. Не ждём системного диалога о геолокации в headless.
    const ctx=await browser.newContext({serviceWorkers:"block",permissions:[],viewport:{width:320,height:750},colorScheme:theme});
    const token = "e30." + Buffer.from(JSON.stringify({sub:"19"})).toString("base64url") + ".fixture";
    await ctx.addInitScript(({lang,theme,token})=>{
      localStorage.setItem("yuldash.lang",lang);
      localStorage.setItem("yuldash.theme",theme);
      localStorage.setItem("yuldash.session","synthetic-taxi-draft");
      localStorage.setItem("yuldash.token",token);
      localStorage.setItem("yuldash.refresh","synthetic-refresh");
    },{lang,theme,token});
    const estimates=[], orders=[];
    await ctx.routeWebSocket("**/*",s=>s.close());
    await ctx.route("**/*",r=>{
      const u=new URL(r.request().url());
      if(u.origin!==origin)return r.abort();
      if(!u.pathname.startsWith(api+"/"))return r.continue();
      const path=u.pathname.slice(api.length);
      if(path==="/config/features")return r.fulfill({json:{taxi:true}});
      if(path==="/instant/nearby-drivers")return r.fulfill({json:{drivers:[]}});
      if(path==="/me/update")return r.fulfill({json:{ok:true,language:lang}});
      if(path==="/me")return r.fulfill({json:{id:19,role:"passenger",verified:true}});
      if(path==="/instant/availability")return r.fulfill({json:{enabled:true}});
      if (path === "/places/saved") return r.fulfill({ json: [
        { id: 2, kind: "home", label: "Тестовая подача", address: "Тестовая подача", lat: 50.01, lng: 55.01 },
        { id: 3, kind: "work", label: "Тестовое назначение", address: "Тестовое назначение", lat: 50.03, lng: 55.03 },
      ] });
      if(path==="/instant/estimate"){
        estimates.push(r.request().postDataJSON());
        return r.fulfill({json:{price:312,base_price:312,distance_km:45,eta_min:45,round_trip_available:true}});
      }
      if(path.startsWith("/instant/orders")&&r.request().method()==="POST"){
        orders.push(path);
        if(path==="/instant/orders/attempt/v2")assert.equal(r.request().postDataJSON().max_price_kop,31200);
        if(path==="/instant/orders/attempt/v2")return r.fulfill({json:{
          id:74,passenger_id:19,role:"passenger",status:"cancelled",cancel_by:"passenger",
          from_text:"Альфа",to_text:"Бета",price_estimate:312,cancel_fee_kop:0,
        }});
      }
      return r.fulfill({json:[]});
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(10000);
    const errors=[];
    page.on("pageerror", e=>errors.push(e.message));
    await page.goto(origin+"/taxi");
    const toggle=page.locator(".taxi-draft input");
    const expand=page.getByRole("button",{name:lang==="ru"?"Развернуть панель":"Панелде йәйеү",exact:true});
    await toggle.waitFor();
    assert.equal(await toggle.isChecked(),false);
    assert.equal(await page.evaluate(k=>localStorage.getItem(k),key),null);
    await page.getByRole("textbox", { name: lang === "ru" ? "Откуда едем" : "Ҡайҙан барабыҙ" }).click();
    await page.getByRole("button", { name: "Тестовая подача", exact: true }).click();
    await page.getByRole("textbox", { name: lang === "ru" ? "Куда едем" : "Ҡайҙа барабыҙ" }).click();
    await page.getByRole("button", { name: "Тестовое назначение", exact: true }).click();

    const pay = page.locator(".taxi-order-footer__pay");
    await pay.click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: lang === "ru" ? "Переводом по СБП" : "СБП аша күсереү", exact: true }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(page.url(), origin + "/taxi");
    assert.equal((await pay.innerText()).trim(), "СБП");
    assert.equal(await pay.evaluate(button => button === document.activeElement), true);
    await pay.click();
    const selected = dialog.getByRole("button", { name: lang === "ru" ? "Переводом по СБП" : "СБП аша күсереү", exact: true });
    assert.equal(await selected.getAttribute("aria-pressed"), "true");
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await pay.evaluate(button => button === document.activeElement), true);
    for (const point of ["Тестовая подача", "Тестовое назначение"]) {
      await page.getByText(point, { exact: true }).first().waitFor();
    }
    assert.equal(await page.evaluate(k => localStorage.getItem(k), key), null);
    assert.deepEqual(orders, []);
    await expand.click();
    await toggle.check();
    await page.waitForFunction(k=>localStorage.getItem(k)!==null,key);
    await page.evaluate(k=>{
      const d=JSON.parse(localStorage.getItem(k));
      const p=(text,lat)=>({text,lat,lng:58});
      Object.assign(d.data,{from:p("Альфа",52),to:p("Бета",53),stops:[p("Один",52.1),p("Два",52.3)],
        category:"comfort",womenOnly:true,options:["booster"],roundTrip:true,returnWaitMin:120});
      localStorage.setItem(k,JSON.stringify(d));
    },key);
    const seed=await page.evaluate(k=>localStorage.getItem(k),key);
    await page.reload();
    await page.locator(".taxi-route__chosen").first().waitFor();
    assert.match(await page.locator(".taxi-sheet__header").innerText(),/Альфа/);
    await expand.press("Enter");
    await toggle.waitFor();
    assert.equal(await toggle.isChecked(),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await page.waitForFunction(()=>document.body.innerText.includes("312"));
    assert.deepEqual(estimates.at(-1).waypoints.map(p=>p.text),["Один","Два"]);
    assert.equal(estimates.at(-1).category,"comfort");
    assert.equal(estimates.at(-1).return_wait_min,120);
    assert.deepEqual(estimates.at(-1).options,["booster"]);
    const filter=page.locator(".taxi-women:not(.taxi-draft) input");
    assert.equal(await filter.isChecked(),true);
    await filter.uncheck();
    await page.waitForFunction(k=>JSON.parse(localStorage.getItem(k)).data.womenOnly===false,key);
    await page.evaluate(k=>{
      const d=JSON.parse(localStorage.getItem(k));
      d.data.when="later";
      d.data.schedAt="2020-01-01T12:00";
      localStorage.setItem(k,JSON.stringify(d));
    },key);
    const before=estimates.length;
    await page.reload();
    await page.locator(".taxi-route__chosen").first().waitFor();
    await expand.press("Enter");
    await toggle.waitFor();
    assert.equal(await filter.isChecked(),false);
    assert.equal(await page.locator("input[type=datetime-local]").inputValue(),"2020-01-01T12:00");
    assert.equal(await page.locator(".taxi-order-footer__cta").isEnabled(),false);
    assert.equal(estimates.length,before);
    await toggle.uncheck();
    await page.waitForFunction(k=>!localStorage.getItem(k),key);
    await page.reload();
    await toggle.waitFor();
    assert.equal(await toggle.isChecked(),false);
    assert.equal(await page.locator(".taxi-route__chosen").count(),0);
    assert.deepEqual(orders,[]);
    await page.evaluate(([k,d])=>localStorage.setItem(k,d),[key,seed]);
    await page.reload();
    const submit=page.locator(".taxi-order-footer__cta");
    await page.waitForFunction(()=>document.querySelector(".taxi-order-footer__cta")?.disabled===false);
    if(theme==="dark"){
      // Соседняя вкладка сохранила более свежую версию в открытой форме.
      const other=await ctx.newPage();
      await other.goto(origin+"/taxi");
      await other.locator(".taxi-route__chosen").first().waitFor();
      await other.evaluate(k=>{
        const d=JSON.parse(localStorage.getItem(k));
        d.data.revision="different-revision";
        d.data.to.text="Гамма";
        localStorage.setItem(k,JSON.stringify(d));
      },key);
      await other.close();
    }
    await submit.click();
    await page.getByRole("button",{name:lang==="ru"?"Новый заказ":"Яңы заказ",exact:true}).click();
    await toggle.waitFor();
    assert.equal(await toggle.isChecked(),false);
    assert.equal(await page.locator(".taxi-route__chosen").filter({hasText:"Бета"}).count(),0);
    assert.deepEqual(orders,["/instant/orders/attempt/v2"]);
    const saved=await page.evaluate(k=>localStorage.getItem(k),key);
    if(theme==="light")assert.equal(saved,null);
    else assert.equal(JSON.parse(saved).data.to.text,"Гамма");
    assert.deepEqual(errors,[]);
    console.log(lang,theme,"passed");
    await ctx.close();
  }
} finally {
  await browser?.close();
  await server.close();
}
