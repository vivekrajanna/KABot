import { defineConfig } from "vite";

export default defineConfig({
  build: {
    outDir: "dist",
    emptyOutDir: false,
    lib: {
      entry: "src/widget/widget.ts",
      name: "KABotWidget",
      formats: ["iife"],
      fileName: () => "widget.js",
    },
  },
});
