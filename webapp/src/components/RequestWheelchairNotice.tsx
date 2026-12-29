import { Link } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { wheelchairUnavailableText } from "../utils/requestWheelchair";

export default function RequestWheelchairNotice({ showHelp = true }: { showHelp?: boolean }) {
  const { appText } = useLang();
  return (
    <p className="field__hint" role="status">
      {appText(...wheelchairUnavailableText)}.
      {showHelp && <>{" "}<Link to="/help">{appText("Помощь", "Ярҙәм")}</Link></>}
    </p>
  );
}
