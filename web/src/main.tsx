import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import DataUsePage, { DATA_USE_PATH } from "./DataUse";
import "./index.css";
import SignIn from "./SignIn";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {window.location.pathname === DATA_USE_PATH ? (
      <DataUsePage />
    ) : (
      <SignIn>{(session) => <App session={session} />}</SignIn>
    )}
  </StrictMode>,
);
