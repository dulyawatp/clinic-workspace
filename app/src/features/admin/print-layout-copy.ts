import { useLocale } from "../../i18n/LocaleProvider";

export function usePrintLayoutCopy() {
  const { locale } = useLocale();
  return (thai: string, english: string) => locale === "th" ? thai : english;
}
