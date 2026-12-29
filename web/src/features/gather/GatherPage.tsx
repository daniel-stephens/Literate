// The Gather stage (SPEC §3.8): papers come in by upload only (#973, #974, #1005). Gather is the
// Upload step: a bar with the one decision (move on to screening, or go back) above the Search
// queries panel, whose results can be imported, and the library as a full-width table. Approve and
// Send back stay in the decision dock.
import { Held, useCanAct } from "../../access";
import { useContext, useState } from "react";
import { api, type Draft, type Paper, type ProjectStatus } from "../../api";
import GoBack from "../../GoBack";
import ImportExport, { type SearchToImport } from "./ImportExport";
import PaperViewer from "../../PaperViewer";
import { LibraryWorkspace } from "../../PaperUpload";
import GapAnalysis from "./GapAnalysis";
import LibraryMetadata from "./LibraryMetadata";
import SearchQueries from "./SearchQueries";
import { stageIndex } from "../../stages";

/** Edits of the query plan that are not saved: open in the form, or being checked by a save. Gather
 * no longer edits a plan (#1005), so it is always ``false``; the decision dock still reads it. */
export type QueryEdits = false | "open" | "checking";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** The current checkpoint's draft (what ``literate show`` prints); Gather no longer reads it. */
  draft: Draft | null;
  /** Something changed on the server: reload the status and the draft. */
  onChanged: () => void;
  /** Open the Project page. Unused since the databases line went (#1005). */
  onConfigure?: () => void;
  /** The person went back to a finished step: reload and say so. */
  onWentBack: (message: string) => void;
  /** Show another stage's page, such as Filter once the library is approved (H9-1c). */
  onOpenStage?: (stage: string) => void;
  /** Told whether edits of the query plan are open and unsaved (#243). Unused since Gather's plan
   * form went (#1005): the edits are never open. */
  onUnsavedQueries?: (edits: QueryEdits) => void;
}

export default function GatherPage({ slug, person, status, onChanged, onWentBack, onOpenStage }: Props) {
  const current = status.checkpoint;
  // past gather (filter onwards) Upload is done; before it (scoping) it is ahead. A search or
  // snowball step left current by an older server counts as past Upload, so Upload offers Go back.
  const state =
    current === "gather.upload"
      ? "current"
      : current.startsWith("gather.") || stageIndex(current) > stageIndex("gather.upload")
        ? "done"
        : "ahead";
  const stranded = current === "gather.search" || current === "gather.snowball";
  const [error, setError] = useState<string | null>(null);
  const [toImport, setToImport] = useState<SearchToImport | null>(null); // a query whose results come next
  const [viewing, setViewing] = useState<{ paper: Paper; inLibrary: boolean } | null>(null);
  const onOpen = (paper: Paper, inLibrary: boolean) => setViewing({ paper, inLibrary });

  const viewer = viewing && (
    <PaperViewer
      key={viewing.paper.id}
      slug={slug}
      paper={viewing.paper}
      inLibrary={viewing.inLibrary}
      onClose={() => setViewing(null)}
      person={person}
    />
  );

  const queries = (
    <SearchQueries
      slug={slug}
      person={person}
      checkpoint={status.checkpoint}
      drafting={status.job?.name === "draft queries" ? status.job.job_id : null}
      onChanged={onChanged}
      onImport={current === "gather.upload" ? setToImport : undefined}
    />
  );

  return (
    <div className="gather-page upload-only">
      {stranded && (
        <p className="notice" role="status">
          Searching is switched off, so papers come in by upload only. Go back to Upload below and approve the library
          again to move on to screening.
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className={`upload-bar ${state}`}>
        <div className="upload-bar-text">
          <h2>
            Upload {state === "done" && <span className="pill approved">Done</span>}
          </h2>
          <p>
            {state === "done"
              ? `The library of ${status.papers === 1 ? "1 paper" : `${status.papers} papers`} was approved and went on to screening.`
              : state === "ahead"
                ? "Upload opens once the protocol is approved. You can already add the PDFs you have."
                : status.status === "awaiting_review"
                  ? "The library is ready for your check. Papers you add now come back to you to check again."
                  : "Add the PDFs this review will screen."}
          </p>
        </div>
        {state === "done" && (
          <div className="upload-bar-actions">
            <GoBack slug={slug} person={person} to="gather.upload" label="Upload" onDone={onWentBack} />
            {onOpenStage && (
              <button type="button" onClick={() => onOpenStage("filter")}>
                Go to Filter <span aria-hidden="true">→</span>
              </button>
            )}
          </div>
        )}
        {current === "gather.upload" && status.papers > 0 && (
          <NextStep slug={slug} person={person} status={status} onChanged={onChanged} setError={setError} onDone={() => onOpenStage?.("filter")} />
        )}
      </div>
      {queries}
      <ImportExport
        search={toImport}
        slug={slug}
        person={person}
        canImport={current === "gather.upload"}
        reopens={current === "gather.upload" && status.status === "awaiting_review"}
        onChanged={onChanged}
      />
      <GapAnalysis slug={slug} person={person} papers={status.papers} />
      <LibraryWorkspace
        slug={slug}
        person={person}
        papers={status.papers}
        canUpload={stageIndex(current) < stageIndex("filter")}
        onChanged={onChanged}
        onOpen={onOpen}
      />
      <LibraryMetadata slug={slug} papers={status.papers} onOpen={onOpen} />
      {viewer}
    </div>
  );
}

interface StepProps {
  slug: string;
  person: string;
  status: ProjectStatus;
  onChanged: () => void;
  setError: (message: string | null) => void;
}

/** In the Upload bar: approve the library as the person and move on to screening. */
function NextStep({
  slug,
  person,
  status,
  onChanged,
  setError,
  onDone,
}: StepProps & { /** The library was approved and went on to screening. */ onDone?: () => void }) {
  const papers = status.papers;
  const awaiting = status.status === "awaiting_review";
  const [advancing, setAdvancing] = useState(false);
  const named = useCanAct(person);
  const held = useContext(Held); // a running job: the server refuses the approval until it ends

  async function next() {
    setError(null);
    setAdvancing(true);
    try {
      if (!awaiting) await api.submitLibrary(slug, person.trim());
      await api.approve(slug, "gather.upload", person.trim());
      onDone?.(); // the library went on to screening: show the Filter page
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setAdvancing(false);
      onChanged();
    }
  }

  return (
    <div className="gather-next">
      <span className="quiet">
        {held && !advancing ? (
          <>{held} You can go on once it has finished.</>
        ) : (
          <>Approves the library of {papers === 1 ? "1 paper" : `${papers} papers`} with your name, and moves on to screening.</>
        )}
      </span>
      <button type="button" disabled={!named || advancing || held !== null} title={held ?? undefined} onClick={() => void next()}>
        Next: screen the papers <span aria-hidden="true">→</span>
      </button>
    </div>
  );
}
