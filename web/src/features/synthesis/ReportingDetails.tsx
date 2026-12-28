// The review's registration, funding and competing interests (H8-13): PRISMA 2020 items 24a, 25
// and 26 read them from project.yaml, and this form records them by name. Shown on a systematic
// review's Synthesis page, next to the exports that report them.
import { useEffect, useRef, useState } from "react";
import { api, type ReportingDetails as Details } from "../../api";
import "./ReportingDetails.css";
import { useCanAct, cannot } from "../../access";

interface Props {
  slug: string;
  person: string;
  /** After sign-off: while nothing is on record, show one line that opens the form. */
  folded?: boolean;
  /** Called once the details have loaded, or could not be: there is something to draw. */
  onSettled?: () => void;
}

interface Form {
  registry: string;
  id: string;
  date: string;
  /** The person states that the review is not registered (PRISMA 2020 item 24a asks to say so). */
  none: boolean;
  funding: string;
  interests: string;
}

/** Whether anything is filled in: a registration (or the statement that there is none), funding
 * or competing interests. */
function recorded(form: Form): boolean {
  return form.none || [form.registry, form.id, form.date, form.funding, form.interests].some((value) => value.trim() !== "");
}

function toForm(d: Details): Form {
  return {
    registry: d.registration?.registry ?? "",
    id: d.registration?.id ?? "",
    date: d.registration?.registered_on ?? "",
    none: d.registration === null && d.not_registered === true,
    funding: d.funding ?? "",
    interests: d.competing_interests ?? "",
  };
}

export default function ReportingDetails({ slug, person, folded = false, onSettled }: Props) {
  const [form, setForm] = useState<Form | null>(null);
  const [onRecord, setOnRecord] = useState(false); // something is recorded on the server
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const named = useCanAct(person);

  const settled = useRef(onSettled);
  useEffect(() => {
    settled.current = onSettled;
  });

  useEffect(() => {
    let live = true;
    api
      .reporting(slug)
      .then((loaded) => {
        if (!live) return;
        setForm(toForm(loaded));
        setOnRecord(recorded(toForm(loaded)));
      })
      .catch((err: Error) => live && setError(err.message))
      .finally(() => live && settled.current?.());
    return () => {
      live = false;
    };
  }, [slug]);

  if (form === null) {
    return error ? (
      <p className="error" role="alert">
        Could not load the registration and funding: {error}
      </p>
    ) : null;
  }
  const reg = [form.registry, form.id, form.date].map((v) => v.trim());
  const partial = !form.none && reg.some((v) => v !== "") && reg.some((v) => v === "");
  const set = (key: keyof Form) => (event: { target: { value: string } }) => {
    setForm({ ...form, [key]: event.target.value });
    setSaved(false);
  };

  async function save(current: Form) {
    setBusy(true);
    setError(null);
    try {
      const registration =
        !current.none && current.registry.trim()
          ? { registry: current.registry.trim(), id: current.id.trim(), registered_on: current.date }
          : null;
      const stored = await api.saveReporting(slug, person.trim(), {
        registration,
        not_registered: current.none,
        funding: current.funding,
        competing_interests: current.interests,
      });
      setForm(toForm(stored));
      // while not folded the wrapper is not drawn, so what is on record can change without a
      // remount (a later sign-off must not hide it); while folded it stays as it is, or the swap
      // would remount the form and lose focus (#780)
      if (!folded) setOnRecord(recorded(toForm(stored)));
      setSaved(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const details = (
    <section className="config-group" aria-labelledby="reporting-title">
      <h2 id="reporting-title">Registration, funding and competing interests</h2>
      <p className="hint">PRISMA 2020 items 24a, 25 and 26. Leave funding or competing interests empty if there is none. If the review is
        not registered, tick the box: empty registration fields say only that nothing is recorded.</p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!partial && !busy) void save(form); // a second press while saving sends nothing
        }}
      >
        <div className="form-row">
          <label className="field">
            Registry
            <input value={form.registry} placeholder="OSF Registries" disabled={form.none} onChange={set("registry")} />
          </label>
          <label className="field">
            Registration number
            <input value={form.id} disabled={form.none} onChange={set("id")} />
          </label>
          <label className="field">
            Registered on
            <input type="date" value={form.date} disabled={form.none} onChange={set("date")} />
          </label>
        </div>
        <label className="hint">
          <input
            type="checkbox"
            checked={form.none}
            onChange={(event) => {
              setForm({ ...form, none: event.target.checked });
              setSaved(false);
            }}
          />{" "}
          This review is not registered. The checklist then says so, instead of leaving item 24a open.
        </label>
        <label className="field">
          Funding
          <textarea value={form.funding} onChange={set("funding")} />
        </label>
        <label className="field">
          Competing interests
          <textarea value={form.interests} onChange={set("interests")} />
        </label>
        {partial && <p className="hint">A registration needs the registry, its number and the date.</p>}
        {!named && <p className="hint">{cannot("record these")}</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="actions">
          {/* busy is aria-disabled, not disabled: a browser moves focus off a control that becomes
              disabled and does not bring it back, so a keyboard Save would lose focus (#780) */}
          <button type="submit" disabled={!named || partial} aria-disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </button>
          {saved && <span className="quiet">Saved.</span>}
        </div>
      </form>
    </section>
  );
  // After sign-off an empty form is five blank fields above the report: one line that opens them.
  // Once something is on record the form shows as it is. A save made while folded does not change
  // it, as switching the wrapper would remount the form and lose focus (#780); one made before
  // sign-off does, so the sign-off does not fold what was just recorded.
  if (folded && !onRecord) {
    return (
      <details className="reporting-fold">
        <summary>Add registration and funding</summary>
        {details}
      </details>
    );
  }
  return details;
}
