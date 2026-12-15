/** Transaction types and what each one needs, mirroring backend/database/src/returns.py validate() */

export type TxnType =
  | "buy"
  | "sell"
  | "dividend"
  | "split"
  | "bonus"
  | "deposit"
  | "withdrawal"
  | "fee"
  | "interest"
  | "opening_balance";

export interface TxnRow {
  id: string;
  account_id: string;
  txn_type: TxnType;
  trade_date: string;
  symbol: string | null;
  /** The instrument's name, for rows whose symbol isn't something people read */
  instrument_name: string | null;
  quantity: number | null;
  /** In rupees */
  price: number | null;
  amount: number | null;
  fees: number;
  cash_effect: number;
  source: "manual" | "csv" | "system";
  external_ref: string | null;
  note: string | null;
  /** Set when the price was entered in the listing's own currency */
  currency: string | null;
  native_price: number | null;
  fx_rate: number | null;
  account_name?: string;
}

export const TXN_LABELS: Record<TxnType, string> = {
  buy: "Buy",
  sell: "Sale",
  dividend: "Dividend",
  split: "Split",
  bonus: "Bonus",
  deposit: "Deposit",
  withdrawal: "Withdrawal",
  fee: "Fee",
  interest: "Interest",
  opening_balance: "Opening balance",
};

export const TYPE_ORDER: TxnType[] = ["buy", "sell", "dividend", "opening_balance", "bonus", "split", "deposit", "withdrawal", "interest", "fee"];

export const NEEDS_SYMBOL = new Set<TxnType>(["buy", "sell", "dividend", "split", "bonus", "opening_balance"]);
export const NEEDS_UNITS = new Set<TxnType>(["buy", "sell", "split", "bonus", "opening_balance"]);
export const NEEDS_PRICE = new Set<TxnType>(["buy", "sell", "opening_balance"]);
export const NEEDS_AMOUNT = new Set<TxnType>(["dividend", "deposit", "withdrawal", "fee", "interest"]);
export const MOVES_CASH = new Set<TxnType>(["buy", "sell", "dividend", "deposit", "withdrawal", "fee", "interest"]);

export const formatTxnDate = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

/** What a transaction does to the account's cash, in rupees */
export function cashEffect(type: TxnType, units: number, price: number, amount: number, fees: number): number {
  if (type === "buy") return -(units * price + fees);
  if (type === "sell") return units * price - fees;
  if (type === "dividend" || type === "interest" || type === "deposit") return amount;
  if (type === "withdrawal" || type === "fee") return -amount;
  return 0;
}
