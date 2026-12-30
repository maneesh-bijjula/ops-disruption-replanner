import { useMemo, useState } from 'react';
import type { ArcInfo, HubInfo, PlanItem } from '../types';

interface Props {
  hubs: HubInfo[];
  arcs: ArcInfo[];
  plan: PlanItem | null;
}

// Project US hub lat/lon cleanly into an 820×380 SVG viewport.
function project(lat: number, lon: number): [number, number] {
  const minLon = -126.5;
  const maxLon = -69.5;
  const minLat = 28.0;
  const maxLat = 50.5;
  const x = 50 + ((lon - minLon) / (maxLon - minLon)) * 720;
  const y = 340 - ((lat - minLat) / (maxLat - minLat)) * 290;
  return [x, y];
}

export function NetworkMap({ hubs, arcs, plan }: Props) {
  const [hovered, setHovered] = useState<string | null>(null);

  const hubCoords = useMemo(() => {
    const m = new Map<string, [number, number]>();
    for (const h of hubs) m.set(h.code, project(h.lat, h.lon));
    return m;
  }, [hubs]);

  const reroutedArcIds = useMemo(() => {
    const s = new Set<string>();
    if (!plan) return s;
    for (const a of plan.assignments) {
      if (a.changed) {
        for (const aid of a.arc_ids) s.add(aid);
      }
    }
    return s;
  }, [plan]);

  const usedUnitsByArc = useMemo(() => {
    const m = new Map<string, number>();
    if (!plan) return m;
    for (const a of plan.assignments) {
      for (const aid of a.arc_ids) m.set(aid, (m.get(aid) ?? 0) + a.units);
    }
    return m;
  }, [plan]);

  const hoveredArc = arcs.find((a) => a.id === hovered);
  const hoveredHub = hubs.find((h) => h.code === hovered);

  return (
    <div className="relative rounded-xl border border-slate-800 bg-[#060a12] p-3">
      <svg viewBox="0 0 820 380" className="h-[310px] w-full select-none" role="img" aria-label="US freight hub disruption and CP-SAT reroute network map">
        <defs>
          <pattern id="grid" width="32" height="32" patternUnits="userSpaceOnUse">
            <path d="M 32 0 L 0 0 0 32" fill="none" stroke="#1e293b" strokeWidth="0.5" strokeOpacity="0.45" />
          </pattern>
        </defs>
        <rect width="820" height="380" fill="url(#grid)" rx="8" />

        {/* Stylized US outline silhouette */}
        <path
          d="M 85 78 L 210 66 L 340 70 L 490 78 L 625 90 L 728 74 L 748 118 L 716 175 L 672 248 L 642 325 L 598 320 L 570 282 L 495 292 L 420 330 L 350 304 L 265 292 L 170 278 L 92 225 L 72 152 Z"
          fill="#0d1626"
          stroke="#253650"
          strokeWidth="1.2"
          fillOpacity="0.72"
        />

        {/* Arcs */}
        {arcs.map((arc) => {
          const p1 = hubCoords.get(arc.origin);
          const p2 = hubCoords.get(arc.dest);
          if (!p1 || !p2) return null;
          const isClosed = !arc.active || arc.effective_capacity <= 0;
          const isReroute = reroutedArcIds.has(arc.id);
          const isAir = arc.mode === 'air';
          const mx = (p1[0] + p2[0]) / 2;
          const my = (p1[1] + p2[1]) / 2 - (isAir ? 36 : -6);
          const d = `M ${p1[0]} ${p1[1]} Q ${mx} ${my} ${p2[0]} ${p2[1]}`;

          let stroke = '#334155';
          let width = 1.4;
          let dash = isAir ? '5 4' : undefined;
          let opacity = 0.55;
          if (isClosed) {
            stroke = '#fb7185';
            width = 2.8;
            dash = '6 4';
            opacity = 0.95;
          } else if (isReroute && isAir) {
            stroke = '#38bdf8';
            width = 2.6;
            dash = '6 3';
            opacity = 0.95;
          } else if (isReroute) {
            stroke = '#34d399';
            width = 2.6;
            opacity = 0.95;
          } else if (isAir) {
            stroke = '#475569';
            opacity = 0.28;
          }
          if (hovered === arc.id) {
            width += 1.4;
            opacity = 1;
          }

          return (
            <g key={arc.id} onMouseEnter={() => setHovered(arc.id)} onMouseLeave={() => setHovered(null)} className="cursor-pointer">
              <path d={d} fill="none" stroke="transparent" strokeWidth={10} />
              <path d={d} fill="none" stroke={stroke} strokeWidth={width} strokeDasharray={dash} strokeOpacity={opacity} strokeLinecap="round" />
              {isClosed && (
                <g transform={`translate(${mx}, ${my - 10})`}>
                  <rect x={-23} y={-8} width={46} height={13} rx={3} fill="#060a12" fillOpacity={0.9} stroke="#fb7185" strokeOpacity={0.5} strokeWidth={0.7} />
                  <text y={1.5} textAnchor="middle" fill="#fda4af" fontSize="8.5" fontWeight="700" fontFamily="monospace">
                    CLOSED
                  </text>
                </g>
              )}
            </g>
          );
        })}

        {/* Hubs */}
        {hubs.map((h) => {
          const coord = hubCoords.get(h.code);
          if (!coord) return null;
          const congested = h.congestion_delay_hours > 0;
          return (
            <g
              key={h.code}
              transform={`translate(${coord[0]}, ${coord[1]})`}
              onMouseEnter={() => setHovered(h.code)}
              onMouseLeave={() => setHovered(null)}
              className="cursor-pointer"
            >
              {congested && <circle r={18} fill="#f59e0b" fillOpacity={0.14} stroke="#f59e0b" strokeOpacity={0.65} strokeDasharray="3 2" />}
              <circle r={9.5} fill="#0b1220" stroke={congested ? '#fbbf24' : '#22d3ee'} strokeWidth={2.2} />
              <circle r={3.2} fill={congested ? '#fbbf24' : '#22d3ee'} />
              <text y={-15} textAnchor="middle" fill="#f8fafc" fontSize="11" fontWeight="700" fontFamily="monospace">
                {h.code}
              </text>
              {congested && (
                <text y={25} textAnchor="middle" fill="#fcd34d" fontSize="9.5" fontFamily="monospace">
                  +{h.congestion_delay_hours}h
                </text>
              )}
            </g>
          );
        })}
      </svg>

      {/* Legend */}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2 text-[11px] text-slate-400">
        <div className="flex flex-wrap items-center gap-4">
          <span className="inline-flex items-center gap-1.5"><span className="h-0.5 w-4 rounded bg-rose-400" /> Disrupted / Closed</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-0.5 w-4 rounded bg-emerald-400" /> CP-SAT Ground Reroute</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-0.5 w-4 border-t-2 border-dashed border-sky-400" /> Expedited Air Backup</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full border border-amber-400 bg-amber-400/20" /> Congested Hub</span>
        </div>
        <div className="font-mono text-[10px] text-slate-300">
          {hoveredArc
            ? `${hoveredArc.id} (${hoveredArc.mode}) · ${hoveredArc.carrier} · load ${usedUnitsByArc.get(hoveredArc.id) ?? 0}/${hoveredArc.effective_capacity}u · ${hoveredArc.transit_hours + hoveredArc.extra_delay_hours}h`
            : hoveredHub
              ? `${hoveredHub.code} ${hoveredHub.name} · cap ${hoveredHub.effective_capacity}/${hoveredHub.base_capacity}u · delay +${hoveredHub.congestion_delay_hours}h`
              : 'Hover any hub or corridor to inspect capacity & delay'}
        </div>
      </div>
    </div>
  );
}
