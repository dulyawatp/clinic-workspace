import { useId } from "react";
import { useTranslation } from "react-i18next";

type Lot = {
  batch_no: string;
  expiry_date: string | null;
  available_qty: number;
  outstanding_qty: number;
  pickable_qty: number;
};
export type LotBalance = { warehouse: string; actual_qty: number; lots: readonly Lot[] | null };

export function trackedLotBalances(balances: readonly (Omit<LotBalance, "lots"> & { lots?: LotBalance["lots"] })[]) {
  return balances.filter((balance): balance is LotBalance => balance.lots !== undefined);
}

const copy = "authorizedOrders.lotPreview";

export function PickLotSelect({ lots, quantity, value, disabled, label, change }: {
  lots: LotBalance["lots"];
  quantity: number;
  value: string;
  disabled: boolean;
  label?: string;
  change: (batch: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <label className="pc-field">
      <span className="pc-field__label">{t(`${copy}.lot`)}</span>
      <select aria-label={label} value={value} disabled={disabled}
        onChange={(event) => change(event.target.value)}>
        <option value="" disabled>{t(`${copy}.chooseLot`)}</option>
        {lots?.map((lot) => (
          <option key={lot.batch_no} value={lot.batch_no} disabled={lot.pickable_qty < quantity}>{lot.batch_no}</option>
        ))}
      </select>
    </label>
  );
}

export function PickLotAllocation({ batchNo, expiryDate }: {
  batchNo: string | undefined;
  expiryDate: string | null | undefined;
}) {
  const { t } = useTranslation();
  return batchNo === undefined ? null : <>
    <div><dt>{t(`${copy}.lot`)}</dt><dd><bdi>{batchNo}</bdi></dd></div>
    <div>
      <dt>{t(`${copy}.expiry`)}</dt>
      <dd>{expiryDate ? <time dateTime={expiryDate}>{expiryDate}</time> : t(`${copy}.noExpiry`)}</dd>
    </div>
  </>;
}

export function PickLotPreview({ balances, quantity, stockUom }: {
  balances: readonly LotBalance[];
  quantity: number;
  stockUom: string;
}) {
  const { t, i18n } = useTranslation();
  const heading = useId();
  const format = new Intl.NumberFormat(i18n.resolvedLanguage, { maximumSignificantDigits: 15 });

  return (
    <section className="pick-lot-preview" aria-labelledby={heading}>
      <h4 id={heading}>{t(`${copy}.title`)}</h4>
      <p className="pc-note">{t(`${copy}.hint`)}</p>
      <ul className="pick-lot-preview__list">
        {balances.map(({ warehouse, actual_qty, lots }) => (
          <li key={warehouse}>
            <p><strong><bdi>{warehouse}</bdi></strong></p>
            <dl className="pick-lot-preview__facts">
              <div><dt>{t(`${copy}.physicalStock`)}</dt><dd><bdi>{format.format(actual_qty)} {stockUom}</bdi></dd></div>
            </dl>
            {lots === null ? <p className="pc-note">{t(`${copy}.unavailable`)}</p> :
              lots.length === 0 ? <p className="pc-note">{t(`${copy}.empty`)}</p> :
              <ul className="pick-lot-preview__list">
                {lots.map((lot) => (
                  <li key={lot.batch_no}>
                    <p><strong><bdi>{lot.batch_no}</bdi></strong></p>
                    <dl className="pick-lot-preview__facts">
                      <div>
                        <dt>{t(`${copy}.expiry`)}</dt>
                        <dd>{lot.expiry_date ? <time dateTime={lot.expiry_date}>{lot.expiry_date}</time> : t(`${copy}.noExpiry`)}</dd>
                      </div>
                      {([
                        ["available", lot.available_qty],
                        ["outstanding", lot.outstanding_qty],
                        ["pickable", lot.pickable_qty],
                        ["shortage", Math.max(0, quantity - lot.pickable_qty)],
                      ] as const).map(([label, value]) => (
                        <div key={label}><dt>{t(`${copy}.${label}`)}</dt><dd><bdi>{format.format(value)} {stockUom}</bdi></dd></div>
                      ))}
                    </dl>
                  </li>
                ))}
              </ul>}
          </li>
        ))}
      </ul>
    </section>
  );
}
