/**
 * The NSE session and the delayed prices from GET /api/market/snapshot
 * (DynamoDB, written by backend/pricer), plus the date helpers they share.
 */

export interface Session {
  state: "open" | "closed";
  reason: "weekend" | "holiday" | "before_open" | "after_close" | null;
  closes_at: string | null;
  next_open: string | null;
}

const IST = "Asia/Kolkata";

/** "25 Sept 2026" for an ISO date (dates are exchange dates, so no time zone shift) */
export function formatMarketDate(iso: string | null | undefined, withWeekday = false): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-IN", {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
    year: "numeric",
    ...(withWeekday ? { weekday: "short" } : {}),
  });
}

/** "NSE open until 3:30 pm" / "NSE closed, opens Mon 9:15 am" */
export function describeSession(session: Session | null | undefined, now: Date = new Date()): string {
  if (!session) return "";
  if (session.state === "open" && session.closes_at) {
    return `NSE open until ${new Date(session.closes_at).toLocaleTimeString("en-IN", { timeZone: IST, hour: "numeric", minute: "2-digit" })}`;
  }
  if (!session.next_open) return "NSE closed";
  const next = new Date(session.next_open);
  const sameDay = next.toLocaleDateString("en-CA", { timeZone: IST }) === now.toLocaleDateString("en-CA", { timeZone: IST });
  const when = next.toLocaleString("en-IN", {
    timeZone: IST,
    ...(sameDay ? {} : { weekday: "short" }),
    hour: "numeric",
    minute: "2-digit",
  });
  const why = session.reason === "holiday" ? " for a holiday" : "";
  return `NSE closed${why}, opens ${sameDay ? "today at " : ""}${when}`;
}

/** One delayed price (backend/database/src/market_live.py). change_pct is a fraction. */
export interface LiveQuote {
  symbol: string;
  name?: string;
  price: number;
  prev_close?: number;
  change?: number;
  change_pct?: number;
  day_open?: number;
  day_high?: number;
  day_low?: number;
  /** End of the 5-minute bar the price comes from (IST, ISO) */
  as_of: string;
  source: string;
  delay_minutes: number;
  updated_at: string;
}

export interface MarketSnapshot {
  available: boolean;
  session: Session;
  /** Whether delayed prices can still change today (until 15:50 IST), else when they next will */
  updates: { active: boolean; until: string | null; next: string | null };
  source: string | null;
  source_label: string | null;
  delay_minutes: number;
  updated_at: string | null;
  quotes: Record<string, LiveQuote>;
  disclaimer: string;
}

/** The snapshot takes at most this many symbols (backend/database/src/market_live.py MAX_SYMBOLS) */
export const SNAPSHOT_MAX_SYMBOLS = 99;
export const SNAPSHOT_POLL_MS = 60_000;

/**
 * Milliseconds until the snapshot should be fetched again, or null to stop.
 * Every minute while delayed prices can still change; after that, one wake-up
 * when the next session's first delayed price is due. Nothing polls overnight.
 */
export function nextSnapshotPoll(snapshot: MarketSnapshot | null, now: number = Date.now()): number | null {
  if (!snapshot) return null;
  const { active, until, next } = snapshot.updates;
  if (active && until) return Math.max(1_000, Math.min(SNAPSHOT_POLL_MS, Date.parse(until) - now));
  if (next) return Math.min(Math.max(1_000, Date.parse(next) - now), 2_147_000_000); // setTimeout's limit
  return null;
}

/** "2:35 pm" in IST */
export function istClock(iso: string): string {
  return new Date(iso)
    .toLocaleTimeString("en-IN", { timeZone: IST, hour: "numeric", minute: "2-digit" })
    .replace(/\s?(am|pm)$/i, (m) => ` ${m.trim().toLowerCase()}`);
}

/** True when a delayed price is the session's close rather than a mid-session price */
export function isClosingPrice(iso: string): boolean {
  return istClock(iso) === "3:30 pm";
}
