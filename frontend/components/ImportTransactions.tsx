import { Check, CircleHelp, Download, FileUp } from "lucide-react";
import { ChangeEvent, useEffect, useMemo, useState } from "react";
import { formatCurrency, formatINR, formatNumberIN } from "../lib/currency";
import { useApi } from "../lib/http";
import { labelOf, SearchResult } from "../lib/instruments";
import { formatTxnDate, TXN_LABELS, TxnType } from "../lib/transactions";
import InstrumentSearch, { resultDetail } from "./InstrumentSearch";
import { showToast } from "./Toast";
import { Badge, Button, Modal, Segmented, Skeleton } from "./ui";

interface PreviewRow {
  line: number;
  txn_type: TxnType;
  trade_date: string;
  /** What the file calls it: a symbol, ISIN or name */
  symbol: string | null;
  quantity: number | null;
  price: number | null;
  amount: number | null;
  fees: number;
}

/** One company or fund the file names, and what the app thinks it is */
interface FileInstrument {
  key: string;
  isin: string | null;
  name: string | null;
  rows: number;
  status: "matched" | "choose" | "not_found";
  match: SearchResult | null;
  options: SearchResult[];
  /** True when a search source didn't answer, so the options may be short */
  partial: boolean;
}

interface Preview {
  rows: PreviewRow[];
  errors: { line: number; message: string }[];
  instruments: FileInstrument[];
  columns: Record<string, string>;
}

const SKIP = "skip" as const;
type Choice = SearchResult | typeof SKIP;

const rowsText = (n: number) => `${n} transaction${n === 1 ? "" : "s"}`;

/** One name from the file: what it was matched to, or the ways to settle it */
function InstrumentMatch({ item, choice, onChoose }: { item: FileInstrument; choice: Choice | undefined; onChoose: (choice: Choice | undefined) => void }) {
  const [searching, setSearching] = useState(false);
  const fileName = item.name && item.name !== item.key ? `${item.name} (${item.key})` : item.key;
  const settled = choice !== undefined;

  return (
    <li className="px-3.5 py-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="break-words text-[13px] font-medium text-ink">{fileName}</p>
          <p className="text-[12px] text-muted">{rowsText(item.rows)}</p>
        </div>
        {choice === SKIP ? (
          <Badge>Left out</Badge>
        ) : settled ? (
          <Badge tone="good" icon={<Check className="h-3.5 w-3.5" strokeWidth={2.4} />}>
            Matched
          </Badge>
        ) : (
          <Badge tone="warn" icon={<CircleHelp className="h-3.5 w-3.5" strokeWidth={2.2} />}>
            {item.status === "choose" ? "Choose one" : "Not found"}
          </Badge>
        )}
      </div>

      {settled ? (
        <div className="mt-1.5 flex items-baseline justify-between gap-3 text-[12.5px]">
          <p className="min-w-0 text-ink-2">
            {choice === SKIP ? (
              "These rows won't be recorded."
            ) : (
              <>
                {choice.name}
                <span className="text-muted">, {resultDetail(choice)}</span>
              </>
            )}
          </p>
          <button
            type="button"
            onClick={() => {
              onChoose(undefined);
              setSearching(item.options.length === 0);
            }}
            className="shrink-0 font-medium text-muted underline underline-offset-2 hover:text-ink"
            aria-label={`Change what ${item.key} is`}
          >
            Change
          </button>
        </div>
      ) : (
        <div className="mt-2 space-y-2">
          {item.partial && <p className="text-[12.5px] text-warn">Company search isn&apos;t answering right now, so this list may be missing some.</p>}
          {!searching && item.options.length > 0 && (
            <div className="flex flex-col gap-1.5">
              {item.options.slice(0, 5).map((o) => (
                <button
                  key={o.ref}
                  type="button"
                  onClick={() => onChoose(o)}
                  className="rounded-xl border border-line px-3 py-2 text-left transition-colors hover:border-line-strong hover:bg-sunken"
                >
                  <span className="block text-[13px] font-medium text-ink">{o.name}</span>
                  <span className="block truncate text-[12px] text-muted">{resultDetail(o)}</span>
                </button>
              ))}
            </div>
          )}
          {(searching || item.options.length === 0) && (
            <InstrumentSearch
              id={`match-${item.key.replace(/\W/g, "-")}`}
              onPick={(o) => {
                setSearching(false);
                onChoose(o);
              }}
              initialQuery={item.name ?? item.key}
              listClassName="max-h-[180px]"
            />
          )}
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[12.5px] font-medium">
            {item.options.length > 0 && (
              <button type="button" onClick={() => setSearching((s) => !s)} className="text-muted underline underline-offset-2 hover:text-ink">
                {searching ? "Show suggestions" : "Search for something else"}
              </button>
            )}
            <button type="button" onClick={() => onChoose(SKIP)} className="text-muted underline underline-offset-2 hover:text-ink">
              Leave these rows out
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

/** Reads a broker's CSV, settles what every name in it is, then records the rows. */
export function ImportModal({ open, onClose, accountId, onImported }: { open: boolean; onClose: () => void; accountId: string; onImported: () => Promise<void> }) {
  const api = useApi();
  const [csv, setCsv] = useState("");
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [foreignPrices, setForeignPrices] = useState<"native" | "inr">("native");
  const [updateCash, setUpdateCash] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setCsv("");
      setFileName("");
      setPreview(null);
      setChoices({});
      setForeignPrices("native");
      setUpdateCash(false);
      setError(null);
    }
  }, [open]);

  const downloadTemplate = async () => {
    try {
      const { csv: text, filename } = await api<{ csv: string; filename: string }>("/api/transactions/template");
      const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't download the template.");
    }
  };

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = ""; // so choosing the same file again reads it again
    if (!file) return;
    if (file.size > 2_000_000) return setError("That file is over 2 MB. Split it and import the parts.");
    const text = await file.text();
    setFileName(file.name);
    setCsv(text);
    setPreview(null);
    setBusy(true);
    setError(null);
    try {
      const result = await api<Preview>("/api/transactions/import", { method: "POST", body: JSON.stringify({ account_id: accountId, csv: text, dry_run: true }) });
      setPreview(result);
      setChoices(Object.fromEntries(result.instruments.filter((i) => i.status === "matched" && i.match).map((i) => [i.key, i.match!])));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't read the file.");
    } finally {
      setBusy(false);
    }
  };

  const record = async () => {
    setBusy(true);
    setError(null);
    try {
      const matches = Object.fromEntries(Object.entries(choices).map(([key, choice]) => [key, choice === SKIP ? SKIP : choice.ref]));
      const result = await api<{ imported: number; duplicates: number; skipped: number; errors: { line: number; message: string }[] }>("/api/transactions/import", {
        method: "POST",
        body: JSON.stringify({ account_id: accountId, csv, dry_run: false, update_cash: updateCash, matches, foreign_prices: currencies.length ? foreignPrices : null }),
      });
      await onImported();
      const parts = [`${result.imported} recorded`];
      if (result.duplicates) parts.push(`${result.duplicates} already imported`);
      if (result.skipped) parts.push(`${result.skipped} left out`);
      if (result.errors.length) parts.push(`${result.errors.length} couldn't be recorded`);
      showToast(result.errors.length ? "error" : "success", `Import finished: ${parts.join(", ")}.`);
      if (result.errors.length) {
        setPreview((p) => (p ? { ...p, rows: [], instruments: [], errors: result.errors } : p));
      } else {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't import the file.");
    } finally {
      setBusy(false);
    }
  };

  // Whatever still needs an answer comes first
  const instruments = useMemo(() => [...(preview?.instruments ?? [])].sort((a, b) => Number(a.status === "matched") - Number(b.status === "matched")), [preview]);
  const unsettled = instruments.filter((i) => choices[i.key] === undefined).length;
  const kept = useMemo(() => (preview?.rows ?? []).filter((r) => !r.symbol || choices[r.symbol] !== SKIP), [preview, choices]);
  const shown = kept.slice(0, 40);
  const pickedFor = (key: string | null) => {
    const choice = key ? choices[key] : undefined;
    return choice && choice !== SKIP ? choice : null;
  };
  // A CSV doesn't say what currency its prices are in, so foreign shares need asking about
  const currencies = [...new Set(Object.values(choices).flatMap((c) => (c !== SKIP && c.currency !== "INR" ? [c.currency] : [])))];
  const money = (value: number, key: string | null) => {
    const currency = pickedFor(key)?.currency ?? "INR";
    return currency !== "INR" && foreignPrices === "native" ? formatCurrency(value, currency) : formatINR(value);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Import transactions"
      description="A CSV with one transaction per line: a tradebook or order history from your broker, or the app's template. Nothing is recorded until you've checked every match."
      width="max-w-2xl"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {preview && !preview.rows.length ? "Close" : "Cancel"}
          </Button>
          {preview && preview.rows.length > 0 && (
            <Button onClick={record} loading={busy} disabled={unsettled > 0 || kept.length === 0}>
              {unsettled > 0 ? `${unsettled} left to settle` : `Record ${rowsText(kept.length)}`}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <label className="sm-btn sm-btn-secondary cursor-pointer">
            <FileUp className="h-4 w-4" strokeWidth={2} />
            {fileName ? "Choose another file" : "Choose a CSV file"}
            <input type="file" accept=".csv,text/csv" className="sr-only" onChange={onFile} />
          </label>
          <Button variant="ghost" onClick={downloadTemplate} icon={<Download className="h-4 w-4" strokeWidth={2} />}>
            Download the template
          </Button>
        </div>
        {fileName && <p className="text-[12.5px] text-muted">{fileName}</p>}
        {busy && !preview && (
          <div role="status">
            <p className="mb-2 text-[12.5px] text-muted">Reading the file and looking up what it names…</p>
            <Skeleton className="h-32" />
          </div>
        )}

        {preview && (
          <>
            {instruments.length > 0 && (
              <section aria-label="Companies and funds in the file">
                <p className="mb-2 text-[13px] font-medium text-ink">
                  Companies and funds in the file
                  <span className="ml-2 font-normal text-muted">
                    {unsettled > 0 ? `${unsettled} of ${instruments.length} need an answer` : `all ${instruments.length} settled`}
                  </span>
                </p>
                <ul className="sm-scroll-thin max-h-[320px] divide-y divide-line overflow-y-auto rounded-xl border border-line">
                  {instruments.map((item) => (
                    <InstrumentMatch
                      key={item.key}
                      item={item}
                      choice={choices[item.key]}
                      onChoose={(choice) =>
                        setChoices((c) => {
                          const next = { ...c };
                          if (choice === undefined) delete next[item.key];
                          else next[item.key] = choice;
                          return next;
                        })
                      }
                    />
                  ))}
                </ul>
              </section>
            )}

            {currencies.length > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-accent-soft px-3.5 py-3">
                <p className="max-w-[44ch] text-[13px] leading-5 text-ink">
                  This file has foreign shares. What currency are their prices in?
                  {foreignPrices === "native" && <span className="block text-[12px] text-ink-2">Each trade is converted at its own day&apos;s exchange rate.</span>}
                </p>
                <Segmented
                  size="sm"
                  ariaLabel="Currency of foreign prices"
                  value={foreignPrices}
                  onChange={setForeignPrices}
                  items={[
                    { value: "native", label: currencies.join(", ") },
                    { value: "inr", label: "Rupees" },
                  ]}
                />
              </div>
            )}

            {kept.length > 0 && (
              <div className="sm-scroll-thin max-h-[260px] overflow-auto rounded-xl border border-line">
                <table className="w-full min-w-[520px] text-[12.5px]">
                  <thead className="sticky top-0 bg-sunken text-muted">
                    <tr>
                      <th className="px-3 py-2 text-left font-medium">Line</th>
                      <th className="px-3 py-2 text-left font-medium">Date</th>
                      <th className="px-3 py-2 text-left font-medium">Type</th>
                      <th className="px-3 py-2 text-left font-medium">Holding</th>
                      <th className="px-3 py-2 text-right font-medium">Units</th>
                      <th className="px-3 py-2 text-right font-medium">Price or amount</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.map((r) => (
                      <tr key={r.line} className="border-t border-line">
                        <td className="tabular px-3 py-1.5 text-muted">{r.line}</td>
                        <td className="tabular whitespace-nowrap px-3 py-1.5 text-ink-2">{formatTxnDate(r.trade_date)}</td>
                        <td className="px-3 py-1.5 text-ink">{TXN_LABELS[r.txn_type]}</td>
                        <td className="max-w-[200px] truncate px-3 py-1.5 font-medium text-ink">{pickedFor(r.symbol) ? labelOf(pickedFor(r.symbol)!) : r.symbol ?? "—"}</td>
                        <td className="tabular px-3 py-1.5 text-right text-ink-2">{r.quantity != null ? formatNumberIN(r.quantity, r.quantity % 1 ? 2 : 0) : "—"}</td>
                        <td className="tabular px-3 py-1.5 text-right text-ink-2">
                          {r.price != null ? money(r.price, r.symbol) : r.amount != null ? money(r.amount, r.symbol) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {kept.length > shown.length && <p className="text-[12.5px] text-muted">And {kept.length - shown.length} more.</p>}
            {preview.errors.length > 0 && (
              <div className="rounded-xl bg-bad-soft px-3.5 py-3 text-[12.5px] text-bad">
                <p className="font-semibold">
                  {preview.errors.length} line{preview.errors.length === 1 ? "" : "s"} can&apos;t be recorded:
                </p>
                <ul className="mt-1.5 max-h-[140px] space-y-0.5 overflow-auto">
                  {preview.errors.map((e) => (
                    <li key={`${e.line}-${e.message}`}>
                      Line {e.line}: {e.message}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {preview.rows.length > 0 && (
              <label className="flex items-start gap-2.5 rounded-xl bg-sunken px-3.5 py-3 text-[13px] text-ink-2">
                <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={updateCash} onChange={(e) => setUpdateCash(e.target.checked)} />
                <span>
                  Also change this account&apos;s cash balance by what these transactions paid and received
                  <span className="mt-0.5 block text-[12px] text-muted">Leave it off for history that today&apos;s balance already reflects.</span>
                </span>
              </label>
            )}
            <p className="text-[12px] leading-5 text-muted">
              Broker files rarely list bonus shares or splits. If a company had one since you bought, record it here afterwards, or its return will look wrong.
              Importing the same file again skips rows already recorded.
            </p>
          </>
        )}
        {error && (
          <p className="text-[13px] text-bad" role="alert">
            {error}
          </p>
        )}
      </div>
    </Modal>
  );
}
