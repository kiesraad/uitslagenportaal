/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The backend is not published to the host, so the dev server gets its data through the pv-overview container.
const username = process.env.PV_OVERVIEW_USERNAME ?? "pv-overview";
const password = process.env.PV_OVERVIEW_PASSWORD ?? "password";
const container = { target: "http://localhost:8090", auth: `${username}:${password}` };

export default defineConfig({
   plugins: [react(), tailwindcss()],
   server: {
      port: 5174,
      proxy: { "/internal": container },
   },
   test: {
      environment: "jsdom",
      setupFiles: ["./tests/setup.ts"],
      include: ["tests/**/*.test.{ts,tsx}"],
   },
});
