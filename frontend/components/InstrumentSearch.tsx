import { Loader2, Plus, Search } from "lucide-react";
import { KeyboardEvent, ReactNode, useEffect, useRef, useState } from "react";
import { labelize } from "../lib/format";
import { initialsOf, isFund, isOwn, labelOf, SearchResult, useInstrumentSearch } from "../lib/instruments";

/** "RELIANCE, NSE and BSE" / "Mutual fund, Flexi Cap Fund" / "Private company, yours" */
export function resultDetail(item: SearchResult): string {
  if (item.owned || isOwn(item.symbol)) return `${item.category || "Your own asset"}, added by you`;
  if (isFund(item.symbol)) return ["Mutual fund", item.category].filter(Boolean).join(", ");
  const where = [item.exchange, ...(item.also_on ?? [])].join(" and ");
  const kind = item.instrument_type === "stock" ? item.category : labelize(item.instrument_type);
  return [item.symbol.replace(/\.[A-Z]+$/, ""), where, kind].filter(Boolean).join(", ");
}

/** One company, fund or own asset as a row: badge, name, then ticker, exchange and industry */
export function ResultRow({ item, trailing }: { item: SearchResult; trailing?: ReactNode }) {
  return (
    <>
      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[10px] bg-accent-soft text-[12px] font-bold text-accent-text" aria-hidden="true">
        {initialsOf(item)}
      </span>
      <span className="min-w-0 flex-1">
        <span className="line-clamp-2 text-[13.5px] font-semibold leading-5 text-ink">{item.name}</span>
        <span className="block truncate text-[12px] text-muted">{resultDetail(item)}</span>
      </span>
      {trailing ?? (item.currency !== "INR" && <span className="sm-chip shrink-0">{item.currency}</span>)}
    </>
  );
}

interface InstrumentSearchProps {
  id: string;
  onPick: (item: SearchResult) => void;
  /** Shown before anything is typed, for example what this account already holds */
  suggestions?: SearchResult[];
  suggestionsTitle?: string;
  /** Offers "add it yourself" with what was typed, for things no exchange lists */
  onAddOwn?: (name: string) => void;
  initialQuery?: string;
  placeholder?: string;
  autoFocus?: boolean;
  disabled?: boolean;
  /** Height of the results list */
  listClassName?: string;
}

/**
 * Finds any listed company, mutual fund or own asset. Used everywhere the app
 * asks "which one?", so people are never limited to a fixed list.
 */
export default function InstrumentSearch({
  id,
  onPick,
  suggestions = [],
  suggestionsTitle,
  onAddOwn,
  initialQuery = "",
  placeholder = "Company, fund, symbol or ISIN",
  autoFocus,
  disabled,
  listClassName = "max-h-[280px]",
}: InstrumentSearchProps) {
  const [text, setText] = useState(initialQuery);
  const [cursor, setCursor] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);
  const { query, active, results, searched, message, loading, error } = useInstrumentSearch(text, !disabled);
  const items = active ? results : suggestions;
  const listId = `${id}-options`;
  const showList = items.length > 0 || active;

  useEffect(() => setCursor(0), [query, results]);
  useEffect(() => {
    listRef.current?.querySelector(`[data-index="${cursor}"]`)?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setCursor((c) => Math.min(items.length - 1, c + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setCursor((c) => Math.max(0, c - 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (items[cursor]) onPick(items[cursor]);
    }
  };

  return (
    <div>
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" strokeWidth={2} />
        <input
          id={id}
          className="sm-field px-9"
          placeholder={placeholder}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={showList}
          aria-controls={listId}
          aria-activedescendant={items[cursor] ? `${id}-option-${cursor}` : undefined}
          autoComplete="off"
          autoCorrect="off"
          spellCheck={false}
          autoFocus={autoFocus}
          disabled={disabled}
          maxLength={60}
        />
        {loading && <Loader2 className="absolute right-3 top-1/2 -mt-2 h-4 w-4 animate-spin text-muted" strokeWidth={2} aria-label="Searching" />}
      </div>

      {showList && (
        <div className="mt-2 overflow-hidden rounded-xl border border-line">
          {!active && suggestionsTitle && <p className="border-b border-line bg-sunken px-3 py-1.5 text-[12px] font-medium text-muted">{suggestionsTitle}</p>}
          <ul ref={listRef} id={listId} role="listbox" aria-label="Matches" className={`sm-scroll-thin overflow-y-auto ${listClassName}`}>
            {items.map((item, i) => (
              <li key={item.ref} id={`${id}-option-${i}`} data-index={i} role="option" aria-selected={i === cursor}>
                <button
                  type="button"
                  tabIndex={-1}
                  onMouseMove={() => setCursor(i)}
                  onClick={() => onPick(item)}
                  className={`flex w-full items-center gap-3 px-3 py-2.5 text-left ${i === cursor ? "bg-sunken" : ""}`}
                >
                  <ResultRow item={item} />
                </button>
              </li>
            ))}
            {active && items.length === 0 && (
              <li className="px-3 py-3 text-[12.5px] leading-5 text-muted" role="status">
                {error ? (
                  <span className="text-bad">{error}</span>
                ) : searched && !loading ? (
                  <>
                    Nothing found for <span className="font-semibold text-ink">{query}</span>. Companies are listed under their current name, so if it was
                    renamed try the new one, the stock symbol or the ISIN.
                  </>
                ) : (
                  "Searching NSE, BSE, US and global exchanges and every mutual fund…"
                )}
              </li>
            )}
          </ul>
          {active && message && <p className="border-t border-line bg-warn-soft px-3 py-2 text-[12.5px] text-warn">{message}</p>}
          {active && onAddOwn && (searched || error) && (
            <button
              type="button"
              onClick={() => onAddOwn(query)}
              className="flex w-full items-center gap-2 border-t border-line px-3 py-2.5 text-left text-[12.5px] font-medium text-ink-2 hover:bg-sunken hover:text-ink"
            >
              <Plus className="h-4 w-4 shrink-0 text-muted" strokeWidth={2} />
              <span className="min-w-0 truncate">Not listed anywhere? Add “{query}” yourself</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** The picked thing, with a way to change it */
export function PickedInstrument({ item, children, onClear }: { item: SearchResult; children?: ReactNode; onClear?: () => void }) {
  return (
    <div className="rounded-xl border border-line bg-sunken px-3.5 py-3">
      <div className="flex items-center gap-3">
        <ResultRow
          item={item}
          trailing={
            onClear ? (
              <button type="button" onClick={onClear} className="shrink-0 text-[12.5px] font-medium text-muted underline underline-offset-2 hover:text-ink" aria-label={`Change ${labelOf(item)}`}>
                Change
              </button>
            ) : null
          }
        />
      </div>
      {children}
    </div>
  );
}
