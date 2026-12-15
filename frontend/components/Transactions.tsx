import { FileUp, Loader2, Pencil, Plus, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { currencySymbol, formatCurrency, formatINR, formatNumberIN } from "../lib/currency";
import { useApi } from "../lib/http";
import { isFund, isOwn, labelOf, listingOf, SearchResult, useAddInstrument } from "../lib/instruments";
import type { Position } from "../lib/portfolio";
import {
  cashEffect,
  formatTxnDate,
  MOVES_CASH,
  NEEDS_AMOUNT,
  NEEDS_PRICE,
  NEEDS_SYMBOL,
  NEEDS_UNITS,
  TXN_LABELS,
  TxnRow,
  TxnType,
  TYPE_ORDER,
} from "../lib/transactions";
import ConfirmModal from "./ConfirmModal";
import { ImportModal } from "./ImportTransactions";
import InstrumentSearch, { PickedInstrument } from "./InstrumentSearch";
import { todayLocal } from "./OwnAsset";
import { showToast } from "./Toast";
import { Badge, Button, Card, EmptyState, Field, Modal, Money, Segmented, Skeleton } from "./ui";

/** An account's holding in the shape of a search result, so it can be suggested and picked */
function asResult(position: Position): SearchResult | null {
  const inst = position.instrument;
  if (!inst) return null;
  return {
    ref: inst.ref,
    symbol: inst.symbol,
    name: inst.name,
    instrument_type: inst.instrument_type,
    exchange: listingOf(inst.symbol) ?? (isFund(inst.symbol) ? "AMFI" : "NSE"),
    currency: inst.currency,
    category: inst.category,
    owned: isOwn(inst.symbol),
  };
}

// ---------------------------------------------------------------------------
// Record / edit
// ---------------------------------------------------------------------------

interface FormState {
  type: TxnType;
  date: string;
  units: string;
  /** In the currency `priceIn` says */
  price: string;
  /** Foreign listings: whether the price typed is in the listing's own currency or rupees */
  priceIn: "native" | "inr";
  fxRate: string;
  amount: string;
  fees: string;
  note: string;
  updateCash: boolean;
}

const blank = (): FormState => ({
  type: "buy", date: todayLocal(), units: "", price: "", priceIn: "native", fxRate: "", amount: "", fees: "", note: "", updateCash: false,
});

function fromRow(row: TxnRow): FormState {
  const s = (v: number | null) => (v == null ? "" : String(v));
  return {
    type: row.txn_type,
    date: row.trade_date.slice(0, 10),
    units: s(row.quantity),
    price: s(row.price),
    priceIn: "inr",
    fxRate: "",
    amount: NEEDS_AMOUNT.has(row.txn_type) ? s(row.amount) : "",
    fees: row.fees ? String(row.fees) : "",
    note: row.note ?? "",
    updateCash: Math.abs(row.cash_effect) > 0.004,
  };
}

const num = (text: string) => parseFloat(text.replace(/,/g, "")) || 0;

/** The rate for a foreign trade's day, fetched when the day or currency changes */
function useExchangeRate(currency: string | null, date: string) {
  const api = useApi();
  const [state, setState] = useState<{ rate: number | null; as_of: string | null; loading: boolean }>({ rate: null, as_of: null, loading: false });
  useEffect(() => {
    if (!currency || !date || date > todayLocal()) {
      setState({ rate: null, as_of: null, loading: false });
      return;
    }
    let live = true;
    setState((s) => ({ ...s, loading: true }));
    api<{ rate: number | null; as_of: string | null }>(`/api/fx?currency=${currency}&on=${date}`)
      .then((r) => live && setState({ rate: r.rate, as_of: r.as_of, loading: false }))
      .catch(() => live && setState({ rate: null, as_of: null, loading: false }));
    return () => {
      live = false;
    };
  }, [api, currency, date]);
  return state;
}

export function TransactionModal({
  open,
  onClose,
  accountId,
  existing,
  positions,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  accountId: string;
  existing: TxnRow | null;
  positions: Position[];
  onSaved: () => Promise<void>;
}) {
  const api = useApi();
  const { item, adding, error: addError, add, reset } = useAddInstrument();
  const [picked, setPicked] = useState<SearchResult | null>(null);
  const [form, setForm] = useState<FormState>(blank);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (open) {
      setForm(existing ? fromRow(existing) : blank());
      setPicked(null);
      reset();
      setError(null);
    }
  }, [open, existing, reset]);

  const suggestions = useMemo(() => positions.map(asResult).filter((r): r is SearchResult => r !== null), [positions]);
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((f) => ({ ...f, [key]: value }));
  const t = form.type;
  const editing = existing !== null;
  const estimated = existing?.source === "system";

  // A foreign buy can be entered in dollars; the server stores rupees with the dollars and rate beside them
  const foreign = !editing && picked && picked.currency !== "INR" ? picked.currency : null;
  const inNative = Boolean(foreign) && form.priceIn === "native" && NEEDS_PRICE.has(t);
  const dayRate = useExchangeRate(foreign && NEEDS_PRICE.has(t) ? foreign : null, form.date);
  const rate = num(form.fxRate) || dayRate.rate || 0;
  const rupeePrice = inNative ? num(form.price) * rate : num(form.price);
  const effect = cashEffect(t, num(form.units), rupeePrice, num(form.amount), num(form.fees));

  const submit = async () => {
    if (!editing && NEEDS_SYMBOL.has(t) && !picked) return setError("Search for the holding and pick it.");
    if (!editing && picked && !item) return setError(addError ?? "Still looking it up. Try again in a moment.");
    if (NEEDS_UNITS.has(t) && !num(form.units)) return setError("Enter the number of units.");
    if ((t === "buy" || t === "sell") && !num(form.price)) return setError("Enter the price per unit.");
    if (inNative && num(form.price) && !rate) return setError(`Enter the exchange rate: how many rupees one ${foreign} cost.`);
    if (NEEDS_AMOUNT.has(t) && !(num(form.amount) > 0)) return setError("Enter the amount.");
    if (form.date > todayLocal()) return setError("The date can't be in the future.");

    const hasPrice = NEEDS_PRICE.has(t) && form.price.trim() !== "";
    const values = {
      trade_date: form.date,
      quantity: NEEDS_UNITS.has(t) ? num(form.units) : null,
      amount: NEEDS_AMOUNT.has(t) ? num(form.amount) : null,
      fees: t === "buy" || t === "sell" ? num(form.fees) : 0,
      note: form.note.trim() || null,
    };
    setSaving(true);
    setError(null);
    try {
      if (editing) {
        // An unchanged price is left out: sending one drops the foreign price and rate it came from
        const price = hasPrice ? num(form.price) : null;
        await api(`/api/transactions/${existing.id}`, {
          method: "PUT",
          body: JSON.stringify(NEEDS_PRICE.has(t) && price !== existing.price ? { ...values, price } : values),
        });
      } else {
        await api("/api/transactions", {
          method: "POST",
          body: JSON.stringify({
            ...values,
            ...(hasPrice ? (inNative ? { native_price: num(form.price), fx_rate: rate } : { price: num(form.price) }) : {}),
            account_id: accountId,
            txn_type: t,
            symbol: (NEEDS_SYMBOL.has(t) || t === "fee") && item ? item.symbol : null,
            update_cash: MOVES_CASH.has(t) && form.updateCash,
          }),
        });
      }
      await onSaved();
      showToast("success", editing ? "Transaction updated." : `${TXN_LABELS[t]} recorded.`);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save the transaction.");
    } finally {
      setSaving(false);
    }
  };

  const wantsHolding = NEEDS_SYMBOL.has(t) || t === "fee";
  const priceLabel = t === "opening_balance" ? "Average price paid" : "Price per unit";

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={editing ? `Edit ${TXN_LABELS[t].toLowerCase()}` : "Record a transaction"}
      description={
        estimated
          ? "The app created this opening balance from the quantity you entered and valued it at that day's close. Enter when you bought and at what price, and your returns are measured from then."
          : editing
            ? "The type, holding and account stay as they are. To change those, delete this row and record a new one."
            : "Holdings in this account are worked out from these rows."
      }
      width="max-w-lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={submit} loading={saving} disabled={adding}>
            {editing ? "Save changes" : `Record ${TXN_LABELS[t].toLowerCase()}`}
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Type" htmlFor="t-type">
          <select id="t-type" className="sm-field" value={t} disabled={editing} onChange={(e) => set("type", e.target.value as TxnType)}>
            {TYPE_ORDER.map((type) => (
              <option key={type} value={type}>
                {TXN_LABELS[type]}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Date" htmlFor="t-date">
          <input id="t-date" type="date" className="sm-field" max={todayLocal()} value={form.date} onChange={(e) => set("date", e.target.value)} />
        </Field>

        {wantsHolding && (
          <div className="sm:col-span-2">
            {editing ? (
              existing.symbol && (
                <Field label="Holding">
                  <p className="rounded-xl bg-sunken px-3.5 py-2.5 text-[13.5px] font-medium text-ink">{existing.instrument_name ?? existing.symbol}</p>
                </Field>
              )
            ) : picked ? (
              <Field label="Holding">
                <PickedInstrument
                  item={picked}
                  onClear={() => {
                    setPicked(null);
                    reset();
                  }}
                >
                  {addError && <p className="mt-2 text-[12.5px] text-bad">{addError}</p>}
                </PickedInstrument>
              </Field>
            ) : (
              <Field label={t === "fee" ? "Holding (optional)" : "Holding"} htmlFor="t-holding">
                <InstrumentSearch
                  id="t-holding"
                  suggestions={suggestions}
                  suggestionsTitle="In this account"
                  listClassName="max-h-[220px]"
                  onPick={(result) => {
                    setPicked(result);
                    setError(null);
                    add(result.ref);
                  }}
                />
              </Field>
            )}
          </div>
        )}

        {NEEDS_UNITS.has(t) && (
          <Field label={t === "split" || t === "bonus" ? "Units added" : "Units"} htmlFor="t-units" hint={t === "split" ? "Negative for a consolidation." : undefined}>
            <input id="t-units" className="sm-field" inputMode="decimal" type="number" step="any" value={form.units} onChange={(e) => set("units", e.target.value)} />
          </Field>
        )}
        {NEEDS_PRICE.has(t) && (
          <Field
            label={priceLabel}
            htmlFor="t-price"
            hint={
              t === "opening_balance"
                ? "Leave empty if you don't know it."
                : editing && existing.native_price != null && existing.fx_rate != null && existing.currency
                  ? `Entered as ${formatCurrency(existing.native_price, existing.currency)} at ${formatINR(existing.fx_rate)}. Changes here are in rupees.`
                  : undefined
            }
          >
            <div className="relative">
              <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted">{inNative && foreign ? currencySymbol(foreign) : "₹"}</span>
              <input
                id="t-price"
                className={`sm-field ${inNative && foreign && currencySymbol(foreign).length > 1 ? "pl-12" : "pl-7"}`}
                inputMode="decimal"
                type="number"
                step="any"
                min="0"
                value={form.price}
                onChange={(e) => set("price", e.target.value)}
              />
            </div>
          </Field>
        )}
        {foreign && NEEDS_PRICE.has(t) && (
          <div className="rounded-xl bg-sunken px-3.5 py-3 sm:col-span-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-[13px] font-medium text-ink">The price above is in</p>
              <Segmented
                size="sm"
                ariaLabel="Currency of the price"
                value={form.priceIn}
                onChange={(v) => set("priceIn", v)}
                items={[
                  { value: "native", label: foreign },
                  { value: "inr", label: "Rupees" },
                ]}
              />
            </div>
            {inNative && (
              <div className="mt-3 flex flex-wrap items-end gap-3">
                <div className="w-[150px]">
                  <Field label={`Rupees for 1 ${foreign}`} htmlFor="t-fx">
                    <input
                      id="t-fx"
                      className="sm-field"
                      inputMode="decimal"
                      type="number"
                      step="any"
                      min="0"
                      placeholder={dayRate.rate ? dayRate.rate.toFixed(2) : ""}
                      value={form.fxRate}
                      onChange={(e) => set("fxRate", e.target.value)}
                    />
                  </Field>
                </div>
                <p className="min-w-[180px] flex-1 pb-1 text-[12.5px] leading-5 text-muted">
                  {dayRate.loading ? (
                    <span className="flex items-center gap-1.5">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={2} /> Looking up that day&apos;s rate…
                    </span>
                  ) : num(form.price) && rate ? (
                    <>
                      {formatCurrency(num(form.price), foreign)} is <span className="font-semibold text-ink">{formatINR(rupeePrice)}</span>
                      {!num(form.fxRate) && dayRate.as_of && <> at the rate of {formatTxnDate(dayRate.as_of)} (Yahoo Finance, demo data)</>}.
                    </>
                  ) : dayRate.rate ? (
                    "That day's rate is filled in. Type the one you paid if you know it."
                  ) : (
                    "No rate found for that day. Type the one you paid."
                  )}
                </p>
              </div>
            )}
          </div>
        )}
        {NEEDS_AMOUNT.has(t) && (
          <Field label="Amount" htmlFor="t-amount" hint={foreign ? "What you received, in rupees." : undefined}>
            <div className="relative">
              <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted">₹</span>
              <input id="t-amount" className="sm-field pl-7" inputMode="decimal" type="number" step="any" min="0" value={form.amount} onChange={(e) => set("amount", e.target.value)} />
            </div>
          </Field>
        )}
        {(t === "buy" || t === "sell") && (
          <Field label="Charges" htmlFor="t-fees" hint={foreign ? "Brokerage and other charges, in rupees." : "Brokerage, STT, stamp duty and other charges."}>
            <div className="relative">
              <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted">₹</span>
              <input id="t-fees" className="sm-field pl-7" inputMode="decimal" type="number" step="any" min="0" value={form.fees} onChange={(e) => set("fees", e.target.value)} />
            </div>
          </Field>
        )}

        <div className="sm:col-span-2">
          <Field label="Note (optional)" htmlFor="t-note">
            <input id="t-note" className="sm-field" maxLength={500} value={form.note} onChange={(e) => set("note", e.target.value)} />
          </Field>
        </div>

        {MOVES_CASH.has(t) && !editing && (
          <label className="flex items-start gap-2.5 rounded-xl bg-sunken px-3.5 py-3 text-[13px] text-ink-2 sm:col-span-2">
            <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={form.updateCash} onChange={(e) => set("updateCash", e.target.checked)} />
            <span>
              Also change this account&apos;s cash balance
              {effect !== 0 && (
                <span className="font-semibold text-ink">
                  {" "}
                  by {effect > 0 ? "+" : "−"}
                  {formatINR(Math.abs(effect))}
                </span>
              )}
              <span className="mt-0.5 block text-[12px] text-muted">Leave it off for older transactions that today&apos;s balance already reflects.</span>
            </span>
          </label>
        )}
        {editing && Math.abs(existing.cash_effect) > 0.004 && (
          <p className="text-[12.5px] text-muted sm:col-span-2">This row moved the account&apos;s cash; saving moves it again by any difference.</p>
        )}

        {error && (
          <p className="text-[13px] text-bad sm:col-span-2" role="alert">
            {error}
          </p>
        )}
      </div>
    </Modal>
  );
}

// ---------------------------------------------------------------------------
// The account page's ledger card
// ---------------------------------------------------------------------------

function useTransactions(accountId: string) {
  const api = useApi();
  const [rows, setRows] = useState<TxnRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!accountId) return;
    try {
      const data = await api<{ transactions: TxnRow[] }>(`/api/transactions?account_id=${encodeURIComponent(accountId)}`);
      setRows(data.transactions);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't load transactions.");
    }
  }, [api, accountId]);

  return { rows, error, reload: load };
}

export function TransactionsCard({ accountId, positions, onChanged }: { accountId: string; positions: Position[]; onChanged: () => Promise<void> }) {
  const api = useApi();
  const { rows, error, reload } = useTransactions(accountId);
  // A holding added or changed elsewhere on the page writes its own opening balance
  const held = positions.map((p) => `${p.symbol}:${p.quantity}`).join();
  useEffect(() => {
    reload();
  }, [held, reload]);
  const [editing, setEditing] = useState<TxnRow | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [deleting, setDeleting] = useState<TxnRow | null>(null);
  const [working, setWorking] = useState(false);
  const [showAll, setShowAll] = useState(false);

  const changed = async () => {
    await Promise.all([reload(), onChanged()]);
  };

  const remove = async () => {
    if (!deleting) return;
    setWorking(true);
    try {
      await api(`/api/transactions/${deleting.id}`, { method: "DELETE" });
      await changed();
      showToast("success", `${TXN_LABELS[deleting.txn_type]} deleted.`);
      setDeleting(null);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't delete it.");
    } finally {
      setWorking(false);
    }
  };

  const estimates = useMemo(() => (rows ?? []).filter((r) => r.source === "system").length, [rows]);
  const visible = showAll ? rows ?? [] : (rows ?? []).slice(0, 12);

  return (
    <Card
      title="Transactions"
      subtitle="The holdings above are worked out from these rows"
      action={
        <>
          <Button variant="ghost" size="sm" onClick={() => setImportOpen(true)} icon={<FileUp className="h-3.5 w-3.5" strokeWidth={2} />}>
            Import
          </Button>
          <Button
            size="sm"
            onClick={() => {
              setEditing(null);
              setFormOpen(true);
            }}
            icon={<Plus className="h-3.5 w-3.5" strokeWidth={2.4} />}
          >
            Record
          </Button>
        </>
      }
      bodyClassName="!px-0 !pb-0"
    >
      {estimates > 0 && (
        <p className="mx-5 mb-3 rounded-xl bg-accent-soft px-3.5 py-2.5 text-[12.5px] leading-5 text-ink">
          {estimates === 1 ? "One opening balance is" : `${estimates} opening balances are`} valued at the price on the day you entered the holding. Edit{" "}
          {estimates === 1 ? "it" : "them"} with when you bought and at what price, and your returns are measured from then.
        </p>
      )}
      {error ? (
        <p className="px-5 pb-5 text-[13px] text-bad">{error}</p>
      ) : rows === null ? (
        <div className="px-5 pb-5">
          <Skeleton className="h-24" />
        </div>
      ) : rows.length === 0 ? (
        <EmptyState className="!py-8" title="No transactions yet" body="Record buys, sales and dividends, or import a CSV from your broker." />
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-[13px]">
              <thead className="border-y border-line bg-sunken text-[12px] text-muted">
                <tr>
                  <th className="px-5 py-2 text-left font-medium">Date</th>
                  <th className="px-3 py-2 text-left font-medium">Type</th>
                  <th className="px-3 py-2 text-left font-medium">Holding</th>
                  <th className="px-3 py-2 text-right font-medium">Units</th>
                  <th className="px-3 py-2 text-right font-medium">Price</th>
                  <th className="px-3 py-2 text-right font-medium">Value</th>
                  <th className="px-3 py-2 text-right font-medium">Cash</th>
                  <th className="w-20 px-3 py-2" aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {visible.map((r) => {
                  const value = r.amount ?? (r.quantity != null && r.price != null ? r.quantity * r.price : null);
                  return (
                    <tr key={r.id} className="group border-b border-line last:border-0">
                      <td className="tabular whitespace-nowrap px-5 py-2.5 text-ink-2">{formatTxnDate(r.trade_date)}</td>
                      <td className="px-3 py-2.5 text-ink">
                        {TXN_LABELS[r.txn_type]}
                        {r.source === "system" && (
                          <Badge tone="warn" className="ml-2 !h-5">
                            Estimated
                          </Badge>
                        )}
                      </td>
                      <td className="max-w-[220px] truncate px-3 py-2.5 font-medium text-ink" title={r.instrument_name ?? undefined}>
                        {r.symbol ? labelOf({ symbol: r.symbol, name: r.instrument_name }) : "—"}
                      </td>
                      <td className="tabular px-3 py-2.5 text-right text-ink-2">{r.quantity != null ? formatNumberIN(r.quantity, r.quantity % 1 ? 2 : 0) : "—"}</td>
                      <td className="tabular px-3 py-2.5 text-right text-ink-2">
                        {r.price != null ? <Money value={r.price} decimals={2} /> : "—"}
                        {r.native_price != null && r.currency && <span className="block text-[11.5px] text-muted">{formatCurrency(r.native_price, r.currency)}</span>}
                      </td>
                      <td className="tabular px-3 py-2.5 text-right text-ink">{value != null ? <Money value={value} /> : "—"}</td>
                      <td className={`tabular px-3 py-2.5 text-right ${r.cash_effect > 0 ? "text-good" : "text-ink-2"}`}>
                        {Math.abs(r.cash_effect) > 0.004 ? (
                          <>
                            {r.cash_effect > 0 ? "+" : "−"}
                            <Money value={Math.abs(r.cash_effect)} />
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        <div className="flex justify-end gap-0.5 opacity-70 group-hover:opacity-100">
                          <button
                            onClick={() => {
                              setEditing(r);
                              setFormOpen(true);
                            }}
                            className="sm-icon-btn h-8 w-8"
                            aria-label={`Edit ${TXN_LABELS[r.txn_type]} on ${r.trade_date}`}
                          >
                            <Pencil className="h-3.5 w-3.5" strokeWidth={2} />
                          </button>
                          <button onClick={() => setDeleting(r)} className="sm-icon-btn h-8 w-8 hover:text-bad" aria-label={`Delete ${TXN_LABELS[r.txn_type]} on ${r.trade_date}`}>
                            <Trash2 className="h-3.5 w-3.5" strokeWidth={2} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {rows.length > 12 && (
            <button onClick={() => setShowAll((v) => !v)} className="w-full border-t border-line px-5 py-3 text-[13px] font-medium text-muted hover:text-ink">
              {showAll ? "Show fewer" : `Show all ${rows.length}`}
            </button>
          )}
        </>
      )}

      <TransactionModal open={formOpen} onClose={() => setFormOpen(false)} accountId={accountId} existing={editing} positions={positions} onSaved={changed} />
      <ImportModal open={importOpen} onClose={() => setImportOpen(false)} accountId={accountId} onImported={changed} />
      <ConfirmModal
        isOpen={deleting !== null}
        title={`Delete this ${deleting ? TXN_LABELS[deleting.txn_type].toLowerCase() : "row"}?`}
        message={
          deleting && Math.abs(deleting.cash_effect) > 0.004
            ? "The holding is worked out again without it, and the cash it moved goes back."
            : "The holding is worked out again without it."
        }
        confirmText="Delete"
        destructive
        onConfirm={remove}
        onCancel={() => setDeleting(null)}
        isProcessing={working}
      />
    </Card>
  );
}
