import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import type { CertificateFormat } from "../../transport/native/certificate-formats";
import { issueDoctorCertificate, previewDoctorCertificate } from "../../transport/native/doctor-certificate-issue";
import { listDoctorCertificateOptions } from "../../transport/native/doctor-certificates";
import { DoctorCertificateOptions } from "./DoctorCertificateOptions";

vi.mock("../../transport/native/doctor-certificates", () => ({
  listDoctorCertificateOptions: vi.fn(),
}));
vi.mock("../../transport/native/doctor-certificate-issue", () => ({
  issueDoctorCertificate: vi.fn(),
  previewDoctorCertificate: vi.fn(),
}));

const listOptions = vi.mocked(listDoctorCertificateOptions);
const issueCertificate = vi.mocked(issueDoctorCertificate);
const previewCertificate = vi.mocked(previewDoctorCertificate);
const visit = { appointment: "APT-1", encounter: "ENC-1" };

function format(title: string): CertificateFormat {
  return {
    name: `Clinic MC - ${title}`,
    config: {
      title, language: "en", kind: "visit", clinicName: "Clinic",
      heading: "Medical certificate", statement: `Statement for ${title}`,
    },
  };
}

function ready(page: number, title: string, hasNext = false, context = visit) {
  return { kind: "ready" as const, value: { ...context, page, items: [format(title)], hasNext } };
}

const panel = (context = visit) => (
  <LocaleProvider initial="en">
    <DoctorCertificateOptions {...context} />
  </LocaleProvider>
);

const click = (id: string) => fireEvent.click(screen.getByTestId(`doctor-certificate-${id}`));
const search = (value: string) => fireEvent.change(screen.getByTestId("doctor-certificate-search"), { target: { value } });

beforeEach(() => {
  listOptions.mockReset();
  issueCertificate.mockReset();
  previewCertificate.mockReset();
});

afterEach(() => vi.unstubAllGlobals());

it("does not request options on mount and shows a preview only after choosing an option", async () => {
  listOptions.mockResolvedValueOnce(ready(1, "Visit confirmation"));
  render(panel());

  expect(listOptions).not.toHaveBeenCalled();
  expect(screen.queryByTestId("doctor-certificate-preview")).not.toBeInTheDocument();

  click("open");
  const option = await screen.findByTestId("doctor-certificate-option");
  expect(listOptions).toHaveBeenCalledExactlyOnceWith("APT-1", "ENC-1", 1, "", expect.any(AbortSignal));
  expect(screen.queryByTestId("doctor-certificate-preview")).not.toBeInTheDocument();

  fireEvent.click(option);
  const preview = await screen.findByTestId("doctor-certificate-preview");
  expect(within(preview).getByText("Statement for Visit confirmation")).toBeVisible();
  expect(listOptions).toHaveBeenCalledTimes(1);
});

it("discards results that arrive after the visit context changes", async () => {
  let resolve!: (value: Awaited<ReturnType<typeof listDoctorCertificateOptions>>) => void;
  listOptions.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const { rerender } = render(panel());

  click("open");
  const signal = listOptions.mock.calls[0]?.[4];
  expect(signal).toBeDefined();
  rerender(panel({ appointment: "APT-2", encounter: "ENC-2" }));
  expect(signal?.aborted).toBe(true);

  await act(async () => resolve(ready(1, "Stale certificate")));
  expect(screen.queryByText("Stale certificate")).not.toBeInTheDocument();
  expect(screen.queryByTestId("doctor-certificate-option")).not.toBeInTheDocument();
  expect(screen.queryByTestId("doctor-certificate-preview")).not.toBeInTheDocument();
  expect(listOptions).toHaveBeenCalledTimes(1);
});

it("looks up page one explicitly and pages with the submitted query", async () => {
  listOptions
    .mockResolvedValueOnce(ready(1, "Unfiltered"))
    .mockResolvedValueOnce(ready(1, "First work certificate", true))
    .mockResolvedValueOnce(ready(2, "Second work certificate"));
  render(panel());

  click("open");
  await screen.findByText("Unfiltered");
  search("work");
  expect(listOptions).toHaveBeenCalledTimes(1);

  click("lookup");
  await screen.findByText("First work certificate");
  expect(listOptions).toHaveBeenNthCalledWith(2, "APT-1", "ENC-1", 1, "work", expect.any(AbortSignal));

  search("unsubmitted");
  expect(listOptions).toHaveBeenCalledTimes(2);
  click("next");
  await screen.findByText("Second work certificate");
  expect(listOptions).toHaveBeenNthCalledWith(3, "APT-1", "ENC-1", 2, "work", expect.any(AbortSignal));

  const next = screen.queryByTestId("doctor-certificate-next");
  if (next) fireEvent.click(next);
  expect(listOptions).toHaveBeenCalledTimes(3);
});

async function prepareIssue(kind: CertificateFormat["config"]["kind"] = "visit") {
  const base = format("Visit confirmation");
  const selected = { ...base, config: { ...base.config, kind } };
  listOptions.mockResolvedValue({
    kind: "ready", value: { ...visit, page: 1, items: [selected], hasNext: false },
  });
  render(panel());
  click("open");
  fireEvent.click(await screen.findByTestId("doctor-certificate-option"));
  const fill = (field: string, value: string) => fireEvent.change(
    screen.getByTestId(`doctor-certificate-${field}`), { target: { value } },
  );
  fill("license", "12345");
  fill("opinion", "Doctor opinion");
  if (kind === "leave") {
    fill("leave-from", "2026-12-23");
    fill("leave-to", "2026-12-24");
  }
  return selected;
}

it("reviews completed certificate details without issuing until explicit confirmation", async () => {
  const selected = await prepareIssue("leave");
  issueCertificate.mockResolvedValue({
    kind: "ready",
    value: { ...visit, format: selected.name, certificate: "0123456789abcdef0123456789abcdef", issued: true },
  });

  const unreviewedConfirm = screen.queryByTestId("doctor-certificate-confirm");
  if (unreviewedConfirm) fireEvent.click(unreviewedConfirm);
  expect(issueCertificate).not.toHaveBeenCalled();
  click("review");
  expect(issueCertificate).not.toHaveBeenCalled();
  click("confirm");

  expect(await screen.findByTestId("doctor-certificate-issued")).toBeVisible();
  expect(issueCertificate).toHaveBeenCalledExactlyOnceWith({
    ...visit, format: selected.name, config: selected.config, license: "12345", opinion: "Doctor opinion",
    leaveFrom: "2026-12-23", leaveTo: "2026-12-24",
  }, expect.any(AbortSignal));
});

it.each(["uncertain", "issued"] as const)("does not repeat writes after %s", async (terminal) => {
  const selected = await prepareIssue();
  let resolve!: (value: Awaited<ReturnType<typeof issueDoctorCertificate>>) => void;
  issueCertificate.mockReturnValue(new Promise((done) => { resolve = done; }));
  click("review");
  const confirm = screen.getByTestId("doctor-certificate-confirm");
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(issueCertificate).toHaveBeenCalledExactlyOnceWith({
    ...visit, format: selected.name, config: selected.config, license: "12345", opinion: "Doctor opinion",
    leaveFrom: "", leaveTo: "",
  }, expect.any(AbortSignal));

  await act(async () => resolve(terminal === "uncertain" ? { kind: "uncertain" } : {
    kind: "ready",
    value: { ...visit, format: selected.name, certificate: "0123456789abcdef0123456789abcdef", issued: true },
  }));
  expect(await screen.findByTestId(`doctor-certificate-${terminal}`)).toBeVisible();
  for (const id of ["review", "confirm"]) {
    const action = screen.queryByTestId(`doctor-certificate-${id}`);
    if (action) fireEvent.click(action);
  }
  expect(issueCertificate).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId(`doctor-certificate-${terminal}`)).toBeVisible();
});

const layoutTitle = "Visit confirmation";
const layout = { name: `Clinic MC Layout - ${layoutTitle}`, kind: "layout" as const, modified: "2026-12-27 08:00:00.000001" };
const visualPayload = {
  ...visit, format: layout.name, kind: layout.kind, modified: layout.modified,
  license: "", opinion: "", leaveFrom: "", leaveTo: "",
};
const pdfReview = () => ({
  kind: "ready" as const,
  pdf: new Blob(["%PDF-1.7\n"], { type: "application/pdf" }),
  encounterModified: "2026-12-28 08:00:00.000002",
  reviewToken: "a1".repeat(32),
});

async function chooseLayout(locale: "en" | "th" = "en", encounterModified?: string) {
  const create = vi.fn((_pdf: Blob) => "blob:synthetic-doctor-preview");
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static override createObjectURL = create;
    static override revokeObjectURL = revoke;
  });
  listOptions.mockResolvedValue({
    kind: "ready", value: { ...visit, page: 1, items: [format(layoutTitle), layout], hasNext: false },
  });
  const view = render(
    <LocaleProvider initial={locale}><DoctorCertificateOptions {...visit} encounterModified={encounterModified} /></LocaleProvider>,
  );
  click("open");
  const [legacyOption, visualOption] = await screen.findAllByTestId("doctor-certificate-option");
  expect(legacyOption).toHaveAccessibleName(locale === "th" ? /แบบข้อความ/ : /Text template/);
  expect(visualOption).toHaveAccessibleName(locale === "th" ? /แบบจัดหน้า/ : /Visual layout/);
  expect(legacyOption).toHaveTextContent(layoutTitle);
  expect(visualOption).toHaveTextContent(layoutTitle);
  expect(visualOption).not.toHaveTextContent("Clinic MC Layout - ");
  const controls = visualOption?.getAttribute("aria-controls");
  if (controls) expect(document.getElementById(controls)).not.toBeNull();
  fireEvent.click(visualOption as HTMLElement);
  return { ...view, create, revoke };
}

it("reviews a private visual PDF in Thai before explicit, single issue", async () => {
  const { create, revoke } = await chooseLayout("th");
  const reviewed = pdfReview();
  previewCertificate.mockResolvedValue(reviewed);
  issueCertificate.mockResolvedValue({ kind: "uncertain" });

  click("review");
  expect(issueCertificate).not.toHaveBeenCalled();
  expect(previewCertificate).toHaveBeenCalledExactlyOnceWith(visualPayload, expect.any(AbortSignal));
  const frame = await screen.findByTitle("ตัวอย่างใบรับรองแพทย์ (PDF)");
  expect(frame.getAttribute("src")).toBe("blob:synthetic-doctor-preview#view=Fit");
  expect(create).toHaveBeenCalledExactlyOnceWith(reviewed.pdf);
  expect(screen.queryByText(reviewed.reviewToken)).not.toBeInTheDocument();
  const confirm = screen.getByTestId("doctor-certificate-confirm");
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(issueCertificate).toHaveBeenCalledExactlyOnceWith({
    ...visualPayload, encounterModified: reviewed.encounterModified, reviewToken: reviewed.reviewToken,
  }, expect.any(AbortSignal));
  expect(await screen.findByTestId("doctor-certificate-uncertain")).toBeVisible();
  expect(screen.queryByTestId("doctor-certificate-review")).not.toBeInTheDocument();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:synthetic-doctor-preview");
});

it("does not reuse a stale review after a 409 and requires fresh preview and confirmation", async () => {
  const { revoke } = await chooseLayout();
  const fresh = {
    ...pdfReview(), encounterModified: "2026-12-28 10:30:00.000001", reviewToken: "b2".repeat(32),
  };
  previewCertificate.mockResolvedValueOnce(pdfReview()).mockResolvedValueOnce(fresh);
  issueCertificate.mockResolvedValueOnce({ kind: "conflict" }).mockResolvedValueOnce({
    kind: "ready", value: { ...visit, format: layout.name, certificate: "0123456789abcdef0123456789abcdef", issued: true },
  });
  click("review");
  fireEvent.click(await screen.findByTestId("doctor-certificate-confirm"));
  expect(await screen.findByText(/Get a new PDF preview/)).toBeVisible();
  expect(screen.queryByTestId("doctor-certificate-confirm")).not.toBeInTheDocument();
  expect(revoke).toHaveBeenCalledTimes(1);
  click("review");
  const confirm = await screen.findByTestId("doctor-certificate-confirm");
  expect(previewCertificate).toHaveBeenCalledTimes(2);
  expect(issueCertificate).toHaveBeenCalledTimes(1);
  fireEvent.click(confirm);
  expect(await screen.findByTestId("doctor-certificate-issued")).toBeVisible();
  expect(issueCertificate).toHaveBeenNthCalledWith(2, {
    ...visualPayload, encounterModified: fresh.encounterModified, reviewToken: fresh.reviewToken,
  }, expect.any(AbortSignal));
});

it("validates an optional date pair and discards the reviewed PDF when going back to edit", async () => {
  const { revoke } = await chooseLayout();
  previewCertificate.mockResolvedValue(pdfReview());
  const fillDate = (field: string, value: string) => fireEvent.change(
    screen.getByTestId(`doctor-certificate-leave-${field}`), { target: { value } },
  );
  fillDate("from", "2026-12-28");
  click("review");
  expect(screen.getByRole("alert")).toHaveTextContent(/Enter both leave dates/);
  fillDate("to", "2026-12-27");
  click("review");
  expect(previewCertificate).not.toHaveBeenCalled();

  fillDate("to", "2026-12-29");
  click("review");
  await screen.findByTestId("doctor-certificate-confirm");
  const link = screen.getByRole("link", { name: "Open preview PDF in a new tab" });
  expect(link).toHaveAttribute("href", "blob:synthetic-doctor-preview");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
  expect(previewCertificate).toHaveBeenCalledExactlyOnceWith({
    ...visualPayload, leaveFrom: "2026-12-28", leaveTo: "2026-12-29",
  }, expect.any(AbortSignal));
  fireEvent.click(screen.getByRole("button", { name: "Back to details" }));
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:synthetic-doctor-preview");
  expect(screen.queryByTestId("doctor-certificate-confirm")).not.toBeInTheDocument();
  expect(issueCertificate).not.toHaveBeenCalled();
});

it("cancels a pending review on edit and ignores a late PDF across context changes", async () => {
  const { create, rerender } = await chooseLayout();
  let edited!: (value: ReturnType<typeof pdfReview>) => void;
  let previousVisit!: (value: ReturnType<typeof pdfReview>) => void;
  previewCertificate.mockReturnValueOnce(new Promise((resolve) => { edited = resolve; }))
    .mockReturnValueOnce(new Promise((resolve) => { previousVisit = resolve; }));
  const review = screen.getByTestId("doctor-certificate-review");
  fireEvent.click(review);
  fireEvent.click(review);
  expect(previewCertificate).toHaveBeenCalledTimes(1);
  fireEvent.change(screen.getByTestId("doctor-certificate-opinion"), { target: { value: "Updated" } });
  expect(previewCertificate.mock.calls[0]?.[1].aborted).toBe(true);
  click("review");
  await act(async () => edited(pdfReview()));
  expect(create).not.toHaveBeenCalled();
  rerender(panel({ appointment: "APT-2", encounter: "ENC-2" }));
  expect(previewCertificate.mock.calls[1]?.[1].aborted).toBe(true);
  await act(async () => previousVisit(pdfReview()));
  expect(create).not.toHaveBeenCalled();
  expect(issueCertificate).not.toHaveBeenCalled();
});

it.each([
  ["en", /Reopen this encounter/],
  ["th", /กรุณาเปิดการตรวจครั้งนี้ใหม่/],
] as const)("asks to reopen after a response revision mismatch and accepts a new review after refresh (%s)", async (locale, recovery) => {
  const { create, rerender } = await chooseLayout(locale, "known-revision");
  const current = pdfReview();
  previewCertificate.mockResolvedValue(current);
  click("review");
  expect(await screen.findByRole("alert")).toHaveTextContent(recovery);
  expect(screen.queryByTestId("doctor-certificate-confirm")).not.toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
  expect(issueCertificate).not.toHaveBeenCalled();

  rerender(
    <LocaleProvider initial={locale}><DoctorCertificateOptions {...visit} encounterModified={current.encounterModified} /></LocaleProvider>,
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(previewCertificate).toHaveBeenCalledTimes(1);
  click("review");
  expect(await screen.findByTestId("doctor-certificate-confirm")).toBeVisible();
  expect(previewCertificate).toHaveBeenCalledTimes(2);
  expect(issueCertificate).not.toHaveBeenCalled();
});

it("invalidates a pending and then a completed visual review when the same encounter revision changes", async () => {
  const first = pdfReview();
  const { create, revoke, rerender } = await chooseLayout("en", first.encounterModified);
  let resolve!: (value: ReturnType<typeof pdfReview>) => void;
  previewCertificate.mockReturnValueOnce(new Promise((done) => { resolve = done; }))
    .mockResolvedValueOnce({ ...first, encounterModified: "changed-revision" });
  const revision = (encounterModified: string) => (
    <LocaleProvider initial="en"><DoctorCertificateOptions {...visit} encounterModified={encounterModified} /></LocaleProvider>
  );
  click("review");
  rerender(revision("changed-revision"));
  expect(previewCertificate.mock.calls[0]?.[1].aborted).toBe(true);
  await act(async () => resolve(first));
  expect(create).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent(/Get a new PDF preview/);
  click("review");
  await screen.findByTestId("doctor-certificate-confirm");
  rerender(revision("next-revision"));
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:synthetic-doctor-preview");
  expect(screen.queryByTestId("doctor-certificate-confirm")).not.toBeInTheDocument();
  expect(screen.getByTestId("doctor-certificate-opinion")).toBeVisible();
  expect(issueCertificate).not.toHaveBeenCalled();
});

it("preserves an in-flight issue and its reconciliation across known revision changes", async () => {
  const first = pdfReview();
  const { rerender } = await chooseLayout("en", first.encounterModified);
  let resolve!: (value: Awaited<ReturnType<typeof issueDoctorCertificate>>) => void;
  previewCertificate.mockResolvedValue(first);
  issueCertificate.mockReturnValue(new Promise((done) => { resolve = done; }));
  const revision = (encounterModified: string) => (
    <LocaleProvider initial="en"><DoctorCertificateOptions {...visit} encounterModified={encounterModified} /></LocaleProvider>
  );
  click("review");
  fireEvent.click(await screen.findByTestId("doctor-certificate-confirm"));
  rerender(revision("revision-during-issue"));
  expect(issueCertificate.mock.calls[0]?.[1].aborted).toBe(false);
  expect(screen.queryByTestId("doctor-certificate-confirm")).not.toBeInTheDocument();
  expect(screen.queryByTestId("doctor-certificate-review")).not.toBeInTheDocument();
  await act(async () => resolve({ kind: "uncertain" }));
  expect(await screen.findByTestId("doctor-certificate-uncertain")).toBeVisible();
  rerender(revision("revision-after-issue"));
  expect(screen.getByTestId("doctor-certificate-uncertain")).toBeVisible();
  expect(screen.queryByTestId("doctor-certificate-review")).not.toBeInTheDocument();
  expect(issueCertificate).toHaveBeenCalledTimes(1);
});
