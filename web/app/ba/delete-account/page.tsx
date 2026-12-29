import type { Metadata } from "next";
import { LEGAL } from "@/components/config";
import { LegalView } from "@/components/LegalView";
import { DELETE_ACCOUNT } from "@/components/legal-content";

// The Russian source is canonical until a reviewed translation is available.
export const metadata: Metadata = {
  title: `${DELETE_ACCOUNT.title.ba} — Юлдаш`,
  alternates: { canonical: LEGAL.deleteAccount, languages: {} },
};

export default function Page() {
  return <LegalView doc={DELETE_ACCOUNT} path={LEGAL.deleteAccount} lang="ba" />;
}
