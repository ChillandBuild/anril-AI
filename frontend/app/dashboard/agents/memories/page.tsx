"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { companionsApi, type CompanionPerson } from "@/lib/api";
import { CharacterSelect, useCharacters } from "@/components/agents/CharacterSelect";
import { personLabel } from "@/components/agents/playground";
import { PersonMemory } from "@/components/agents/PersonMemory";
import { PAGE_SIZE } from "@/lib/pagination";
import { Pagination } from "@/components/ui/Pagination";
import { CARD, ErrorNote, INPUT, LoadingRows, formatDate } from "@/components/agents/ui";


export default function MemoriesPage() {
  const { characters, selected, select, error: listError } = useCharacters();
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [people, setPeople] = useState<CompanionPerson[] | null>(null);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<CompanionPerson | null>(null);

  // Debounce typing into the search box.
  useEffect(() => {
    const t = setTimeout(() => {
      setSearch(query.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [query]);

  const load = useCallback(() => {
    if (!selected) return;
    setError("");
    setPeople(null);
    companionsApi
      .people(selected.id, { q: search, limit: PAGE_SIZE, offset })
      .then((r) => {
        setPeople(r.people);
        setTotal(r.total);
      })
      .catch((e: Error) => setError(e.message || "Could not load people."));
  }, [selected, search, offset]);
  useEffect(load, [load]);
  useEffect(() => setOpen(null), [selected?.id]);

  if (listError) return <div className="w-full p-4 sm:p-6"><ErrorNote message={listError} /></div>;
  if (characters === null) return <div className="w-full p-4 sm:p-6"><LoadingRows /></div>;
  if (!selected) {
    return (
      <div className="w-full p-4 sm:p-6">
        <div className={`${CARD} text-sm text-ink-secondary`}>
          Make a character first on <Link href="/dashboard/agents/characters" className="text-primary underline">Characters</Link>.
        </div>
      </div>
    );
  }

  return (
    <div className="w-full space-y-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">Memories</h2>
          <p className="text-xs text-ink-muted">Inspect and manage what {selected.name} remembers about each person.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <CharacterSelect characters={characters} value={selected.id} onChange={select} />
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,300px)_minmax(0,1fr)]">
        <section className={cn(CARD, "p-0")} aria-label="People">
          <div className="space-y-3 border-b border-border-subtle p-3.5">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-ink">People</h3>
              {people !== null && (
                <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-primary">
                  {total.toLocaleString("en-IN")}
                </span>
              )}
            </div>
            <label className="relative block">
              <span className="sr-only">Search people</span>
              <Search size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted" aria-hidden="true" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by name or user id" maxLength={100} className={cn(INPUT, "pl-8")} />
            </label>
          </div>
          {error ? (
            <div className="p-4"><ErrorNote message={error} onRetry={load} /></div>
          ) : people === null ? (
            <div className="p-4"><LoadingRows /></div>
          ) : people.length === 0 ? (
            <p className="p-5 text-sm text-ink-secondary">{search ? `No one matches "${search}".` : `No one has talked to ${selected.name} yet.`}</p>
          ) : (
            <>
              <ul className="divide-y divide-border-subtle">
                {people.map((p) => {
                  const label = personLabel(p);
                  const active = open?.external_user_id === p.external_user_id;
                  return (
                    <li key={p.external_user_id}>
                      <button
                        type="button"
                        onClick={() => setOpen(p)}
                        aria-current={active ? "true" : undefined}
                        className={cn("flex w-full items-start gap-2.5 px-3.5 py-3 text-left transition-colors hover:bg-surface-mid/60", active && "bg-primary/5")}
                      >
                        <span
                          className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-primary/10 text-xs font-semibold text-primary"
                          aria-hidden="true"
                        >
                          {label.charAt(0).toUpperCase() || "?"}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex items-baseline justify-between gap-2">
                            <span className="flex min-w-0 items-center gap-1.5">
                              <span className="truncate text-sm font-medium text-ink">{label}</span>
                              {p.is_test && <span className="shrink-0 rounded-full bg-surface-mid px-1.5 py-px text-[10px] text-ink-secondary">Playground</span>}
                            </span>
                            <span className="shrink-0 text-[11px] text-ink-muted">{formatDate(p.last_seen_at)}</span>
                          </span>
                          <span className="mt-0.5 block text-[11px] text-ink-muted">
                            {p.is_test ? "Test customer" : p.external_user_id} · {p.fact_count !== null ? `${p.fact_count} facts` : p.fact_count_unavailable ? "facts unavailable right now" : "private"} · {p.message_count} msgs
                          </span>
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
              <Pagination page={Math.floor(offset / PAGE_SIZE) + 1} total={total} onPageChange={(p) => setOffset((p - 1) * PAGE_SIZE)} noun="people" />
            </>
          )}
        </section>

        {open ? (
          <PersonMemory
            key={`${selected.id}:${open.external_user_id}`}
            characterId={selected.id}
            person={open}
            onForgotten={() => {
              setOpen(null);
              load();
            }}
          />
        ) : (
          <div className={cn(CARD, "flex items-center justify-center p-8 text-center text-sm text-ink-muted")}>
            Pick a person to see what {selected.name} remembers.
          </div>
        )}
      </div>
    </div>
  );
}
