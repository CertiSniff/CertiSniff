import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const environment = loadEnv(mode, ".", "CERTISNIFF_");
  const api = environment.CERTISNIFF_API ?? "http://127.0.0.1:8765";
  const proxy = { "/api": {target: api, changeOrigin: new URL(api).protocol === "https:"} };
  return {
    plugins: [react()],
    server: { proxy },
    preview: { proxy },
  };
});
