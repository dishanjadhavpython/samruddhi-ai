import { Building2, Globe2, Landmark, Lock, Plus } from "lucide-react";
import { useRouter } from "next/router";
import { useMemo, useState } from "react";
import AddHoldingModal from "../components/AddHolding";
import InstrumentSearch from "../components/InstrumentSearch";
import Layout from "../components/Layout";
import { Button, Card, PageHeader } from "../components/ui";
import { companyHref, isFund, isOwn, listingOf, SearchResult } from "../lib/instruments";
import { usePortfolio } from "../lib/portfolio-context";

const COVERED = [
  { icon: Building2, title: "NSE and BSE", body: "Every listed company and ETF, including ones that trade only on BSE." },
  { icon: Landmark, title: "Mutual funds", body: "Every scheme AMFI publishes a NAV for, direct and regular, growth and dividend." },
  { icon: Globe2, title: "US and global", body: "New York, NASDAQ, London, Europe, Tokyo, Hong Kong, Singapore, Toronto and Sydney. Values are shown in rupees." },
  { icon: Lock, title: "Your own", body: "Private companies, unlisted shares, deposits, bonds, gold and property. You set the value and only you see them." },
];

export default function SearchPage() {
  const router = useRouter();
  const { metrics } = usePortfolio();
  const [ownOpen, setOwnOpen] = useState(false);
  const start = typeof router.query.q === "string" ? router.query.q : "";

  const held = useMemo<SearchResult[]>(
    () =>
      metrics.holdings
        .filter((h) => h.instrument)
        .slice(0, 8)
        .map((h) => ({
          ref: h.instrument!.ref,
          symbol: h.symbol,
          name: h.name,
          instrument_type: h.type,
          exchange: listingOf(h.symbol) ?? (isFund(h.symbol) ? "AMFI" : "NSE"),
          currency: h.instrument!.currency,
          category: h.instrument!.category,
          owned: isOwn(h.symbol),
        })),
    [metrics.holdings],
  );

  return (
    <Layout title="Search">
      <PageHeader title="Search" subtitle="Find any company or fund, see the facts about it, then add it to an account or watch it." />

      <div className="mt-7 grid gap-4 *:min-w-0 lg:grid-cols-12">
        <div className="sm-card self-start p-5 lg:col-span-8">
          <InstrumentSearch
            key={start}
            id="page-search"
            autoFocus
            initialQuery={start}
            suggestions={held}
            suggestionsTitle="What you hold"
            onPick={(item) => router.push(companyHref(item.ref))}
            placeholder="Company, fund, symbol or ISIN"
            listClassName="max-h-[56vh]"
          />
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl bg-sunken px-4 py-3">
            <p className="text-[13px] text-ink-2">Holding something that isn&apos;t listed anywhere?</p>
            <Button size="sm" variant="secondary" onClick={() => setOwnOpen(true)} icon={<Plus className="h-3.5 w-3.5" strokeWidth={2.4} />}>
              Add your own asset
            </Button>
          </div>
        </div>

        <Card title="What you can find" className="lg:col-span-4">
          <ul className="space-y-4">
            {COVERED.map((c) => (
              <li key={c.title} className="flex gap-3">
                <c.icon className="mt-0.5 h-[18px] w-[18px] shrink-0 text-accent-text" strokeWidth={2} />
                <div>
                  <p className="text-[13.5px] font-semibold text-ink">{c.title}</p>
                  <p className="mt-0.5 text-[12.5px] leading-5 text-muted">{c.body}</p>
                </div>
              </li>
            ))}
          </ul>
          <p className="mt-4 border-t border-line pt-4 text-[12.5px] leading-5 text-muted">
            Futures, options and cryptocurrency aren&apos;t covered. Companies are listed under their current name.
          </p>
        </Card>
      </div>

      <AddHoldingModal open={ownOpen} onClose={() => setOwnOpen(false)} startOwn />
    </Layout>
  );
}
