import type { Metadata } from "next";
import { LEGAL } from "@/components/config";
import { LegalView } from "@/components/LegalView";
import { TERMS } from "@/components/legal-content";

// The Russian source is canonical until a reviewed translation is available.
export const metadata: Metadata = {
  title: `${TERMS.title.ba} — Юлдаш`,
  alternates: { canonical: LEGAL.terms, languages: {} },
};

export default function Page() {
  return <LegalView doc={TERMS} path={LEGAL.terms} lang="ba" />;
}
