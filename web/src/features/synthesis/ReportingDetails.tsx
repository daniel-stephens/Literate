// The review's registration, funding and competing interests (H8-13): PRISMA 2020 items 24a, 25
// and 26 read them from project.yaml, and this form records them by name. Shown on a systematic
// review's Synthesis page, next to the exports that report them.
import { useEffect, useState } from "react";
import { api, type ReportingDetails as Details } from "../../api";
import LoadingWork from "../../components/LoadingWork";
import { useCanAct, cannot } from "../../access";

interface Props {
  slug: string;
  person: string;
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

export default function ReportingDetails({ slug, person }: Props) {
  const [form, setForm] = useState<Form | null>(null);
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
    ) : (
      <LoadingWork text="Loading the reporting details…" />
    );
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
      setSaved(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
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
}
