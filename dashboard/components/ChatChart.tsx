"use client";

import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ChartSpec } from "@/lib/chat";

// Hex twins of the globals.css tokens — SVG presentation attributes don't
// reliably resolve var() across browsers.
const PALETTE = ["#17b26a", "#c9c9cf", "#f5a623", "#3ecf8e", "#f04438", "#8e8e96"];

function fmtY(v: number, f: ChartSpec["y_format"]): string {
  if (f === "pct") return `${(v * 100).toFixed(1)}%`;
  if (f === "usd") return Math.abs(v) >= 1000 ? `$${(v / 1000).toFixed(1)}k` : `$${v.toFixed(2)}`;
  return Math.abs(v) >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 0 }) : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

const tickX = (v: string) => (/^\d{4}-\d{2}-\d{2}$/.test(v) ? v.slice(5) : v);

/** Inline chart rendered from a server-built spec (see chat_tools.show_chart). */
export function ChatChart({ spec }: { spec: ChartSpec }) {
  const names = spec.series.map((s) => s.name);
  const byX = new Map<string, Record<string, number | string>>();
  spec.series.forEach((s) =>
    s.points.forEach((p) => {
      const row = byX.get(p.x) ?? { x: p.x };
      row[s.name] = p.y;
      byX.set(p.x, row);
    }),
  );
  const data = [...byX.values()];
  const single = names.length === 1;
  const common = { data, margin: { top: 6, right: 12, left: 0, bottom: 0 } };
  const axes = (
    <>
      <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
      <XAxis
        dataKey="x"
        tickFormatter={tickX}
        tick={{ fill: "#6e6e77", fontSize: 10 }}
        axisLine={false}
        tickLine={false}
        minTickGap={28}
      />
      <YAxis
        tickFormatter={(v) => fmtY(Number(v), spec.y_format)}
        tick={{ fill: "#6e6e77", fontSize: 10 }}
        axisLine={false}
        tickLine={false}
        width={56}
        domain={["auto", "auto"]}
      />
      <Tooltip
        contentStyle={{ background: "#1d1d1f", border: "1px solid #3f3f46", borderRadius: 8, fontSize: 11 }}
        labelStyle={{ color: "#9d9da6" }}
        itemStyle={{ color: "#f7f7f8" }}
        formatter={(v) => fmtY(Number(v), spec.y_format)}
      />
    </>
  );
  return (
    <div className="chat-chart" data-testid="desk-chart">
      <div className="t">{spec.title}</div>
      <div style={{ width: "100%", height: 200 }}>
        <ResponsiveContainer>
          {spec.type === "bar" ? (
            <BarChart {...common}>
              {axes}
              {names.map((n, i) => (
                <Bar key={n} dataKey={n} fill={PALETTE[i % PALETTE.length]} radius={[3, 3, 0, 0]} isAnimationActive={false}>
                  {single &&
                    data.map((d, j) => (
                      <Cell key={j} fill={Number(d[n]) < 0 ? "#f04438" : "#17b26a"} />
                    ))}
                </Bar>
              ))}
            </BarChart>
          ) : (
            <LineChart {...common}>
              {axes}
              {names.map((n, i) => (
                <Line
                  key={n}
                  type="monotone"
                  dataKey={n}
                  stroke={PALETTE[i % PALETTE.length]}
                  strokeWidth={i === 0 ? 2 : 1.5}
                  dot={false}
                  isAnimationActive={false}
                />
              ))}
            </LineChart>
          )}
        </ResponsiveContainer>
      </div>
      {!single && (
        <div className="legend">
          {names.map((n, i) => (
            <span key={n}>
              <i style={{ background: PALETTE[i % PALETTE.length] }} />
              {n}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
