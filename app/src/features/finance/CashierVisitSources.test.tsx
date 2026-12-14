import { render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { CashierVisitSources, type VisitSourceReview } from "./CashierVisitSources";

const review: VisitSourceReview = {
  status: "ready",
  items: [
    {
      kind: "consultation",
      sourceRef: "APP-001",
      quantity: 1,
      billing: "unpriced",
    },
    {
      kind: "lab",
      sourceRef: "SR-001",
      quantity: 2.5,
      billing: "nonbillable",
    },
    {
      kind: "lab",
      sourceRef: "SR-002",
      quantity: null,
      billing: "unknown",
    },
  ],
};

it("shows only the selected appointment and makes no network requests", () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  try {
    render(
      <LocaleProvider initial="en">
        <CashierVisitSources appointmentNumber="APP-001" review={review} />
      </LocaleProvider>,
    );
    const panel = screen.getByRole("region", { name: "Appointment source review" });
    expect(within(panel).getByRole("definition")).toHaveTextContent("APP-001");
    const table = within(panel).getByRole("table", { name: "Consultation and Lab sources" });
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    fetch.mockRestore();
  }
});

it("shows native quantities and sources without exposing amounts or billing controls", () => {
  render(
    <LocaleProvider initial="en">
      <CashierVisitSources appointmentNumber="APP-001" review={review} />
    </LocaleProvider>,
  );
  const panel = screen.getByRole("region", { name: "Appointment source review" });
  expect(within(panel).getByText(/not an invoice or a total for the visit/i)).toBeVisible();
  expect(within(panel).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
    "Service", "Native source", "Quantity", "Billing status",
  ]);
  expect(within(panel).getByRole("row", { name: "Consultation Appointment APP-001 1 Unpriced" })).toBeVisible();
  expect(within(panel).getByRole("row", { name: "Lab Service Request SR-001 2.5 Nonbillable" })).toBeVisible();
  expect(within(panel).getByRole("row", { name: "Lab Service Request SR-002 Unknown Unknown" })).toBeVisible();
  expect(panel.querySelector("button, a, input, select, textarea, form")).toBeNull();
  expect(panel).not.toHaveTextContent(/THB|net total|grand total|unit price/i);
});

it("announces unknown review results without calling them empty", () => {
  const { rerender } = render(
    <LocaleProvider initial="en">
      <CashierVisitSources appointmentNumber="APP-001" review={{ status: "unknown" }} />
    </LocaleProvider>,
  );
  expect(screen.getByRole("status")).toHaveTextContent(/could not verify/i);
  expect(screen.queryByText(/no consultation or lab/i)).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  rerender(
    <LocaleProvider initial="en">
      <CashierVisitSources appointmentNumber="APP-001" review={{ status: "ready", items: [] }} />
    </LocaleProvider>,
  );
  expect(screen.getByRole("status")).toHaveTextContent(/no consultation or lab/i);
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("explains the review scope and billing distinctions in Thai", () => {
  render(
    <LocaleProvider initial="th">
      <CashierVisitSources appointmentNumber="APP-001" review={review} />
    </LocaleProvider>,
  );
  const panel = screen.getByRole("region", { name: "ตรวจทานที่มาของรายการในนัด" });
  expect(within(panel).getByText(/เฉพาะค่าตรวจแพทย์และรายการ Lab/)).toBeVisible();
  for (const status of ["ยังไม่แสดงราคา", "ไม่คิดค่าบริการ", "ไม่ทราบสถานะ"]) {
    expect(within(panel).getByText(status)).toBeVisible();
  }
});
