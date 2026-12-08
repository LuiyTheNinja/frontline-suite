import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// During "npm run dev" the browser asks Vite for /api/..., and Vite passes
// the question on to the backend. In Docker, nginx does the same job.
const api = process.env.FLS_API_URL || "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": api } },
  // "npm run build && npm run preview" serves the production files the same way.
  preview: { port: 4173, proxy: { "/api": api } },
});
