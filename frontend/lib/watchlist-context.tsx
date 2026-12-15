import { useAuth } from "@clerk/nextjs";
import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useApi } from "./http";
import type { InstrumentSummary } from "./instruments";

export type WatchedItem = InstrumentSummary & { watched_since: string };

interface WatchlistContextValue {
  items: WatchedItem[];
  /** How many a list can hold */
  limit: number;
  loading: boolean;
  error: string | null;
  has: (symbol: string) => boolean;
  /** Follow a search result; throws the server's message when it refuses */
  watch: (ref: string) => Promise<void>;
  unwatch: (symbol: string) => Promise<void>;
  reload: () => Promise<void>;
}

const Ctx = createContext<WatchlistContextValue | null>(null);

// A just-added instrument gets its first price a few seconds later
const FIRST_PRICE_CHECKS_MS = [4_000, 10_000, 20_000];

/** One shared copy of the companies and funds the user follows without holding them. */
export function WatchlistProvider({ children }: { children: ReactNode }) {
  const { isSignedIn } = useAuth();
  const api = useApi();
  const [items, setItems] = useState<WatchedItem[]>([]);
  const [limit, setLimit] = useState(50);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const data = await api<{ items: WatchedItem[]; limit: number }>("/api/watchlist");
      setItems(data.items);
      setLimit(data.limit);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't load your watchlist.");
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    if (isSignedIn) reload();
  }, [isSignedIn, reload]);

  const unpriced = items.filter((i) => i.current_price == null).map((i) => i.symbol).join(",");
  useEffect(() => {
    if (!unpriced) return;
    const timers = FIRST_PRICE_CHECKS_MS.map((ms) => window.setTimeout(reload, ms));
    return () => timers.forEach((t) => window.clearTimeout(t));
  }, [unpriced, reload]);

  const watch = useCallback(
    async (ref: string) => {
      await api("/api/watchlist", { method: "POST", body: JSON.stringify({ ref }) });
      await reload();
    },
    [api, reload],
  );

  const unwatch = useCallback(
    async (symbol: string) => {
      await api(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" });
      setItems((list) => list.filter((i) => i.symbol !== symbol));
    },
    [api],
  );

  const value = useMemo(
    () => ({ items, limit, loading, error, has: (symbol: string) => items.some((i) => i.symbol === symbol), watch, unwatch, reload }),
    [items, limit, loading, error, watch, unwatch, reload],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useWatchlist(): WatchlistContextValue {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useWatchlist must be used inside WatchlistProvider");
  return ctx;
}
