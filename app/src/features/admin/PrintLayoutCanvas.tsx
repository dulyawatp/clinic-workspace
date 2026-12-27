import {
  DragDropProvider,
  KeyboardSensor,
  PointerSensor,
  useDraggable,
  useDroppable,
} from "@dnd-kit/react";
import { Fragment, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Button } from "../../design/components";
import { CERTIFICATE_FIELDS, type FieldAddress, moveField, type PrintField, type PrintLayout, removeColumn } from "./print-layout";
import { usePrintLayoutCopy } from "./print-layout-copy";

type Copy = ReturnType<typeof usePrintLayoutCopy>;
type ColumnAddress = Pick<FieldAddress, "section" | "column">;
type DragKind = "field" | "section";
const sameColumn = (a: ColumnAddress, b: ColumnAddress) => a.section === b.section && a.column === b.column;
const fieldKey = ({ section, column, index }: FieldAddress) => `${section}:${column}:${index}`;
const columnAt = (layout: PrintLayout, { section, column }: ColumnAddress) =>
  layout.sections[section]?.columns[column];

function readIndex(part: string | undefined) {
  if (part === undefined || !/^\d+$/.test(part)) return undefined;
  const index = Number(part);
  return Number.isSafeInteger(index) ? index : undefined;
}

function readFieldAddress(parts: string[]): FieldAddress | undefined {
  if (parts.length !== 3) return undefined;
  const [section, column, index] = parts.map(readIndex);
  if (section === undefined || column === undefined || index === undefined) return undefined;
  return { section, column, index };
}

const LINKS = [
  { fieldtype: "Link", fieldname: "patient", options: "Patient", en: "Patient", th: "ผู้ป่วย", sample: "SAMPLE-PATIENT" },
  { fieldtype: "Link", fieldname: "practitioner", options: "Healthcare Practitioner", en: "Practitioner", th: "แพทย์ผู้รักษา", sample: "SAMPLE-PRACTITIONER" },
] as const;
const NATIVE_FIELDS = [...LINKS, ...CERTIFICATE_FIELDS];

function Grip({ kind, id, label, disabled, instructions, children }: {
  kind: DragKind; id: string; label: string; disabled: boolean; instructions: string; children: ReactNode;
}) {
  const drag = useDraggable({ id: `${kind}:${id}`, type: kind, disabled, data: { label } });
  const copy = usePrintLayoutCopy();
  return (
    <div className="ple-grip-row" ref={drag.ref} data-dragging={drag.isDragging || undefined}>
      <button ref={drag.handleRef} className="pc-button pc-button--ghost ple-grip" type="button" aria-label={label}
        aria-describedby={instructions} aria-roledescription={copy("ที่จับสำหรับลาก", "drag handle")} title={label} disabled={disabled}>
        <svg aria-hidden="true" viewBox="0 0 16 20" fill="currentColor" width="16" height="20">
          {[4, 10, 16].map((y) => <g key={y}><circle cx="5" cy={y} r="1.5" /><circle cx="11" cy={y} r="1.5" /></g>)}
        </svg>
      </button>
      {children}
    </div>
  );
}

function DropSlot({ kind, id, disabled, empty, label }: {
  kind: DragKind; id: string; disabled: boolean; empty?: boolean; label?: string;
}) {
  const drop = useDroppable({ id: `${kind}-slot:${id}`, accept: kind, disabled, data: { label } });
  return (
    <div ref={drop.ref} className="ple-drop" data-empty={empty || undefined} data-over={drop.isDropTarget || undefined} aria-hidden={!empty}>
      {empty && label}
    </div>
  );
}

function replaceColumn(layout: PrintLayout, at: ColumnAddress, fields: PrintField[]): PrintLayout {
  return {
    ...layout,
    sections: layout.sections.map((section, s) => s !== at.section ? section : {
      ...section,
      columns: section.columns.map((column, c) => c === at.column ? { ...column, fields } : column),
    }),
  };
}

function columnName(copy: Copy, section: number, column: number) {
  return copy(`ส่วน ${section + 1} คอลัมน์ ${column + 1}`, `Section ${section + 1}, Column ${column + 1}`);
}

export function PrintLayoutCanvas({ layout, disabled, readOnly, certificateFields, onChange }: {
  layout: PrintLayout; disabled: boolean; readOnly: boolean; certificateFields: boolean; onChange: (layout: PrintLayout) => void;
}) {
  const copy = usePrintLayoutCopy();
  const previewId = useId();
  const collectionId = useId();
  const instructionsId = useId();
  const inspectorId = useId();
  const inspector = useRef<HTMLFieldSetElement>(null);
  const jumpToInspector = useRef(false);
  const [selection, setSelection] = useState<FieldAddress>();
  const [destination, setDestination] = useState<ColumnAddress>({ section: 0, column: 0 });
  const [fieldQuery, setFieldQuery] = useState("");
  const [announcement, setAnnouncement] = useState("");
  const selectedColumn = selection && columnAt(layout, selection);
  const selected = selection && selectedColumn?.fields[selection.index];
  const columns = layout.sections.flatMap((section, s) => section.columns.map((column, c) => ({
    section: s, column: c, length: column.fields.length,
  })));
  const addTo = columns.find((address) => sameColumn(address, destination)) ?? columns[0];
  const fieldSearch = fieldQuery.trim().toLowerCase();

  useEffect(() => {
    if (jumpToInspector.current && inspector.current) {
      jumpToInspector.current = false;
      inspector.current.focus();
    }
  }, [selection]);

  function changeField(patch: Partial<Pick<PrintField, "label" | "align" | "bold" | "font_size">> | { text: string }) {
    if (!selection || !selectedColumn || !selected || disabled) return;
    const fields = [...selectedColumn.fields];
    fields[selection.index] = { ...selected, ...patch };
    onChange(replaceColumn(layout, selection, fields));
  }

  function addField(field: PrintField) {
    if (disabled || !addTo) return;
    const fields = columnAt(layout, addTo)?.fields;
    if (!fields) return;
    onChange(replaceColumn(layout, addTo, [...fields, field]));
    jumpToInspector.current = true;
    setSelection({ section: addTo.section, column: addTo.column, index: fields.length });
    setAnnouncement(copy("เพิ่มช่องแล้ว", "Field added."));
  }

  function reorderField(from: FieldAddress, to: FieldAddress) {
    if (disabled) return;
    const moved = moveField(layout, from, to);
    const target = columnAt(moved, to);
    if (moved === layout || !target?.fields.length) return;
    onChange(moved);
    // Explicit move buttons remain in the inspector; keep keyboard users there.
    if (inspector.current?.contains(document.activeElement)) jumpToInspector.current = true;
    setSelection({
      ...to,
      index: Math.min(to.index, target.fields.length - 1),
    });
    setDestination({ section: to.section, column: to.column });
    setAnnouncement(copy(`ย้ายช่องไปยัง${columnName(copy, to.section, to.column)}แล้ว`, `Field moved to ${columnName(copy, to.section, to.column)}.`));
  }

  function reorderSection(from: number, to: number) {
    const section = layout.sections[from];
    if (disabled || from === to || !section || !layout.sections[to]) return;
    const selectedSection = selection && layout.sections[selection.section];
    const destinationSection = addTo && layout.sections[addTo.section];
    const sections = [...layout.sections];
    sections.splice(from, 1);
    sections.splice(to, 0, section);
    if (selection && selectedSection) setSelection({ ...selection, section: sections.indexOf(selectedSection) });
    if (addTo && destinationSection) setDestination({ ...addTo, section: sections.indexOf(destinationSection) });
    onChange({ ...layout, sections });
    setAnnouncement(copy(`ย้ายส่วนไปยังตำแหน่ง ${to + 1} แล้ว`, `Section moved to position ${to + 1}.`));
  }

  function drop(source: string, target: string) {
    const [kind, ...from] = source.split(":");
    const [slot, ...to] = target.split(":");
    if (kind === "field" && slot === "field-slot") {
      const start = readFieldAddress(from);
      const end = readFieldAddress(to);
      if (!start || !end) return;
      // Drop slots describe gaps in the original column; the model takes final indexes.
      if (sameColumn(start, end) && start.index < end.index) end.index -= 1;
      reorderField(start, end);
    } else if (kind === "section" && slot === "section-slot" && from.length === 1 && to.length === 1) {
      const start = readIndex(from[0]);
      const end = readIndex(to[0]);
      if (start === undefined || end === undefined) return;
      reorderSection(start, start < end ? end - 1 : end);
    }
  }

  function addSection() {
    const section = layout.sections.length;
    onChange({ ...layout, sections: [...layout.sections, { label: "", columns: [{ label: "", fields: [] }] }] });
    setDestination({ section, column: 0 });
    setAnnouncement(copy(`เพิ่มส่วน ${section + 1} แล้ว`, `Section ${section + 1} added.`));
  }

  function addColumn(section: number) {
    const current = layout.sections[section];
    if (disabled || current?.columns.length !== 1) return;
    const sections = [...layout.sections];
    sections[section] = { ...current, columns: [...current.columns, { label: "", fields: [] }] };
    onChange({ ...layout, sections });
    setDestination({ section, column: 1 });
  }

  function deleteColumn(section: number, column: number) {
    onChange(removeColumn(layout, section, column));
    if (selection?.section === section && selection.column > column) {
      setSelection({ ...selection, column: selection.column - 1 });
    }
    if (destination.section === section) setDestination({ section, column: 0 });
  }

  const matchingNative = (certificateFields ? NATIVE_FIELDS : LINKS).filter(({ en, th, fieldname }) =>
    [th, en.toLowerCase(), fieldname].some((value) => value.includes(fieldSearch)));
  const staticMatches = ["static text", "ข้อความคงที่"].some((value) => value.includes(fieldSearch));
  const srInstructions = copy(
    "ลากจากที่จับ หรือเลือกช่องแล้วใช้ปุ่มย้าย กด Space เพื่อเริ่มใช้แป้นพิมพ์ กดปุ่มลูกศรเพื่อเลื่อน และกด Space เพื่อวาง",
    "Drag by the handle, or select a field and use the move buttons. For keyboard dragging, press Space to pick up, arrow keys to move, and Space to drop.",
  );

  return (
    <div className="ple-workspace">
      {!readOnly && <div className="ple-work">
        <div className="ple-builder" aria-labelledby={collectionId}>
          <div className="ple-toolbar">
            <h4 id={collectionId}>{copy("จัดวางรูปแบบ", "Layout builder")}</h4>
            <Button onClick={addSection} disabled={disabled}>{copy("เพิ่มส่วน", "Add section")}</Button>
          </div>
          <p id={instructionsId} className="pc-note">{srInstructions}</p>
          <DragDropProvider sensors={[PointerSensor, KeyboardSensor]} onDragEnd={({ canceled, operation }) => {
            if (!canceled && operation.source && operation.target) drop(String(operation.source.id), String(operation.target.id));
          }}>
            {layout.sections.map((section, s) => (
              <Fragment key={s}>
                <DropSlot kind="section" id={String(s)} disabled={disabled || layout.sections.length < 2} />
                <section className="ple-section">
                  <div className="ple-toolbar ple-section__bar">
                    <Grip kind="section" id={String(s)} label={copy(`ลากส่วน ${s + 1}`, `Drag Section ${s + 1}`)} instructions={instructionsId} disabled={disabled || layout.sections.length < 2}>
                      <h5>{copy(`ส่วน ${s + 1}`, `Section ${s + 1}`)}{section.label && ` · ${section.label}`}</h5>
                    </Grip>
                    <div className="ple-actions">
                      <Button size="sm" disabled={disabled || s === 0} onClick={() => reorderSection(s, s - 1)} aria-label={copy(`ย้ายส่วน ${s + 1} ขึ้น`, `Move Section ${s + 1} up`)}>
                        {copy("ขึ้น", "Up")}
                      </Button>
                      <Button size="sm" disabled={disabled || s === layout.sections.length - 1} onClick={() => reorderSection(s, s + 1)} aria-label={copy(`ย้ายส่วน ${s + 1} ลง`, `Move Section ${s + 1} down`)}>
                        {copy("ลง", "Down")}
                      </Button>
                      {section.columns.length === 1 && <Button size="sm" disabled={disabled} onClick={() => addColumn(s)}>{copy("เพิ่มคอลัมน์", "Add column")}</Button>}
                    </div>
                  </div>
                  <div className="ple-columns" data-columns={section.columns.length}>
                    {section.columns.map((column, c) => (
                      <div key={c} role="group" aria-label={columnName(copy, s, c)} className="ple-column">
                        <div className="ple-toolbar ple-column__bar">
                          <span>{copy(`คอลัมน์ ${c + 1}`, `Column ${c + 1}`)}{column.label && ` · ${column.label}`}</span>
                          {section.columns.length === 2 && column.fields.length === 0 &&
                            <Button size="sm" variant="ghost" disabled={disabled} onClick={() => deleteColumn(s, c)}
                              aria-label={copy(`ลบคอลัมน์ ${c + 1}`, `Remove Column ${c + 1}`)}>{copy("ลบคอลัมน์", "Remove column")}</Button>}
                        </div>
                        {column.fields.map((field, index) => {
                          const address = { section: s, column: c, index };
                          const key = fieldKey(address);
                          const certificate = CERTIFICATE_FIELDS.find(({ fieldname }) => fieldname === field.fieldname);
                          const label = field.label || (certificate ? copy(certificate.th, certificate.en) :
                            field.fieldtype === "Link" ? field.fieldname : copy("ข้อความ", "Text"));
                          const current = Boolean(selection && fieldKey(selection) === key);
                          return (
                            <Fragment key={index}>
                              <DropSlot kind="field" id={key} disabled={disabled} />
                              <div className="ple-field" data-selected={current || undefined}>
                                <Grip kind="field" id={key} disabled={disabled} instructions={instructionsId}
                                  label={copy(`ลาก ${label} รายการ ${index + 1}`, `Drag ${label}, item ${index + 1}`)}>
                                  <button type="button" className="ple-field__pick" disabled={disabled} aria-pressed={current}
                                    aria-controls={selected ? inspectorId : undefined}
                                    onClick={() => {
                                      jumpToInspector.current = true;
                                      setSelection(address);
                                      setDestination(address);
                                    }}
                                    aria-label={copy(`แก้ไข ${label}`, `Edit ${label}`)}>
                                    <strong>{label}</strong>
                                    <span>{field.fieldtype === "Static Text" ? field.text || copy("ข้อความคงที่", "Static text") :
                                      certificate ? copy("ช่องใบรับรองแพทย์", "Certificate field") : field.fieldname}</span>
                                  </button>
                                </Grip>
                              </div>
                            </Fragment>
                          );
                        })}
                        <DropSlot kind="field" id={fieldKey({ section: s, column: c, index: column.fields.length })}
                          disabled={disabled} empty={!column.fields.length} label={copy("ยังไม่มีช่อง · วางช่องที่นี่", "Empty · drop a field here")} />
                      </div>
                    ))}
                  </div>
                </section>
              </Fragment>
            ))}
            <DropSlot kind="section" id={String(layout.sections.length)} disabled={disabled || layout.sections.length < 2} />
          </DragDropProvider>
          {!layout.sections.length && <p className="ple-empty">{copy("เพิ่มส่วนเพื่อเริ่มจัดวาง", "Add a section to start arranging fields.")}</p>}
        </div>
        {selected && selection && selectedColumn && (
          <FieldInspector
            key={fieldKey(selection)}
            id={inspectorId}
            inspector={inspector}
            copy={copy}
            field={selected}
            selection={selection}
            columns={columns}
            disabled={disabled}
            onChange={changeField}
            onMove={(to) => reorderField(selection, to)}
            onRemove={() => {
              const fields = selectedColumn.fields.filter((_, index) => index !== selection.index);
              onChange(replaceColumn(layout, selection, fields));
              setSelection(undefined);
              setAnnouncement(copy("ลบช่องแล้ว", "Field removed."));
            }}
          />
        )}
        {addTo && (
          <fieldset className="ple-palette" disabled={disabled}>
            <legend>{copy("เพิ่มช่อง", "Add a field")}</legend>
            <div className="ple-form-line">
              <label className="ple-control">
                {copy("ค้นหาช่องบันทึกทางคลินิก", "Find Clinical Note fields")}
                <input type="search" value={fieldQuery} onChange={(event) => setFieldQuery(event.target.value)} />
              </label>
              <label className="ple-control">
                {copy("เพิ่มไปยัง", "Add to")}
                <select value={`${addTo.section}:${addTo.column}`} onChange={(event) => {
                  const next = columns.find(({ section, column }) => `${section}:${column}` === event.target.value);
                  if (next) setDestination({ section: next.section, column: next.column });
                }}>
                  {columns.map(({ section, column }) => <option key={`${section}:${column}`} value={`${section}:${column}`}>{columnName(copy, section, column)}</option>)}
                </select>
              </label>
            </div>
            <div className="ple-actions">
              {staticMatches && <Button size="sm" onClick={() => addField({ label: copy("ข้อความ", "Text"), fieldtype: "Static Text", fieldname: "static_text", custom: 1, text: "" })}>
                {copy("เพิ่มข้อความคงที่", "Add static text")}
              </Button>}
              {matchingNative.map(({ th, en, sample: _sample, ...field }) => (
                <Button size="sm" key={field.fieldname} onClick={() => addField({ ...field, label: copy(th, en), show_label: 1 })}>
                  {copy(`เพิ่ม${th}`, `Add ${en}`)}
                </Button>
              ))}
              {!staticMatches && !matchingNative.length && <p className="pc-note">{copy("ไม่พบช่องที่ตรงกับคำค้น", "No fields match this search.")}</p>}
            </div>
          </fieldset>
        )}
        <span role="status" className="ple-sr-only">{announcement}</span>
      </div>}
      <section className="ple-preview" aria-labelledby={previewId}>
        <div className="ple-preview__head">
          <h4 id={previewId}>{copy("ตัวอย่างรูปแบบ", "Sample preview")}</h4>
          <p>{copy("ใช้ข้อมูลสมมติเท่านั้น ไม่ใช่ตัวอย่างไฟล์ PDF", "Fictional data only. This is not a PDF preview.")}</p>
        </div>
        <div className="ple-paper">
          <div className="ple-paper__label">
            <span lang="th">ข้อมูลสมมติ</span><span aria-hidden="true"> / </span><span lang="en">Sample</span>
          </div>
          {layout.sections.some((section) => section.columns.some((column) => column.fields.length)) ? layout.sections.map((section, s) => (
            <div className="ple-paper__section" key={s}>
              {section.label && <strong>{section.label}</strong>}
              <div className="ple-paper__columns" data-columns={section.columns.length}>
                {section.columns.map((column, c) => <div key={c}>
                  {column.fields.map((field, i) => (
                    <div className="ple-paper__item" key={i} style={{
                      textAlign: field.align,
                      fontWeight: field.bold === 1 ? 700 : undefined,
                      fontSize: field.font_size ? `${Math.min(144, field.font_size) / 16}rem` : undefined,
                    }}>
                      {field.fieldtype === "Static Text" ? field.text : <>
                        <strong>{field.label}</strong>
                        <span lang={field.fieldtype === "Small Text" ? "th" : "en"}>
                          {NATIVE_FIELDS.find(({ fieldname }) => fieldname === field.fieldname)?.sample}
                        </span>
                      </>}
                    </div>
                  ))}
                </div>)}
              </div>
            </div>
          )) : <p className="ple-empty">{copy("เพิ่มช่องเพื่อดูการจัดวางในตัวอย่าง", "Add fields to see how they sit on the page.")}</p>}
        </div>
      </section>
    </div>
  );
}

function FieldInspector({ id, inspector, copy, field, selection, columns, disabled, onChange, onMove, onRemove }: {
  id: string; inspector: React.RefObject<HTMLFieldSetElement>;
  copy: Copy; field: PrintField; selection: FieldAddress; columns: (ColumnAddress & { length: number })[]; disabled: boolean;
  onChange: (patch: Partial<Pick<PrintField, "label" | "align" | "bold" | "font_size">> | { text: string }) => void;
  onMove: (to: FieldAddress) => void; onRemove: () => void;
}) {
  const [moveTo, setMoveTo] = useState("");
  const siblings = columns.find((column) => sameColumn(column, selection))?.length ?? 0;
  const otherColumn = columns.find((column) => column.section === selection.section && column.column !== selection.column);
  const otherSections = columns.filter((column) => column.section !== selection.section);
  const picked = otherSections.find(({ section, column }) => `${section}:${column}` === moveTo);
  return (
    <fieldset id={id} ref={inspector} tabIndex={-1} className="ple-inspector" disabled={disabled}>
      <legend>{copy("แก้ไขช่อง", "Edit field")} · {columnName(copy, selection.section, selection.column)} · {selection.index + 1}</legend>
      {field.fieldtype === "Static Text" && (
        <label className="ple-control">
          {copy("เนื้อหาข้อความ", "Text content")}
          <textarea value={field.text} rows={3} onChange={(event) => onChange({ text: event.target.value })} />
        </label>
      )}
      <div className="ple-form-line">
        <label className="ple-control">
          {copy("ป้ายชื่อ", "Label")}
          <input value={field.label} onChange={(event) => onChange({ label: event.target.value })} />
        </label>
        <label className="ple-control">
          {copy("การจัดแนว", "Alignment")}
          <select value={field.align ?? ""} onChange={(event) => onChange({ align: (event.target.value || undefined) as PrintField["align"] })}>
            <option value="">{copy("ค่าเริ่มต้น", "Default")}</option>
            <option value="left">{copy("ซ้าย", "Left")}</option>
            <option value="center">{copy("กึ่งกลาง", "Center")}</option>
            <option value="right">{copy("ขวา", "Right")}</option>
          </select>
        </label>
        <label className="ple-control">
          {copy("ขนาดตัวอักษร", "Font size")}
          <input type="number" min={1} max={144} step={1} value={field.font_size ?? ""} onChange={(event) => {
            onChange({ font_size: event.target.value ? event.target.valueAsNumber : undefined });
          }} />
        </label>
        <label className="ple-check"><input type="checkbox" checked={field.bold === 1} onChange={(event) => onChange({ bold: event.target.checked ? 1 : 0 })} />{copy("ตัวหนา", "Bold")}</label>
      </div>
      <div className="ple-actions">
        <Button size="sm" onClick={() => onMove({ ...selection, index: selection.index - 1 })} disabled={selection.index === 0}>{copy("ย้ายขึ้น", "Move up")}</Button>
        <Button size="sm" onClick={() => onMove({ ...selection, index: selection.index + 1 })} disabled={selection.index >= siblings - 1}>{copy("ย้ายลง", "Move down")}</Button>
        {otherColumn && <Button size="sm" onClick={() => onMove({ ...otherColumn, index: otherColumn.length })}>
          {copy(`ย้ายไปคอลัมน์ ${otherColumn.column + 1}`, `Move to Column ${otherColumn.column + 1}`)}
        </Button>}
        <Button size="sm" variant="ghost" onClick={onRemove}>{copy("ลบช่อง", "Remove field")}</Button>
      </div>
      {otherSections.length > 0 && (
        <div className="ple-form-line">
          <label className="ple-control">
            {copy("ย้ายไปส่วนอื่น", "Move to another section")}
            <select value={moveTo} onChange={(event) => setMoveTo(event.target.value)}>
              <option value="">{copy("เลือกปลายทาง", "Choose destination")}</option>
              {otherSections.map(({ section, column }) => <option key={`${section}:${column}`} value={`${section}:${column}`}>{columnName(copy, section, column)}</option>)}
            </select>
          </label>
          <Button size="sm" disabled={!picked} onClick={() => picked && onMove({ ...picked, index: picked.length })}>{copy("ย้ายช่อง", "Move field")}</Button>
        </div>
      )}
    </fieldset>
  );
}
