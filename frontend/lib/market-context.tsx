import { useAuth } from "@clerk/nextjs";
import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "./http";
import { isFund, isOwn } from "./instruments";
import { MarketSnapshot, nextSnapshotPoll, SNAPSHOT_MAX_SYMBOLS } from "./market";
import { usePortfolio } from "./portfolio-context";
import { useWatchlist } from "./watchlist-context";

// Delayed intraday prices come from the snapshot (DynamoDB): every minute while
// they can still change, and not at all after the close, apart from one wake-up
// when the next session's first delayed price is due (plan section 11, Phase 5).

interface MarketContextValue {
  /** Delayed prices for the Indian listings the user holds or watches, and the NSE session */
  snapshot: MarketSnapshot | null;
}

const Ctx = createContext<MarketContextValue | null>(null);

/** Funds and foreign listings get one price a day and own assets none, so only Indian listings are polled */
const changesDuringSession = (symbol: string, currency: string | null | undefined) => !isFund(symbol) && !isOwn(symbol) && (currency ?? "INR") === "INR";

/** One shared copy of the delayed prices for every page. */
export function MarketProvider({ children }: { children: ReactNode }) {
  const { isSignedIn } = useAuth();
  const api = useApi();
  const { accounts, loading: portfolioLoading, setLiveQuotes } = usePortfolio();
  const { items: watched } = useWatchlist();
  const [snapshot, setSnapshot] = useState<MarketSnapshot | null>(null);
  const missedWhileHidden = useRef(false);

  const symbols = useMemo(() => {
    const held = accounts.flatMap((a) => a.positions.filter((p) => changesDuringSession(p.symbol, p.instrument?.currency)).map((p) => p.symbol));
    const followed = watched.filter((w) => changesDuringSession(w.symbol, w.currency)).map((w) => w.symbol);
    return [...new Set([...held.sort(), ...followed.sort()])].slice(0, SNAPSHOT_MAX_SYMBOLS).join(",");
  }, [accounts, watched]);

  const loadSnapshot = useCallback(async () => {
    try {
      const data = await api<MarketSnapshot>(`/api/market/snapshot${symbols ? `?symbols=${encodeURIComponent(symbols)}` : ""}`);
      setSnapshot(data);
      setLiveQuotes(data.quotes ?? {});
    } catch {
      // Keep the stored prices; schedule the next attempt from the last snapshot's timing
      setSnapshot((previous) => (previous ? { ...previous } : previous));
    }
  }, [api, symbols, setLiveQuotes]);

  useEffect(() => {
    if (!isSignedIn || portfolioLoading) return;
    loadSnapshot();
  }, [isSignedIn, portfolioLoading, loadSnapshot]);

  // Each snapshot says when the next one is worth asking for
  useEffect(() => {
    if (!isSignedIn || !snapshot) return;
    const wait = nextSnapshotPoll(snapshot);
    if (wait === null) return;
    const timer = window.setTimeout(() => {
      if (document.visibilityState === "visible") loadSnapshot();
      else missedWhileHidden.current = true;
    }, wait);
    return () => window.clearTimeout(timer);
  }, [isSignedIn, snapshot, loadSnapshot]);

  useEffect(() => {
    if (!isSignedIn) return;
    const onVisible = () => {
      if (document.visibilityState !== "visible" || !missedWhileHidden.current) return;
      missedWhileHidden.current = false;
      loadSnapshot();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [isSignedIn, loadSnapshot]);

  const value = useMemo(() => ({ snapshot }), [snapshot]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useMarket(): MarketContextValue {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useMarket must be used inside MarketProvider");
  return ctx;
}
