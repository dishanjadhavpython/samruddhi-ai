import { Eye, EyeOff, Info, Loader2, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/router";
import { ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import AddHoldingModal from "../components/AddHolding";
import { assetClassColor, HBarList, SERIES } from "../components/charts";
import ConfirmModal from "../components/ConfirmModal";
import Layout from "../components/Layout";
import { EditOwnAssetModal } from "../components/OwnAsset";
import { BarsResponse, PriceChart, PriceChartView } from "../components/PriceChart";
import { CalmToggle, DayChange, PriceStamp } from "../components/PriceStamp";
import { showToast } from "../components/Toast";
import { Badge, Button, Card, EmptyState, LinkButton, Money, Skeleton } from "../components/ui";
import { formatCurrency, formatNumberIN } from "../lib/currency";
import { formatSignedPct, labelize } from "../lib/format";
import { useApi } from "../lib/http";
import { initialsOf, InstrumentSummary, isFund, labelOf, SearchResult } from "../lib/instruments";
import { formatMarketDate } from "../lib/market";
import { useMarket } from "../lib/market-context";
import { rankEntries } from "../lib/portfolio";
import { withQuote } from "../lib/pricing";
import { useWatchlist } from "../lib/watchlist-context";

/** GET /api/company. Until someone adds it, prices are in quote_currency and bars come with it. */
interface Company extends Omit<InstrumentSummary, "price_status"> {
  price_status: string | null;
  added: boolean;
  pricing?: boolean;
  watched: boolean;
  quote_currency: string;
  fund_house?: string | null;
  sector?: string | null;
  holdings: { position_id: string; account_id: string; account_name: string; quantity: number; avg_cost: number | null; cost_basis: number | null }[];
  year_range: { low: number; high: number; from: string; to: string } | null;
  bars: BarsResponse | null;
  disclaimer: string;
}

const CLASSIFIED: Record<string, string> = {
  market: "From its exchange listing.",
  amfi: "From its AMFI category.",
  owner: "From the kind of asset you chose.",
  ai: "An AI estimate, worked out from its name and type. It can be wrong.",
  pending: "The Tagger agent works this out in your next analysis.",
};

function YearRange({ range, price, currency }: { range: NonNullable<Company["year_range"]>; price: number | null; currency: string }) {
  const span = range.high - range.low;
  const at = price != null && span > 0 ? Math.max(0, Math.min(100, ((price - range.low) / span) * 100)) : null;
  return (
    <div>
      <div className="relative h-1.5 rounded-full bg-line">
        {at !== null && <span className="absolute top-1/2 h-3.5 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-ink ring-2 ring-surface" style={{ left: `${at}%` }} />}
      </div>
      <div className="mt-2 flex justify-between text-[13px]">
        <span>
          <span className="block text-[12px] text-muted">Lowest</span>
          <span className="tabular font-semibold text-ink">{formatCurrency(range.low, currency)}</span>
        </span>
        <span className="text-right">
          <span className="block text-[12px] text-muted">Highest</span>
          <span className="tabular font-semibold text-ink">{formatCurrency(range.high, currency)}</span>
        </span>
      </div>
      <p className="mt-2 text-[12px] text-muted">
        {formatMarketDate(range.from)} to {formatMarketDate(range.to)}
        {at !== null && ". The mark is the latest price."}
      </p>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-4 py-2.5 text-[13px]">
      <dt className="shrink-0 text-muted">{label}</dt>
      <dd className="min-w-0 text-right text-ink">{children}</dd>
    </div>
  );
}

export default function CompanyPage() {
  const router = useRouter();
  const api = useApi();
  const { snapshot } = useMarket();
  const { has, watch, unwatch } = useWatchlist();
  const ref = typeof router.query.ref === "string" ? router.query.ref : "";
  const [company, setCompany] = useState<Company | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [editing, setEditing] = useState<{ symbol: string; name: string; current_price: number | null } | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [working, setWorking] = useState(false);

  const load = useCallback(async () => {
    if (!ref) return;
    try {
      setCompany(await api<Company>(`/api/company?ref=${encodeURIComponent(ref)}`));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't load this page.");
    }
  }, [api, ref]);

  useEffect(() => {
    setCompany(null);
    setError(null);
    load();
  }, [load]);

  // A newly added company's first price takes a few seconds
  const pricingSymbol = company?.pricing ? company.symbol : null;
  useEffect(() => {
    if (!pricingSymbol) return;
    let tries = 0;
    const timer = window.setInterval(async () => {
      tries += 1;
      const latest = await api<InstrumentSummary>(`/api/instruments/${encodeURIComponent(pricingSymbol)}`).catch(() => null);
      if (latest?.price_status === "ok" || tries >= 15) {
        window.clearInterval(timer);
        if (latest?.price_status === "ok") load();
        else setCompany((c) => (c ? { ...c, pricing: false } : c));
      }
    }, 2_000);
    return () => window.clearInterval(timer);
  }, [pricingSymbol, api, load]);

  const asResult = useMemo<SearchResult | null>(
    () =>
      company && {
        ref: company.ref,
        symbol: company.symbol,
        name: company.name,
        instrument_type: company.instrument_type,
        exchange: company.exchange ?? "Yours",
        currency: company.currency,
        category: company.category,
        owned: company.own,
      },
    [company],
  );

  if (error || !ref) {
    return (
      <Layout title="Company">
        <div className="sm-card">
          <EmptyState title="Couldn't open that" body={error ?? "Search for a company or fund to see its page."} action={<LinkButton href="/search" variant="primary">Search</LinkButton>} />
        </div>
      </Layout>
    );
  }
  if (!company) {
    return (
      <Layout title="Company">
        <div className="space-y-4" role="status" aria-label="Loading">
          <Skeleton className="h-16 w-2/3" />
          <div className="grid gap-4 lg:grid-cols-12">
            <Skeleton className="h-[420px] lg:col-span-8" />
            <Skeleton className="h-[420px] lg:col-span-4" />
          </div>
        </div>
      </Layout>
    );
  }

  const priced = company.added ? withQuote(company, snapshot?.quotes?.[company.symbol]) : company;
  const label = labelOf(company);
  const watched = has(company.symbol);
  const preview = company.quote_currency !== "INR";
  const price = preview ? company.native_price ?? null : priced.current_price;
  const held = company.holdings.reduce((sum, h) => sum + h.quantity, 0);
  const classes = rankEntries(company.allocation_asset_class ?? {}, 5);
  const regions = rankEntries(company.allocation_regions ?? {}, 5);
  const sectors = rankEntries(company.allocation_sectors ?? {}, 5);

  const toggleWatch = async () => {
    setWorking(true);
    try {
      if (watched) await unwatch(company.symbol);
      else await watch(company.ref);
      showToast("success", watched ? `${label} removed from your watchlist.` : `${label} is on your watchlist.`);
      if (!company.added) await load();
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "That didn't work. Try again.");
    } finally {
      setWorking(false);
    }
  };

  const removeOwn = async () => {
    setWorking(true);
    try {
      await api(`/api/own-assets/${encodeURIComponent(company.symbol)}`, { method: "DELETE" });
      showToast("success", `${label} deleted.`);
      router.push("/holdings");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't delete it.");
      setConfirmDelete(false);
    } finally {
      setWorking(false);
    }
  };

  return (
    <Layout title={label}>
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex min-w-0 items-start gap-4">
          <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-[16px] bg-accent font-display text-[18px] font-bold text-accent-ink" aria-hidden="true">
            {initialsOf(company)}
          </span>
          <div className="min-w-0">
            <h1 className="font-display text-[26px] font-semibold leading-tight tracking-[-0.03em] text-ink sm:text-[30px]">{company.name}</h1>
            <p className="mt-1.5 flex flex-wrap items-center gap-2 text-[13.5px] text-muted">
              {label !== company.name && <span className="font-semibold text-ink-2">{label}</span>}
              <Badge>{company.own ? company.category ?? "Your own asset" : labelize(company.instrument_type)}</Badge>
              {company.own ? <Badge>Only you can see this</Badge> : company.exchange && <Badge>{company.exchange}</Badge>}
            </p>
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap gap-2">
          {company.own ? (
            <>
              {company.holdings.length === 0 && (
                <Button variant="ghost" onClick={() => setConfirmDelete(true)} icon={<Trash2 className="h-4 w-4" strokeWidth={2} />}>
                  Delete
                </Button>
              )}
              <Button
                variant="secondary"
                onClick={() => setEditing({ symbol: company.symbol, name: company.name, current_price: company.current_price })}
                icon={<Pencil className="h-4 w-4" strokeWidth={2} />}
              >
                Update value
              </Button>
            </>
          ) : (
            <Button variant="secondary" onClick={toggleWatch} loading={working} icon={watched ? <EyeOff className="h-4 w-4" strokeWidth={2} /> : <Eye className="h-4 w-4" strokeWidth={2} />}>
              {watched ? "Stop watching" : "Watch"}
            </Button>
          )}
          <Button onClick={() => setAddOpen(true)} icon={<Plus className="h-4 w-4" strokeWidth={2.4} />}>
            Add to an account
          </Button>
        </div>
      </div>

      <div className="mt-6 grid gap-4 *:min-w-0 lg:grid-cols-12">
        <section className="sm-card p-5 lg:col-span-8">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
            <div>
              <p className="text-[12.5px] font-medium text-muted">{company.own ? "Value of one" : isFund(company.symbol) ? "Latest NAV" : "Latest price"}</p>
              {price != null ? (
                <p className="mt-1.5 font-display text-[32px] font-semibold leading-none tracking-[-0.03em] text-ink">{formatCurrency(price, company.quote_currency)}</p>
              ) : (
                <p className="mt-1.5 font-display text-[22px] font-semibold text-muted">No price yet</p>
              )}
              <div className="mt-2">
                {company.pricing ? (
                  <span className="flex items-center gap-2 text-[12.5px] text-muted" role="status">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={2} />
                    Getting the latest price…
                  </span>
                ) : preview ? (
                  <span className="text-[12px] leading-5 text-muted">
                    Close of {formatMarketDate(company.price_as_of)}, Yahoo Finance (demo data). Shown in {company.quote_currency}; once you add or watch it, it&apos;s converted to rupees.
                  </span>
                ) : (
                  <PriceStamp instrument={priced} />
                )}
                {!preview && <DayChange instrument={priced} className="mt-1 block text-[13px]" />}
              </div>
            </div>
            {!company.own && !preview && <CalmToggle />}
          </div>
          <div className="pt-4">
            {company.bars ? (
              <PriceChartView label={label} data={company.bars} currency={company.quote_currency} />
            ) : company.added ? (
              <PriceChart key={`${company.symbol}-${company.price_as_of}`} symbol={company.symbol} label={label} />
            ) : (
              <p className="text-[13px] leading-6 text-muted">Its price history appears here once you add or watch it.</p>
            )}
          </div>
        </section>

        <div className="flex flex-col gap-4 lg:col-span-4">
          <Card title="What you hold">
            {company.holdings.length ? (
              <ul className="space-y-3">
                {company.holdings.map((h) => {
                  const value = priced.current_price != null ? h.quantity * priced.current_price : null;
                  return (
                    <li key={h.position_id} className="flex items-start justify-between gap-3 text-[13px]">
                      <span className="min-w-0">
                        <Link href={`/accounts/${h.account_id}`} className="block truncate font-medium text-ink hover:underline">
                          {h.account_name}
                        </Link>
                        <span className="tabular text-[12.5px] text-muted">
                          {formatNumberIN(h.quantity, h.quantity % 1 ? 2 : 0)} {h.quantity === 1 ? "unit" : "units"}
                          {h.avg_cost != null && (
                            <>
                              , average cost <Money value={h.avg_cost} decimals={2} />
                            </>
                          )}
                        </span>
                      </span>
                      <span className="shrink-0 text-right">
                        {value != null && <Money value={value} className="tabular block font-semibold text-ink" />}
                        {value != null && h.cost_basis != null && h.cost_basis > 0 && (
                          <span className={`tabular text-[12px] ${value >= h.cost_basis ? "text-good" : "text-bad"}`}>{formatSignedPct(((value - h.cost_basis) / h.cost_basis) * 100, 1)}</span>
                        )}
                      </span>
                    </li>
                  );
                })}
                {company.holdings.length > 1 && (
                  <li className="border-t border-line pt-3 text-[12.5px] text-muted">
                    {formatNumberIN(held, held % 1 ? 2 : 0)} units in {company.holdings.length} accounts
                  </li>
                )}
              </ul>
            ) : (
              <p className="text-[13px] leading-6 text-muted">You don&apos;t hold this in any account.</p>
            )}
          </Card>

          {company.year_range && (
            <Card title="Last 52 weeks" subtitle={company.bars?.kind === "ohlc" || !isFund(company.symbol) ? "From each day's high and low" : "From daily NAVs"}>
              <YearRange range={company.year_range} price={price} currency={company.quote_currency} />
            </Card>
          )}

          <Card title="About it" bodyClassName="!pt-1.5">
            <dl className="divide-y divide-line">
              {company.category && !company.own && <Fact label={isFund(company.symbol) ? "Category" : "Industry"}>{company.category}</Fact>}
              {company.fund_house && <Fact label="Fund house">{company.fund_house}</Fact>}
              {company.exchange && <Fact label={isFund(company.symbol) ? "Listed by" : "Exchange"}>{company.exchange}</Fact>}
              {company.currency !== "INR" && <Fact label="Trades in">{company.currency}</Fact>}
              {company.own && <Fact label="Priced by">You</Fact>}
            </dl>
          </Card>
        </div>

        <Card title="How it counts in your portfolio" subtitle={CLASSIFIED[company.classified_by ?? ""] ?? undefined} className="lg:col-span-12">
          {classes.length ? (
            <div className="grid gap-6 md:grid-cols-3">
              <div>
                <p className="mb-3 text-[12.5px] font-medium text-muted">Asset class</p>
                <HBarList items={classes.map(([k, v]) => ({ key: k, label: labelize(k), value: v, color: assetClassColor(k) }))} total={100} />
              </div>
              <div>
                <p className="mb-3 text-[12.5px] font-medium text-muted">Sector</p>
                {sectors.length ? (
                  <HBarList items={sectors.map(([k, v], i) => ({ key: k, label: labelize(k), value: v, color: SERIES[i] }))} total={100} />
                ) : (
                  <p className="text-[13px] text-muted">Not classified yet.</p>
                )}
              </div>
              <div>
                <p className="mb-3 text-[12.5px] font-medium text-muted">Region</p>
                {regions.length ? (
                  <HBarList items={regions.map(([k, v], i) => ({ key: k, label: labelize(k), value: v, color: SERIES[i] }))} total={100} />
                ) : (
                  <p className="text-[13px] text-muted">Not classified yet.</p>
                )}
              </div>
            </div>
          ) : (
            <p className="text-[13px] leading-6 text-muted">
              What it holds isn&apos;t known yet, so it shows as &ldquo;Unclassified&rdquo; in your charts until an analysis runs.
            </p>
          )}
        </Card>
      </div>

      <p className="mt-6 flex gap-2 text-[12.5px] leading-5 text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={2} />
        <span>{company.disclaimer}</span>
      </p>

      <AddHoldingModal open={addOpen} onClose={() => setAddOpen(false)} start={asResult} onAdded={load} />
      <EditOwnAssetModal asset={editing} onClose={() => setEditing(null)} onSaved={load} />
      <ConfirmModal
        isOpen={confirmDelete}
        title={`Delete ${label}?`}
        message="It and the values you entered for it are removed. This can't be undone."
        confirmText="Delete"
        destructive
        onConfirm={removeOwn}
        onCancel={() => setConfirmDelete(false)}
        isProcessing={working}
      />
    </Layout>
  );
}
