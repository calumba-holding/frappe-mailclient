import path from "node:path";
import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";

function stripFrappeJinjaBootPlugin(): Plugin {
  return {
    name: "strip-frappe-jinja-boot",
    transformIndexHtml(html) {
      return html.replace("{{ boot or \"{}\" }}", "{}");
    },
  };
}

export default defineConfig(({ mode, command }) => {
  const isDesktop = mode === "desktop" || Boolean(process.env.TAURI_ENV_PLATFORM);
  const stripJinja = isDesktop || command === "serve";

  return {
    base: isDesktop ? "/" : "/assets/mailclient/frontend/",
    plugins: [vue(), ...(stripJinja ? [stripFrappeJinjaBootPlugin()] : [])],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "src"),
      },
    },
    server: {
      port: isDesktop ? 1420 : 8080,
      strictPort: isDesktop,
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
      outDir: isDesktop ? "../clients/desktop/dist" : "../mailclient/public/frontend",
      emptyOutDir: true,
      target: "es2022",
      sourcemap: true,
    },
  };
});
