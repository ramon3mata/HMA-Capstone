import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  base: './',
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        headers: process.env.VALENTINA_OPERATOR_TOKEN
          ? { Authorization: `Bearer ${process.env.VALENTINA_OPERATOR_TOKEN}` } : {},
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
      '/bridge': {
        target: 'http://127.0.0.1:3002',
        changeOrigin: true,
        headers: process.env.VALENTINA_BRIDGE_TOKEN
          ? { Authorization: `Bearer ${process.env.VALENTINA_BRIDGE_TOKEN}` } : {},
        rewrite: (path) => path.replace(/^\/bridge/, ''),
      },
    },
  },
});
