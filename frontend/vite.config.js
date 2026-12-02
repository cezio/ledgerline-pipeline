import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// In development, /api is proxied to the FastAPI backend (BACKEND_URL, default http://localhost:8000),
// the same way nginx does it in the container. The app itself always calls the relative /api path.
const backend = process.env.BACKEND_URL || "http://localhost:8000";

export default defineConfig({
  plugins: [vue()],
  server: {
    proxy: {
      "/api": { target: backend, changeOrigin: true, rewrite: (p) => p.replace(/^\/api/, "") },
    },
  },
});
