/**
 * Companies, funds and people's own assets as backend/api/main.py describes
 * them, what to call each one on screen, and the hooks that search for and add
 * them. Rupees everywhere; a foreign listing also carries its own currency.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { labelize } from "./format";
import { useApi } from "./http";
import type { PriceFields } from "./pricing";

/** One hit from GET /api/search. `ref` is the only part the server trusts back. */
export interface SearchResult {
  ref: string;
  symbol: string;
  name: string;
  instrument_type: string;
  exchange: string;
  region?: string;
  currency: string;
  category: string | null;
  sector?: string | null;
  also_on?: string[];
  /** True for something this user added themselves */
  owned?: boolean;
}

interface SearchResponse {
  query: string;
  results: SearchResult[];
  /** True when one source didn't answer, so the list may be short; `message` says which */
  partial: boolean;
  message: string | null;
}

/** What GET /api/instruments returns for anything in the catalogue */
export interface InstrumentSummary extends PriceFields {
  ref: string;
  symbol: string;
  name: string;
  instrument_type: string;
  category: string | null;
  exchange: string | null;
  currency: string;
  own: boolean;
  /** seed | market | amfi | ai | owner | pending: who decided the allocations below */
  classified_by: string | null;
  allocation_asset_class: Record<string, number> | null;
  allocation_regions: Record<string, number> | null;
  allocation_sectors: Record<string, number> | null;
}

/** Kinds of own asset (backend/database/src/catalogue.py OWN_KINDS). `units` ones can be counted. */
export const OWN_KINDS: { value: string; label: string; units: boolean; example: string }[] = [
  { value: "private_company", label: "Private company", units: true, example: "Sunrise Foods Pvt Ltd" },
  { value: "unlisted_shares", label: "Unlisted shares", units: true, example: "Unlisted shares of a company" },
  { value: "fixed_deposit", label: "Fixed deposit", units: false, example: "Bank FD, matures 2028" },
  { value: "bond", label: "Bond", units: true, example: "Tax-free bond 2031" },
  { value: "gold", label: "Gold or silver", units: true, example: "Gold jewellery" },
  { value: "property", label: "Property", units: false, example: "Flat in Pune" },
  { value: "other", label: "Something else", units: false, example: "Loan to a friend" },
];

// ---------------------------------------------------------------------------
// What to call it
// ---------------------------------------------------------------------------

interface Named {
  symbol: string;
  name?: string | null;
}

export const isFund = (symbol: string) => /^MF\d+$/.test(symbol);
export const isOwn = (symbol: string) => symbol.startsWith("OWN-");

/**
 * The main label: the ticker when it's something people recognise (RELIANCE,
 * AAPL), otherwise the name. Fund codes and own-asset ids are never shown.
 */
export function labelOf({ symbol, name }: Named): string {
  if (isFund(symbol) || isOwn(symbol)) return name || "Unnamed";
  const ticker = symbol.replace(/\.[A-Z]+$/, "");
  return /[A-Z]/.test(ticker) ? ticker : name || symbol;
}

/** A label short enough for a chart: "Parag Parikh Flexi Cap Fund", without the plan and option */
export function shortLabelOf(item: Named): string {
  const label = labelOf(item);
  return isFund(item.symbol) ? label.split(/\s+-\s*|\s*-\s+|\s*\(/)[0].trim() || label : label;
}

const EXCHANGE_BY_SUFFIX: Record<string, string> = {
  BO: "BSE", US: "US", L: "London", DE: "Xetra", PA: "Paris", AS: "Amsterdam", MI: "Milan", MC: "Madrid",
  SW: "Swiss", T: "Tokyo", HK: "Hong Kong", SI: "Singapore", TO: "Toronto", AX: "Australia",
};

/** Where a non-NSE listing trades ("US", "BSE"); null for NSE, funds and own assets */
export function listingOf(symbol: string): string | null {
  const suffix = symbol.match(/\.([A-Z]+)$/)?.[1];
  return suffix ? EXCHANGE_BY_SUFFIX[suffix] ?? null : null;
}

/** The second line under labelOf: the name, or what kind of thing it is when the label already is the name */
export function sublabelOf(item: Named & { instrument_type?: string; category?: string | null }): string {
  if (isOwn(item.symbol)) return `${item.category || "Your own asset"}, added by you`;
  if (isFund(item.symbol)) return item.category || "Mutual fund";
  const listing = listingOf(item.symbol);
  const name = labelOf(item) === item.name ? item.category || labelize(item.instrument_type || "stock") : item.name || "";
  return listing ? `${name}${name ? ", " : ""}${listing}` : name;
}

/** Two letters for the square badge beside a holding */
export const initialsOf = (item: Named) => labelOf(item).replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "··";

/** The company page for anything with a ref */
export const companyHref = (ref: string) => `/company?ref=${encodeURIComponent(ref)}`;

// ---------------------------------------------------------------------------
// Searching and adding
// ---------------------------------------------------------------------------

export const SEARCH_MIN_LENGTH = 2;

/** Debounced GET /api/search. Results always belong to the `query` returned beside them. */
export function useInstrumentSearch(text: string, enabled = true) {
  const api = useApi();
  const [found, setFound] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const query = text.trim().replace(/\s+/g, " ");
  const active = enabled && query.length >= SEARCH_MIN_LENGTH;

  useEffect(() => {
    if (!active) {
      setFound(null);
      setLoading(false);
      setError(null);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    const timer = window.setTimeout(() => {
      api<SearchResponse>(`/api/search?q=${encodeURIComponent(query)}`, { signal: controller.signal })
        .then((response) => {
          setFound(response);
          setError(null);
          setLoading(false);
        })
        .catch((err) => {
          if (controller.signal.aborted) return;
          setFound(null);
          setError(err instanceof Error ? err.message : "Search didn't work. Try again.");
          setLoading(false);
        });
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [api, query, active]);

  return { query, active, results: found?.results ?? [], searched: found !== null, message: found?.message ?? null, loading, error };
}

const PRICE_POLL_MS = 1_500;
const PRICE_WAIT_MS = 30_000;

/**
 * Adds a search result to the catalogue and follows its first price, which
 * arrives a few seconds later.
 */
export function useAddInstrument() {
  const api = useApi();
  const [item, setItem] = useState<InstrumentSummary | null>(null);
  const [adding, setAdding] = useState(false);
  const [pricing, setPricing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useRef(0);

  const reset = useCallback(() => {
    run.current += 1;
    setItem(null);
    setAdding(false);
    setPricing(false);
    setError(null);
  }, []);

  const add = useCallback(
    async (ref: string): Promise<InstrumentSummary | null> => {
      const mine = ++run.current;
      setItem(null);
      setError(null);
      setAdding(true);
      setPricing(false);
      try {
        const added = await api<InstrumentSummary & { pricing: boolean }>("/api/instruments", { method: "POST", body: JSON.stringify({ ref }) });
        if (run.current !== mine) return null;
        setItem(added);
        setPricing(added.pricing);
        return added;
      } catch (err) {
        if (run.current === mine) setError(err instanceof Error ? err.message : "Couldn't add it. Try again.");
        return null;
      } finally {
        if (run.current === mine) setAdding(false);
      }
    },
    [api],
  );

  const symbol = item?.symbol;
  useEffect(() => {
    if (!symbol || !pricing) return;
    const mine = run.current;
    const deadline = Date.now() + PRICE_WAIT_MS;
    let timer = 0;
    const check = async () => {
      const latest = await api<InstrumentSummary>(`/api/instruments/${encodeURIComponent(symbol)}`).catch(() => null);
      if (run.current !== mine) return;
      if (latest?.current_price != null && latest.price_status === "ok") {
        setItem(latest);
        setPricing(false);
      } else if (Date.now() > deadline) {
        setPricing(false);
      } else {
        timer = window.setTimeout(check, PRICE_POLL_MS);
      }
    };
    timer = window.setTimeout(check, PRICE_POLL_MS);
    return () => window.clearTimeout(timer);
  }, [api, symbol, pricing]);

  return { item, adding, pricing, error, add, reset };
}
