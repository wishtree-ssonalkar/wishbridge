import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Served by WishBridge at /app/. In development (npm run dev) /api goes to `wishbridge web` on port 8501.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8501" } },
  build: { outDir: "dist", sourcemap: false },
});
