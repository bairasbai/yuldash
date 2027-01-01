import type { Lang } from "./lang";

export function SkipToContent({ lang }: { lang: Lang }) {
  return (
    <a
      href="#main-content"
      className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:rounded-full focus:bg-green-bright focus:px-4 focus:py-2 focus:font-semibold focus:text-night"
    >
      {lang === "ba" ? "Төп йөкмәткегә күсеү" : "Перейти к содержимому"}
    </a>
  );
}
