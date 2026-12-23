import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { PrintLayoutSettings } from "./AdminClinicalPage";

type Transport = typeof import("../../transport/native/print-layouts");
const transport = vi.hoisted(() => ({
  listPrintLayouts: vi.fn<Transport["listPrintLayouts"]>(),
  loadPrintLayout: vi.fn<Transport["loadPrintLayout"]>(),
  createPrintLayout: vi.fn<Transport["createPrintLayout"]>(),
  savePrintLayoutDraft: vi.fn<Transport["savePrintLayoutDraft"]>(),
  applyPrintLayoutDraft: vi.fn<Transport["applyPrintLayoutDraft"]>(),
  previewPrintLayout: vi.fn<Transport["previewPrintLayout"]>(),
}));
vi.mock("../../transport/native/print-layouts", () => transport);

const name = "Clinic Layout - Sample";
const text = { label: "Text", fieldname: "static_text", fieldtype: "Static Text", custom: 1, text: "ไทย / English" };
const fixture = {
  header: { columns: [] },
  footer: { columns: [] },
  sections: [{ label: "", columns: [
    { label: "", fields: [text, text] },
    { label: "", fields: [] },
  ] }],
};
const record = { name, modified: "r1", format_data: JSON.stringify(fixture), hasDraft: false, canWrite: true, canApply: true };
const ready = <T,>(value: T) => ({ kind: "ready" as const, value });
const panel = (generation: number, locale: "th" | "en" = "en") => (
  <LocaleProvider initial={locale}><PrintLayoutSettings workspaceKey={generation} /></LocaleProvider>
);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(transport.listPrintLayouts).mockResolvedValue(ready({ items: [{ name, hasDraft: false }], canCreate: true, hasNext: false }));
  vi.mocked(transport.loadPrintLayout).mockResolvedValue(ready(record));
});

async function openExisting() {
  const user = userEvent.setup();
  render(panel(1));
  await user.click(screen.getByRole("button", { name: "Open print layout editor" }));
  await user.click(await screen.findByRole("button", { name }));
  await screen.findByRole("heading", { name });
  return user;
}

it("opens on demand, searches native names, and uses Thai controls", async () => {
  const user = userEvent.setup();
  render(panel(1, "th"));
  expect(transport.listPrintLayouts).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "เปิดตัวแก้ไขรูปแบบการพิมพ์" }));
  const search = await screen.findByRole("searchbox", { name: "ค้นหาชื่อรูปแบบหรือป้ายชื่อช่อง" });
  await user.type(search, "Sample");
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("button", { name })).toBeVisible();
  expect(transport.listPrintLayouts).toHaveBeenLastCalledWith(1, expect.any(AbortSignal), "Sample");
});

it("edits one duplicate and moves it to an empty column with keyboard and click controls", async () => {
  const user = await openExisting();
  const left = screen.getByRole("group", { name: "Section 1, Column 1" });
  const right = screen.getByRole("group", { name: "Section 1, Column 2" });
  const [first] = within(left).getAllByRole("button", { name: "Edit Text" });
  if (!first) throw new Error("Expected an editable text block");
  first.focus();
  await user.keyboard("{Enter}");
  const field = screen.getByRole("textbox", { name: "Text content" });
  await user.clear(field);
  await user.type(field, "หัวข้อ / Heading");
  await user.click(screen.getByRole("checkbox", { name: "Bold" }));
  await user.selectOptions(screen.getByRole("combobox", { name: "Alignment" }), "right");
  await user.click(screen.getByRole("button", { name: "Move to Column 2" }));
  expect(within(left).getByRole("button", { name: "Edit Text" })).toBeVisible();
  expect(within(left).getByText("ไทย / English")).toBeVisible();
  expect(within(right).getByRole("button", { name: "Edit Text" })).toBeVisible();
  expect(screen.getByRole("textbox", { name: "Text content" })).toHaveValue("หัวข้อ / Heading");
  const preview = screen.getByRole("region", { name: "Sample preview" });
  expect(within(preview).getByText("หัวข้อ / Heading")).toHaveStyle({ textAlign: "right" });
  expect(within(preview).getByText("ไทย / English")).toBeVisible();
  expect(within(preview).getByText(/not a PDF preview/i)).toBeVisible();
  expect(transport.savePrintLayoutDraft).not.toHaveBeenCalled();
});

it("picks up and cancels a field with the real drag handle keyboard sensor", async () => {
  const user = await openExisting();
  const left = screen.getByRole("group", { name: "Section 1, Column 1" });
  const right = screen.getByRole("group", { name: "Section 1, Column 2" });
  const handle = within(left).getByRole("button", { name: "Drag Text, item 1" });
  // Supply browser geometry/animation APIs absent in jsdom; keep real dnd-kit sensors.
  const source = handle.parentElement;
  if (!source) throw new Error("Expected a drag source around the handle");
  const geometry = vi.spyOn(source, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 20, 20, 20));
  Object.defineProperty(document, "getAnimations", { configurable: true, value: () => [] });
  Object.defineProperty(document, "elementFromPoint", { configurable: true, value: () => null });
  Object.defineProperty(Element.prototype, "getAnimations", { configurable: true, value: () => [] });
  Object.defineProperty(Element.prototype, "animate", { configurable: true, value: () => ({ finished: Promise.resolve() }) });
  class LayoutObserver {
    observe() {}
    disconnect() {}
  }
  vi.stubGlobal("IntersectionObserver", LayoutObserver);
  vi.stubGlobal("ResizeObserver", LayoutObserver);
  try {
    handle.focus();
    await user.keyboard("[Space]");
    await waitFor(() => expect(handle).toHaveAttribute("aria-pressed", "true"));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(handle).toHaveAttribute("aria-pressed", "false"));
    expect(within(right).getByText("Empty · drop a field here")).toBeVisible();
    expect(within(left).getAllByRole("button", { name: "Edit Text" })).toHaveLength(2);
  } finally {
    geometry.mockRestore();
    Reflect.deleteProperty(document, "getAnimations");
    Reflect.deleteProperty(document, "elementFromPoint");
    Reflect.deleteProperty(Element.prototype, "getAnimations");
    Reflect.deleteProperty(Element.prototype, "animate");
    vi.unstubAllGlobals();
  }
});

it("creates an initial format with a searched native Link and no document data", async () => {
  const user = userEvent.setup();
  vi.mocked(transport.createPrintLayout).mockImplementation(async (_title, format_data) => ready({ ...record, format_data }));
  render(panel(1));
  await user.click(screen.getByRole("button", { name: "Open print layout editor" }));
  await user.click(await screen.findByRole("button", { name: "New format" }));
  await user.type(screen.getByRole("textbox", { name: "Format title" }), " Sample ");
  await user.type(screen.getByRole("searchbox", { name: "Find Clinical Note fields" }), "patient");
  expect(screen.queryByRole("button", { name: "Add Practitioner" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Add Patient" }));
  expect(within(screen.getByRole("region", { name: "Sample preview" })).getByText("SAMPLE-PATIENT")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Create format" }));
  expect(await screen.findByRole("heading", { name })).toBeVisible();
  const call = transport.createPrintLayout.mock.calls[0];
  if (!call) throw new Error("Expected a format creation request");
  const [title, format] = call;
  expect(title).toBe("Sample");
  expect(JSON.parse(format).sections[0].columns[0].fields).toEqual([
    { label: "Patient", fieldname: "patient", fieldtype: "Link", options: "Patient", show_label: 1 },
  ]);
  expect(screen.getByRole("button", { name: "Apply saved draft" })).toBeDisabled();
});

it.each(["conflict", "uncertain"] as const)("keeps edits on %s and blocks writes until explicit reload", async (kind) => {
  const user = await openExisting();
  vi.mocked(transport.savePrintLayoutDraft).mockResolvedValueOnce({ kind });
  await user.click(screen.getByRole("button", { name: "Add section" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/reload/i);
  expect(screen.getByRole("group", { name: "Section 2, Column 1" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(transport.loadPrintLayout).toHaveBeenCalledTimes(1);
  vi.mocked(transport.loadPrintLayout).mockResolvedValueOnce(ready({ ...record, modified: "r2", hasDraft: true }));
  await user.click(screen.getByRole("button", { name: "Reload saved format" }));
  await user.click(screen.getByRole("button", { name: "Reload and discard local edits" }));
  await user.click(await screen.findByRole("button", { name: "Continue with shared draft" }));
  await screen.findByText("Saved draft");
  expect(screen.queryByRole("group", { name: "Section 2, Column 1" })).not.toBeInTheDocument();
  vi.mocked(transport.applyPrintLayoutDraft).mockResolvedValueOnce(ready({ ...record, modified: "r3" }));
  await user.click(screen.getByRole("button", { name: "Apply saved draft" }));
  expect(await screen.findByText("Draft applied to format. Clinical use was not enabled.")).toBeVisible();
  expect(transport.applyPrintLayoutDraft).toHaveBeenCalledWith(name, "r2", record.format_data, expect.any(AbortSignal));
  expect(transport.savePrintLayoutDraft).toHaveBeenCalledTimes(1);
});

it("allows saving a draft without exposing apply when canApply is false", async () => {
  const read = { ...record, hasDraft: true, canApply: false };
  transport.loadPrintLayout.mockResolvedValueOnce(ready(read));
  transport.savePrintLayoutDraft.mockImplementationOnce(async (_name, _revision, format_data) =>
    ready({ ...read, modified: "r2", format_data }));
  const user = await openExisting();
  await user.click(screen.getByRole("button", { name: "Continue with shared draft" }));
  expect(screen.queryByRole("button", { name: "Apply saved draft" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Add section" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText(/Draft saved\. The applied format has not changed/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Continue with shared draft" })).not.toBeInTheDocument();
  expect(transport.applyPrintLayoutDraft).not.toHaveBeenCalled();
});

it("asks before opening an editable shared draft; Thai keyboard cancel performs no write", async () => {
  transport.loadPrintLayout.mockResolvedValueOnce(ready({ ...record, hasDraft: true }));
  const user = userEvent.setup();
  render(panel(1, "th"));
  await user.click(screen.getByRole("button", { name: "เปิดตัวแก้ไขรูปแบบการพิมพ์" }));
  await user.click(await screen.findByRole("button", { name }));
  const question = await screen.findByRole("heading", { name: "มีฉบับร่างที่ใช้ร่วมกัน" });
  expect(question).toHaveFocus();
  expect(screen.queryByRole("button", { name: "บันทึกฉบับร่าง" })).not.toBeInTheDocument();
  await user.tab();
  expect(screen.getByRole("button", { name: "ยกเลิกและกลับไปรายการรูปแบบ" })).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("button", { name })).toBeVisible();
  expect(transport.savePrintLayoutDraft).not.toHaveBeenCalled();
  expect(transport.applyPrintLayoutDraft).not.toHaveBeenCalled();
});

it("opens a read-only shared draft without asking for permission to edit it", async () => {
  transport.loadPrintLayout.mockResolvedValueOnce(ready({ ...record, hasDraft: true, canWrite: false, canApply: false }));
  await openExisting();
  expect(screen.getByRole("region", { name: "Sample preview" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Continue with shared draft" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
});

it("reports a definite unavailable write without telling the operator its outcome is unknown", async () => {
  transport.savePrintLayoutDraft.mockResolvedValueOnce({ kind: "unavailable" });
  const user = await openExisting();
  await user.click(screen.getByRole("button", { name: "Add section" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The print layout service is unavailable right now.");
  expect(screen.queryByRole("button", { name: "Reload saved format" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
});

it("never opens unsupported native settings for edits", async () => {
  vi.mocked(transport.loadPrintLayout).mockResolvedValueOnce(ready({
    ...record, format_data: JSON.stringify({ ...fixture, custom_style: "" }),
  }));
  const user = await openExisting();
  expect(screen.getByRole("alert")).toHaveTextContent(/unsupported/i);
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Sample preview" })).not.toBeInTheDocument();
  expect(transport.savePrintLayoutDraft).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Back to formats" }));
  expect(await screen.findByRole("button", { name })).toBeVisible();
});

it("aborts pending reads and closes the editor across workspace changes", async () => {
  const user = userEvent.setup();
  let signal: AbortSignal | undefined;
  let finish!: (result: ReturnType<typeof ready<typeof record>>) => void;
  vi.mocked(transport.loadPrintLayout).mockImplementationOnce((_name, token) => {
    signal = token;
    return new Promise((resolve) => { finish = resolve; });
  });
  const { rerender } = render(panel(1));
  await user.click(screen.getByRole("button", { name: "Open print layout editor" }));
  await user.click(await screen.findByRole("button", { name }));
  rerender(panel(2));
  finish(ready(record));
  expect(signal?.aborted).toBe(true);
  expect(screen.getByRole("button", { name: "Open print layout editor" })).toBeVisible();
  expect(screen.queryByRole("heading", { name })).not.toBeInTheDocument();
});

const pdf = new Blob(["%PDF-1.7\nSynthetic preview"], { type: "application/pdf" });
const previewButton = () => screen.getByRole("button", { name: "Preview PDF" });
const backToEditing = () => screen.getByRole("button", { name: "Back to editing" });

function previewEnvironment(inline = true) {
  Object.defineProperty(navigator, "pdfViewerEnabled", { configurable: true, value: inline });
  const create = vi.fn(() => "blob:sample-preview");
  const revoke = vi.fn();
  class PreviewURL extends URL {
    static override createObjectURL = create;
    static override revokeObjectURL = revoke;
  }
  vi.stubGlobal("URL", PreviewURL);
  transport.previewPrintLayout.mockResolvedValue(ready(pdf));
  return { create, revoke };
}

afterEach(() => {
  Reflect.deleteProperty(navigator, "pdfViewerEnabled");
  vi.unstubAllGlobals();
});

it("previews only on explicit request using current edits and preserves the canvas and revision on return", async () => {
  const { create, revoke } = previewEnvironment();
  const user = await openExisting();
  await user.click(screen.getAllByRole("button", { name: "Edit Text" })[0]!);
  const field = screen.getByRole("textbox", { name: "Text content" });
  await user.clear(field);
  await user.type(field, "Unsaved sample text");
  expect(transport.previewPrintLayout).not.toHaveBeenCalled();
  previewButton().focus();
  await user.keyboard("{Enter}");

  const region = await screen.findByRole("region", { name: "PDF preview" });
  expect(within(region).getByRole("heading")).toHaveFocus();
  expect(within(region).getByText(/sample data/i)).toBeVisible();
  expect(within(region).getByTitle("PDF preview")).toHaveAttribute("src", expect.stringMatching(/^blob:sample-preview/));
  expect(field).not.toBeVisible();
  const [raw, source, s] = transport.previewPrintLayout.mock.calls[0]!;
  expect(JSON.parse(raw).sections[0].columns[0].fields[0].text).toBe("Unsaved sample text");
  expect(source).toEqual({ name, modified: "r1" });
  expect(s).toBeInstanceOf(AbortSignal);
  expect(create).toHaveBeenCalledExactlyOnceWith(pdf);
  expect(transport.createPrintLayout).not.toHaveBeenCalled();
  expect(transport.savePrintLayoutDraft).not.toHaveBeenCalled();
  expect(transport.applyPrintLayoutDraft).not.toHaveBeenCalled();

  await user.tab();
  expect(backToEditing()).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(previewButton()).toHaveFocus();
  expect(field).toBeVisible();
  expect(field).toHaveValue("Unsaved sample text");
  expect(screen.getByText("Unsaved changes")).toBeVisible();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:sample-preview");
});

it("previews a new format without sending its title or selecting a saved format", async () => {
  previewEnvironment();
  const user = userEvent.setup();
  render(panel(1, "th"));
  await user.click(screen.getByRole("button", { name: "เปิดตัวแก้ไขรูปแบบการพิมพ์" }));
  await user.click(await screen.findByRole("button", { name: "รูปแบบใหม่" }));
  const title = screen.getByRole("textbox", { name: "ชื่อรูปแบบ" });
  await user.type(title, "Local title");
  await user.click(screen.getByRole("button", { name: "เพิ่มส่วน" }));
  await user.click(screen.getByRole("button", { name: "ดูตัวอย่าง PDF" }));

  const [raw, source] = transport.previewPrintLayout.mock.calls[0]!;
  expect(JSON.parse(raw).sections).toHaveLength(2);
  expect(source).toBeUndefined();
  expect(transport.loadPrintLayout).not.toHaveBeenCalled();
  expect(transport.createPrintLayout).not.toHaveBeenCalled();
  await user.click(await screen.findByRole("button", { name: "กลับไปแก้ไข" }));
  expect(title).toHaveValue("Local title");
});

it.each([
  ["expired", /session expired/i],
  ["conflict", /saved format changed/i],
  ["unavailable", /could not generate/i],
] as const)("distinguishes %s preview failures and keeps edits", async (kind, message) => {
  const { create } = previewEnvironment();
  transport.previewPrintLayout.mockResolvedValueOnce({ kind });
  const user = await openExisting();
  await user.click(screen.getByRole("button", { name: "Add section" }));
  await user.click(previewButton());

  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(transport.previewPrintLayout).toHaveBeenCalledTimes(1);
  expect(create).not.toHaveBeenCalled();
  await user.click(backToEditing());
  expect(screen.getByRole("group", { name: "Section 2, Column 1" })).toBeVisible();
});

it("does not offer preview until the shared draft choice is resolved", async () => {
  previewEnvironment();
  transport.loadPrintLayout.mockResolvedValueOnce(ready({ ...record, hasDraft: true }));
  const user = await openExisting();
  expect(screen.queryByRole("button", { name: "Preview PDF" })).not.toBeInTheDocument();
  expect(transport.previewPrintLayout).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Continue with shared draft" }));
  await user.click(previewButton());
  await user.click(backToEditing());
  expect(screen.getByText("Saved draft")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Continue with shared draft" })).not.toBeInTheDocument();
});

it.each(["return", "workspace"] as const)("ignores delayed preview bytes after %s and does not leak a URL", async (exit) => {
  const { create, revoke } = previewEnvironment();
  let finish!: (result: ReturnType<typeof ready<Blob>>) => void;
  transport.previewPrintLayout.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const user = userEvent.setup();
  const { rerender } = render(panel(1));
  await user.click(screen.getByRole("button", { name: "Open print layout editor" }));
  await user.click(await screen.findByRole("button", { name }));
  await user.click(await screen.findByRole("button", { name: "Preview PDF" }));
  expect(within(screen.getByRole("region", { name: "PDF preview" })).getByRole("status")).toHaveTextContent(/generating/i);
  const s = transport.previewPrintLayout.mock.calls[0]![2];

  if (exit === "workspace") rerender(panel(2));
  else await user.click(backToEditing());
  await act(async () => finish(ready(pdf)));

  expect(s.aborted).toBe(true);
  expect(screen.queryByRole("region", { name: "PDF preview" })).not.toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
  expect(revoke).not.toHaveBeenCalled();
});

it.each([false, true])("keeps same-byte print and download available when inline preview fails (enabled: %s)", async (inline) => {
  const { revoke } = previewEnvironment(inline);
  const user = userEvent.setup();
  const { rerender } = render(panel(1));
  await user.click(screen.getByRole("button", { name: "Open print layout editor" }));
  await user.click(await screen.findByRole("button", { name }));
  await user.click(await screen.findByRole("button", { name: "Preview PDF" }));
  if (inline) fireEvent.error(await screen.findByTitle("PDF preview"));
  expect(await screen.findByText(/cannot display.*here/i)).toBeVisible();
  expect(screen.queryByTitle("PDF preview")).not.toBeInTheDocument();
  const open = screen.getByRole("link", { name: "Open to print" });
  const download = screen.getByRole("link", { name: "Download" });
  expect(open).toHaveAttribute("href", "blob:sample-preview");
  expect(open).toHaveAttribute("target", "_blank");
  expect(download).toHaveAttribute("href", "blob:sample-preview");
  expect(download).toHaveAttribute("download", expect.stringMatching(/\.pdf$/));
  for (const link of [open, download]) {
    link.addEventListener("click", (event) => event.preventDefault(), { once: true });
    await user.click(link);
  }
  expect(transport.previewPrintLayout).toHaveBeenCalledTimes(1);
  rerender(panel(2));
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:sample-preview");
});
