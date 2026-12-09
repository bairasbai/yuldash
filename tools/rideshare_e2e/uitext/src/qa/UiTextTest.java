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
  private void collectExactVisible(AccessibilityNodeInfo node, String text,
                                   java.util.List<AccessibilityNodeInfo> matches) {
    if (node == null) return;
    if (node.isVisibleToUser() && (text.equals(node.getText() == null ? "" : node.getText().toString())
        || text.equals(node.getContentDescription() == null ? "" : node.getContentDescription().toString()))) {
      matches.add(node);
    }
    // Compose exposes virtual descendants through getChild, while the platform text search
    // may return no results for its accessibility provider.
    for (int i = 0; i < node.getChildCount(); i++) collectExactVisible(node.getChild(i), text, matches);
  }

  private AccessibilityNodeInfo exactVisible(AccessibilityNodeInfo root, String text, String check) {
    java.util.List<AccessibilityNodeInfo> matches = new java.util.ArrayList<>();
    collectExactVisible(root, text, matches);
    assertEquals(check, 1, matches.size());
    return matches.get(0);
  }

  private void clickInWindow(AccessibilityNodeInfo root, String text, String window) {
    assertNotNull("QA_EXPECT_ACTIVE_WINDOW", root);
    exactVisible(root, window, "QA_EXPECT_ONE_SHEET_TITLE");
    AccessibilityNodeInfo action = exactVisible(root, text, "QA_EXPECT_ONE_ACTION_LABEL");
    while (action != null && action.isVisibleToUser() && action.isEnabled() && !action.isClickable()) {
      action = action.getParent();
    }
    assertNotNull("QA_EXPECT_VISIBLE_BUTTON", action);
    assertTrue("QA_EXPECT_ENABLED_BUTTON", action.isVisibleToUser() && action.isEnabled() && action.isClickable());
    assertTrue("QA_EXPECT_ACTION_ACCEPTED", action.performAction(AccessibilityNodeInfo.ACTION_CLICK));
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
