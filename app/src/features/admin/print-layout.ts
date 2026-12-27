type FieldFormat = {
  align?: "left" | "center" | "right";
  bold?: 0 | 1;
  font_size?: number;
};

// Native field names and types match core/certificate_fields.py.
export const CERTIFICATE_FIELDS = [
  { fieldname: "custom_clinic_certificate_number", fieldtype: "Data", en: "Certificate number", th: "เลขที่ใบรับรองแพทย์", sample: "SAMPLE-CERT-001" },
  { fieldname: "custom_clinic_certificate_license", fieldtype: "Data", en: "Medical license number", th: "เลขที่ใบอนุญาตประกอบวิชาชีพเวชกรรม", sample: "SAMPLE-LIC-001" },
  { fieldname: "custom_clinic_certificate_opinion", fieldtype: "Small Text", en: "Medical opinion", th: "ความเห็นแพทย์", sample: "อาการดีขึ้น พักผ่อนให้เพียงพอ" },
  { fieldname: "custom_clinic_certificate_issued_on", fieldtype: "Date", en: "Date issued", th: "วันที่ออกใบรับรอง", sample: "2026-12-02" },
  { fieldname: "custom_clinic_certificate_visit_on", fieldtype: "Date", en: "Visit date", th: "วันที่เข้ารับการตรวจ", sample: "2026-12-01" },
  { fieldname: "custom_clinic_certificate_leave_from", fieldtype: "Date", en: "Leave start date", th: "วันที่เริ่มลาพัก", sample: "" },
  { fieldname: "custom_clinic_certificate_leave_to", fieldtype: "Date", en: "Leave end date", th: "วันที่สิ้นสุดการลาพัก", sample: "" },
] as const;

type NativeField<T> = T extends { fieldtype: string; fieldname: string } ? Pick<T, "fieldtype" | "fieldname"> : never;

export type PrintField = FieldFormat & { label: string } & (
  | { fieldtype: "Static Text"; fieldname: string; custom: 1; text: string }
  | ({ fieldtype: "Link"; show_label?: 1; custom?: 0 } & (
    | { fieldname: "patient"; options: "Patient" }
    | { fieldname: "practitioner"; options: "Healthcare Practitioner" }
  ))
  | (NativeField<(typeof CERTIFICATE_FIELDS)[number]> & { show_label?: 1; custom?: 0 })
);
export type PrintColumn = { label: string; fields: PrintField[] };
export type PrintSection = { label: string; columns: PrintColumn[] };
export type PrintLayout = {
  header: { columns: [] };
  footer: { columns: [] };
  sections: PrintSection[];
};
export type FieldAddress = { section: number; column: number; index: number };

function unsupported(): never {
  throw new Error("Unsupported native print layout");
}

function requireUniqueKeys(raw: string): void {
  // JSON.parse already checked syntax. Scan whole strings and braces so quoted
  // punctuation never changes object scope, and decode keys to catch aliases.
  const objects: Set<string>[] = [];
  for (const [token, quoted, colon] of raw.matchAll(/("(?:[^"\\]|\\.)*")(\s*:)?|[{}]/gu)) {
    if (token === "{") objects.push(new Set());
    else if (token === "}") objects.pop();
    else if (quoted && colon) {
      const key = JSON.parse(quoted) as string;
      const keys = objects.at(-1);
      if (!keys || keys.has(key)) unsupported();
      keys.add(key);
    }
  }
}

function object(value: unknown, keys: readonly string[]): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value) ||
      Object.keys(value).some((key) => !keys.includes(key))) {
    unsupported();
  }
  return value as Record<string, unknown>;
}

function plainText(value: unknown): boolean {
  // Unicode regex matches lone surrogates, but not supplementary code points.
  return typeof value === "string" &&
    !/[<>]|\{[{%#]|[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\ud800-\udfff]/u.test(value);
}

function flag(value: unknown): boolean {
  return value === 0 || value === 1;
}

function validateField(value: unknown): void {
  const common = ["label", "fieldtype", "fieldname", "align", "bold", "font_size", "custom"];
  const field = object(value, [...common, "text", "options", "show_label"]);
  if (!plainText(field.label) ||
      ("align" in field && field.align !== "left" && field.align !== "center" && field.align !== "right") ||
      ("bold" in field && !flag(field.bold)) ||
      ("font_size" in field && (typeof field.font_size !== "number" ||
        !Number.isInteger(field.font_size) || field.font_size < 1 || field.font_size > 144))) {
    unsupported();
  }
  if (field.fieldtype === "Static Text") {
    if ("options" in field || "show_label" in field || field.custom !== 1 ||
        typeof field.fieldname !== "string" || !/^static_text(?:_[A-Za-z0-9]+)*$/u.test(field.fieldname) ||
        !plainText(field.text)) {
      unsupported();
    }
    return;
  }
  if ("text" in field ||
      ("custom" in field && field.custom !== 0) ||
      ("show_label" in field && field.show_label !== 1)) {
    unsupported();
  }
  if (field.fieldtype === "Link") {
    if ((field.fieldname === "patient" && field.options === "Patient") ||
        (field.fieldname === "practitioner" && field.options === "Healthcare Practitioner")) return;
  } else if (!("options" in field) && CERTIFICATE_FIELDS.some(({ fieldname, fieldtype }) =>
    fieldname === field.fieldname && fieldtype === field.fieldtype)) return;
  unsupported();
}

/** Validate without normalizing or dropping native values. Serialize with JSON.stringify. */
export function parsePrintLayout(raw: string): PrintLayout {
  const parsed: unknown = JSON.parse(raw);
  requireUniqueKeys(raw);
  const layout = object(parsed, ["header", "footer", "sections"]);
  for (const value of [layout.header, layout.footer]) {
    const { columns } = object(value, ["columns"]);
    if (!Array.isArray(columns) || columns.length !== 0) unsupported();
  }
  if (!Array.isArray(layout.sections)) unsupported();
  for (const value of layout.sections) {
    const section = object(value, ["label", "columns"]);
    if (!plainText(section.label) || !Array.isArray(section.columns) ||
        section.columns.length < 1 || section.columns.length > 2) {
      unsupported();
    }
    for (const value of section.columns) {
      const column = object(value, ["label", "fields"]);
      if (!plainText(column.label) || !Array.isArray(column.fields)) unsupported();
      column.fields.forEach(validateField);
    }
  }
  return layout as PrintLayout;
}

/** Destination index is final position (length also means append). Invalid/canceled drops are no-ops. */
export function moveField(layout: PrintLayout, from: FieldAddress, to: FieldAddress | null | undefined): PrintLayout {
  if (!to || ![from.section, from.column, from.index, to.section, to.column, to.index]
    .every((index) => Number.isInteger(index) && index >= 0)) return layout;

  const source = layout.sections[from.section]?.columns[from.column];
  const target = layout.sections[to.section]?.columns[to.column];
  const field = source?.fields[from.index];
  if (!source || !target || !field || to.index > target.fields.length) return layout;
  const sameColumn = from.section === to.section && from.column === to.column;
  if (sameColumn && from.index === Math.min(to.index, target.fields.length - 1)) return layout;

  return {
    ...layout,
    sections: layout.sections.map((section, s) => {
      if (s !== from.section && s !== to.section) return section;
      return {
        ...section,
        columns: section.columns.map((column, c) => {
          const take = s === from.section && c === from.column;
          const put = s === to.section && c === to.column;
          if (!take && !put) return column;
          const fields = [...column.fields];
          if (take) fields.splice(from.index, 1);
          if (put) fields.splice(to.index, 0, field);
          return { ...column, fields };
        }),
      };
    }),
  };
}

/** Only an empty non-final column may be removed. */
export function removeColumn(layout: PrintLayout, sectionIndex: number, columnIndex: number): PrintLayout {
  const section = layout.sections[sectionIndex];
  const column = section?.columns[columnIndex];
  if (!section || !column || section.columns.length < 2 || column.fields.length > 0) {
    throw new Error("Only an empty column in a two-column section can be removed");
  }
  const sections = [...layout.sections];
  sections[sectionIndex] = { ...section, columns: section.columns.filter((_, index) => index !== columnIndex) };
  return { ...layout, sections };
}
