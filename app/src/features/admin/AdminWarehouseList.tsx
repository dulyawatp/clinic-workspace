import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button, Card, DataTable } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import { InventoryReadError, readNativeInventory } from "../../transport/native/inventory-read";

const PAGE_SIZE = 25; // Visible page size of the native read adapter.

const copy = {
  en: {
    title: "Warehouses",
    hint: "Warehouse records from ERPNext. This list does not show stock quantities.",
    empty: "No warehouse records found.",
    denied: "You don’t have access to view warehouses.",
    unavailable: "Couldn’t load warehouses.",
  },
  th: {
    title: "คลังสินค้า",
    hint: "ข้อมูลคลังสินค้าจาก ERPNext รายการนี้ไม่แสดงจำนวนสินค้าในคลัง",
    empty: "ไม่พบข้อมูลคลังสินค้า",
    denied: "คุณไม่มีสิทธิ์ดูข้อมูลคลังสินค้า",
    unavailable: "โหลดข้อมูลคลังสินค้าไม่สำเร็จ",
  },
};

type WarehousePage = Awaited<ReturnType<typeof readNativeInventory<"warehouses">>>;
type Outcome = WarehousePage | "permission" | "unavailable";

export function AdminWarehouseList() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const text = copy[locale];
  const [request, setRequest] = useState({ offset: 0 });
  const [result, setResult] = useState<{ request: typeof request; outcome: Outcome }>();
  const { offset } = request;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void readNativeInventory("warehouses", request.offset, signal).then(
      (page) => {
        if (!signal.aborted) setResult({ request, outcome: page });
      },
      (error: unknown) => {
        if (!signal.aborted) setResult({
          request,
          outcome: error instanceof InventoryReadError ? error.kind : "unavailable",
        });
      },
    );
    return () => controller.abort();
  }, [request]);

  const outcome = result?.request === request ? result.outcome : undefined;
  const page = typeof outcome === "object" ? outcome : undefined;

  return (
    <Card
      title={text.title}
      hint={text.hint}
      flush={page !== undefined}
      footer={outcome !== "permission" && (offset > 0 || page?.hasMore) ? (
        <>
          <Button variant="secondary" size="sm" disabled={offset === 0} onClick={() => setRequest({ offset: offset - PAGE_SIZE })}>
            {t("inventoryRead.previous")}
          </Button>
          <span className="pc-note" role="status">{t("inventoryRead.page", { page: offset / PAGE_SIZE + 1 })}</span>
          <Button variant="secondary" size="sm" disabled={!page?.hasMore} onClick={() => setRequest({ offset: offset + PAGE_SIZE })}>
            {t("action.next")}
          </Button>
        </>
      ) : undefined}
    >
      {page ? (
        <DataTable
          caption={text.title}
          columns={[
            { key: "warehouse", label: t("inventoryRead.column.warehouse") },
            { key: "company", label: t("field.company") },
            { key: "status", label: t("inventoryRead.column.status") },
          ]}
          rows={page.rows.map((row) => [
            row.name,
            row.company,
            <Badge key="status" tone={row.disabled ? "neutral" : "success"}>
              {t(row.disabled ? "inventoryRead.disabled" : "inventoryRead.enabled")}
            </Badge>,
          ])}
          empty={text.empty}
        />
      ) : outcome === "permission" ? (
        <p role="alert" className="pc-error">{text.denied}</p>
      ) : outcome === "unavailable" ? (
        <>
          <p role="alert" className="pc-error">{text.unavailable}</p>
          <Button variant="secondary" size="sm" onClick={() => setRequest({ offset })}>
            {t("action.retry")}
          </Button>
        </>
      ) : (
        <p role="status" className="pc-note">{t("common.loading")}</p>
      )}
    </Card>
  );
}
