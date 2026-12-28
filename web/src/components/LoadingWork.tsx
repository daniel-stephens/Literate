// A page's room while its data loads, so what is around it stays where it is when the data comes (#964).

/** Grey lines in the place of the work, with what is loading said for a screen reader. */
export default function LoadingWork({ text }: { text: string }) {
  return (
    <div className="loading-work">
      <p className="visually-hidden" role="status">
        {text}
      </p>
      <div className="skeleton tall" aria-hidden="true">
        <span />
        <span />
        <span />
        <span />
      </div>
    </div>
  );
}
