import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Leaves out what the app never shows: the older woff copy of every font and the square copy of every flag.
function smallerAssets() {
  return {
    name: "scoutlas-smaller-assets",
    enforce: "pre",
    transform(code, id) {
      if (id.includes("@fontsource") && id.includes(".css")) return code.replace(/,\s*url\([^)]*\.woff\)\s*format\(['"]woff['"]\)/g, "");
      if (id.includes("flag-icons")) return code.replace(/\.fi-[\w-]+\.fis\s*\{[^}]*\}/g, "");
    },
  };
}

export default defineConfig({
  plugins: [smallerAssets(), react()],
  server: {
    port: 4173,
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
});
