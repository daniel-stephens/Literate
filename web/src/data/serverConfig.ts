// The server's own config (`GET /api/config`: its runtimes, connectors and budget ceiling), asked
// for once per page load and shared by every component that needs it (#197). It is the server's
// environment, which does not change while a page is open.
import { api, type ServerConfig } from "../api";

let asked: Promise<ServerConfig> | null = null;

/** The server's config. Every caller gets the same request; one that fails is forgotten, so the
 * next caller asks again. */
export function loadServerConfig(): Promise<ServerConfig> {
  if (asked === null) {
    const request = api.config();
    asked = request;
    request.catch(() => {
      if (asked === request) asked = null;
    });
  }
  return asked;
}

/** Forget the answer, so the next caller asks the server again (the tests, between cases). */
export function forgetServerConfig(): void {
  asked = null;
}
