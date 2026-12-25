type Decimal = { units: bigint; exponent: number };
type Quantity = Decimal | number;

// Use the same decimal digits as the numeric request, including scientific notation.
function decimal(value: number): Decimal {
  const [mantissa = "0", exponent = "0"] = String(value).split("e");
  const [whole = "0", fraction = ""] = mantissa.split(".");
  return {
    units: BigInt(whole + fraction),
    exponent: Number(exponent) - fraction.length,
  };
}

function add(a: Decimal, b: Decimal): Decimal {
  const exponent = Math.min(a.exponent, b.exponent);
  return {
    units:
      a.units * 10n ** BigInt(a.exponent - exponent) +
      b.units * 10n ** BigInt(b.exponent - exponent),
    exponent,
  };
}

export function decimalQuantitySum<T>(
  rows: readonly T[],
  quantity: (row: T) => number,
): Quantity {
  let total: Decimal = { units: 0n, exponent: 0 };
  for (const row of rows) {
    const value = quantity(row);
    if (!Number.isFinite(value)) return value;
    total = add(total, decimal(value));
  }
  return total;
}

export function quantityNumber(quantity: Quantity): number {
  return typeof quantity === "number"
    ? quantity
    : Number(`${quantity.units}e${quantity.exponent}`);
}

export function decimalQuantityRemaining(
  total: Quantity,
  received: number,
  factor: number,
): number {
  const required = received * factor;
  const assigned = quantityNumber(total);
  if (
    typeof total === "number" ||
    !Number.isFinite(required) ||
    !Number.isFinite(assigned)
  ) {
    return required - assigned;
  }
  const a = decimal(received);
  const b = decimal(factor);
  return quantityNumber(
    add(
      { units: a.units * b.units, exponent: a.exponent + b.exponent },
      { units: -total.units, exponent: total.exponent },
    ),
  );
}
