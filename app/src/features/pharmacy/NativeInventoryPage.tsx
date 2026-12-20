import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, DataTable, PageHeader } from "../../design/components";
import type { TableColumn } from "../../design/components/DataTable";
import {
  type InventoryKind,
  InventoryReadError,
  type InventoryRows,
  readNativeInventory,
  readNativeItemReorderLevels,
} from "../../transport/native/inventory-read";
import { ProductEditor } from "./ProductEditor";
import { NativeStockItemSetup, useStockItemSetupAuthority } from "./NativeStockItemSetup";
import { ProductSetup, useMedicationSetupAuthority } from "./ProductSetup";

const SURFACE = { items: "PHA-02", batches: "PHA-03", balances: "PHA-04", movements: "PHA-06" };
const PAGE_SIZE = 25; // Visible page size of the native read adapter.

function isBalanceInventoryRow(row: InventoryRows[InventoryKind]): row is InventoryRows["balances"] {
  return "projected_qty" in row && typeof row.projected_qty === "number" &&
    typeof row.item_code === "string" && typeof row.warehouse === "string";
}

export function NativeInventoryPage({
  kind, children,
}: { kind: InventoryKind; children?: ReactNode }) {
  const { t } = useTranslation();
  const { session, status, authGeneration } = useSession();
  const stockAuthority = useStockItemSetupAuthority(kind === "items");
  const [stockSetup, setStockSetup] = useState<typeof stockAuthority>();
  const [stockRevision, setStockRevision] = useState(0);
  const stockTrigger = stockAuthority && <Button variant="primary" onClick={() => {
    if (stockAuthority.current()) setStockSetup(stockAuthority);
  }}>{t("stockItemSetup.action")}</Button>;
  return (
    <div data-surface={SURFACE[kind]} data-testid={`pharmacy-${kind}`}>
      <PageHeader
        breadcrumb={
          <>
            <Link to={ROUTES.home}>{t("inventoryRead.home")}</Link>
            <span aria-hidden="true">/</span>
            <span>{SURFACE[kind]}</span>
          </>
        }
        eyebrow={t("inventoryRead.source")}
        title={t(`inventoryRead.${kind}.title`)}
      />
      <div className="pc-page__body">
        {status === "authenticated" ? (
          <InventoryView key={`${kind}:${authGeneration}`} kind={kind} stockRevision={stockRevision} stockTrigger={stockTrigger} />
        ) : (
          <Card title={t(`inventoryRead.${kind}.section`)}>
            {status === "loading" ? (
              <p role="status" className="pc-note">{t("common.loading")}</p>
            ) : (
              <p role="alert" className="pc-error">
                {t(status === "anonymous" ? "inventoryRead.permission" : "inventoryRead.unavailable")}
              </p>
            )}
          </Card>
        )}
        {status === "authenticated" && children}
        {kind === "items" && stockSetup && status === "authenticated" && session?.mode === "live" &&
          session.user.id === stockSetup.actor[1] && session.user.roles.length === 1 && session.user.roles[0] === "PHA" &&
          <NativeStockItemSetup authority={stockSetup} close={() => setStockSetup(undefined)}
            onVerified={() => setStockRevision((revision) => revision + 1)} />}
      </div>
    </div>
  );
}

function InventoryView({ kind, stockRevision, stockTrigger }: {
  kind: InventoryKind; stockRevision: number; stockTrigger: ReactNode;
}) {
  const { t } = useTranslation();
  const { session } = useSession();
  const canEdit = session?.mode === "live" && session.user.roles.includes("PHA");
  const medicationAuthority = useMedicationSetupAuthority(kind === "items");
  const [medicationSetup, setMedicationSetup] = useState<typeof medicationAuthority>();
  const [editCode, setEditCode] = useState<string>();
  const [catalogRevision, setCatalogRevision] = useState(0);
  const col = (key: string, align?: "end"): TableColumn => ({
    key, label: t(`inventoryRead.column.${key}`), align,
  });
  const recordStatus = (disabled: number) => (
    <Badge tone={disabled ? "neutral" : "success"}>
      {t(`inventoryRead.${disabled ? "disabled" : "enabled"}`)}
    </Badge>
  );

  switch (kind) {
    case "items":
      return (
        <>
          <InventoryCard
            kind="items"
            revision={catalogRevision + stockRevision}
            actions={stockTrigger || medicationAuthority ? <>
              {stockTrigger}
              {medicationAuthority && <Button variant={stockTrigger ? "secondary" : "primary"} onClick={() => {
                if (medicationAuthority.current()) setMedicationSetup(medicationAuthority);
              }}>{t("productSetup.medicationAction")}</Button>}
            </> : undefined}
            columns={[col("item"), col("unit"), col("batchTracked"), col("status")]}
            cells={(row) => [
              <span key="item">
                <strong>{row.item_name}</strong><br />
                <span className="pc-note ops-mono">{row.item_code}</span>
              </span>,
              row.stock_uom,
              t(row.has_batch_no ? "inventoryRead.yes" : "inventoryRead.no"),
              <div className="pc-stack">
                <div>{recordStatus(row.disabled)}</div>
                {canEdit && <div><Button size="sm" aria-label={t("productEdit.rowAction", { code: row.item_code })}
                  onClick={() => setEditCode(row.item_code)}>{t("productEdit.action")}</Button></div>}
              </div>,
            ]}
          />
          {canEdit && editCode && <ProductEditor key={editCode} code={editCode} close={() => setEditCode(undefined)}
            onSaved={() => setCatalogRevision((revision) => revision + 1)} />}
          {medicationSetup && medicationSetup === medicationAuthority && <ProductSetup authority={medicationSetup}
            close={() => setMedicationSetup(undefined)} onCreated={() => setCatalogRevision((revision) => revision + 1)} />}
        </>
      );
    case "batches":
      return (
        <InventoryCard
          kind="batches"
          columns={[col("batch"), col("itemCode"), col("expiry"), col("status")]}
          cells={(row) => [
            row.batch_id, row.item, row.expiry_date || t("inventoryRead.noExpiry"), recordStatus(row.disabled),
          ]}
        />
      );
    case "balances":
      return (
        <InventoryCard
          kind="balances"
          columns={[col("itemCode"), col("warehouse"), col("unit"), col("actual", "end"), col("reorderLevel", "end"), col("lowStock")]}
          cells={(row) => [
            row.item_code, row.warehouse, row.stock_uom, row.actual_qty,
            row.reorder_status === "unavailable" ? t("inventoryRead.lowStock.unavailable") :
              row.reorder_level === null || row.reorder_level === undefined ? t("inventoryRead.notConfigured") : row.reorder_level,
            t(`inventoryRead.lowStock.${row.reorder_status ?? "unavailable"}`),
          ]}
          actions={
            <Link className="pc-button pc-button--secondary pc-button--sm" to={ROUTES.pharmacyMovements}>
              {t("inventoryRead.movements.section")}
            </Link>
          }
        />
      );
    case "movements":
      return (
        <InventoryCard
          kind="movements"
          columns={[
            col("posting"), col("document"), col("itemCode"), col("warehouse"), col("change", "end"), col("after", "end"),
          ]}
          cells={(row) => [
            `${row.posting_date} ${row.posting_time}`,
            <span key="document">
              {row.voucher_type}<br />
              <span className="pc-note ops-mono">{row.voucher_no}</span>
            </span>,
            row.item_code, row.warehouse, `${row.actual_qty > 0 ? "+" : ""}${row.actual_qty}`, row.qty_after_transaction,
          ]}
        />
      );
  }
}

function InventoryCard<K extends InventoryKind>({
  kind, columns, cells, actions, revision = 0,
}: {
  kind: K;
  columns: TableColumn[];
  cells: (row: InventoryRows[K]) => ReactNode[];
  actions?: ReactNode;
  revision?: number;
}) {
  const { t } = useTranslation();
  const [request, setRequest] = useState({ offset: 0 });
  const [result, setResult] = useState<{
    request: { offset: number };
    outcome: { rows: InventoryRows[K][]; hasMore: boolean } | "permission" | "unavailable";
  } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void readNativeInventory(kind, request.offset, controller.signal).then(
      async (page) => {
        if (kind === "balances") {
          page.rows = await Promise.all(page.rows.map(async (row) => {
            if (!isBalanceInventoryRow(row)) return { ...row, reorder_status: "unavailable" as const };
            try {
              const levels = await readNativeItemReorderLevels(row.item_code, controller.signal);
              const related = levels.filter((level) => level.warehouse === row.warehouse || level.warehouse_group === row.warehouse);
              const active = related.filter((level) => level.warehouse_reorder_level !== 0 || level.warehouse_reorder_qty !== 0);
              if (active.some((level) => level.warehouse_group !== level.warehouse)) {
                return { ...row, reorder_status: "unavailable" as const };
              }
              if (active.length === 0) return { ...row, reorder_level: null, reorder_status: "notConfigured" as const };
              if (active.length > 1) return { ...row, reorder_status: "unavailable" as const };
              const level = active[0]!;
              return {
                ...row, reorder_level: level.warehouse_reorder_level,
                reorder_status: row.projected_qty <= level.warehouse_reorder_level ? "low" as const : "ok" as const,
              };
            } catch {
              return { ...row, reorder_status: "unavailable" as const };
            }
          })) as typeof page.rows;
        }
        if (!controller.signal.aborted) setResult({ request, outcome: page });
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setResult({
          request, outcome: error instanceof InventoryReadError ? error.kind : "unavailable",
        });
      },
    );
    return () => controller.abort();
  }, [kind, request, revision]);

  const outcome = result?.request === request ? result.outcome : null;
  const page = outcome && typeof outcome === "object" ? outcome : null;
  const failed = typeof outcome === "string";
  const { offset } = request;
  const title = t(`inventoryRead.${kind}.section`);
  return (
    <Card
      title={title}
      hint={t(`inventoryRead.${kind}.hint`)}
      actions={actions}
      flush={page !== null}
      footer={offset > 0 || page?.hasMore ? (
        <>
          <button
            type="button"
            className="pc-button pc-button--secondary pc-button--sm"
            disabled={offset === 0}
            onClick={() => setRequest({ offset: offset - PAGE_SIZE })}
          >
            {t("inventoryRead.previous")}
          </button>
          <span className="pc-note" role="status">{t("inventoryRead.page", { page: offset / PAGE_SIZE + 1 })}</span>
          <button
            type="button"
            className="pc-button pc-button--secondary pc-button--sm"
            disabled={!page?.hasMore}
            onClick={() => setRequest({ offset: offset + PAGE_SIZE })}
          >
            {t("action.next")}
          </button>
        </>
      ) : undefined}
    >
      {page ? (
        <DataTable
          caption={title}
          columns={columns}
          rows={page.rows.map(cells)}
          empty={t(kind === "batches" ? "inventoryRead.batches.empty" : "inventoryRead.empty")}
        />
      ) : failed ? (
        <>
          <p role="alert" className="pc-error">{t(`inventoryRead.${outcome}`)}</p>
          <button
            type="button"
            className="pc-button pc-button--secondary pc-button--sm"
            onClick={() => setRequest({ offset })}
          >
            {t("action.retry")}
          </button>
        </>
      ) : <p role="status" className="pc-note">{t("common.loading")}</p>}
    </Card>
  );
}
