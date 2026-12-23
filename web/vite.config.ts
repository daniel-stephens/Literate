/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `make web` runs the Django server (`make server`) on 127.0.0.1:8001; the UI calls it as /api/*,
// which Django serves under the same path, and so are the admin page (/admin) and its files
// (/static). LITERATE_API points the proxy at another server.
const API = process.env.LITERATE_API ?? "http://127.0.0.1:8001";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target: API },
      "/admin": { target: API },
      "/static": { target: API },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/setupTests.ts"],
  },
});
