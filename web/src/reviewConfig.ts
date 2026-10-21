// The review's agent (runtime and model), databases and budget. They are saved on the server in the
// project's config.yaml, so this page, the CLI and the gather stages all use the same choice.
import { useEffect, useState } from "react";
import { api, type ApiError, type ReviewConfig } from "./api";

const EVENT = "literate:review-config";

export const DEFAULTS: ReviewConfig = { runtime: null, model: null, base_url: null, databases: null, budget_usd: null };

/** Tell every view of this review that its config is now ``saved`` (the server's answer to a save). */
export function announceConfig(slug: string, saved: ReviewConfig) {
  window.dispatchEvent(new CustomEvent<Announcement>(EVENT, { detail: { slug, saved } }));
}

interface Announcement {
  slug: string;
  saved: ReviewConfig;
}

function isConfig(value: unknown): value is ReviewConfig {
  const v = value as Partial<ReviewConfig> | null;
  return (
    v !== null &&
    typeof v === "object" &&
    (v.runtime === null || typeof v.runtime === "string") &&
    (v.model === null || typeof v.model === "string") &&
    (v.databases === null || Array.isArray(v.databases))
  );
}

export interface LoadedConfig {
  /** null while loading, or when it could not be read (``error`` says why). */
  config: ReviewConfig | null;
  error: string | null;
}

/**
 * The review's config, reloaded when a save announces a change. An older server without
 * per-review config (404/405) means the defaults; any other failure, such as a config.yaml the
 * server cannot read, is reported rather than shown as the defaults.
 */
export function useReviewConfig(slug: string): LoadedConfig {
  const [loaded, setLoaded] = useState<LoadedConfig>({ config: null, error: null });

  useEffect(() => {
    // the saved config is the state at once, so a next change builds on it, not on a reload
    const adopt = (event: Event) => {
      const { detail } = event as CustomEvent<Announcement>;
      if (detail.slug === slug) setLoaded({ config: detail.saved, error: null });
    };
    window.addEventListener(EVENT, adopt);
    return () => window.removeEventListener(EVENT, adopt);
  }, [slug]);

  useEffect(() => {
    let current = true;
    api
      .reviewConfig(slug)
      .then((config) => {
        if (!current) return;
        setLoaded(
          isConfig(config)
            ? { config, error: null }
            : { config: null, error: "The server sent a configuration this page cannot read." },
        );
      })
      .catch((err: ApiError) => {
        if (!current) return;
        if (err.status === 404 || err.status === 405) setLoaded({ config: DEFAULTS, error: null });
        else setLoaded({ config: null, error: err.message });
      });
    return () => {
      current = false;
    };
  }, [slug]);

  return loaded;
}

export const RUNTIME_LABEL: Record<string, string> = {
  openai: "OpenAI API",
  anthropic: "Anthropic API",
  local: "Local LLM",
  claude_agent_sdk: "Claude Agent SDK",
  codex: "Codex CLI",
  fake: "Fake (tests)",
};

export const CONNECTOR_LABEL: Record<string, string> = {
  arxiv: "arXiv",
  pubmed: "PubMed",
  openalex: "OpenAlex",
  semantic_scholar: "Semantic Scholar",
  crossref: "Crossref",
  ieee: "IEEE Xplore",
  acm: "ACM",
  scopus: "Scopus",
};

export function connectorLabel(name: string): string {
  return CONNECTOR_LABEL[name] ?? name;
}
