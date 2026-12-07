import { defineConfig } from "vite";

export default defineConfig({
  server: {
    proxy: {
      "/health": "http://127.0.0.1:5100",
      "/room": { target: "http://127.0.0.1:5100", ws: true }
    }
  }
});
