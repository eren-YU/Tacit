/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        paper: "var(--bg-canvas)",
        surface: "var(--bg-surface)",
        elevated: "var(--bg-elevated)",
        ink: "var(--text-primary)",
        muted: "var(--text-secondary)",
        subtle: "var(--text-subtle)",
        line: "var(--border-hairline)",
        "line-strong": "var(--border-strong)",
        accent: "var(--accent-primary)",
        "accent-soft": "var(--accent-soft)",
        emerald: {
          ink: "var(--status-pass)",
        },
        amber: {
          ink: "var(--status-warn)",
        },
        crimson: {
          ink: "var(--status-reject)",
        },
      },
      fontFamily: {
        serif: ['"Newsreader"', '"Songti SC"', '"Noto Serif SC"', "Georgia", "serif"],
        sans: ['"Inter"', '"PingFang SC"', '"Hiragino Sans GB"', '"Microsoft YaHei"', "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono"', '"SF Mono"', "Menlo", "Monaco", "Consolas", "monospace"],
      },
      boxShadow: {
        card: "0 1px 2px rgba(12, 13, 16, 0.04), 0 8px 24px -16px rgba(12, 13, 16, 0.10)",
        drawer: "-12px 0 40px -12px rgba(12, 13, 16, 0.18)",
      },
    },
  },
  plugins: [],
};
