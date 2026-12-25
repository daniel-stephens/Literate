import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import DataUsePage from "./DataUse";
import "./index.css";
import { useRoute } from "./routes";
import SignIn from "./SignIn";

/** The data-use page sits outside the log-in so the log-in page can link to it; every other route
 * is the app, behind the log-in. */
function Root() {
  return useRoute().name === "data-use" ? (
    <DataUsePage />
  ) : (
    <SignIn>{(session) => <App session={session} />}</SignIn>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
