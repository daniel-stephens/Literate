// The synthesis plan of a systematic review (H8-6b, SWiM): the agent drafts it, a person edits it
// as a new version and approves one version by name. Synthesis is refused until a version is
// approved: the Synthesis page opens on this tab while there is no report and the plan holds it back.
import { useState } from "react";
import { api, type Outcome, type PlanGroup, type SynthesisMethod, type SynthesisPlan, type SynthesisPlanView } from "../../api";
import { useJob } from "../../useJob";
import { useCanAct, useRunWait, READ_ONLY } from "../../access";

export const METHODS: Record<SynthesisMethod, string> = {
  vote_counting_direction_of_effect: "Vote counting based on direction of effect",
  summarising_effect_estimates: "Summarising effect estimates",
  narrative: "Structured narrative, without a statistical synthesis",
};

const PLAN_FIELDS = { heterogeneity: "Heterogeneity", sensitivity: "Sensitivity checks", reporting_bias: "Reporting bias" };

interface Props {
  slug: string;
  person: string;
  view: SynthesisPlanView;
  /** Synthesis is signed off: the plan can no longer change. */
  closed: boolean;
  onChanged: () => void;
}

/** The outcomes a plan's groups refer to: the protocol's, else the plan's own proposal. */
export function outcomesOf(view: SynthesisPlanView, plan: SynthesisPlan | undefined): Outcome[] {
  return view.outcomes.length > 0 ? view.outcomes : (plan?.outcomes ?? []);
}

/** The approved plan no longer fits the protocol (an amendment changed its outcomes): a new one is
 * needed, and ``blocked`` says why. */
export function outdated(view: SynthesisPlanView): boolean {
  return view.approved !== null && view.blocked !== null;
}

export default function SynthesisPlanPanel({ slug, person, view, closed, onChanged }: Props) {
  const [jobId, setJobId] = useState<string | null>(null);
  const [edit, setEdit] = useState<SynthesisPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const latest = view.latest;
  const approved = view.approved;
  const outcomes = outcomesOf(view, latest?.plan);
  const name = (id: string) => outcomes.find((o) => o.id === id)?.name ?? id;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  async function act(action: () => Promise<unknown>) {
    setError(null);
    setBusy(true);
    try {
      await action();
      onChanged();
      return true;
    } catch (err) {
      setError((err as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  const draft = () => act(async () => setJobId((await api.draftSynthesisPlan(slug)).job_id));
  const save = async () => {
    if (edit && (await act(() => api.saveSynthesisPlan(slug, person.trim(), edit)))) setEdit(null);
  };
  const approve = () => latest && act(() => api.approveSynthesisPlan(slug, person.trim(), latest.version));

  const group = (index: number, change: Partial<PlanGroup>) =>
    edit && setEdit({ ...edit, groups: edit.groups.map((g, i) => (i === index ? { ...g, ...change } : g)) });
  const running = jobId !== null;
  const approvedHere = approved !== null && latest !== null && approved.version === latest.version;

  return (
    <section className="screen-controls synthesis-plan" aria-label="Synthesis plan">
      <h3>Synthesis plan</h3>
      <p className="hint">
        A systematic review states how it will synthesise before it does (SWiM). A person approves one version; the
        report is written under it.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {latest === null && !running && <p className="quiet">No plan yet. The agent drafts one from the protocol and the included studies.</p>}
      {latest !== null && (
        <p data-testid="plan-approval">
          {approvedHere
            ? `Plan v${latest.version}, approved by ${approved.by} on ${approved.time.slice(0, 10)}${approved.after_extraction ? ", after data extraction" : ""}.`
            : approved
              ? `Plan v${latest.version} is not approved; v${approved.version} is the approved plan.`
              : `Plan v${latest.version}, not approved yet.`}
        </p>
      )}

      {!closed && outdated(view) && <p className="hint warn">{view.blocked}.</p>}

      {latest !== null && edit === null && (
        <div className="plan-body">
          {latest.plan.groups.map((g) => (
            <div key={g.id} className="plan-group">
              <h4>
                {g.id}: {g.name}
              </h4>
              <dl>
                <dt>Why these together</dt>
                <dd>{g.rationale}</dd>
                <dt>Outcomes</dt>
                <dd>{g.outcome_ids.map(name).join(", ")}</dd>
                <dt>Effect measure or metric</dt>
                <dd>{g.metric}</dd>
                <dt>Method</dt>
                <dd>
                  {METHODS[g.method]}: {g.method_reason}
                </dd>
              </dl>
            </div>
          ))}
          <dl>
            <dt>Heterogeneity</dt>
            <dd>{latest.plan.heterogeneity}</dd>
            <dt>Sensitivity checks</dt>
            <dd>{latest.plan.sensitivity}</dd>
            <dt>Reporting bias</dt>
            <dd>{latest.plan.reporting_bias}</dd>
          </dl>
          {latest.plan.outcomes.length > 0 && (
            <>
              <h4>Proposed outcomes (the protocol names none)</h4>
              <ul>
                {latest.plan.outcomes.map((o) => (
                  <li key={o.id}>
                    {o.id}: {o.name}
                    {o.description ? ` (${o.description})` : ""}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}

      {edit !== null && (
        <form
          className="plan-edit"
          aria-label="Edit the plan"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          {edit.groups.map((g, i) => (
            <fieldset key={g.id}>
              <legend>{g.id}</legend>
              <label className="field">
                {g.id} name
                <input value={g.name} onChange={(e) => group(i, { name: e.target.value })} />
              </label>
              <label className="field">
                {g.id} why these together
                <textarea value={g.rationale} onChange={(e) => group(i, { rationale: e.target.value })} />
              </label>
              <fieldset className="plan-outcomes">
                <legend>{g.id} outcomes</legend>
                {outcomesOf(view, edit).map((o) => (
                  <label key={o.id}>
                    <input
                      type="checkbox"
                      checked={g.outcome_ids.includes(o.id)}
                      onChange={(e) =>
                        group(i, {
                          outcome_ids: e.target.checked
                            ? [...g.outcome_ids, o.id]
                            : g.outcome_ids.filter((id) => id !== o.id),
                        })
                      }
                    />{" "}
                    {o.id}: {o.name}
                  </label>
                ))}
              </fieldset>
              <label className="field">
                {g.id} effect measure or metric
                <textarea value={g.metric} onChange={(e) => group(i, { metric: e.target.value })} />
              </label>
              <label className="field">
                {g.id} method
                <select value={g.method} onChange={(e) => group(i, { method: e.target.value as SynthesisMethod })}>
                  {Object.entries(METHODS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                {g.id} why this method
                <textarea value={g.method_reason} onChange={(e) => group(i, { method_reason: e.target.value })} />
              </label>
            </fieldset>
          ))}
          {(["heterogeneity", "sensitivity", "reporting_bias"] as const).map((key) => (
            <label key={key} className="field">
              {PLAN_FIELDS[key]}
              <textarea value={edit[key]} onChange={(e) => setEdit({ ...edit, [key]: e.target.value })} />
            </label>
          ))}
          {edit.outcomes.map((o, i) => (
            <label key={o.id} className="field">
              Proposed outcome {o.id}
              <input
                value={o.name}
                onChange={(e) =>
                  setEdit({ ...edit, outcomes: edit.outcomes.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)) })
                }
              />
            </label>
          ))}
          <div className="actions">
            <button type="submit" disabled={!named || busy}>
              Save as plan v{(latest?.version ?? 0) + 1}
            </button>
            <button type="button" className="secondary" onClick={() => setEdit(null)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      {!closed && edit === null && (
        <div className="actions">
          <button type="button" disabled={!named || running || busy || runWait !== null}
            title={runWait ?? undefined}
            onClick={() => void draft()}
          >
            {running ? "Drafting the plan…" : latest === null ? "Draft the plan with the agent" : "Draft a new plan with the agent"}
          </button>
          {latest !== null && (
            <button type="button" className="secondary" disabled={running || busy} onClick={() => setEdit(latest.plan)}>
              Edit the plan
            </button>
          )}
          {latest !== null && !approvedHere && (
            <button type="button" disabled={!named || running || busy} onClick={() => void approve()}>
              Approve plan v{latest.version}
            </button>
          )}
        </div>
      )}
      {!closed && !named && <p className="hint">{READ_ONLY} Approving a plan records who approved it.</p>}
    </section>
  );
}
