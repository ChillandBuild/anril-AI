"use client";
import type { ReactNode } from "react";
import {
  AI_DOWN_OPTIONS,
  GOAL_MAX,
  HANDOVER_OPTIONS,
  MINUTES_DEFAULT,
  MINUTES_MAX,
  MINUTES_MIN,
  RULE_MAX,
  aiProblem,
  estimateAiMinutes,
  needsRecording,
  parseMinutes,
  type AiChoices,
  type AiContext,
  type AiDown,
  type Handover,
  type StartMode,
  type VoiceAiConfig,
} from "@/lib/voiceCampaignsAi";
import { AI_INPUT, CountedField, RadioList, type RadioOption } from "./BulkCallsAiParts";

/** Shown whenever the AI is picked and the client has not saved a Gemini key. */
export function GeminiWarning({ show }: { show: boolean }) {
  if (!show) return null;
  return (
    <p role="alert" className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-sm text-amber-800">
      The AI agent talks using your own Gemini key, and none is saved yet. Ask the Anril team to add it for you.
    </p>
  );
}

/** The goal, the "interested" rule, handover, length and (when the AI starts the call) what to do if the AI is down. */
export function AiCampaignFields(p: {
  choices: AiChoices;
  onChange: (c: AiChoices) => void;
  /** False on the confirm step, where the AI only takes a press of 1: "if the AI is down" does not apply there. */
  includeDown: boolean;
  secondAgent: boolean;
  telecallersWithMobile: number;
  disabled?: boolean;
}) {
  const c = p.choices;
  const set = (patch: Partial<AiChoices>) => p.onChange({ ...c, ...patch });
  const down: RadioOption<AiDown>[] = AI_DOWN_OPTIONS
    .filter((o) => o.value !== "second_agent" || p.secondAgent)
    .map((o) => (o.value === "telecaller" && p.telecallersWithMobile === 0
      ? { ...o, off: true, help: "Add a mobile number for a telecaller in Team to use this." }
      : o));
  const handover: RadioOption<Handover>[] = HANDOVER_OPTIONS;
  return (
    <div className="mt-4 space-y-1">
      <CountedField
        id="bulk-ai-goal"
        label="What should the AI agent do on this call?"
        help='One line. Example: "Tell them about the Pongal offer: 20% off reports till 15 Jan."'
        value={c.goal}
        onChange={(v) => set({ goal: v })}
        max={GOAL_MAX}
        rows={2}
        disabled={p.disabled}
      />
      <CountedField
        id="bulk-ai-rule"
        label="Who counts as interested?"
        help='Example: "Wants the offer, or asks for a call back."'
        value={c.interestedRule}
        onChange={(v) => set({ interestedRule: v })}
        max={RULE_MAX}
        rows={2}
        disabled={p.disabled}
      />
      <RadioList
        name="bulk-ai-handover"
        legend="When someone is interested and a telecaller joins"
        value={c.handover}
        onChange={(v) => set({ handover: v })}
        options={handover}
        disabled={p.disabled}
        columns
      />
      {p.includeDown && (
        <RadioList
          name="bulk-ai-down"
          legend="If the AI agent is down"
          value={c.onAiDown}
          onChange={(v) => set({ onAiDown: v })}
          options={down}
          disabled={p.disabled}
          columns
        />
      )}
      <div className="pt-4">
        <label htmlFor="bulk-ai-minutes" className="block font-label text-sm font-semibold text-on-surface">Longest call (minutes)</label>
        <p className="font-body text-xs text-gray-500">The AI wraps up politely when this time is reached. {MINUTES_MIN} to {MINUTES_MAX} minutes.</p>
        <input
          id="bulk-ai-minutes"
          inputMode="numeric"
          value={c.minutes}
          onChange={(e) => set({ minutes: e.target.value.replace(/\D/g, "").slice(0, 2) })}
          disabled={p.disabled}
          className={`${AI_INPUT} max-w-[8rem]`}
        />
      </div>
    </div>
  );
}

/** Everything step 2 needs when the AI is switched on for the account. */
export type StartStepAi = {
  title: string;
  /** The "How does the call start?" choice and, for the AI, its fields. Shown above the recording list. */
  before: ReactNode;
  /** True when the AI starts the call and no recording is needed. */
  hideRecording: boolean;
  /** A line above the recording list, which says what the recording is for. */
  recordingLabel: string;
  /** What is missing on this step, or null. Shown when Next is pressed. */
  problem: string | null;
};

export function buildStartStep(a: {
  ai: VoiceAiConfig;
  choices: AiChoices;
  onChoices: (c: AiChoices) => void;
  /** Called when the mode changes, so the caller can drop settings that no longer fit. */
  onMode: (m: StartMode) => void;
  ctx: AiContext;
  onInterested: string;
}): StartStepAi {
  const { choices: c } = a;
  const modes: RadioOption<StartMode>[] = [
    { value: "recording", label: "Recording", help: "People hear your recording and press 1 if interested." },
    { value: "ai", label: "AI agent", help: "An AI agent talks to each person from the first second and works out who is interested." },
  ];
  const before = (
    <div>
      <RadioList
        name="bulk-ai-mode"
        legend="How does the call start?"
        value={c.mode}
        onChange={(m) => { a.onMode(m); a.onChoices({ ...c, mode: m }); }}
        options={modes}
        columns
      />
      {c.mode === "ai" && (
        <>
          <GeminiWarning show={!a.ai.has_gemini_key} />
          <AiCampaignFields
            choices={c}
            onChange={a.onChoices}
            includeDown
            secondAgent={a.ai.second_agent}
            telecallersWithMobile={a.ctx.telecallersWithMobile}
          />
        </>
      )}
    </div>
  );
  return {
    title: "How does the call start?",
    before,
    hideRecording: !needsRecording(c),
    recordingLabel: c.mode === "ai" ? "Recording to play when the AI agent cannot take a call" : "Which recording should they hear?",
    problem: c.mode === "ai" ? aiProblem(c, a.onInterested, a.ctx) : null,
  };
}

/** What the confirm step needs to offer the AI as a place to send a press of 1, and to show the AI's own fields. */
export type ConfirmAi = {
  /** The AI starts the call: there are no keys to press, so the "other keys" part is not shown. */
  mode: StartMode;
  /** The "AI agent" choice next to telecaller and call-back list, or null when it is not offered (AI starts the call). */
  option: { off: boolean; help: string } | null;
  /** The goal / rule / handover / length boxes, when a press of 1 goes to the AI. */
  fields: ReactNode;
  /** Replaces the cost tile when set: the AI talks longer than one minute. */
  costInr?: number;
  /** Replaces the "Time needed" tile when set: an AI call can run to its max length, not 45 seconds. */
  minutesText?: string;
  /** The legend over the choice list. */
  legend: string;
};

export function buildConfirmAi(a: {
  ai: VoiceAiConfig;
  choices: AiChoices;
  onChoices: (c: AiChoices) => void;
  onInterested: string;
  telecallersWithMobile: number;
  people: number;
  lineCostInr: number;
  atATime: number;
  disabled: boolean;
}): ConfirmAi {
  const { choices: c } = a;
  const off = !a.ai.enabled || !a.ai.has_gemini_key;
  const help = !a.ai.has_gemini_key
    ? "Needs your Gemini key: ask the Anril team to add it."
    : "An AI agent talks to the person who pressed 1, then hands them to a telecaller if they want to buy.";
  return {
    mode: c.mode,
    option: c.mode === "ai" ? null : { off, help },
    legend: c.mode === "ai" ? "When the AI agent finds someone interested" : "When someone presses 1",
    costInr: c.mode === "ai" ? a.lineCostInr : undefined,
    minutesText: c.mode === "ai"
      ? `Up to ${estimateAiMinutes(a.people, parseMinutes(c.minutes) ?? MINUTES_DEFAULT, a.atATime)} min`
      : undefined,
    fields: c.mode === "recording" && a.onInterested === "ai" ? (
      <div className="mt-2">
        <GeminiWarning show={!a.ai.has_gemini_key} />
        <AiCampaignFields
          choices={c}
          onChange={a.onChoices}
          includeDown={false}
          secondAgent={a.ai.second_agent}
          telecallersWithMobile={a.telecallersWithMobile}
          disabled={a.disabled}
        />
      </div>
    ) : null,
  };
}
