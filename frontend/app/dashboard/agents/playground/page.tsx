"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { companionsApi, type CompanionAppTool, type CompanionModel, type PlaygroundDefaults, type PlaygroundSources, type TestPerson } from "@/lib/api";
import { CharacterSelect, useCharacters } from "@/components/agents/CharacterSelect";
import { PlaygroundAdvanced } from "@/components/agents/PlaygroundAdvanced";
import { PlaygroundChat } from "@/components/agents/PlaygroundChat";
import { PlaygroundModes, PlaygroundSetupsView, useSetups } from "@/components/agents/PlaygroundModelTest";
import { AddMemoriesMode, SearchMemoriesMode } from "@/components/agents/PlaygroundMemoryModes";
import { FALLBACK_DEFAULTS } from "@/components/agents/playground";
import { CARD, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { useSettingsScreen } from "@/lib/settingsScreen";

/**
 * Chat with a character exactly as website visitors will get it, with a small closed "Advanced"
 * section under it. In Advanced, "Files only" makes the next test message answer from files alone.
 * A character on the new memory also has "Try other models": test other setups, then review before anything goes live.
 */
const TECH_KEY = "pg-tech-lines";

function readTech(): boolean {
  try {
    return window.localStorage.getItem(TECH_KEY) === "1";
  } catch {
    return false;   // blocked storage: off
  }
}

export default function PlaygroundPage() {
  const settingsScreen = useSettingsScreen();
  const { characters, selected, select, replace, error } = useCharacters();
  const { store, snap } = useSetups(selected?.id ?? null);
  const status = snap?.status ?? "loading";
  const [live, setLive] = useState<PlaygroundDefaults>(FALLBACK_DEFAULTS);
  const [models, setModels] = useState<CompanionModel[]>([]);
  const [sources, setSources] = useState<PlaygroundSources>("all");
  const [tools, setTools] = useState<CompanionAppTool[]>([]);
  const [person, setPerson] = useState<TestPerson | undefined>(undefined);   // who the chat is testing as
  const [techLines, setTechLines] = useState(false);   // off until the browser says otherwise (no server/client mismatch)
  useEffect(() => setTechLines(readTech()), []);

  const changeTechLines = (on: boolean) => {
    setTechLines(on);
    try {
      window.localStorage.setItem(TECH_KEY, on ? "1" : "0");
    } catch {
      /* blocked: it just won't be remembered */
    }
  };

  useEffect(() => {
    companionsApi
      .models()
      .then((r) => {
        setModels(r.models);
        if (r.playground_defaults) setLive(r.playground_defaults);
      })
      .catch(() => setModels([]));   // the model chip just hides; the fallback numbers stay
  }, []);

  return (
    <div className="w-full space-y-4 p-4 sm:p-6 max-md:p-0">
      {error ? (
        <ErrorNote message={error} />
      ) : characters === null ? (
        <LoadingRows />
      ) : characters.length === 0 || !selected ? (
        <div className={`${CARD} text-sm text-ink-secondary`}>
          Make a character first on <Link href="/dashboard/agents/characters" className="text-primary underline">Characters</Link>.
        </div>
      ) : (
        <section className={`${CARD} p-[18px] max-md:p-3`} aria-label="Playground">
          {status === "ready" && (   // new memory confirmed: card characters never see this, not even while loading
            <div className="mb-4 flex flex-wrap items-start justify-between gap-2">
              <div><h1 className="text-lg font-semibold text-ink">Memory Lab</h1><p className="text-sm text-ink-secondary">Try a conversation with {selected.name} and inspect what gets remembered.</p></div>
              <span className="rounded-full bg-surface-mid px-3 py-1 text-xs text-ink-secondary">Playground tests</span>
            </div>
          )}
          <PlaygroundModes
            status={status}
            chat={
              <>
                <PlaygroundChat
                  character={selected}
                  characters={characters}
                  onSelectCharacter={select}
                  hideModel={status !== "not_applicable"}
                  onCharacterSaved={status === "not_applicable" || (!settingsScreen && status === "ready") ? replace : undefined}
                  sources={sources}
                  live={live}
                  models={models}
                  tools={tools}
                  techLines={techLines}
                  onPerson={setPerson}
                />
                <PlaygroundAdvanced
                  character={selected}
                  live={live}
                  sources={sources}
                  onSources={setSources}
                  techLines={techLines}
                  onTechLines={changeTechLines}
                  tools={tools}
                  onTools={setTools}
                  person={person}
                />
              </>
            }
            other={
              <div className="space-y-3">
                <CharacterSelect characters={characters} value={selected.id} onChange={select} inline />
                {store && snap && (
                  <PlaygroundSetupsView key={selected.id} store={store} snap={snap} language={selected.language} />
                )}
              </div>
            }
            add={
              store && snap ? (
                <div className="space-y-3">
                  <CharacterSelect characters={characters} value={selected.id} onChange={select} inline />
                  <AddMemoriesMode store={store} snap={snap} />
                </div>
              ) : null
            }
            search={
              store && snap ? (
                <div className="space-y-3">
                  <CharacterSelect characters={characters} value={selected.id} onChange={select} inline />
                  <SearchMemoriesMode store={store} snap={snap} />
                </div>
              ) : null
            }
          />
        </section>
      )}
    </div>
  );
}
