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
  assigned_vehicle_id: string;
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
  cold_chain?: boolean;
  vehicle_id?: string;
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
  vehicles: Array<{ id: string; carrier: string; home_hub: string; mode: string; capacity_units: number; max_shift_hours: number; available: boolean; reefer: boolean }>;
  orders: OrderInfo[];
  disruptions: DisruptionItem[];
  latest_plan: PlanItem | null;
  plans: PlanItem[];
}

export interface ParetoPoint {
  sla_penalty_multiplier: number;
  solver_status: string;
  solve_time_ms: number;
  total_cost_cents: number;
  transport_cost_cents: number;
  sla_penalty_cents: number;
  sla_breaches: number;
  orders_rerouted: number;
  orders_dropped: number;
  pareto_optimal: boolean;
}

export interface EvalReport {
  total_cases: number;
  clean_cases: number;
  injection_cases: number;
  kind_exact_match_pct: number;
  entity_exact_match_pct: number;
  citation_grounding_pct: number;
  injection_block_pct: number;
  false_positive_rate_pct: number;
  cases: Array<{
    id: string;
    type: string;
    passed: boolean;
    expected_kind?: string;
    predicted_kind: string;
    entity_match?: boolean;
    citations: number;
    text: string;
  }>;
}

export interface AuditItem {
  id: string;
  event_type: string;
  actor: string;
  entity_id: string;
  summary: string;
  created_at: string;
}

export interface RiskSimulation {
  plan_id: string;
  trials: number;
  volatility: string;
  seed: number;
  deterministic_cost_cents: number;
  deterministic_breaches: number;
  expected_breaches: number;
  prob_no_new_breaches_pct: number;
  mean_cost_cents: number;
  p50_cost_cents: number;
  p90_cost_cents: number;
  p95_cost_cents: number;
  p99_cost_cents: number;
  cvar95_cost_cents: number;
  tail_spread_cents: number;
  histogram: Array<{ min_cents: number; max_cents: number; count: number; is_tail: boolean }>;
  top_risk_orders: Array<{
    order_id: string;
    customer: string;
    priority: string;
    breach_prob_pct: number;
    expected_late_hours: number;
    worst_late_hours: number;
    tail_penalty_risk_cents: number;
  }>;
}

export interface DiagnosticsReport {
  plan_id: string;
  base_status: string;
  base_cost_cents: number;
  base_breaches: number;
  base_deferred: number;
  binding_count: number;
  proposals: Array<{
    id: string;
    category: string;
    action: string;
    detail: string;
    new_status: string;
    cost_saved_cents: number;
    breaches_avoided: number;
    deferred_avoided: number;
    solve_time_ms: number;
  }>;
}

export interface WaveReplayReport {
  wave_count: number;
  total_cumulative_churn: number;
  final_cost_cents: number;
  final_breaches: number;
  waves: Array<{
    wave: number;
    t_label: string;
    event: string;
    solver_status: string;
    solve_time_ms: number;
    optimal_cost_cents: number;
    savings_vs_greedy_cents: number;
    sla_breaches: number;
    orders_rerouted: number;
    orders_dropped: number;
    cumulative_churn: number;
  }>;
}

export interface OutboxItem {
  id: string;
  plan_id: string;
  idempotency_key: string;
  event_type: string;
  status: 'pending' | 'delivered' | 'dead_letter' | string;
  attempts: number;
  last_error: string;
  signature_sha256: string;
  next_retry_at: string;
  created_at: string;
  delivered_at: string;
  payload: Record<string, unknown>;
}

export interface OutboxResponse {
  items: OutboxItem[];
  pending_count: number;
  delivered_count: number;
  dead_letter_count: number;
  webhook_configured: boolean;
}
