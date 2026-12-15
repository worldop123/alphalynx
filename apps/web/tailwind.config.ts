import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}", "../../packages/ui/src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        lynx: {
          bg: "#0A0B0F",
          cyan: "#00E5FF",
          purple: "#7C3AED",
          profit: "#16C784",
          loss: "#EA3943",
        },
      },
    },
  },
  plugins: [],
};

export default config;
