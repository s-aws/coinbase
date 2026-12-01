import { resolve } from "node:path";

import { defineConfig } from "vitest/config";

const projectRoot = import.meta.dirname;

export default defineConfig({
  base: "/",
  root: resolve(projectRoot, "operator_console"),
  build: {
    emptyOutDir: true,
    manifest: "manifest.json",
    outDir: resolve(projectRoot, "dist/operator-console"),
    sourcemap: false,
    target: "es2022",
  },
  server: {
    host: "127.0.0.1",
    strictPort: true,
  },
  test: {
    environment: "node",
    include: ["tests/**/*.test.ts"],
  },
});
