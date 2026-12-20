import assert from "node:assert/strict";
import { load } from "./fake-react.mjs";

const owner = globalThis.__draftOwner = { userId: 19, generation: "first" };
const values = new Map();
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem: k => values.get(k) ?? null, setItem: (k,v) => values.set(k,v), removeItem: k => values.delete(k),
}});
const { loadTaxiRoute, saveTaxiRoute, discardTaxiRoute } = await load(
  'export * from "./src/utils/taxiRouteDraft";', [[/api\/client$/, `
    export const getAccountSession = () => globalThis.__draftOwner;
    export const getSessionGeneration = () => globalThis.__draftOwner.generation;
  `], [/components\/TaxiOrderExtras$/, 'export const TAXI_OPTIONS = [{code:"booster"}];']]);
const p = text => ({lat:51,lng:58,text,phone:"private"});
const route = {from:null,to:p("B"),stops:[p("1"),p("2")],category:"comfort",options:["booster"],
  womenOnly:true,roundTrip:true,returnWaitMin:60,when:"later",schedAt:"2026-12-15T12:00",comment:"private",price:101};
const first = saveTaxiRoute("first",route,null);
assert.ok(first);
const d = loadTaxiRoute("first");
assert.deepEqual(d.stops.map(s=>s.text),["1","2"]);
assert.equal(d.from,null);
assert.equal(d.schedAt,route.schedAt);
assert.ok(!JSON.stringify(d).includes("private") && !("price" in d));
owner.generation="second";
assert.equal(loadTaxiRoute("second"),null);
assert.equal(saveTaxiRoute("first",route,first),null);
owner.generation="first";
const next=saveTaxiRoute("first",{...route,from:p("A")},first);
discardTaxiRoute("first",first);
assert.equal(loadTaxiRoute("first").revision,next);
discardTaxiRoute("first",next);
assert.equal(values.size,0);
assert.equal(saveTaxiRoute("first",route,next),null);
assert.equal(saveTaxiRoute("first",{...route,to:p("B"),stops:[{}]},null),null);
assert.ok(saveTaxiRoute("first",route,null));
owner.userId=20;
assert.equal(loadTaxiRoute("first"),null);
assert.ok(saveTaxiRoute("first",route,null));
const saved=loadTaxiRoute("first").saved;
Date.now=()=>saved+86400000;
assert.equal(loadTaxiRoute("first"),null);
assert.equal(values.size,0);
console.log("✓ Черновик такси — владелец, порядок, приватность, отзыв и срок");
