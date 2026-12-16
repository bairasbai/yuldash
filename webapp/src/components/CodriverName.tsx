import type { CodriverSummary } from "../api/rides";
import { useLang } from "../i18n/lang";

export default function CodriverName({ codriver }: { codriver?: CodriverSummary | null }) {
  const { appText } = useLang();
  if (!codriver?.name?.trim()) return null;
  return <p className="list-row__sub codriver-name" data-testid="codriver-name">
    {appText("Второй водитель", "Икенсе йөрөтөүсе")} · {codriver.name}
  </p>;
}
