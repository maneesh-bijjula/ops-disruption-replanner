export interface HubInfo {
  code: string;
  name: string;
  region: string;
  lat: number;
  lon: number;
  base_capacity: number;
  effective_capacity: number;
  congestion_delay_hours: number;
}

export interface ArcInfo {
  id: string;
  origin: string;
  dest: string;
  mode: 'ground' | 'air' | string;
  carrier: string;
  transit_hours: number;
  cost_usd_cents: number;
  base_capacity: number;
  effective_capacity: number;
  active: boolean;
  extra_delay_hours: number;
}

export interface OrderInfo {
  id: string;
  customer: string;
  origin: string;
  dest: string;
  units: number;
  priority: 'CRITICAL' | 'HIGH' | 'STANDARD' | string;
  revenue_cents: number;
  sla_deadline_hours: number;
  late_penalty_per_hr_cents: number;
  cold_chain: boolean;
  assigned_path: string[];
  assigned_arc_ids: string[];
  assigned_mode: string;
  assigned_eta_hours: number;
}

export interface DisruptionItem {
  id: string;
  kind: string;
  severity: string;
  title: string;
  source_text: string;
  affected_hub: string;
  affected_arc_id: string;
  affected_vehicle_id: string;
  delay_hours: number;
  capacity_pct_remaining: number;
  citations: Array<{ field: string; quote: string }>;
  confidence: number;
  prompt_injection_flagged: boolean;
  active: boolean;
  created_at: string;
}

export interface AssignmentItem {
  order_id: string;
  customer: string;
  priority: string;
  units: number;
  origin: string;
  dest: string;
  status: 'rerouted' | 'unchanged' | 'deferred' | string;
  hubs: string[];
  arc_ids: string[];
  prev_arc_ids: string[];
  mode: string;
  eta_hours: number;
  sla_deadline_hours: number;
  late_hours: number;
  total_cost_cents: number;
  changed: boolean;
}

export interface PlanItem {
  id: string;
  status: 'draft' | 'approved' | 'rejected' | 'rolled_back' | string;
  solver_status: string;
  solve_time_ms: number;
  optimality_gap_pct: number;
  baseline_cost_cents: number;
  greedy_cost_cents: number;
  optimal_cost_cents: number;
  savings_vs_baseline_cents: number;
  savings_vs_greedy_cents: number;
  sla_breaches_baseline: number;
  sla_breaches_greedy: number;
  sla_breaches_optimal: number;
  orders_rerouted: number;
  orders_dropped: number;
  weights: {
    sla_penalty_multiplier: number;
    expedite_cost_multiplier: number;
    churn_penalty_cents: number;
    allow_expedited_air: boolean;
  };
  assignments: AssignmentItem[];
  binding_constraints: Array<{ resource: string; used: number; capacity: number; utilization_pct: number }>;
  created_by: string;
  approved_by: string;
  created_at: string;
}

export interface NetworkData {
  db_dialect: string;
  hubs: HubInfo[];
  arcs: ArcInfo[];
  vehicles: Array<{ id: string; carrier: string; home_hub: string; mode: string; capacity_units: number; available: boolean }>;
  orders: OrderInfo[];
  disruptions: DisruptionItem[];
  latest_plan: PlanItem | null;
  plans: PlanItem[];
}

export interface AuditItem {
  id: string;
  event_type: string;
  actor: string;
  entity_id: string;
  summary: string;
  created_at: string;
}
