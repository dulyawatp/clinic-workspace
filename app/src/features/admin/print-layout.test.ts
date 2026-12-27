import fixture from "@clinic/contracts/fixtures/clinical-note-layout.json";
import { expect, it } from "vitest";
import { moveField, parsePrintLayout, removeColumn } from "./print-layout";

const load = () => parsePrintLayout(JSON.stringify(fixture));

it("round-trips all native fixture keys without adding editor IDs", () => {
  expect(JSON.parse(JSON.stringify(load()))).toStrictEqual(fixture);
});

it("preserves supported native text controls and empty columns", () => {
  const draft = structuredClone(fixture);
  Object.assign(draft.sections[0]!.columns[0]!.fields[0]!, {
    text: "ไทย & English\nSample",
    fieldname: "static_text_ab12",
    align: "right",
    font_size: 24,
    bold: 0,
  });
  draft.sections[0]!.columns.push({ label: "", fields: [] });
  expect(parsePrintLayout(JSON.stringify(draft))).toStrictEqual(draft);
});

it.each([
  JSON.stringify(fixture).replace('"sections":', '"sections":null,"sections":'),
  JSON.stringify(fixture).replace('"label":', '"label":"discarded","\\u006cabel":'),
])("rejects duplicate keys before returning normalized JSON", (raw) => {
  expect(() => parsePrintLayout(raw)).toThrow();
});

it("accepts escaped Unicode pairs and key-like text inside strings", () => {
  const raw = JSON.stringify(fixture).replace(
    "ใบรับรองแพทย์ SAMPLE", String.raw`Quoted \"label\": {Sample} \uD83D\uDE00`,
  );
  const field = parsePrintLayout(raw).sections[0]!.columns[0]!.fields[0]!;
  expect(field).toMatchObject({ text: 'Quoted "label": {Sample} 😀' });
});

it.each([
  ["malformed JSON", "{"],
  ["wrong root", "[]"],
  ["native style", JSON.stringify({ ...fixture, custom_style: "" })],
  ["invalid zone", JSON.stringify({ ...fixture, header: fixture.sections[0] })],
  ["three columns", JSON.stringify({ ...fixture, sections: [
    { label: "", columns: Array.from({ length: 3 }, () => ({ label: "", fields: [] })) },
  ] })],
  ["zero columns", JSON.stringify({ ...fixture, sections: [{ label: "", columns: [] }] })],
])("rejects %s instead of dropping it", (_reason, raw) => {
  expect(() => parsePrintLayout(raw)).toThrow();
});

it.each([
  { text: "{{ value }}" },
  { text: "{% statement %}" },
  { text: "{# comment #}" },
  { text: "<b>heading</b>" },
  { text: "\uD83D" },
  { label: "\uDE00" },
  { label: "{{ value }}" },
  { align: "inherit" },
  { bold: true },
  { font_size: "18px" },
  { font_size: 0 },
  { font_size: 145 },
  { html: "" },
  { id: "drag-id" },
  { remove: 1 },
])("rejects unsupported text field data: %o", (patch) => {
  const draft = structuredClone(fixture);
  Object.assign(draft.sections[0]!.columns[0]!.fields[0]!, patch);
  expect(() => parsePrintLayout(JSON.stringify(draft))).toThrow();
});

it.each([
  { fieldname: "notes" },
  { fieldtype: "Data" },
  { options: "User" },
  { custom: 1 },
  { show_label: 0 },
  { link_path: "name" },
])("rejects unsupported Link field data: %o", (patch) => {
  const draft = structuredClone(fixture);
  Object.assign(draft.sections[1]!.columns[0]!.fields[0]!, patch);
  expect(() => parsePrintLayout(JSON.stringify(draft))).toThrow();
});

it("accepts omitted Link show_label and inclusive font size limits", () => {
  const draft = structuredClone(fixture);
  for (const [index, size] of [1, 144].entries()) {
    const field = draft.sections[1]!.columns[index]!.fields[0]!;
    Reflect.deleteProperty(field, "show_label");
    Object.assign(field, { font_size: size });
  }
  expect(parsePrintLayout(JSON.stringify(draft))).toStrictEqual(draft);
});

it("moves one field into an empty column without mutating native input", () => {
  const layout = load();
  const source = layout.sections[1]!.columns[0]!;
  const empty = { label: "", fields: [] };
  layout.sections[0]!.columns.push(empty);
  const field = source.fields[0]!;
  const moved = moveField(layout, { section: 1, column: 0, index: 0 }, { section: 0, column: 1, index: 0 });
  const target = moved.sections[0]!.columns[1]!;
  expect(target.fields).toEqual([field]);
  expect(target.fields[0]).toBe(field);
  expect(moved.sections[1]!.columns[0]!.fields).toEqual([]);
  expect(source.fields).toEqual([field]);
  expect(empty.fields).toEqual([]);
});

it("reorders by final index and keeps identical text blocks independently addressable", () => {
  const layout = load();
  const fields = layout.sections[0]!.columns[0]!.fields;
  const first = fields[0]!;
  const link = layout.sections[1]!.columns[0]!.fields[0]!;
  const duplicate = { ...first };
  fields.push(link, duplicate);
  const moved = moveField(layout, { section: 0, column: 0, index: 0 }, { section: 0, column: 0, index: 2 });
  const ordered = moved.sections[0]!.columns[0]!.fields;
  expect(ordered).toEqual([link, duplicate, first]);
  expect(ordered[1]).toBe(duplicate);
  expect(ordered[2]).toBe(first);
  expect(fields).toEqual([first, link, duplicate]);
});

it("returns unchanged layout on canceled, same, or invalid drops", () => {
  const layout = load();
  const from = { section: 0, column: 0, index: 0 };
  expect(moveField(layout, from, null)).toBe(layout);
  expect(moveField(layout, from, from)).toBe(layout);
  expect(moveField(layout, from, { section: 20, column: 0, index: 0 })).toBe(layout);
  expect(moveField(layout, { ...from, index: -1 }, { ...from, index: 1 })).toBe(layout);
  expect(moveField(layout, from, { ...from, index: 20 })).toBe(layout);
});

it("refuses occupied or last-column removal and removes an empty second column", () => {
  const layout = load();
  expect(() => removeColumn(layout, 1, 1)).toThrow();
  const moved = moveField(layout, { section: 0, column: 0, index: 0 }, { section: 1, column: 1, index: 1 });
  expect(() => removeColumn(moved, 0, 0)).toThrow();
  moved.sections[0]!.columns.push({ label: "", fields: [] });
  expect(removeColumn(moved, 0, 1).sections[0]!.columns).toEqual([{ label: "", fields: [] }]);
  expect(moved.sections[0]!.columns).toHaveLength(2);
});
it("round-trips the seven certificate fields with their native types", () => {
  const fields = [
    ["number", "Data"], ["license", "Data"], ["opinion", "Small Text"], ["issued_on", "Date"],
    ["visit_on", "Date"], ["leave_from", "Date"], ["leave_to", "Date"],
  ].map(([name, fieldtype]) => ({ fieldname: `custom_clinic_certificate_${name}`, fieldtype, label: "ตัวอย่าง", show_label: 1 }));
  const layout = { header: { columns: [] }, footer: { columns: [] }, sections: [{ label: "", columns: [{ label: "", fields }] }] };
  expect(parsePrintLayout(JSON.stringify(layout))).toEqual(layout);
  const leaveEnd = fields[6];
  if (!leaveEnd) throw new Error("Missing leave end field");
  leaveEnd.fieldtype = "Data";
  expect(() => parsePrintLayout(JSON.stringify(layout))).toThrow();
});
