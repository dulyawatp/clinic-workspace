import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { renderWithFixtures } from "../../test/render";
import { LinkedProcedures } from "./LinkedProcedures";

it("shows the Thai procedure name while clarifying that the linked order is not treatment", () => {
  render(
    <LocaleProvider initial="th">
      <LinkedProcedures
        procedures={{
          state: "available",
          complete: true,
          items: [
            { id: "SYNTHETIC-ROW", procedure: "ทำแผลที่แขน", issued: true },
          ],
        }}
        drafts={[]}
        editable={false}
        locked={false}
        appointmentRef="SYNTHETIC"
        visitScope="synthetic"
        onChange={vi.fn()}
      />
    </LocaleProvider>,
  );

  expect(screen.getByText("ทำแผลที่แขน")).toBeVisible();
  expect(
    screen.getByText("ใบขอรับบริการที่เชื่อมไว้เป็นคำขอหัตถการ ไม่ใช่บันทึกว่าทำหัตถการแล้ว"),
  ).toBeVisible();
});

it("explains Thai procedure draft billing without promising that no request is placed", () => {
  renderWithFixtures(
    <LocaleProvider initial="th">
      <LinkedProcedures
        procedures={{ state: "available", complete: true, items: [] }}
        drafts={[{ key: 1, choice: { id: "SYNTHETIC", label: "ทำแผลที่แขน" } }]}
        editable
        locked
        appointmentRef="SYNTHETIC"
        visitScope="synthetic"
        onChange={vi.fn()}
      />
    </LocaleProvider>,
    { role: "DOC" },
  );

  expect(
    screen.getByText(
      "หนึ่งรายการต่อหัตถการหนึ่งครั้ง ยังส่งต่อข้อมูลค่าบริการจากร่างไม่ได้จนกว่าแพทย์จะยืนยันการตรวจ การบันทึกร่างไม่ออกใบแจ้งหนี้",
    ),
  ).toBeVisible();
});
