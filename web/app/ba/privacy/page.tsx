import type { Metadata } from "next";
import { LEGAL } from "@/components/config";
import { LegalView } from "@/components/LegalView";
import { PRIVACY } from "@/components/legal-content";

// The Russian source is canonical until a reviewed translation is available.
export const metadata: Metadata = {
  title: `${PRIVACY.title.ba} — Юлдаш`,
  alternates: { canonical: LEGAL.privacy, languages: {} },
};

export default function Page() {
  return <LegalView doc={PRIVACY} path={LEGAL.privacy} lang="ba" />;
}
