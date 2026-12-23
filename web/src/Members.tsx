// Who is on a review and in which role (H12-2b, SPEC §3.10). Every member sees the list; an
// owner adds people from the server's accounts, changes their roles and removes them.
import { useEffect, useState, type FormEvent } from "react";
import type { Role } from "./access";
import { api, type Member } from "./api";

const ROLES: { id: Role; label: string }[] = [
  { id: "owner", label: "Owner" },
  { id: "reviewer", label: "Reviewer" },
  { id: "read-only", label: "Read only" },
];

const labelOf = (role: Role) => ROLES.find((r) => r.id === role)?.label ?? role;

interface Props {
  slug: string;
  /** Called after a change, which may have changed the caller's own role. */
  onChanged?: () => void;
}

/** The members panel: the list and roles for everyone; adding, re-roling and removing for an owner. */
export default function Members({ slug, onChanged }: Props) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [mine, setMine] = useState<Role | null>(null);
  const [users, setUsers] = useState<string[]>([]);
  const [adding, setAdding] = useState("");
  const [addRole, setAddRole] = useState<Role>("reviewer");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const owner = mine === "owner";

  useEffect(() => {
    let current = true;
    api
      .members(slug)
      .then(async (found) => {
        if (!current) return;
        setMembers(found.members); // shown even if the account list below fails
        setMine(found.role);
        if (found.role !== "owner") return;
        const names = (await api.users()).users;
        if (current) setUsers(names);
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  async function change(action: () => Promise<unknown>): Promise<boolean> {
    setBusy(true);
    try {
      await action();
      setError(null);
      setRevision((n) => n + 1);
      onChanged?.();
      return true;
    } catch (err) {
      setError((err as Error).message); // the server's own words, e.g. the last owner
      return false;
    } finally {
      setBusy(false);
    }
  }

  const listed = new Set((members ?? []).map((m) => m.username));
  const addable = users.filter((name) => !listed.has(name));

  function add(event: FormEvent) {
    event.preventDefault();
    if (adding === "") return;
    void change(() => api.setMember(slug, adding, addRole)).then((ok) => ok && setAdding(""));
  }

  return (
    <section id="members-panel" className="members" aria-labelledby="members-title">
      <h2 id="members-title">People on this review</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {members === null ? (
        !error && <p className="quiet">Loading…</p>
      ) : (
        <table className="data">
          <thead>
            <tr>
              <th scope="col">Person</th>
              <th scope="col">Role</th>
              {owner && (
                <th scope="col">
                  <span className="visually-hidden">Remove</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {members.map((member) => (
              <tr key={member.username}>
                <td>{member.username}</td>
                <td>
                  {owner ? (
                    <select
                      aria-label={`Role of ${member.username}`}
                      value={member.role}
                      disabled={busy}
                      onChange={(e) => void change(() => api.setMember(slug, member.username, e.target.value as Role))}
                    >
                      {ROLES.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.label}
                        </option>
                      ))}
                    </select>
                  ) : (
                    labelOf(member.role)
                  )}
                </td>
                {owner && (
                  <td>
                    <button
                      type="button"
                      className="secondary"
                      aria-label={`Remove ${member.username}`}
                      disabled={busy}
                      onClick={() => void change(() => api.removeMember(slug, member.username))}
                    >
                      Remove
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {owner ? (
        <form className="add-member" onSubmit={add}>
          <label>
            Person
            <select value={adding} onChange={(e) => setAdding(e.target.value)}>
              <option value="">{addable.length ? "Choose a person" : "Everyone is on this review"}</option>
              {addable.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Role
            <select value={addRole} onChange={(e) => setAddRole(e.target.value as Role)}>
              {ROLES.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" disabled={busy || adding === ""}>
            Add
          </button>
        </form>
      ) : (
        mine !== null && <p className="hint">Only the review's owners can change who is on it.</p>
      )}
    </section>
  );
}
