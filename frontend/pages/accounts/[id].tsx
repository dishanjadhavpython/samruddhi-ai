import { Check, ChevronLeft, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/router";
import { useMemo, useState } from "react";
import AddHoldingModal from "../../components/AddHolding";
import { assetClassColor, CompositionBar, toSlices } from "../../components/charts";
import ConfirmModal from "../../components/ConfirmModal";
import Layout from "../../components/Layout";
import { EditOwnAssetModal } from "../../components/OwnAsset";
import { CalmToggle, DayChange, PriceStamp } from "../../components/PriceStamp";
import { showToast } from "../../components/Toast";
import { TransactionsCard } from "../../components/Transactions";
import { AccountTile, Badge, Button, Card, EmptyState, Field, Modal, Money, Skeleton, Stat } from "../../components/ui";
import { formatIndianNumberInput, formatNumberIN } from "../../lib/currency";
import { formatPct, formatSignedPct } from "../../lib/format";
import { useApi } from "../../lib/http";
import { companyHref, isOwn, labelOf, sublabelOf } from "../../lib/instruments";
import { ACCOUNT_TYPES, AccountType, accountTypeLabel, positionValue, rankEntries } from "../../lib/portfolio";
import { usePortfolio } from "../../lib/portfolio-context";

export default function AccountDetail() {
  const router = useRouter();
  const api = useApi();
  const { accounts, metrics, loading, refresh } = usePortfolio();
  const id = typeof router.query.id === "string" ? router.query.id : "";
  const index = accounts.findIndex((a) => a.id === id);
  const account = index >= 0 ? accounts[index] : null;
  const summary = metrics.accounts.find((a) => a.id === id);

  const [editOpen, setEditOpen] = useState(false);
  const [edit, setEdit] = useState<{ name: string; purpose: string; cash: string; type: AccountType }>({ name: "", purpose: "", cash: "", type: "other" });
  const [savingAccount, setSavingAccount] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [editingRow, setEditingRow] = useState<string | null>(null);
  const [rowQty, setRowQty] = useState("");
  const [rowSaving, setRowSaving] = useState(false);
  const [confirm, setConfirm] = useState<{ kind: "position"; id: string; label: string } | { kind: "account" } | null>(null);
  const [revaluing, setRevaluing] = useState<{ symbol: string; name: string; current_price: number | null } | null>(null);
  const [working, setWorking] = useState(false);

  const openEdit = () => {
    if (!account) return;
    setEdit({ name: account.account_name, purpose: account.account_purpose, cash: formatNumberIN(account.cash_balance), type: account.account_type });
    setEditOpen(true);
  };

  const saveAccount = async () => {
    if (!edit.name.trim()) return;
    setSavingAccount(true);
    try {
      await api(`/api/accounts/${id}`, {
        method: "PUT",
        body: JSON.stringify({
          account_name: edit.name.trim(),
          account_purpose: edit.purpose.trim(),
          cash_balance: parseFloat(edit.cash.replace(/,/g, "")) || 0,
          account_type: edit.type,
        }),
      });
      await refresh();
      setEditOpen(false);
      showToast("success", "Account saved.");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't save the account.");
    } finally {
      setSavingAccount(false);
    }
  };

  const saveRow = async (positionId: string) => {
    const quantity = parseFloat(rowQty);
    if (!(quantity >= 0)) {
      showToast("error", "Enter a quantity of zero or more.");
      return;
    }
    setRowSaving(true);
    try {
      await api(`/api/positions/${positionId}`, { method: "PUT", body: JSON.stringify({ quantity }) });
      await refresh();
      setEditingRow(null);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't update the holding.");
    } finally {
      setRowSaving(false);
    }
  };

  const runConfirm = async () => {
    if (!confirm) return;
    setWorking(true);
    try {
      if (confirm.kind === "position") {
        await api(`/api/positions/${confirm.id}`, { method: "DELETE" });
        await refresh();
        showToast("success", `${confirm.label} removed.`);
      } else {
        await api(`/api/accounts/${id}`, { method: "DELETE" });
        await refresh();
        showToast("success", "Account deleted.");
        router.push("/accounts");
      }
      setConfirm(null);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "That didn't work — try again.");
    } finally {
      setWorking(false);
    }
  };

  const positions = useMemo(() => [...(account?.positions ?? [])].sort((a, b) => positionValue(b) - positionValue(a)), [account]);
  const classSlices = useMemo(() => toSlices(rankEntries(summary?.assetClasses ?? {}, 6), (k) => assetClassColor(k)), [summary]);
  const invested = summary?.invested ?? 0;

  if (!account) {
    return (
      <Layout title="Account">
        {loading ? (
          <div className="space-y-4">
            <Skeleton className="h-16 w-1/2" />
            <Skeleton className="h-[360px]" />
          </div>
        ) : (
          <div className="sm-card">
            <EmptyState title="Account not found" body="It may have been deleted, or the link is out of date." action={<Link href="/accounts" className="sm-btn sm-btn-primary">Back to accounts</Link>} />
          </div>
        )}
      </Layout>
    );
  }

  return (
    <Layout title={account.account_name}>
      <Link href="/accounts" className="inline-flex items-center gap-1 text-[13px] font-medium text-muted hover:text-ink">
        <ChevronLeft className="h-4 w-4" strokeWidth={2} />
        Accounts
      </Link>

      <div className="mt-3 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-4">
          <AccountTile name={account.account_name} index={index} size={56} />
          <div className="min-w-0">
            <h1 className="font-display text-[28px] font-semibold leading-tight tracking-[-0.03em] text-ink">{account.account_name}</h1>
            <p className="flex flex-wrap items-center gap-2 text-[14px] text-muted">
              <Badge>{accountTypeLabel(account.account_type)}</Badge>
              {account.account_purpose || "Investment account"}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" onClick={() => setConfirm({ kind: "account" })} icon={<Trash2 className="h-4 w-4" strokeWidth={2} />}>
            Delete
          </Button>
          <Button variant="secondary" onClick={openEdit} icon={<Pencil className="h-4 w-4" strokeWidth={2} />}>
            Edit account
          </Button>
          <Button onClick={() => setAddOpen(true)} icon={<Plus className="h-4 w-4" strokeWidth={2.4} />}>
            Add holding
          </Button>
        </div>
      </div>

      <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Total value" value={<Money value={summary?.total ?? account.cash_balance} compact />} />
        <Stat label="Invested" value={<Money value={invested} compact />} />
        <Stat label="Cash" value={<Money value={account.cash_balance} compact />} hint="Edit to update after a deposit" />
        <Stat label="Holdings" value={positions.length} />
      </div>

      {classSlices.length > 0 && (
        <Card title="Inside this account" subtitle="By asset class, including cash" className="mt-4">
          <CompositionBar slices={classSlices} height={18} />
        </Card>
      )}

      <div className="mt-4">
        <section className="sm-card overflow-hidden">
          <header className="flex items-center justify-between px-5 pb-3 pt-4">
            <h2 className="text-[13.5px] font-semibold text-ink">Holdings</h2>
            <div className="flex items-center gap-3">
              <p className="hidden text-[12.5px] text-muted sm:block">Change quantities by recording transactions below</p>
              {positions.length > 0 && <CalmToggle />}
            </div>
          </header>
          {positions.length === 0 ? (
            <EmptyState
              title="Nothing invested here yet"
              body="Add the shares, funds or anything else this account holds."
              action={
                <Button onClick={() => setAddOpen(true)} icon={<Plus className="h-4 w-4" strokeWidth={2.4} />}>
                  Add holding
                </Button>
              }
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[820px] text-[13.5px]">
                <thead className="border-y border-line bg-sunken text-[12.5px] text-muted">
                  <tr>
                    <th className="px-5 py-2.5 text-left font-medium">Holding</th>
                    <th className="px-4 py-2.5 text-right font-medium">Units</th>
                    <th className="px-4 py-2.5 text-right font-medium">Price</th>
                    <th className="px-4 py-2.5 text-right font-medium">Value</th>
                    <th className="px-4 py-2.5 text-right font-medium">Cost</th>
                    <th className="px-4 py-2.5 text-right font-medium">Share</th>
                    <th className="w-12 px-3 py-2.5" aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {positions.map((p) => {
                    const value = positionValue(p);
                    const editing = editingRow === p.id;
                    const named = p.instrument ?? { symbol: p.symbol, name: p.symbol };
                    const label = labelOf(named);
                    const cls = p.instrument ? Object.entries(p.instrument.allocation_asset_class).sort((a, b) => b[1] - a[1])[0]?.[0] : undefined;
                    return (
                      <tr key={p.id} className="group border-b border-line last:border-0">
                        <td className="px-5 py-3">
                          <div className="flex items-center gap-3">
                            <span className="h-8 w-1.5 shrink-0 rounded-full" style={{ background: assetClassColor(cls ?? "unclassified") }} aria-hidden="true" />
                            <div className="min-w-0">
                              <p className="max-w-[260px] truncate font-semibold text-ink" title={label}>
                                {p.instrument ? (
                                  <Link href={companyHref(p.instrument.ref)} className="hover:underline">
                                    {label}
                                  </Link>
                                ) : (
                                  label
                                )}
                              </p>
                              <p className="max-w-[260px] truncate text-[12.5px] text-muted">{sublabelOf(named)}</p>
                            </div>
                          </div>
                        </td>
                        <td className="px-4 py-3 text-right">
                          {editing ? (
                            <form
                              className="ml-auto flex w-[150px] items-center gap-1"
                              onSubmit={(e) => {
                                e.preventDefault();
                                saveRow(p.id);
                              }}
                            >
                              <input
                                autoFocus
                                type="number"
                                step="any"
                                min="0"
                                value={rowQty}
                                onChange={(e) => setRowQty(e.target.value)}
                                onKeyDown={(e) => e.key === "Escape" && setEditingRow(null)}
                                className="sm-field !h-8 !px-2 text-right"
                                aria-label={`Units of ${label}`}
                              />
                              <button type="submit" disabled={rowSaving} className="sm-icon-btn h-8 w-8 shrink-0 text-good" aria-label="Save">
                                <Check className="h-4 w-4" strokeWidth={2.4} />
                              </button>
                            </form>
                          ) : (
                            <button
                              onClick={() => {
                                setEditingRow(p.id);
                                setRowQty(String(p.quantity));
                              }}
                              className="tabular rounded-md px-1.5 py-0.5 text-ink-2 underline decoration-line-strong decoration-dotted underline-offset-4 hover:bg-sunken hover:text-ink"
                            >
                              {formatNumberIN(p.quantity, p.quantity % 1 ? 2 : 0)}
                            </button>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right text-ink-2">
                          {p.price != null ? <Money value={p.price} decimals={2} /> : <span className="text-warn">No price</span>}
                          <PriceStamp instrument={p.instrument} className="mt-0.5 justify-end" />
                          {p.instrument && isOwn(p.symbol) && (
                            <button
                              type="button"
                              onClick={() => setRevaluing({ symbol: p.symbol, name: p.instrument!.name, current_price: p.instrument!.current_price })}
                              className="text-[12px] font-medium text-muted underline underline-offset-2 hover:text-ink"
                            >
                              Update value
                            </button>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right font-semibold text-ink">
                          <Money value={value} />
                          <DayChange instrument={p.instrument} quantity={p.quantity} className="mt-0.5 block font-normal" />
                        </td>
                        <td className="px-4 py-3 text-right text-ink-2">
                          {p.cost_basis != null ? (
                            <>
                              <Money value={p.cost_basis} />
                              {p.cost_basis > 0 && p.price != null && (
                                <span className={`tabular mt-0.5 block text-[12px] ${value >= p.cost_basis ? "text-good" : "text-bad"}`}>
                                  {formatSignedPct(((value - p.cost_basis) / p.cost_basis) * 100, 1)}
                                </span>
                              )}
                            </>
                          ) : (
                            <span className="text-[12.5px] text-muted" title="The opening balance has no price. Edit it under Transactions.">
                              Unknown
                            </span>
                          )}
                        </td>
                        <td className="tabular px-4 py-3 text-right text-ink-2">{formatPct(invested ? (value / invested) * 100 : 0, 1)}</td>
                        <td className="px-3 py-3 text-right">
                          <button
                            onClick={() => setConfirm({ kind: "position", id: p.id, label })}
                            className="sm-icon-btn h-8 w-8 opacity-60 hover:text-bad group-hover:opacity-100"
                            aria-label={`Remove ${label}`}
                          >
                            <Trash2 className="h-4 w-4" strokeWidth={2} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

      </div>

      <div className="mt-4">
        <TransactionsCard accountId={id} positions={positions} onChanged={refresh} />
      </div>

      <AddHoldingModal open={addOpen} onClose={() => setAddOpen(false)} accountId={id} />
      <EditOwnAssetModal asset={revaluing} onClose={() => setRevaluing(null)} onSaved={refresh} />

      <Modal
        open={editOpen}
        onClose={() => setEditOpen(false)}
        title="Edit account"
        footer={
          <>
            <Button variant="secondary" onClick={() => setEditOpen(false)}>
              Cancel
            </Button>
            <Button onClick={saveAccount} loading={savingAccount} disabled={!edit.name.trim()}>
              Save changes
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="Account name" htmlFor="e-name">
            <input id="e-name" className="sm-field" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} />
          </Field>
          <Field label="Account type" htmlFor="e-type">
            <select id="e-type" className="sm-field" value={edit.type} onChange={(e) => setEdit({ ...edit, type: e.target.value as AccountType })}>
              {ACCOUNT_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="What it's for" htmlFor="e-purpose">
            <input id="e-purpose" className="sm-field" value={edit.purpose} onChange={(e) => setEdit({ ...edit, purpose: e.target.value })} />
          </Field>
          <Field label="Cash balance" htmlFor="e-cash">
            <div className="relative">
              <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted">₹</span>
              <input id="e-cash" inputMode="decimal" className="sm-field pl-7" value={edit.cash} onChange={(e) => setEdit({ ...edit, cash: formatIndianNumberInput(e.target.value) })} />
            </div>
          </Field>
        </div>
      </Modal>

      <ConfirmModal
        isOpen={confirm !== null}
        title={confirm?.kind === "position" ? `Remove ${confirm.label}?` : `Delete ${account.account_name}?`}
        message={
          confirm?.kind === "position"
            ? "The holding and its recorded transactions are removed from this account. Cash they moved stays where it is."
            : "This permanently removes the account, every holding inside it and their transactions. Past reports stay."
        }
        confirmText={confirm?.kind === "position" ? "Remove holding" : "Delete account"}
        destructive
        onConfirm={runConfirm}
        onCancel={() => setConfirm(null)}
        isProcessing={working}
      />
    </Layout>
  );
}
