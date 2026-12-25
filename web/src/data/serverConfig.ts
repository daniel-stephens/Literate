// The server's own config (`GET /api/config`: its runtimes, connectors and budget ceiling), asked
// for once per page load and shared by every component that needs it (#197). It is the server's
// environment, which does not change while a page is open.
import { api, type ServerConfig } from "../api";

let asked: Promise<ServerConfig> | null = null;

/** The server's config. Every caller gets the same request. One that fails, or whose answer names
 * problems in the server's settings or cannot be read, is forgotten, so the next caller asks again. */
export function loadServerConfig(): Promise<ServerConfig> {
  if (asked === null) {
    const request = api.config();
    asked = request;
    const forget = () => {
      if (asked === request) asked = null;
    };
    // An answer that says the server's settings need a fix, or one this page cannot read (an older
    // server), is given to whoever is waiting and then forgotten: both are put right by restarting
    // the server, and the next visit to the page should see that without a reload.
    request.then((config) => {
      const readable = Array.isArray(config?.runtimes) && Array.isArray(config.connectors);
      if (!readable || (config.problems?.length ?? 0) > 0) forget();
    }, forget);
  }
  return asked;
}

/** Forget the answer, so the next caller asks the server again (the tests, between cases). */
export function forgetServerConfig(): void {
  asked = null;
}
