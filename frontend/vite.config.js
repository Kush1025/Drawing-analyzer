// Vite config: React plugin, and in development every /api request is forwarded to the FastAPI backend.
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // three.js alone is ~520 kB minified; it's already split out and loaded only when a 3D mesh is shown.
  build: { chunkSizeWarningLimit: 600 },
  server: {
    port: 5173,
    proxy: { "/api": "http://localhost:8000" },
  },
});
