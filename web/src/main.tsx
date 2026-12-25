// index.css first: the page-wide rules come before any component's own stylesheet in the bundle,
// so a component's rule wins over a page-wide one of the same weight (decisions/736.md)
import "./index.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import DataUsePage from "./DataUse";
import { useRoute } from "./routes";
import SignIn from "./SignIn";

/** The page of the current address (`routes.ts`). The data-use page is outside the log-in, so the
 * log-in page can link to it; every other address is the app's, behind the log-in. */
function Root() {
  const route = useRoute();
  if (route.name === "data-use") return <DataUsePage />;
  return <SignIn>{(session) => <App session={session} />}</SignIn>;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
