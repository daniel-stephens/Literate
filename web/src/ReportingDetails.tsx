// The review's registration, funding and competing interests (H8-13): PRISMA 2020 items 24a, 25
// and 26 read them from project.yaml, and this form records them by name. Shown on a systematic
// review's Synthesis page, next to the exports that report them.
import { useEffect, useState } from "react";
import { api, type ReportingDetails as Details } from "./api";
import "./ReportingDetails.css";
import { useCanAct } from "./access";

interface Props {
  slug: string;
  person: string;
  /** After sign-off: while nothing is on record, show one line that opens the form. */
  folded?: boolean;
}

interface Form {
  registry: string;
  id: string;
  date: string;
  funding: string;
  interests: string;
}

/** Whether anything is filled in: a registration, funding or competing interests. */
function recorded(form: Form): boolean {
  return Object.values(form).some((value) => value.trim() !== "");
}

function toForm(d: Details): Form {
  return {
    registry: d.registration?.registry ?? "",
    id: d.registration?.id ?? "",
    date: d.registration?.registered_on ?? "",
    funding: d.funding ?? "",
    interests: d.competing_interests ?? "",
  };
}

export default function ReportingDetails({ slug, person, folded = false }: Props) {
  const [form, setForm] = useState<Form | null>(null);
  const [onRecord, setOnRecord] = useState(false); // something is recorded on the server
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const named = useCanAct(person);

  useEffect(() => {
    let live = true;
    api
      .reporting(slug)
      .then((loaded) => {
        if (!live) return;
        setForm(toForm(loaded));
        setOnRecord(recorded(toForm(loaded)));
      })
      .catch((err: Error) => live && setError(err.message));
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
  const partial = reg.some((v) => v !== "") && reg.some((v) => v === "");
  const set = (key: keyof Form) => (event: { target: { value: string } }) => {
    setForm({ ...form, [key]: event.target.value });
    setSaved(false);
  };

  async function save(current: Form) {
    setBusy(true);
    setError(null);
    try {
      const registration = current.registry.trim()
        ? { registry: current.registry.trim(), id: current.id.trim(), registered_on: current.date }
        : null;
      const stored = await api.saveReporting(slug, person.trim(), {
        registration,
        funding: current.funding,
        competing_interests: current.interests,
      });
      setForm(toForm(stored));
      // a save only ever unfolds: clearing every field keeps the form, and its "Saved.", on screen
      if (recorded(toForm(stored))) setOnRecord(true);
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
      <p className="hint">PRISMA 2020 items 24a, 25 and 26. Leave a field empty if there is none.</p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!partial) void save(form);
        }}
      >
        <div className="form-row">
          <label className="field">
            Registry
            <input value={form.registry} placeholder="OSF Registries" onChange={set("registry")} />
          </label>
          <label className="field">
            Registration number
            <input value={form.id} onChange={set("id")} />
          </label>
          <label className="field">
            Registered on
            <input type="date" value={form.date} onChange={set("date")} />
          </label>
        </div>
        <label className="field">
          Funding
          <textarea value={form.funding} onChange={set("funding")} />
        </label>
        <label className="field">
          Competing interests
          <textarea value={form.interests} onChange={set("interests")} />
        </label>
        {partial && <p className="hint">A registration needs the registry, its number and the date.</p>}
        {!named && <p className="hint">Enter your name above to record these.</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="actions">
          <button type="submit" disabled={!named || busy || partial}>
            {busy ? "Saving…" : "Save"}
          </button>
          {saved && <span className="quiet">Saved.</span>}
        </div>
      </form>
    </section>
  );
  // After sign-off an empty form is five blank fields above the report: one line that opens them.
  // The fold is decided when the details load; once something is on record the form shows as it is.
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
