import path from "node:path";
import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  base: "/assets/mailclient/frontend/",
  plugins: [vue()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
  server: {
    port: 8080,
    proxy: {
      "/api": {
        target: process.env.FRAPPE_URL || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/socket.io": {
        target: process.env.FRAPPE_SOCKETIO_URL || "http://127.0.0.1:9000",
        ws: true,
      },
    },
  },
  build: {
    outDir: "../mailclient/public/frontend",
    emptyOutDir: true,
    target: "es2022",
    sourcemap: true,
  },
});
