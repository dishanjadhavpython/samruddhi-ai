import { useEffect, useState } from "react";
import { formatINR, formatIndianNumberInput } from "../lib/currency";
import { useApi } from "../lib/http";
import { InstrumentSummary, OWN_KINDS } from "../lib/instruments";
import { showToast } from "./Toast";
import { Button, Field, Modal } from "./ui";

export const todayLocal = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
};

const num = (text: string) => parseFloat(text.replace(/,/g, "")) || 0;

/** A ₹ amount with Indian digit grouping as it's typed */
export function RupeeInput({ id, value, onChange, placeholder }: { id: string; value: string; onChange: (value: string) => void; placeholder?: string }) {
  return (
    <div className="relative">
      <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted">₹</span>
      <input id={id} inputMode="decimal" className="sm-field pl-7" value={value} placeholder={placeholder} onChange={(e) => onChange(formatIndianNumberInput(e.target.value))} autoComplete="off" />
    </div>
  );
}

export interface OwnAssetDraft {
  kind: string;
  name: string;
  units: string;
  value: string;
  date: string;
}

export const blankOwnAsset = (name = ""): OwnAssetDraft => ({ kind: "private_company", name, units: "1", value: "", date: todayLocal() });

const kindOf = (draft: OwnAssetDraft) => OWN_KINDS.find((k) => k.value === draft.kind) ?? OWN_KINDS[0];

/** Units held: one for things that can't be counted, such as a flat */
export const ownUnits = (draft: OwnAssetDraft) => (kindOf(draft).units ? num(draft.units) : 1);

/** What's missing, in words, or null when the draft can be saved */
export function ownAssetProblem(draft: OwnAssetDraft): string | null {
  if (draft.name.trim().length < 2) return "Give it a name.";
  if (!(ownUnits(draft) > 0)) return "Enter how many you hold.";
  if (!(num(draft.value) > 0)) return "Enter what it's worth.";
  if (!draft.date || draft.date > todayLocal()) return "The date can't be in the future.";
  return null;
}

/** Fields for something with no market price: a private company, a deposit, a flat */
export function OwnAssetFields({ draft, onChange }: { draft: OwnAssetDraft; onChange: (draft: OwnAssetDraft) => void }) {
  const kind = kindOf(draft);
  const set = <K extends keyof OwnAssetDraft>(key: K, value: OwnAssetDraft[K]) => onChange({ ...draft, [key]: value });
  const units = ownUnits(draft);
  const total = units * num(draft.value);
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field label="What is it?" htmlFor="own-kind">
        <select id="own-kind" className="sm-field" value={draft.kind} onChange={(e) => set("kind", e.target.value)}>
          {OWN_KINDS.map((k) => (
            <option key={k.value} value={k.value}>
              {k.label}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Name" htmlFor="own-name">
        <input id="own-name" className="sm-field" value={draft.name} maxLength={80} placeholder={kind.example} onChange={(e) => set("name", e.target.value)} autoComplete="off" />
      </Field>
      {kind.units && (
        <Field label="How many" htmlFor="own-units" hint="Shares, units or grams. Leave it at 1 if you only know the total.">
          <input id="own-units" type="number" min="0" step="any" inputMode="decimal" className="sm-field" value={draft.units} onChange={(e) => set("units", e.target.value)} />
        </Field>
      )}
      <Field label={kind.units && units !== 1 ? "Value of one" : "What it's worth"} htmlFor="own-value" hint={kind.units && units > 1 && total > 0 ? `${formatINR(total, 0)} in all` : undefined}>
        <RupeeInput id="own-value" value={draft.value} onChange={(v) => set("value", v)} placeholder="0" />
      </Field>
      <Field label="Value as of" htmlFor="own-date" hint="When it was worth that.">
        <input id="own-date" type="date" className="sm-field" max={todayLocal()} value={draft.date} onChange={(e) => set("date", e.target.value)} />
      </Field>
      <p className="rounded-xl bg-sunken px-3.5 py-3 text-[12.5px] leading-5 text-muted sm:col-span-2">
        Only you can see this. No market sets its price, so it counts at the value you enter until you update it.
      </p>
    </div>
  );
}

/** The body of POST /api/own-assets for a draft */
export const ownAssetBody = (draft: OwnAssetDraft) => ({ kind: draft.kind, name: draft.name.trim(), value: num(draft.value), valued_on: draft.date });

/** Renames an own asset or records a new value for it. Older values stay in its history. */
export function EditOwnAssetModal({
  asset,
  onClose,
  onSaved,
}: {
  asset: { symbol: string; name: string; current_price: number | null } | null;
  onClose: () => void;
  onSaved: (asset: InstrumentSummary) => void | Promise<void>;
}) {
  const api = useApi();
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [date, setDate] = useState(todayLocal);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!asset) return;
    setName(asset.name);
    setValue(asset.current_price != null ? formatIndianNumberInput(String(asset.current_price)) : "");
    setDate(todayLocal());
    setError(null);
  }, [asset]);

  const save = async () => {
    if (!asset) return;
    if (name.trim().length < 2) return setError("Give it a name.");
    if (!(num(value) > 0)) return setError("Enter what it's worth.");
    if (!date || date > todayLocal()) return setError("The date can't be in the future.");
    setSaving(true);
    setError(null);
    try {
      const updated = await api<InstrumentSummary>(`/api/own-assets/${encodeURIComponent(asset.symbol)}`, {
        method: "PUT",
        body: JSON.stringify({ name: name.trim(), value: num(value), valued_on: date }),
      });
      await onSaved(updated);
      showToast("success", "Saved.");
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save it.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={asset !== null}
      onClose={onClose}
      title="Update its value"
      description="The new value counts from its date. Earlier values stay in its history."
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={save} loading={saving}>
            Save
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <Field label="Name" htmlFor="rv-name">
            <input id="rv-name" className="sm-field" value={name} maxLength={80} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </Field>
        </div>
        <Field label="Value of one" htmlFor="rv-value">
          <RupeeInput id="rv-value" value={value} onChange={setValue} />
        </Field>
        <Field label="Value as of" htmlFor="rv-date">
          <input id="rv-date" type="date" className="sm-field" max={todayLocal()} value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        {error && <p className="text-[13px] text-bad sm:col-span-2">{error}</p>}
      </div>
    </Modal>
  );
}
