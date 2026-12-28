import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Tauri expects a fixed port; fail instead of picking a random one.
export default defineConfig({
  // Keep bundle and dev-server styles below unlayered personal rules.
  plugins: [react(), {
    name: "bob-style-layer",
    enforce: "pre",
    transform(code, id) {
      if (!id.endsWith(".css") || !id.includes("/src/")) return;
      const imports = code.match(/^(?:@import [^;]+;\s*)+/)?.[0] ?? "";
      return imports + "@layer bob {\n" + code.slice(imports.length) + "\n}";
    },
  }],
  clearScreen: false,
  server: {
    port: 5173,
    strictPort: true,
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    target: "chrome105",
    minify: "esbuild",
    sourcemap: false,
  },
});
