import assert from "node:assert/strict";
import { bundleComponent, button, checker, langMock, mount, text } from "./shallow-harness.mjs";

const checks = checker();
const local = globalThis.__rideSeriesReview = {};
const owner = { userId: 7, generation: "driver", namespace: "series-review-fixture" };
const monday = {
  id: 21, driver_id: 7, depart_at: "2031-06-02T18:40:00", terms_version: 4, seats_booked: 0,
  has_bookings: false, status: "active", series_managed: true,
};
const friday = { ...monday, id: 37, depart_at: "2031-06-06T18:40:00", seats_booked: 1, has_bookings: true };

for (const lang of ["ru", "ba"]) {
  const Screen = await bundleComponent("src/components/RideSeriesReview.tsx", {
    real: ["/utils/serverTime"],
    mocks: {
      "/i18n/lang": langMock(lang),
      "/api/rideSeries": "export const fetchRideSeriesReview = (...params) => globalThis.__rideSeriesReview.fetch(...params);",
      "/utils/bookingCommandStore": "export const isCurrentBookingOwner = owner => owner === globalThis.__rideSeriesReview.owner;",
    },
  });
  const named = (ru, ba) => lang === "ru" ? ru : ba;
  const openLabel = named("Изменить рейс серии", "Теҙмәләге сәфәрҙе үҙгәртеү");
  const proceedLabel = named("Продолжить для этого рейса", "Ошо сәфәр өсөн дауам итеү");
  const bookedLabel = named("Есть брони", "Брондәр бар");
  const noBookingsLabel = named("Без броней", "Брондәр юҡ");

  await checks.test(`${lang}: даты читаются перед действием и открывают только выбранный рейс`, async () => {
    local.owner = owner;
    local.fetch = async (id, requestOwner) => {
      assert.deepEqual([id, requestOwner], [monday.id, owner]);
      return [monday, friday];
    };
    const view = mount(Screen, { ride: monday, owner, children: ride => `edit:${ride.id}` });
    try {
      await view.settle();
      assert(!text(view.tree).includes("edit:"));
      await button(view.tree, openLabel).props.onClick();
      await view.settle();
      const shown = text(view.tree);
      assert(shown.includes("02.06.2031, 23:40") && shown.includes(noBookingsLabel));
      assert(shown.includes("06.06.2031, 23:40") && shown.includes(bookedLabel));
      assert(!shown.includes("04.06.2031") && !shown.includes("edit:"));
      button(view.tree, proceedLabel).props.onClick();
      await view.settle();
      assert(text(view.tree).includes("edit:21") && !text(view.tree).includes("edit:37"));
    } finally {
      view.unmount();
    }
  });

  await checks.test(`${lang}: сменившийся рейс показан новым местным днём и не разрешает правку старой карточки`, async () => {
    local.owner = owner;
    const moved = { ...monday, terms_version: 5, depart_at: "2031-06-02T19:25:00" };
    local.fetch = async () => [moved, friday];
    const view = mount(Screen, { ride: monday, owner, children: ride => `edit:${ride.id}` });
    try {
      await view.settle();
      await button(view.tree, openLabel).props.onClick();
      await view.settle();
      assert(text(view.tree).includes("03.06.2031, 00:25"));
      assert.equal(button(view.tree, proceedLabel), undefined);
      view.props.ride = moved;
      view.render();
      assert(button(view.tree, proceedLabel));
    } finally {
      view.unmount();
    }
  });

  await checks.test(`${lang}: ошибка и ответ старого аккаунта держат изменения закрытыми`, async () => {
    local.owner = owner;
    local.fetch = async () => { throw new Error("offline"); };
    const view = mount(Screen, { ride: monday, owner, children: ride => `edit:${ride.id}` });
    try {
      await view.settle();
      await button(view.tree, openLabel).props.onClick();
      await view.settle();
      assert.equal(button(view.tree, proceedLabel), undefined);
      let returnOld;
      local.fetch = () => new Promise(resolve => { returnOld = resolve; });
      button(view.tree, named("Повторить", "Ҡабатлау")).props.onClick();
      local.owner = { ...owner, generation: "other" };
      view.props.owner = local.owner;
      view.render();
      returnOld([monday, friday]);
      await view.settle();
      assert(!text(view.tree).includes(bookedLabel));
      assert.equal(button(view.tree, proceedLabel), undefined);
    } finally {
      view.unmount();
    }
  });
}

checks.done();
