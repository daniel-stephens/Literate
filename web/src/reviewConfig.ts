// The review's agent (runtime and model) and databases. They are saved on the server in the
// project's config.yaml, so this page, the CLI and the gather stages all use the same choice.
import { useEffect, useState } from "react";
import { api, type ReviewConfig } from "./api";

const EVENT = "literate:review-config";

export const DEFAULTS: ReviewConfig = { runtime: null, model: null, databases: null };

/** Tell every view of this review that its config changed (after a save). */
export function announceConfig(slug: string) {
  window.dispatchEvent(new CustomEvent(EVENT, { detail: slug }));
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

/** The review's config, reloaded when a save announces a change; the defaults if it can't load. */
export function useReviewConfig(slug: string): ReviewConfig | null {
  const [config, setConfig] = useState<ReviewConfig | null>(null);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const reload = (event: Event) => {
      if ((event as CustomEvent<string>).detail === slug) setRevision((n) => n + 1);
    };
    window.addEventListener(EVENT, reload);
    return () => window.removeEventListener(EVENT, reload);
  }, [slug]);

  useEffect(() => {
    let current = true;
    api
      .reviewConfig(slug)
      .then((loaded) => {
        if (current) setConfig(isConfig(loaded) ? loaded : DEFAULTS);
      })
      .catch(() => {
        if (current) setConfig(DEFAULTS); // an older server has no per-review config
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  return config;
}

export const RUNTIME_LABEL: Record<string, string> = {
  openai: "OpenAI API",
  anthropic: "Anthropic API",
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
