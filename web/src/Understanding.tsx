// What the scoping agent has understood in the interview (H1-8), shown on the Scoping page until a
// protocol is drafted, so the person can check it before asking for the draft.
import { useEffect, useState } from "react";
import { api, type Understood } from "./api";

export default function Understanding({ slug, revision }: { slug: string; revision: number }) {
  const [items, setItems] = useState<Understood[]>([]);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let current = true;
    api
      .understanding(slug)
      .then((data) => {
        if (!current) return;
        setItems(Array.isArray(data?.understanding) ? data.understanding : []);
        setReady(data?.ready === true);
      })
      .catch(() => {
        if (current) setItems([]); // an older server without the interview shows nothing
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  if (items.length === 0) return null;
  return (
    <section className="understanding" aria-labelledby="understanding-title">
      <h2 id="understanding-title">What the agent understood so far</h2>
      <dl>
        {items.map((item, i) => (
          <div key={`${item.label}-${i}`}>
            <dt>{item.label}</dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>
      <p className={ready ? "understanding-next ready" : "understanding-next"}>
        {ready
          ? "The agent has what it needs. Use Draft the protocol in the chat, or keep adding detail."
          : "Not right? Say so in the chat. When it is, use Draft the protocol."}
      </p>
    </section>
  );
}
