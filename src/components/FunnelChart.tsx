import React from "react";
import { DashboardData } from "@/utils/fetchData";

type FunnelNodeProps = {
  x: number;
  y: number;
  w: number;
  h: number;
  label: string;
  value: number;
  color: string;
  denominator: number;
};

const FunnelNode = ({ x, y, w, h, label, value, color, denominator }: FunnelNodeProps) => {
  const percent = denominator > 0 ? ((value / denominator) * 100).toFixed(1) : "0.0";

  return (
  <g>
    <rect x={x} y={y} width={w} height={h} fill={color} rx={4} />
    <text x={x + w / 2} y={y + h / 2 - 8} fill="#fff" fontSize={14} fontWeight="bold" textAnchor="middle" dominantBaseline="middle">
      {label}
    </text>
    <text x={x + w / 2} y={y + h / 2 + 12} fill="rgba(255,255,255,0.7)" fontSize={12} textAnchor="middle" dominantBaseline="middle">
      {value.toLocaleString()} ({percent}%)
    </text>
  </g>
  );
};

export default function FunnelChart({ data, avgScore }: { data: DashboardData["funnel"], avgScore: number }) {
  const { totalCalls, connected, didNotConnect, notInterested, uncertain, qualified } = data;

  const width = 940;
  const height = 360;
  
  // Dimensions
  const boxWidth = 200;
  const gap = 8;
  const startX = 20;
  const totalY = 25;
  const maxH = height - 50; // 250

  // Calculate Heights based on values
  // We want to scale them relative to maxH
  // but if the total isn't exact, we scale by totalCalls.
  // Enforce a minimum height of 40 so labels and percentages always fit.
  const scale = (val: number) => Math.max((val / totalCalls) * maxH, 40);

  const hTotal = scale(totalCalls);
  const hConnected = scale(connected);
  const hDidNotConnect = scale(didNotConnect);

  // Stage 1
  const x1 = startX;
  const y1 = totalY;

  // Stage 2
  const x2 = startX + boxWidth + 150; // 370
  // Connected is top
  const y2Conn = y1;
  // Did not connect is bottom
  const y2Dnc = y2Conn + hConnected + gap;

  // Stage 3
  const x3 = x2 + boxWidth + 150; // 720
  // Ensure that Stage 3 sum matches Connected visually, ignoring gap for now or factoring it in
  // Let's base them on the actual scale
  const hNI = scale(notInterested);
  const hUnc = scale(uncertain);
  const hQual = scale(qualified);

  const y3NI = y2Conn;
  const y3Unc = y3NI + hNI + gap;
  const y3Qual = y3Unc + hUnc + gap;

  // Proportional heights for link start points to prevent overflowing parent boxes
  const sumStage2 = connected + didNotConnect || 1;
  const propConn = (connected / sumStage2) * hTotal;
  const propDnc = (didNotConnect / sumStage2) * hTotal;

  const sumStage3 = notInterested + uncertain + qualified || 1;
  const propNI = (notInterested / sumStage3) * hConnected;
  const propUnc = (uncertain / sumStage3) * hConnected;
  const propQual = (qualified / sumStage3) * hConnected;

  const leftY2Unc = y2Conn + propNI;
  const leftY2Qual = leftY2Unc + propUnc;

  // Paths
  const createPath = (sx: number, sy: number, sh: number, ex: number, ey: number, eh: number) => {
    const cx = (sx + ex) / 2;
    return `M ${sx} ${sy} C ${cx} ${sy}, ${cx} ${ey}, ${ex} ${ey} L ${ex} ${ey + eh} C ${cx} ${ey + eh}, ${cx} ${sy + sh}, ${sx} ${sy + sh} Z`;
  };

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-auto" preserveAspectRatio="xMidYMid meet">
      
      {/* Links Stage 1 -> Stage 2 */}
      <path d={createPath(x1 + boxWidth, y1, propConn, x2, y2Conn, hConnected)} fill="#FFC700" opacity={0.2} />
      <path d={createPath(x1 + boxWidth, y1 + propConn, propDnc, x2, y2Dnc, hDidNotConnect)} fill="#a3a3a3" opacity={0.15} />

      {/* Links Stage 2 -> Stage 3 */}
      {/* For connected to splits, we need to map the starting Y positions dynamically from within the connected box */}
      <path d={createPath(x2 + boxWidth, y2Conn, propNI, x3, y3NI, hNI)} fill="#ff3b3b" opacity={0.2} />
      <path d={createPath(x2 + boxWidth, leftY2Unc, propUnc, x3, y3Unc, hUnc)} fill="#ff7700" opacity={0.2} />
      <path d={createPath(x2 + boxWidth, leftY2Qual, propQual, x3, y3Qual, hQual)} fill="#00d26a" opacity={0.2} />

      {/* Stage 1 */}
      <FunnelNode x={x1} y={y1} w={boxWidth} h={hTotal} label="Unique Calls" value={totalCalls} color="#FFC700" denominator={totalCalls} />

      {/* Stage 2 */}
      <FunnelNode x={x2} y={y2Conn} w={boxWidth} h={hConnected} label="Connected" value={connected} color="#FFC700" denominator={totalCalls} />
      <FunnelNode x={x2} y={y2Dnc} w={boxWidth} h={hDidNotConnect} label="Did Not Connect" value={didNotConnect} color="#333333" denominator={totalCalls} />

      {/* Stage 3 */}
      <FunnelNode x={x3} y={y3NI} w={boxWidth} h={hNI} label="Not Interested" value={notInterested} color="#ff3b3b" denominator={connected} />
      <FunnelNode x={x3} y={y3Unc} w={boxWidth} h={hUnc} label="Uncertain" value={uncertain} color="#ff7700" denominator={connected} />
      <FunnelNode x={x3} y={y3Qual} w={boxWidth} h={hQual} label="Qualified" value={qualified} color="#00d26a" denominator={connected} />

      {/* Avg Qualified Score Card */}
      <g transform={`translate(${x3}, ${height - 50})`}>
        <rect x={0} y={0} width={boxWidth} height={42} fill="#1a1a1a" stroke="#262626" strokeWidth={1} rx={6} />
        <text x={12} y={21} fill="#a3a3a3" fontSize={10} fontWeight="bold" textAnchor="start" dominantBaseline="middle">
          AVG QUALIFIED SCORE:
        </text>
        <text x={boxWidth - 12} y={21} fill="#00d26a" fontSize={16} fontWeight="bold" textAnchor="end" dominantBaseline="middle">
          {avgScore}%
        </text>
      </g>
      
    </svg>
  );
}
