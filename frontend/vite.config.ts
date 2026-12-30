import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Add the TLS front's host name via GANTRY_ALLOWED_HOSTS (comma-separated), for example
    // GANTRY_ALLOWED_HOSTS=gantry.example.com (placeholder: use the real name). Dev server only; production
    // serves a static build behind the proxy.
    allowedHosts: [
      'nebulus',
      'nebulus.local',
      ...(process.env.GANTRY_ALLOWED_HOSTS || '').split(',').map((h) => h.trim()).filter(Boolean),
    ],
    proxy: {
      // Override with GANTRY_API_PROXY (e.g. http://localhost:<backend-port>) for native installs.
      '/api': process.env.GANTRY_API_PROXY || 'http://172.17.0.1:8000',
    },
  },
})
