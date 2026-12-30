import { SiteDocument, siteMetadata, siteViewport } from "../site-document";

export const metadata = siteMetadata;
export const viewport = siteViewport;

export default function RussianLayout({ children }: { children: React.ReactNode }) {
  return <SiteDocument lang="ru">{children}</SiteDocument>;
}
