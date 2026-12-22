import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./index.css";
import SignIn from "./SignIn";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <SignIn>{(session) => <App session={session} />}</SignIn>
  </StrictMode>,
);
