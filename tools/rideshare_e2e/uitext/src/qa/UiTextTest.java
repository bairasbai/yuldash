package qa;
import com.android.uiautomator.testrunner.UiAutomatorTestCase;
import android.view.accessibility.AccessibilityNodeInfo;
/** QA-only text input and scoped actions for the rideshare acceptance stand.
 *  The shell uiautomator process leaves the app process running. */
public class UiTextTest extends UiAutomatorTestCase {
  Object call(Object o, String name) throws Exception {
    Class<?> c = o.getClass();
    while (c != null) {
      try { java.lang.reflect.Method m = c.getDeclaredMethod(name); m.setAccessible(true); return m.invoke(o); }
      catch (NoSuchMethodException e) { c = c.getSuperclass(); }
    }
    throw new Exception(name);
  }
  void edits(AccessibilityNodeInfo n, java.util.List<AccessibilityNodeInfo> out) {
    if (n == null) return;
    if ("android.widget.EditText".contentEquals(n.getClassName())) out.add(n);
    for (int i = 0; i < n.getChildCount(); i++) edits(n.getChild(i), out);
  }
  private AccessibilityNodeInfo exactVisible(AccessibilityNodeInfo root, String text) {
    AccessibilityNodeInfo match = null;
    for (AccessibilityNodeInfo candidate : root.findAccessibilityNodeInfosByText(text)) {
      if (!candidate.isVisibleToUser() ||
          (!text.contentEquals(candidate.getText() == null ? "" : candidate.getText()) &&
           !text.contentEquals(candidate.getContentDescription() == null ? "" : candidate.getContentDescription()))) {
        continue;
      }
      assertNull("Expected one exact visible node in the active window", match);
      match = candidate;
    }
    return match;
  }

  private void clickInWindow(AccessibilityNodeInfo root, String text, String window) {
    assertNotNull("Expected active window", root);
    assertNotNull("Expected active sheet title", exactVisible(root, window));
    AccessibilityNodeInfo action = exactVisible(root, text);
    while (action != null && action.isVisibleToUser() && action.isEnabled() && !action.isClickable()) {
      action = action.getParent();
    }
    assertNotNull("Expected visible button", action);
    assertTrue("Expected enabled button", action.isVisibleToUser() && action.isEnabled() && action.isClickable());
    assertTrue("Accessibility click", action.performAction(AccessibilityNodeInfo.ACTION_CLICK));
    System.out.println("QA_ACTION_CLICK");
  }

  public void testType() throws Exception {
    String text = new String(android.util.Base64.decode(getParams().getString("value"), 0), "UTF-8");
    Object bridge = call(getUiDevice(), "getAutomatorBridge");
    Object controller = call(bridge, "getQueryController");
    AccessibilityNodeInfo root = (AccessibilityNodeInfo) call(controller, "getAccessibilityRootNode");
    String window = getParams().getString("window");
    if (window != null) {
      clickInWindow(root, text, new String(android.util.Base64.decode(window, 0), "UTF-8"));
      return;
    }
    java.util.List<AccessibilityNodeInfo> fields = new java.util.ArrayList<>();
    edits(root, fields);
    String idx = getParams().getString("index");
    AccessibilityNodeInfo field = idx == null ? root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) : fields.get(Integer.parseInt(idx));
    assertNotNull("Focused input", field);
    android.os.Bundle args = new android.os.Bundle();
    args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
    assertTrue("Accessibility text input", field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args));
    System.out.println("QA_TEXT_SET fields=" + fields.size());
  }
}
