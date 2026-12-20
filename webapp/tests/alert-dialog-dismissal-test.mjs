import assert from "node:assert/strict";
import { bundleComponent, checker, mount, ofType } from "./shallow-harness.mjs";

const AlertDialog = await bundleComponent("src/components/AlertDialog.tsx");
const t = checker();

for (const modal of [false, true]) {
  await t.test(`${modal ? "native" : "inline"} dialog blocks implicit dismissal while busy`, () => {
    const windowBefore = globalThis.window;
    const eventTarget = new EventTarget();
    globalThis.window = eventTarget;
    let closed = 0;
    const h = mount(AlertDialog, {
      title: "Подтвердить",
      modal,
      onClose: () => { closed++; },
    });

    function implicitClose() {
      if (modal) {
        let canceled = false;
        h.tree.props.onCancel({ preventDefault: () => { canceled = true; } });
        assert.ok(canceled, "native dismissal is controlled by the component");
      } else {
        const escape = new Event("keydown");
        Object.defineProperty(escape, "key", { value: "Escape" });
        eventTarget.dispatchEvent(escape);
      }
      h.tree.props.onClick();
    }

    try {
      h.props.confirm = { label: "Да", busy: true, onClick: () => {} };
      h.render();
      implicitClose();
      assert.equal(closed, 0, "the command is still running");

      h.props.confirm = { ...h.props.confirm, busy: false, disabled: true };
      h.props.dismiss = { label: "Отмена", disabled: true, onClick: () => {} };
      h.render();
      implicitClose();
      assert.equal(closed, 0, "explicitly disabled dismissal also blocks Escape and backdrop");

      h.props.dismiss = { ...h.props.dismiss, disabled: false };
      h.render();
      implicitClose();
      assert.equal(closed, 2, "backdrop and Escape work again");
      assert.equal(ofType(h.tree, "button")[0].props.disabled, false);
    } finally {
      h.unmount();
      globalThis.window = windowBefore;
    }
  });
}
t.done();
