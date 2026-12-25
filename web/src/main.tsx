import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import DataUsePage from "./DataUse";
import "./index.css";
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
