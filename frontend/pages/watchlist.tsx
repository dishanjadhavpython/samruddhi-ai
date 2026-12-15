import { Eye, Trash2 } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import InstrumentSearch from "../components/InstrumentSearch";
import Layout from "../components/Layout";
import { CalmToggle, DayChange, PriceStamp } from "../components/PriceStamp";
import { showToast } from "../components/Toast";
import { Badge, Card, EmptyState, PageHeader, Skeleton } from "../components/ui";
import { formatINR } from "../lib/currency";
import { companyHref, initialsOf, labelOf, SearchResult, sublabelOf } from "../lib/instruments";
import { useMarket } from "../lib/market-context";
import { usePortfolio } from "../lib/portfolio-context";
import { withQuote } from "../lib/pricing";
import { useWatchlist } from "../lib/watchlist-context";

export default function WatchlistPage() {
  const { items, limit, loading, error, has, watch, unwatch } = useWatchlist();
  const { metrics } = usePortfolio();
  const { snapshot } = useMarket();
  const [adding, setAdding] = useState(false);
  // Remounting the search box after a pick clears it, ready for the next one
  const [round, setRound] = useState(0);
  const rows = useMemo(() => items.map((i) => withQuote(i, snapshot?.quotes?.[i.symbol])), [items, snapshot]);
  const held = useMemo(() => new Set(metrics.holdings.map((h) => h.symbol)), [metrics.holdings]);

  const follow = async (item: SearchResult) => {
    if (item.owned) return showToast("error", "You value that one yourself, so there's nothing to watch.");
    if (has(item.symbol)) return showToast("success", `${labelOf(item)} is already on your watchlist.`);
    setAdding(true);
    try {
      await watch(item.ref);
      showToast("success", `${labelOf(item)} is on your watchlist.`);
      setRound((r) => r + 1);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't add it. Try again.");
    } finally {
      setAdding(false);
    }
  };

  const remove = async (symbol: string, label: string) => {
    try {
      await unwatch(symbol);
      showToast("success", `${label} removed from your watchlist.`);
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Couldn't remove it. Try again.");
    }
  };

  return (
    <Layout title="Watchlist">
      <PageHeader
        title="Watchlist"
        subtitle="Companies and funds you follow without holding them. They don't count in your portfolio or your reports."
        actions={rows.length > 0 && <CalmToggle />}
      />

      <div className="mt-7 grid gap-4 *:min-w-0 lg:grid-cols-12">
        <section className="sm-card overflow-hidden lg:col-span-8">
          {loading ? (
            <div className="space-y-2 p-5">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-14" />
              ))}
            </div>
          ) : error && !rows.length ? (
            <EmptyState title="Your watchlist didn't load" body={error} />
          ) : rows.length === 0 ? (
            <EmptyState icon={<Eye className="h-5 w-5" strokeWidth={2} />} title="Nothing here yet" body="Search for a company or fund to follow its price." />
          ) : (
            <ul className="divide-y divide-line">
              {rows.map((item) => {
                const label = labelOf(item);
                return (
                  <li key={item.symbol} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-3 sm:flex-nowrap sm:px-5">
                    <Link href={companyHref(item.ref)} className="group flex min-w-0 flex-1 items-center gap-3">
                      <span className="hidden h-9 w-9 shrink-0 items-center justify-center rounded-[10px] bg-accent-soft text-[12px] font-bold text-accent-text sm:flex" aria-hidden="true">
                        {initialsOf(item)}
                      </span>
                      <span className="min-w-0">
                        <span className="flex items-center gap-2">
                          <span className="truncate text-[14px] font-semibold text-ink group-hover:underline">{label}</span>
                          {held.has(item.symbol) && <Badge className="!h-5 shrink-0">You hold it</Badge>}
                        </span>
                        <span className="block truncate text-[12.5px] text-muted">{sublabelOf(item)}</span>
                      </span>
                    </Link>
                    <span className="order-last w-full sm:order-none sm:w-auto sm:shrink-0 sm:text-right">
                      <span className="tabular block text-[14px] font-semibold text-ink">{item.current_price != null ? formatINR(item.current_price) : "—"}</span>
                      <DayChange instrument={item} className="block" />
                      <PriceStamp instrument={item} className="mt-0.5 sm:max-w-[240px] sm:justify-end" />
                    </span>
                    <button onClick={() => remove(item.symbol, label)} className="sm-icon-btn h-8 w-8 shrink-0 hover:text-bad" aria-label={`Stop watching ${label}`}>
                      <Trash2 className="h-4 w-4" strokeWidth={2} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <Card title="Follow something" subtitle={`${items.length} of ${limit}`} className="self-start lg:col-span-4">
          {items.length >= limit ? (
            <p className="text-[13px] text-muted">Your list is full. Remove one to follow another.</p>
          ) : (
            <InstrumentSearch key={round} id="watch-search" onPick={follow} disabled={adding} />
          )}
        </Card>
      </div>
    </Layout>
  );
}
