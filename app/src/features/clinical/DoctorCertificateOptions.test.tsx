import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import type { CertificateFormat } from "../../transport/native/certificate-formats";
import { listDoctorCertificateOptions } from "../../transport/native/doctor-certificates";
import { DoctorCertificateOptions } from "./DoctorCertificateOptions";

vi.mock("../../transport/native/doctor-certificates", () => ({
  listDoctorCertificateOptions: vi.fn(),
}));

const listOptions = vi.mocked(listDoctorCertificateOptions);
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
});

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
