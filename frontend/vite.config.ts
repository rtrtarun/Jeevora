import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// VITE_BASE is the sub-path of a GitHub Pages site (for example /Jeevora/); it is unset for local runs and Docker.
export default defineConfig({
  base: process.env.VITE_BASE ?? '/',
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://localhost:8080',
    },
  },
});
