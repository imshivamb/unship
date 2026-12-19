import { renameSync } from 'node:fs';
import { resolve } from 'node:path';

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Forge serves one folder per resource, each with its own index.html. `npm run build` runs
// this once for the page and once for the panel (the UNSHIP_VIEW variable says which).
const view = process.env.UNSHIP_VIEW === 'panel' ? 'panel' : 'page';
const outDir = resolve(import.meta.dirname, 'dist', view);

export default defineConfig({
  root: import.meta.dirname,
  base: './',
  plugins: [
    react(),
    {
      name: 'index-html',
      closeBundle: () => renameSync(resolve(outDir, `${view}.html`), resolve(outDir, 'index.html')),
    },
  ],
  build: { outDir, emptyOutDir: true, rollupOptions: { input: resolve(import.meta.dirname, `${view}.html`) } },
});
