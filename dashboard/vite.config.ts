import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Dev-mode only: docker serves via nginx with the same /api prefix.
    proxy: { "/api": "http://localhost:8003" },
  },
});
