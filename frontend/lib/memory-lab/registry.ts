// A copy of the runtime's model lists, taken 22 Dec 2026. Prices are as written there and none was checked with a provider.
// Writers: backend/app/companion/memory_v3/standard/registry.py (memory agent's worktree).
// Reply models: REPLY_MODELS in backend/app/services/ai_reply.py.
import type { RegistryModel, RegistrySnapshot } from "./contract";

const UNCHECKED = "earlier planning thread, not checked";

function writer(id: string, label: string, provider: string, inUsd: number | null, outUsd: number | null, serviceTier: string | null = null): RegistryModel {
  return {
    id, label, provider, role: "writer", serviceTier, structuredOutput: "unverified",
    pricing: { inputUsdPer1m: inUsd, outputUsdPer1m: outUsd, source: inUsd === null ? "unknown" : UNCHECKED, verified: false },
    enabled: true, evaluationStatus: "not_evaluated", productionReady: false,
  };
}

function reply(id: string, label: string, inUsd: number | null, outUsd: number | null, source: string): RegistryModel {
  return {
    id, label, provider: "google", role: "reply", serviceTier: null, structuredOutput: "unverified",
    pricing: { inputUsdPer1m: inUsd, outputUsdPer1m: outUsd, source, verified: false },
    enabled: true, evaluationStatus: "not_evaluated", productionReady: false,
  };
}

export const REGISTRY: RegistrySnapshot = {
  writers: [
    writer("thinkingmachines/inkling-2-mini", "Inkling 2 Mini", "openrouter", 0.02475, 0.099),
    writer("thinkingmachines/inkling-2-small", "Inkling 2 Small", "openrouter", 0.15, 0.5),
    writer("deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash", "openrouter", 0.036, 0.35),
    writer("openai/gpt-6-luna", "GPT-6 Luna", "openrouter", 0.05, 0.25, "flex"),
    writer("meta/muse-ember-1.1", "Muse Ember 1.1", "openrouter", 0.07, 0.35),
    writer("meta/muse-glimmer-1.5", "Muse Glimmer 1.5", "openrouter", 0.3, 1.2),
    writer("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", "google", null, null),
    writer("anthropic/claude-haiku-5.5", "Claude Haiku 5.5", "openrouter", null, null),
  ],
  replyModels: [
    reply("google/gemini-3.1-flash-lite", "Gemini 3.1 Flash Lite", null, null, "unknown"),
    reply("google/gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", null, null, "unknown"),
    reply("google/gemini-3.8-flash", "Gemini 3.8 Flash", 0.75, 3.75, "comment in ai_reply.py: launch price until 31 Dec 2026, then $1.50 / $7.50"),
  ],
  embedding: { id: "gemini-embedding-2", dims: 768 },
  exchangeRate: { usdToInr: 90, source: "USD_TO_INR in the memory registry (a fixed number, not a market rate)", verified: false },
  pricingVersion: "registry copy, 22 Dec 2026",
  sources: [
    { path: "backend/app/companion/memory_v3/standard/registry.py", sha256: "6f6db7bc72282bdf2d4d4793f6a381a2e8ec5c43c12fec7f3665d4a8a3cc9cc8", kind: "historical_artifact" },
    { path: "backend/app/services/ai_reply.py", sha256: "e84476082ee2952de8a711b46221d12403a7735135e1dd1dcb3bc9c7a09d83cd", kind: "historical_artifact" },
  ],
};

export function modelLabel(id: string | null): string {
  if (!id) return "Not recorded";
  return [...REGISTRY.writers, ...REGISTRY.replyModels].find((m) => m.id === id)?.label ?? id;
}
