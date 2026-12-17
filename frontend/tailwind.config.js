/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{vue,ts}",
    "./node_modules/frappe-ui/src/components/**/*.{vue,js,ts}",
  ],
  theme: {
    extend: {
      colors: {
        mc: {
          primary: "#1b1938",
          "primary-deep": "#0e0c1f",
          "primary-soft": "#f4f1fc",
          "violet-soft": "#c9b4fa",
          "violet-tint": "#f5f0ff",
          "teal-deep": "#0e3030",
          "teal-mid": "#155555",
          "teal-soft": "#edf5f5",
          canvas: "#ffffff",
          "canvas-soft": "#fafaf8",
          hairline: "#e8e4dd",
          "hairline-subtle": "#f1eee8",
          "hairline-dark": "#3f3a52",
          ink: "#292827",
          "ink-mute": "#73706d",
          "ink-faint": "#9a9794",
          danger: "#9f2c2c",
          "danger-soft": "#fdf2f2",
          "danger-border": "#ecc6c6",
        },
      },
      fontFamily: {
        sans: [
          '"Inter Variable"',
          "Inter",
          "-apple-system",
          "BlinkMacSystemFont",
          '"Segoe UI"',
          "system-ui",
          "sans-serif",
        ],
        mono: ['"IBM Plex Mono"', "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      fontWeight: {
        body: "460",
        display: "540",
        cap: "600",
      },
      boxShadow: {
        "mc-1": "0 1px 3px rgba(0, 0, 0, 0.08)",
        "mc-2": "0 8px 24px rgba(0, 0, 0, 0.12)",
      },
    },
  },
  plugins: [],
};
