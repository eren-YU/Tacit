import React from "react";
import type { GraphicKind } from "../../types/api";

export interface MiniGraphicProps {
  kind: GraphicKind;
  colorVar: string;
}

export const MiniGraphic: React.FC<MiniGraphicProps> = ({ kind, colorVar }) => {
  switch (kind) {
    case "gates":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {["G1", "G2", "G3", "G4", "G5", "G6", "G7"].map((g, i) => (
            <g key={g}>
              {i < 6 && (
                <line
                  x1={22 + i * 38}
                  y1="18"
                  x2={52 + i * 38}
                  y2="18"
                  stroke="var(--line-strong)"
                  strokeWidth="1"
                />
              )}
              <circle cx={18 + i * 38} cy="18" r="6" fill="var(--ok)" opacity={0.85 + i * 0.02} />
              <text
                x={18 + i * 38}
                y="38"
                textAnchor="middle"
                fill="var(--ink-3)"
                fontFamily="var(--font-mono)"
                fontSize="9"
              >
                {g}
              </text>
            </g>
          ))}
          <rect x="262" y="10" width="2" height="16" rx="1" fill={colorVar} />
        </svg>
      );
    case "pulses": {
      const hs = [14, 16, 18, 19, 22, 24, 25, 27, 29, 31, 32, 35, 36, 38, 39, 40];
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {hs.map((h, i) => (
            <rect
              key={i}
              x={4 + i * 17}
              y={42 - h}
              width="10"
              height={h}
              rx="2"
              fill={i < 13 ? colorVar : "var(--line-strong)"}
              opacity={i < 13 ? 0.52 + i * 0.036 : 0.7}
            />
          ))}
        </svg>
      );
    }
    case "funnel":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="2" y="6" width="110" height="10" rx="5" fill="var(--line-strong)" />
          <rect x="2" y="6" width="66" height="10" rx="5" fill="var(--ink-3)" opacity="0.55" />
          <text x="122" y="15" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="9">
            V1 DRIFT
          </text>
          <rect x="2" y="26" width="204" height="10" rx="5" fill={colorVar} opacity="0.22" />
          <rect x="2" y="26" width="204" height="10" rx="5" stroke={colorVar} strokeWidth="1" />
          <rect x="2" y="26" width="160" height="10" rx="5" fill={colorVar} />
          <text x="216" y="35" fill={colorVar} fontFamily="var(--font-mono)" fontSize="9" fontWeight="600">
            V2 PASS
          </text>
        </svg>
      );
    case "scale":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <line x1="8" y1="26" x2="272" y2="26" stroke="var(--line-strong)" strokeWidth="1" />
          {[0, 1, 2, 3, 4, 5, 6, 7, 8].map((i) => (
            <line
              key={i}
              x1={12 + i * 32}
              y1={i % 2 === 0 ? 18 : 22}
              x2={12 + i * 32}
              y2="30"
              stroke="var(--ink-3)"
              strokeWidth="1"
            />
          ))}
          <circle cx="140" cy="26" r="7" fill={colorVar} />
          <circle cx="140" cy="26" r="13" stroke={colorVar} strokeWidth="1" opacity="0.35" />
          <text x="140" y="9" textAnchor="middle" fill={colorVar} fontFamily="var(--font-mono)" fontSize="9.5">
            LOCKED ANCHOR
          </text>
        </svg>
      );
    case "drop":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="0" y="24" width="280" height="18" rx="4" fill="var(--ok)" opacity="0.1" />
          <line
            x1="0"
            y1="24"
            x2="280"
            y2="24"
            stroke="var(--ok)"
            strokeDasharray="3 3"
            strokeWidth="1"
            opacity="0.55"
          />
          <path d="M 8 8 C 66 8, 92 10, 128 22 C 160 33, 210 35, 272 36" stroke={colorVar} strokeWidth="2.2" strokeLinecap="round" />
          <circle cx="8" cy="8" r="4" fill="var(--ink-3)" />
          <circle cx="272" cy="36" r="4.5" fill="var(--ok)" />
        </svg>
      );
    case "ramp":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <path d="M 4 38 Q 62 34, 96 22 T 188 12 T 276 8 L 276 42 L 4 42 Z" fill={colorVar} opacity="0.14" />
          <path d="M 4 38 Q 62 34, 96 22 T 188 12 T 276 8" stroke={colorVar} strokeWidth="2" strokeLinecap="round" />
          <circle cx="132" cy="18" r="3.5" fill={colorVar} />
          <circle cx="276" cy="8" r="4" fill={colorVar} />
        </svg>
      );
    case "scatter": {
      const pts: [number, number][] = [
        [16, 12], [40, 30], [64, 14], [88, 28], [112, 9], [136, 34], [160, 18], [184, 31],
        [204, 13], [32, 21], [100, 21], [174, 10], [194, 25], [76, 36], [150, 27], [124, 20],
      ];
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {pts.map(([x, y], i) => (
            <circle key={i} cx={x} cy={y} r={i % 3 === 0 ? 4 : 2.8} fill={colorVar} opacity={0.48 + (i % 4) * 0.15} />
          ))}
          <line x1="216" y1="8" x2="216" y2="36" stroke="var(--line-strong)" strokeDasharray="2 2" strokeWidth="1" />
          <text x="274" y="25" textAnchor="end" fill={colorVar} fontFamily="var(--font-mono)" fontSize="9.5" fontWeight="600">
            DUP 0.0%
          </text>
        </svg>
      );
    }
    case "branches":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <path d="M 18 22 C 74 22, 92 8, 172 8 L 260 8" stroke={colorVar} strokeWidth="1.8" />
          <path d="M 18 22 L 260 22" stroke="var(--trk-0)" strokeWidth="1.8" />
          <path d="M 18 22 C 74 22, 92 36, 172 36 L 260 36" stroke="var(--trk-2)" strokeWidth="1.8" />
          <circle cx="18" cy="22" r="4.5" fill="var(--ink)" />
          <circle cx="260" cy="8" r="4" fill={colorVar} />
          <circle cx="260" cy="22" r="4" fill="var(--trk-0)" />
          <circle cx="260" cy="36" r="4" fill="var(--trk-2)" />
          <text x="242" y="6" textAnchor="end" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="8.5">M1</text>
          <text x="242" y="19" textAnchor="end" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="8.5">M2</text>
          <text x="242" y="34" textAnchor="end" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="8.5">M3</text>
        </svg>
      );
    case "stamps":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {[0, 1, 2].map((i) => (
            <g key={i}>
              <rect
                x={6 + i * 68}
                y="8"
                width="58"
                height="28"
                rx="6"
                fill="var(--ok)"
                opacity="0.14"
                stroke="var(--ok)"
                strokeWidth="1"
              />
              <text
                x={35 + i * 68}
                y="26"
                textAnchor="middle"
                fill="var(--ok)"
                fontFamily="var(--font-mono)"
                fontSize="9.5"
                fontWeight="600"
              >
                PASS
              </text>
            </g>
          ))}
          <rect
            x="210"
            y="8"
            width="64"
            height="28"
            rx="6"
            fill="var(--line)"
            stroke="var(--line-strong)"
            strokeDasharray="3 2"
            strokeWidth="1"
          />
          <text x="242" y="26" textAnchor="middle" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="9">
            RETIRED
          </text>
        </svg>
      );
    case "deck":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {[0, 1, 2, 3, 4, 5, 6].map((i) => (
            <g key={i}>
              <rect
                x={4 + i * 39}
                y="8"
                width="32"
                height="26"
                rx="4"
                fill={i === 2 ? colorVar : "var(--card)"}
                opacity={i === 2 ? 0.25 : 0.9}
                stroke={i === 2 ? colorVar : "var(--line-strong)"}
                strokeWidth="1"
              />
              <line x1={10 + i * 39} y1="16" x2={28 + i * 39} y2="16" stroke="var(--ink-3)" strokeWidth="1.2" opacity="0.6" />
              <line x1={10 + i * 39} y1="22" x2={22 + i * 39} y2="22" stroke="var(--ink-3)" strokeWidth="1" opacity="0.4" />
            </g>
          ))}
        </svg>
      );
    case "slash":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="2" y="8" width="268" height="10" rx="5" fill="var(--danger)" opacity="0.28" />
          <text x="270" y="16" textAnchor="end" fill="var(--danger)" fontFamily="var(--font-mono)" fontSize="8.5">
            APPT $518
          </text>
          <rect x="2" y="26" width="38" height="10" rx="5" fill="var(--ok)" />
          <text x="48" y="34" fill="var(--ok)" fontFamily="var(--font-mono)" fontSize="9.5" fontWeight="600">
            REAL $70.61 (-86%)
          </text>
        </svg>
      );
    case "merge":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          {[6, 14, 22, 30, 38].map((y, i) => (
            <path
              key={y}
              d={`M 10 ${y} C 90 ${y}, 115 22, 185 22 L 266 22`}
              stroke={i === 2 ? colorVar : "var(--line-strong)"}
              strokeWidth={i === 2 ? 2 : 1.1}
            />
          ))}
          <circle cx="185" cy="22" r="5" fill={colorVar} />
          <circle cx="266" cy="22" r="4" fill="var(--ok)" />
        </svg>
      );
    case "gap":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <line x1="8" y1="22" x2="272" y2="22" stroke="var(--line-strong)" strokeWidth="1" />
          <line x1="136" y1="22" x2="260" y2="22" stroke={colorVar} strokeWidth="3" strokeLinecap="round" />
          <circle cx="136" cy="22" r="5.5" fill="var(--ink-3)" />
          <circle cx="260" cy="22" r="6" fill="var(--ok)" />
          <text x="198" y="13" textAnchor="middle" fill={colorVar} fontFamily="var(--font-mono)" fontSize="9.5">
            Δ +0.472
          </text>
        </svg>
      );
    case "diff":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="2" y="4" width="276" height="16" rx="4" fill="var(--danger-soft)" />
          <text x="10" y="15" fill="var(--danger)" fontFamily="var(--font-mono)" fontSize="9.5">
            - name: /^start$/i   (false negative)
          </text>
          <rect x="2" y="24" width="276" height="16" rx="4" fill="var(--ok-soft)" />
          <text x="10" y="35" fill="var(--ok)" fontFamily="var(--font-mono)" fontSize="9.5">
            + locator(&apos;#start&apos;)  (0-tok 0.917)
          </text>
        </svg>
      );
    case "breaker":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="2" y="14" width="276" height="16" rx="8" fill="var(--line)" />
          <rect x="2" y="14" width="266" height="16" rx="8" fill={colorVar} opacity="0.28" />
          <line x1="202" y1="6" x2="202" y2="38" stroke="var(--danger)" strokeWidth="2" />
          <text x="194" y="11" textAnchor="end" fill="var(--danger)" fontFamily="var(--font-mono)" fontSize="8.5">
            BREAKER 70%
          </text>
          <text x="10" y="25" fill="var(--ink)" fontFamily="var(--font-mono)" fontSize="9">
            64/66 PASSED → ARCHIVED
          </text>
        </svg>
      );
    case "sync":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="4" y="10" width="52" height="24" rx="6" stroke="var(--line-strong)" strokeWidth="1" />
          <text x="30" y="25" textAnchor="middle" fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="9">
            CLOUD
          </text>
          <path d="M 64 22 L 210 22" stroke={colorVar} strokeWidth="2" strokeDasharray="5 4" />
          <circle cx="138" cy="22" r="4" fill={colorVar} />
          <rect x="218" y="10" width="58" height="24" rx="6" fill={colorVar} opacity="0.16" stroke={colorVar} strokeWidth="1" />
          <text x="247" y="25" textAnchor="middle" fill={colorVar} fontFamily="var(--font-mono)" fontSize="9">
            LOCAL ✓
          </text>
        </svg>
      );
    case "lock":
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <rect x="2" y="12" width="276" height="20" rx="10" fill="var(--ok-soft)" stroke="var(--ok)" strokeWidth="1" />
          <text x="14" y="25" fill="var(--ok)" fontFamily="var(--font-mono)" fontSize="9.5" fontWeight="600">
            SHA256 828d2b7c…ddb401 · 134 / 134 LOCKED
          </text>
        </svg>
      );
    default:
      return (
        <svg viewBox="0 0 280 44" fill="none" aria-hidden="true" focusable="false">
          <line x1="0" y1="22" x2="280" y2="22" stroke={colorVar} strokeWidth="2" />
        </svg>
      );
  }
};
