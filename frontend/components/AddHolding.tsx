import { Loader2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { formatINR, formatNumberIN } from "../lib/currency";
import { useApi } from "../lib/http";
import { InstrumentSummary, isFund, labelOf, SearchResult, useAddInstrument } from "../lib/instruments";
import { usePortfolio } from "../lib/portfolio-context";
import { nativeQuote } from "../lib/pricing";
import InstrumentSearch, { PickedInstrument } from "./InstrumentSearch";
import { blankOwnAsset, ownAssetBody, OwnAssetDraft, OwnAssetFields, ownAssetProblem, ownUnits } from "./OwnAsset";
import { PriceStamp } from "./PriceStamp";
import { showToast } from "./Toast";
import { Button, Field, Modal, Money } from "./ui";

interface AddHoldingModalProps {
  open: boolean;
  onClose: () => void;
  /** The account to add to; without one the user chooses */
  accountId?: string;
  /** Already chosen, for example from its company page */
  start?: SearchResult | null;
  /** Opens on the form for something no market prices */
  startOwn?: boolean;
  onAdded?: () => void | Promise<void>;
}

/** Adds anything to an account: a listed company, a fund, or an asset only its owner can value. */
export default function AddHoldingModal({ open, onClose, accountId, start = null, startOwn = false, onAdded }: AddHoldingModalProps) {
  const api = useApi();
  const { accounts, refresh } = usePortfolio();
  const { item, adding, pricing, error: addError, add, reset } = useAddInstrument();
  const [picked, setPicked] = useState<SearchResult | null>(null);
  const [own, setOwn] = useState<OwnAssetDraft | null>(null);
  const [chosenAccount, setChosenAccount] = useState("");
  const [quantity, setQuantity] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const pick = (result: SearchResult) => {
    setPicked(result);
    setError(null);
    add(result.ref);
  };

  // Start afresh each time it opens, not when the page behind it reloads what it passes in
  const startRef = useRef({ start, startOwn });
  startRef.current = { start, startOwn };
  useEffect(() => {
    if (!open) return;
    const from = startRef.current;
    reset();
    setOwn(from.startOwn ? blankOwnAsset() : null);
    setQuantity("");
    setError(null);
    setChosenAccount("");
    setPicked(from.start);
    if (from.start) add(from.start.ref);
  }, [open, add, reset]);

  // Funds usually sit in a mutual fund account and shares in a demat one
  const suggestedAccount = useMemo(() => {
    const wanted = picked && isFund(picked.symbol) ? "mutual_fund" : own ? "other" : "demat";
    return (accounts.find((a) => a.account_type === wanted) ?? accounts[0])?.id ?? "";
  }, [accounts, picked, own]);
  const target = accountId ?? (chosenAccount || suggestedAccount);

  const qty = parseFloat(quantity);
  const already = accounts.find((a) => a.id === target)?.positions.find((p) => p.symbol === picked?.symbol);
  const value = item?.current_price != null && qty > 0 ? item.current_price * qty : null;

  const save = async () => {
    if (!target) return setError("Choose an account.");
    if (own) {
      const problem = ownAssetProblem(own);
      if (problem) return setError(problem);
    } else {
      if (!picked) return setError("Search for what you hold and pick it.");
      if (!(qty > 0)) return setError("Enter how many units you hold.");
      if (!item) return setError(addError ?? "Still adding it. Try again in a moment.");
    }
    setSaving(true);
    setError(null);
    try {
      const hold = (symbol: string, units: number) =>
        api("/api/positions", { method: "POST", body: JSON.stringify({ account_id: target, symbol, quantity: units }) });
      let label: string;
      if (own) {
        const created = await api<InstrumentSummary>("/api/own-assets", { method: "POST", body: JSON.stringify(ownAssetBody(own)) });
        label = created.name;
        try {
          await hold(created.symbol, ownUnits(own));
        } catch (err) {
          // Leave nothing half-added, so trying again doesn't make a second copy
          await api(`/api/own-assets/${encodeURIComponent(created.symbol)}`, { method: "DELETE" }).catch(() => undefined);
          throw err;
        }
      } else {
        label = labelOf(item!);
        await hold(item!.symbol, qty);
      }
      await Promise.all([refresh(), onAdded?.()]);
      showToast("success", `${label} added.`);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't add the holding.");
    } finally {
      setSaving(false);
    }
  };

  const ready = own || picked;

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={own ? "Add something of your own" : "Add a holding"}
      description={
        own
          ? "For anything without a market price: a private company, an unlisted share, a deposit, gold or a flat."
          : "Any company on NSE, BSE or a major foreign exchange, and every Indian mutual fund."
      }
      width="max-w-lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={save} loading={saving} disabled={!ready || adding || accounts.length === 0}>
            Add holding
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {accounts.length === 0 ? (
          <p className="text-[13.5px] leading-6 text-ink-2">
            Holdings live in an account.{" "}
            <Link href="/accounts?new=1" className="font-semibold text-ink underline decoration-accent decoration-2 underline-offset-4">
              Add your first account
            </Link>
            , then come back.
          </p>
        ) : own ? (
          <OwnAssetFields draft={own} onChange={setOwn} />
        ) : picked ? (
          <PickedInstrument
            item={picked}
            onClear={() => {
              setPicked(null);
              reset();
            }}
          >
            <div className="mt-2.5 border-t border-line pt-2.5 text-[12.5px]">
              {addError ? (
                <span className="text-bad">{addError}</span>
              ) : item?.current_price != null && !pricing ? (
                <span className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                  <Money value={item.current_price} decimals={2} className="tabular text-[13.5px] font-semibold text-ink" />
                  <PriceStamp instrument={item} />
                </span>
              ) : adding || pricing ? (
                <span className="flex items-center gap-2 text-muted" role="status">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={2} />
                  Getting the latest price…
                </span>
              ) : (
                <span className="text-muted">No price yet. You can add it now; its value appears once a price arrives.</span>
              )}
            </div>
          </PickedInstrument>
        ) : (
          <Field label="What do you hold?" htmlFor="h-search">
            <InstrumentSearch id="h-search" onPick={pick} onAddOwn={(name) => setOwn(blankOwnAsset(name))} />
          </Field>
        )}

        {accounts.length > 0 && !accountId && ready && (
          <Field label="Account" htmlFor="h-account">
            <select id="h-account" className="sm-field" value={target} onChange={(e) => setChosenAccount(e.target.value)}>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.account_name}
                </option>
              ))}
            </select>
          </Field>
        )}

        {picked && !own && (
          <>
            <Field
              label="Units held"
              htmlFor="h-qty"
              hint={
                already
                  ? `This account already has ${formatNumberIN(already.quantity, already.quantity % 1 ? 2 : 0)}. The number you enter replaces it.`
                  : "To enter what you paid and when, edit its opening balance under Transactions afterwards."
              }
            >
              <input id="h-qty" className="sm-field" inputMode="decimal" type="number" min="0" step="any" value={quantity} onChange={(e) => setQuantity(e.target.value)} placeholder="0" />
            </Field>
            {value != null && item && (
              <p className="rounded-xl bg-accent-soft px-3.5 py-3 text-[13px] text-ink">
                {formatNumberIN(qty, qty % 1 ? 2 : 0)} × {nativeQuote(item) ?? formatINR(item.current_price ?? 0)} = <Money value={value} decimals={2} className="font-semibold" />
              </p>
            )}
          </>
        )}

        {!own && !picked && accounts.length > 0 && (
          <button type="button" onClick={() => setOwn(blankOwnAsset())} className="text-[12.5px] font-medium text-muted underline underline-offset-2 hover:text-ink">
            Add a private company, deposit, gold or property instead
          </button>
        )}
        {own && !startOwn && (
          <button type="button" onClick={() => setOwn(null)} className="text-[12.5px] font-medium text-muted underline underline-offset-2 hover:text-ink">
            Back to search
          </button>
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
