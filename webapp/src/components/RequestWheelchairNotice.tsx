import { Link } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { wheelchairUnavailableText } from "../utils/requestWheelchair";

export default function RequestWheelchairNotice({ showHelp = true }: { showHelp?: boolean }) {
  const { appText } = useLang();
  return (
    <div>
      <p className="field__hint" role="status">{appText(...wheelchairUnavailableText)}.</p>
      {showHelp && (
        <Link to="/help" className="btn-ghost request-wheelchair-help">
          {appText("Помощь", "Ярҙәм")}
        </Link>
      )}
    </div>
  );
}
