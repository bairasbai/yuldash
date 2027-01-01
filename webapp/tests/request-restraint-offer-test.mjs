import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, ofType } from "./shallow-harness.mjs";

const t = checker();
const h = globalThis.__restraintOffer = { generation: "driver", sent: [], reads: [], flag: "on" };
const item = { id: 22, seats: 2, child_seat: true, child_restraint_request: { seats: 1, boosters: 1 },
  category: "regular", from_city: "Сибай", to_city: "Акъяр", matched_ride_id: 7,
  matched_ride_from_city: "Сибай", matched_ride_to_city: "Акъяр", matched_ride_depart_at: "2030-01-01T10:00:00Z",
  matched_pickup_stop: "А", matched_dropoff_stop: "Б" };
const client = `export class ApiError extends Error {constructor(status,message){super(message);this.status=status}};globalThis.__restraintOffer.ApiError=ApiError;export const getSessionGeneration=()=>globalThis.__restraintOffer.generation;export const API_BASE='';export const isAccountSession=()=>true;`;
const editorMock = `export const useRestraintOfferCapability=()=>({state:globalThis.__restraintOffer.flag});export const RestraintOfferStatus='RestraintOfferStatus',RequestRestraintEditor='RequestRestraintEditor';`;
for (const lang of ["ru", "ba"]) {
  const Respond = await bundleComponent("src/screens/RequestsFeedScreen.tsx", {
    exportName: "RespondSheet", real: ["/utils/childRestraint", "/utils/format"], mocks: {
      "/i18n/lang": langMock(lang), "/api/client": client,
      "/RequestChildRestraint": `export const useRestraintOfferCapability=()=>({state:globalThis.__restraintOffer.flag});export const RestraintOfferStatus='RestraintOfferStatus';`,
      "/features": "export const getFeatures=()=>({rides:true});export const useFeatures=getFeatures;",
      "/featureRules": "export const isRideCategoryOpen=()=>true;",
      "/api/requests": `export const fetchRequestsFeed=()=>{},fetchMyResponses=()=>{},withdrawResponse=()=>{};
        export const fetchChildRestraintOffer=async(id,ride,price)=>{const h=globalThis.__restraintOffer;h.reads.push([id,ride,price]);return {version:'v'+price,ride_id:ride,price,vehicle:'Тестовая машина',pickup_stop:'А',dropoff_stop:'Б',child_restraint_request:{seats:1,boosters:1}}};
        export const respondToRequest=async(...args)=>{const h=globalThis.__restraintOffer;h.sent.push(args);if(h.failure)throw h.failure;return{id:81}};`,
      "/useSheetExit": "export const useSheetExit=()=>({leaving:false,portal:n=>n,dialogProps:{},close(){}});",
    },
  });
  const send = f => ofType(f.tree, "button").at(-1);
  const ride = f => ofType(f.tree, "input").find(n => n.props.type === "radio");
  await t.test(`${lang}: preview alone never sends or confirms; price change revokes consent`, async () => {
    h.sent = []; h.reads = []; h.flag = "on";
    const f = mount(Respond, { item, onClose() {}, onDone() {} });
    await f.settle();
    assert.equal(send(f).props.disabled, true);
    ride(f).props.onChange(); await f.settle();
    assert.deepEqual(h.reads, [[22, 7, 0]]);
    assert.equal(h.sent.length, 0); assert.equal(send(f).props.disabled, true);
    const consent = () => ofType(f.tree, "input").find(n => n.props.type === "checkbox");
    consent().props.onChange({ target: { checked: true } }); await f.settle();
    assert.equal(send(f).props.disabled, false);
    ofType(f.tree, "input").find(n => n.props.inputMode === "numeric").props.onChange({ target: { value: "450" } });
    await f.settle(); assert.equal(send(f).props.disabled, true);
    consent().props.onChange({ target: { checked: true } }); await f.settle();
    await send(f).props.onClick();
    assert.equal(h.sent.length, 1);
    assert.equal(h.sent[0][3], 7);
    assert.deepEqual(h.sent[0][5], { child_restraint_confirmed: true, child_restraint_offer_version: "v450" });
    f.unmount();
  });
  for (const scenario of ["legacy", "off", "separate"]) await t.test(`${lang}: ${scenario} cannot send an equipment promise`, async () => {
    h.sent = []; h.reads = []; h.flag = scenario === "off" ? "off" : "on";
    const f = mount(Respond, { item: scenario === "legacy" ? { ...item, child_restraint_request: null } : item,
      onClose() {}, onDone() {} });
    await f.settle();
    const radios = ofType(f.tree, "input").filter(n => n.props.type === "radio");
    radios[scenario === "separate" ? 1 : 0].props.onChange(); await f.settle();
    assert.equal(send(f).props.disabled, true);
    await send(f).props.onClick(); assert.equal(h.sent.length, 0); assert.equal(h.reads.length, 0);
    f.unmount();
  });
  await t.test(`${lang}: 409 rereads conditions and requires a new explicit confirmation`, async () => {
    h.sent = []; h.reads = []; h.flag = "on";
    h.failure = new h.ApiError(409, "Условия изменились");
    const f = mount(Respond, { item, onClose() {}, onDone() {} }); await f.settle();
    ride(f).props.onChange(); await f.settle();
    ofType(f.tree, "input").find(n => n.props.type === "checkbox").props.onChange({ target: { checked: true } });
    await f.settle(); await send(f).props.onClick(); await f.settle();
    assert.equal(send(f).props.disabled, true);
    assert.equal(h.reads.length, 1); // Conflict resets the selected ride before another preview.
    ride(f).props.onChange(); await f.settle();
    assert.equal(h.reads.length, 2); assert.equal(send(f).props.disabled, true);
    assert.equal(ofType(f.tree, "input").find(n => n.props.type === "checkbox").props.checked, false);
    assert.equal(h.sent.length, 1); h.failure = null; f.unmount();
  });
  const formMocks = {
    "/i18n/lang": langMock(lang), "/api/client": client, "/RequestChildRestraint": editorMock,
    "react-router-dom": "export const useNavigate=()=>()=>{};export const useParams=()=>({id:'22'});",
    "/features": "export const getFeatures=()=>({rides:true});export const useFeatures=getFeatures;",
    "/featureRules": "export const isRideCategoryOpen=()=>true;",
    "/api/requests": `export const fetchMyRequests=async()=>[globalThis.__restraintOffer.row];
      export const editRequest=async(id,body)=>{globalThis.__restraintOffer.sent.push(body);return{id}};
      export const createRequest=async(body)=>{globalThis.__restraintOffer.sent.push(body);return{id:22}};`,
  };
  const Create = await bundleComponent("src/screens/CreateRequestScreen.tsx", {
    real: ["/utils/childRestraint", "/utils/format", "/utils/requestWheelchair"], mocks: formMocks,
  });
  await t.test(`${lang}: creation requires typed quantities and enforces passenger count`, async () => {
    h.flag = "on"; h.sent = [];
    const f = mount(Create); await f.settle();
    ofType(f.tree, "CityField")[0].props.onChange("Сибай");
    ofType(f.tree, "CityField")[1].props.onChange("Акъяр"); await f.settle();
    button(f.tree, lang === "ru" ? "Дополнительно" : "Өҫтәмә").props.onClick(); await f.settle();
    button(f.tree, lang === "ru" ? "Нужно детское кресло" : "Бала урыны кәрәк").props.onClick(); await f.settle();
    const submit = () => button(f.tree, lang === "ru" ? "Найти водителя" : "Йөрөтөүсе табырға");
    assert.equal(submit().props.disabled, true);
    ofType(f.tree, "RequestRestraintEditor")[0].props.onChange({ seats: 1, boosters: 1 }); await f.settle();
    assert.equal(submit().props.disabled, true);
    ofType(f.tree, "RequestRestraintEditor")[0].props.onChange({ seats: 0, boosters: 1 }); await f.settle();
    assert.equal(submit().props.disabled, false); await submit().props.onClick();
    assert.deepEqual(h.sent[0].child_restraint_request, { seats: 0, boosters: 1 });
    f.unmount();
  });
  const Edit = await bundleComponent("src/screens/EditRequestScreen.tsx", {
    real: ["/utils/childRestraint"], mocks: formMocks,
  });
  await t.test(`${lang}: editing preserves absent field and sends null only on explicit removal`, async () => {
    h.flag = "on"; h.sent = []; h.row = { id: 22, status: "active", from_city: "Сибай", to_city: "Акъяр", seats: 2,
      child_seat: true, child_restraint_request: { seats: 1, boosters: 1 }, can_request_child_restraint: true };
    let f = mount(Edit); await f.settle();
    ofType(f.tree, "textarea")[0].props.onChange({ target: { value: "Тест" } }); await f.settle();
    await button(f.tree, lang === "ru" ? "Сохранить изменения" : "Үҙгәрештәрҙе һаҡларға").props.onClick();
    assert.equal(Object.hasOwn(h.sent[0], "child_restraint_request"), false); f.unmount();
    f = mount(Edit); await f.settle();
    ofType(f.tree, "RequestRestraintEditor")[0].props.onChange(null); await f.settle();
    await button(f.tree, lang === "ru" ? "Сохранить изменения" : "Үҙгәрештәрҙе һаҡларға").props.onClick();
    assert.deepEqual(h.sent[1], { child_restraint_request: null }); f.unmount();
  });
}
const canAccept = await bundleComponent("src/components/RequestChildRestraint.tsx", {
  exportName: "canAcceptRestraintOffer", real: ["/utils/childRestraint"],
});
await t.test("legacy, zero counts and unconfirmed promise cannot be accepted", () => {
  assert.equal(canAccept({}), true);
  assert.equal(canAccept({ child_seat: true }), false);
  assert.equal(canAccept({ child_seat: true, child_restraint_request: { seats: 0, boosters: 0 }, child_restraint_confirmed: true }), false);
  assert.equal(canAccept({ child_restraint_request: { seats: 1, boosters: 1 } }), false);
  assert.equal(canAccept({ child_restraint_request: { seats: 1, boosters: 1 }, child_restraint_confirmed: true }), true);
});
const capability = await bundleComponent("src/components/RequestChildRestraint.tsx", {
  exportName: "useRestraintOfferCapability", mocks: {
    "/api/client": `export const getSessionGeneration=()=>globalThis.__restraintOffer.generation;
      export const apiGet=async()=>{const h=globalThis.__restraintOffer;if(h.capError)throw Error('offline');return h.capResult};`,
  },
});
await t.test("capability defaults off, reports an error and supports explicit retry", async () => {
  h.capResult = {}; h.capError = false;
  const f = mount(capability); await f.settle(); assert.equal(f.tree.state, "off");
  h.capError = true; f.tree.retry(); await f.settle(); assert.equal(f.tree.state, "error");
  h.capError = false; h.capResult = { child_restraint_offer: true };
  f.tree.retry(); await f.settle(); assert.equal(f.tree.state, "on"); f.unmount();
});
t.done();
