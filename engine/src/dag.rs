//! Whole-DAG and Parallel Multi-Deal Batch Executor (Rayon).
//!
//! Eliminates per-node Python/NumPy/FFI round-trips across 500-deal portfolio
//! rollups, deal analytics, optimizer runs, and UNL snapshot builds:
//! - Single-deal evaluation (`eval_dag_core(..., parallel_inner=true)`) uses Rayon
//!   across trial chunks inside heavy term nodes.
//! - Multi-deal batch evaluation (`eval_dags_batch_core`) uses Rayon across deals
//!   with `parallel_inner=false` so each CPU core runs an entire deal DAG from
//!   `LOSS_SOURCE` through filters, uplifts, combinations, treaty terms, and
//!   outputs strictly in L1/L2 cache with zero Python/GIL overhead.

use std::sync::Arc;

use rayon::prelude::*;
use serde::Deserialize;

use crate::terms::{
    build_trial_offsets, eval_agg_xl_parallel, eval_agg_xl_period, eval_cascading_parallel,
    eval_cascading_period, eval_event_order_filter_parallel, eval_occ_xl_parallel,
    eval_occ_xl_period, eval_quota_share_parallel, eval_quota_share_period,
    eval_surplus_share_parallel, eval_surplus_share_period, AggXlParams, EventOrderParams,
    OccXlParams, QuotaShareParams, SurplusShareParams,
};

#[derive(Debug, Clone, Deserialize)]
pub struct DagEdgePlan {
    pub source: usize,
    pub sign: f64,
    pub weight: f64,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "kind")]
pub enum DagNodeOp {
    LossSource {
        #[serde(default)]
        zero: bool,
        #[serde(default)]
        allowed_rp_ids: Option<Vec<i32>>,
        #[serde(default)]
        external_idx: Option<usize>,
    },
    ExternalStream {
        external_idx: usize,
    },
    RegionPerilFilter {
        #[serde(default)]
        allowed_rp_ids: Option<Vec<i32>>,
        #[serde(default)]
        external_idx: Option<usize>,
    },
    DateWindowFilter {
        start_day: u16,
        end_day: u16,
    },
    LossSizeFilter {
        min_loss: f64,
        #[serde(default)]
        max_loss: Option<f64>,
    },
    EventOrderFilter {
        params: EventOrderParams,
    },
    Uplift {
        factor: f64,
        additive_load: f64,
    },
    OccXl {
        params: OccXlParams,
    },
    AggXl {
        params: AggXlParams,
    },
    QuotaShare {
        params: QuotaShareParams,
    },
    SurplusShare {
        params: SurplusShareParams,
    },
    CascadingTower {
        layers: Vec<OccXlParams>,
    },
    IlwOption {
        trigger: f64,
        exhaustion: f64,
        cap: f64,
        trigger_type: String,
    },
    PassThrough {
        #[serde(default)]
        is_combination: bool,
        #[serde(default)]
        empty_is_zero: bool,
    },
}

#[derive(Debug, Clone, Deserialize)]
pub struct DagNodePlan {
    pub node_id: String,
    #[serde(default)]
    pub edges: Vec<DagEdgePlan>,
    pub op: DagNodeOp,
    #[serde(default)]
    pub keep_ann: bool,
    #[serde(default)]
    pub keep_rip: bool,
    #[serde(default)]
    pub keep_ev: bool,
    #[serde(default)]
    pub keep_mx: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DagPlan {
    pub nodes: Vec<DagNodePlan>,
}

/// Output arrays returned for a single evaluated DAG.
/// Each entry pairs `node_id` with its computed vector (only for nodes with `keep_*` set).
pub struct DagEvalOutput {
    pub annual: Vec<(String, Vec<f64>)>,
    pub rip: Vec<(String, Vec<f64>)>,
    pub events: Vec<(String, Vec<f64>)>,
    pub occurrence: Vec<(String, Vec<f64>)>,
}

#[derive(Clone)]
enum StreamRef<'a> {
    Borrowed(&'a [f64]),
    Owned(Arc<Vec<f64>>),
}

impl<'a> StreamRef<'a> {
    #[inline]
    fn as_slice(&self) -> &[f64] {
        match self {
            StreamRef::Borrowed(s) => s,
            StreamRef::Owned(v) => v.as_slice(),
        }
    }

    fn to_vec(&self) -> Vec<f64> {
        self.as_slice().to_vec()
    }
}

/// Fast O(1) region-peril membership mask.
struct RpMask {
    lut: Vec<bool>,
    extras: Vec<i32>,
}

impl RpMask {
    fn from_ids(ids: &[i32]) -> Self {
        let mut max_id: i32 = -1;
        let mut extras = Vec::new();
        for &id in ids {
            if (0..65_536).contains(&id) {
                if id > max_id {
                    max_id = id;
                }
            } else {
                extras.push(id);
            }
        }
        let mut lut = if max_id >= 0 {
            vec![false; (max_id as usize) + 1]
        } else {
            Vec::new()
        };
        for &id in ids {
            if (0..65_536).contains(&id) {
                lut[id as usize] = true;
            }
        }
        Self { lut, extras }
    }

    #[inline]
    fn contains(&self, id: i32) -> bool {
        if id >= 0 && (id as usize) < self.lut.len() {
            return self.lut[id as usize];
        }
        if !self.extras.is_empty() {
            return self.extras.contains(&id);
        }
        false
    }
}

#[inline]
fn compute_ann_only(trial_ids: &[u32], ev: &[f64], num_trials: usize) -> Vec<f64> {
    let mut ann = vec![0.0_f64; num_trials];
    for (&t, &v) in trial_ids.iter().zip(ev.iter()) {
        if t >= 1 && (t as usize) <= num_trials {
            ann[(t - 1) as usize] += v;
        }
    }
    ann
}

#[inline]
fn compute_mx_only(trial_ids: &[u32], ev: &[f64], num_trials: usize) -> Vec<f64> {
    let mut mx = vec![0.0_f64; num_trials];
    for (&t, &v) in trial_ids.iter().zip(ev.iter()) {
        if t >= 1 && (t as usize) <= num_trials {
            let slot = &mut mx[(t - 1) as usize];
            if v > *slot {
                *slot = v;
            }
        }
    }
    mx
}

fn eval_occ_xl_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    params: &OccXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut ev = vec![0.0_f64; losses.len()];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    let mut rip = vec![0.0_f64; num_trials];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            let (a, m, r) = eval_occ_xl_period(&losses[s..e], params, &mut ev[s..e]);
            ann[t] = a;
            mx[t] = m;
            rip[t] = r;
        }
    }
    (ev, ann, mx, rip)
}

fn eval_agg_xl_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    params: &AggXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut ev = vec![0.0_f64; losses.len()];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            let (a, m) = eval_agg_xl_period(&losses[s..e], params, &mut ev[s..e]);
            ann[t] = a;
            mx[t] = m;
        }
    }
    (ev, ann, mx)
}

fn eval_quota_share_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    params: &QuotaShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut ev = vec![0.0_f64; losses.len()];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            let (a, m) = eval_quota_share_period(&losses[s..e], params, &mut ev[s..e]);
            ann[t] = a;
            mx[t] = m;
        }
    }
    (ev, ann, mx)
}

fn eval_surplus_share_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    params: &SurplusShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut ev = vec![0.0_f64; losses.len()];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            let (a, m) = eval_surplus_share_period(&losses[s..e], params, &mut ev[s..e]);
            ann[t] = a;
            mx[t] = m;
        }
    }
    (ev, ann, mx)
}

fn eval_cascading_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    layers: &[OccXlParams],
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut ev = vec![0.0_f64; losses.len()];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    let mut rip = vec![0.0_f64; num_trials];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            let (a, m, r) = eval_cascading_period(&losses[s..e], layers, &mut ev[s..e]);
            ann[t] = a;
            mx[t] = m;
            rip[t] = r;
        }
    }
    (ev, ann, mx, rip)
}

fn eval_event_order_filter_seq(
    offsets: &[usize],
    losses: &[f64],
    num_trials: usize,
    params: &EventOrderParams,
) -> Vec<f64> {
    let mut out = vec![0.0_f64; losses.len()];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        let mut rank = 0usize;
        for i in s..e {
            let g = losses[i];
            if g > 0.0 && g >= params.min_loss_threshold {
                rank += 1;
                let in_max = params.max_order.map(|m| rank <= m).unwrap_or(true);
                if rank >= params.min_order && in_max {
                    out[i] = g;
                }
            }
        }
    }
    out
}

/// Native Rust ILW Option evaluator matching `slice_runner.py` bit-for-bit across all 4 trigger types.
#[allow(clippy::too_many_arguments)]
fn eval_ilw_option(
    subject: &[f64],
    trial_ids: &[u32],
    day_of_year: &[u16],
    event_ids: &[u64],
    offsets: &[usize],
    trials_sorted: bool,
    num_trials: usize,
    trigger: f64,
    exhaustion: f64,
    cap: f64,
    trigger_type: &str,
    want_mx: bool,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let n = subject.len();
    let mut ev = vec![0.0_f64; n];
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = if want_mx {
        vec![0.0_f64; num_trials]
    } else {
        Vec::new()
    };

    let ttype = trigger_type.to_ascii_uppercase();
    if cap <= 0.0 {
        return (ev, ann, mx);
    }
    if n == 0 {
        if ttype == "AGGREGATE" && exhaustion <= trigger && trigger <= 0.0 {
            ann.fill(cap);
        }
        return (ev, ann, mx);
    }

    if ttype == "PRO_RATA" && exhaustion > trigger {
        let denom = exhaustion - trigger;
        if trials_sorted {
            let mut local_idx: Vec<usize> = Vec::new();
            for t in 0..num_trials {
                let s = offsets[t];
                let e = offsets[t + 1];
                if s >= e {
                    continue;
                }
                let span = e - s;
                let mut used = 0.0_f64;
                let mut max_v = 0.0_f64;
                if span == 1 {
                    let raw = ((subject[s] - trigger) / denom).clamp(0.0, 1.0) * cap;
                    let pay = raw.min(cap);
                    ev[s] = pay;
                    used = pay;
                    max_v = pay;
                } else {
                    local_idx.clear();
                    local_idx.extend(s..e);
                    local_idx.sort_unstable_by(|&a, &b| {
                        day_of_year[a]
                            .cmp(&day_of_year[b])
                            .then_with(|| event_ids[a].cmp(&event_ids[b]))
                            .then_with(|| a.cmp(&b))
                    });
                    for &idx in &local_idx {
                        let raw = ((subject[idx] - trigger) / denom).clamp(0.0, 1.0) * cap;
                        let rem = (cap - used).max(0.0);
                        let pay = raw.min(rem);
                        ev[idx] = pay;
                        used += pay;
                        if pay > max_v {
                            max_v = pay;
                        }
                    }
                }
                ann[t] = used;
                if want_mx {
                    mx[t] = max_v;
                }
            }
        } else {
            let mut order: Vec<usize> = (0..n).collect();
            order.sort_unstable_by(|&a, &b| {
                trial_ids[a]
                    .cmp(&trial_ids[b])
                    .then_with(|| day_of_year[a].cmp(&day_of_year[b]))
                    .then_with(|| event_ids[a].cmp(&event_ids[b]))
                    .then_with(|| a.cmp(&b))
            });
            let mut cur_t = u32::MAX;
            let mut used = 0.0_f64;
            for &idx in &order {
                let tr = trial_ids[idx];
                if tr != cur_t {
                    cur_t = tr;
                    used = 0.0;
                }
                let raw = ((subject[idx] - trigger) / denom).clamp(0.0, 1.0) * cap;
                let rem = (cap - used).max(0.0);
                let pay = raw.min(rem);
                ev[idx] = pay;
                used += pay;
                if tr >= 1 && (tr as usize) <= num_trials {
                    let ti = (tr - 1) as usize;
                    ann[ti] += pay;
                    if want_mx && pay > mx[ti] {
                        mx[ti] = pay;
                    }
                }
            }
        }
        return (ev, ann, mx);
    }

    if ttype == "AGGREGATE" {
        let mut ann_ind = vec![0.0_f64; num_trials];
        for (&t, &v) in trial_ids.iter().zip(subject.iter()) {
            if t >= 1 && (t as usize) <= num_trials {
                ann_ind[(t - 1) as usize] += v;
            }
        }
        for (dst, &a) in ann.iter_mut().zip(ann_ind.iter()) {
            *dst = if exhaustion > trigger {
                ((a - trigger) / (exhaustion - trigger)).clamp(0.0, 1.0) * cap
            } else if a >= trigger {
                cap
            } else {
                0.0
            };
        }
        for i in 0..n {
            let tr = trial_ids[i];
            if tr >= 1 && (tr as usize) <= num_trials {
                let ti = (tr - 1) as usize;
                let t_sum = ann_ind[ti];
                if t_sum > 1e-12 {
                    let pay = ann[ti] * (subject[i] / t_sum.max(1e-12));
                    ev[i] = pay;
                    if want_mx && pay > mx[ti] {
                        mx[ti] = pay;
                    }
                }
            }
        }
        return (ev, ann, mx);
    }

    if ttype == "SECOND_EVENT" {
        let mut counts = vec![0u32; num_trials];
        for (&t, &v) in trial_ids.iter().zip(subject.iter()) {
            if v >= trigger && t >= 1 && (t as usize) <= num_trials {
                counts[(t - 1) as usize] += 1;
            }
        }
        for (dst, &cnt) in ann.iter_mut().zip(counts.iter()) {
            if cnt >= 2 {
                *dst = cap;
            }
        }
        for i in 0..n {
            if subject[i] >= trigger {
                let tr = trial_ids[i];
                if tr >= 1 && (tr as usize) <= num_trials {
                    let ti = (tr - 1) as usize;
                    let c = counts[ti];
                    if c >= 2 {
                        let pay = cap / (c as f64);
                        ev[i] = pay;
                        if want_mx && pay > mx[ti] {
                            mx[ti] = pay;
                        }
                    }
                }
            }
        }
        return (ev, ann, mx);
    }

    // Default: BINARY occurrence ILW (first triggering event in each trial pays `cap`)
    let mut hit = vec![false; num_trials];
    for i in 0..n {
        if subject[i] >= trigger {
            let tr = trial_ids[i];
            if tr >= 1 && (tr as usize) <= num_trials {
                let ti = (tr - 1) as usize;
                if !hit[ti] {
                    hit[ti] = true;
                    ev[i] = cap;
                    ann[ti] = cap;
                    if want_mx {
                        mx[ti] = cap;
                    }
                }
            }
        }
    }
    (ev, ann, mx)
}

/// Evaluate a complete topologically-sorted DAG in a single Rust pass.
#[allow(clippy::too_many_arguments)]
pub fn eval_dag_core(
    plan: &DagPlan,
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    base_losses: &[f64],
    num_trials: usize,
    external_streams: &[&[f64]],
    parallel_inner: bool,
) -> Result<DagEvalOutput, String> {
    let n_rows = base_losses.len();
    if trial_ids.len() != n_rows
        || event_ids.len() != n_rows
        || day_of_year.len() != n_rows
        || rp_ids.len() != n_rows
    {
        return Err("YELT column lengths must match base_losses length".to_string());
    }
    for (ext_i, ext) in external_streams.iter().enumerate() {
        if ext.len() != n_rows {
            return Err(format!(
                "External stream {ext_i} length ({}) does not match base_losses length ({n_rows})",
                ext.len()
            ));
        }
    }
    let n_nodes = plan.nodes.len();
    let mut remaining_uses = vec![0usize; n_nodes];
    for (idx, node) in plan.nodes.iter().enumerate() {
        for e in &node.edges {
            if e.source >= idx {
                return Err(format!(
                    "DAG plan is not topologically ordered: edge source {} >= target {}",
                    e.source, idx
                ));
            }
            remaining_uses[e.source] += 1;
        }
    }

    // Check if any node needs CSR trial offsets (compute once per DAG instead of once per layer).
    let needs_offsets = plan.nodes.iter().any(|n| {
        matches!(
            n.op,
            DagNodeOp::OccXl { .. }
                | DagNodeOp::AggXl { .. }
                | DagNodeOp::QuotaShare { .. }
                | DagNodeOp::SurplusShare { .. }
                | DagNodeOp::CascadingTower { .. }
                | DagNodeOp::EventOrderFilter { .. }
                | DagNodeOp::IlwOption { .. }
        )
    });
    let trials_sorted = if needs_offsets {
        trial_ids.iter().all(|&t| t >= 1 && (t as usize) <= num_trials)
            && trial_ids.windows(2).all(|w| w[0] <= w[1])
    } else {
        true
    };
    let offsets = if needs_offsets && trials_sorted {
        build_trial_offsets(trial_ids, num_trials)
    } else {
        Vec::new()
    };

    let mut ev_streams: Vec<Option<StreamRef<'_>>> = vec![None; n_nodes];
    let mut ann_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];
    let mut rip_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];
    let mut mx_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];

    // Identify nodes whose downstream PassThrough consumers need their `ann`, `rip`, or `mx`.
    let mut rip_consumers = vec![0usize; n_nodes];
    let mut ann_consumers = vec![0usize; n_nodes];
    let mut mx_consumers = vec![0usize; n_nodes];
    for node in &plan.nodes {
        if let DagNodeOp::PassThrough { .. } = node.op {
            for e in &node.edges {
                rip_consumers[e.source] += 1;
                if node.edges.len() == 1 {
                    ann_consumers[e.source] += 1;
                    mx_consumers[e.source] += 1;
                }
            }
        }
    }

    for (nid, node) in plan.nodes.iter().enumerate() {
        let single_linear = node.edges.len() == 1
            && (node.edges[0].sign - 1.0).abs() < 1e-12
            && (node.edges[0].weight - 1.0).abs() < 1e-12;

        // Fast zero-copy path for 1:1 linear PassThrough nodes (COMBINATION / PRICING_OUTPUT / YELT_OUTPUT / EP_OUTPUT).
        if single_linear && matches!(node.op, DagNodeOp::PassThrough { .. }) {
            let src = node.edges[0].source;
            let src_ev = ev_streams[src]
                .as_ref()
                .ok_or_else(|| format!("Missing upstream event stream for node {}", node.node_id))?
                .clone();
            let src_ann = match &ann_vecs[src] {
                Some(a) => Some(Arc::clone(a)),
                None if node.keep_ann || ann_consumers[nid] > 0 => Some(Arc::new(compute_ann_only(
                    trial_ids,
                    src_ev.as_slice(),
                    num_trials,
                ))),
                None => None,
            };
            let src_rip = rip_vecs[src].as_ref().map(Arc::clone);
            let src_mx = match &mx_vecs[src] {
                Some(m) => Some(Arc::clone(m)),
                None if node.keep_mx || mx_consumers[nid] > 0 => Some(Arc::new(compute_mx_only(
                    trial_ids,
                    src_ev.as_slice(),
                    num_trials,
                ))),
                None => None,
            };

            if node.keep_ev || remaining_uses[nid] > 0 {
                ev_streams[nid] = Some(src_ev);
            }
            if node.keep_ann || ann_consumers[nid] > 0 {
                ann_vecs[nid] = src_ann;
            }
            if node.keep_rip || rip_consumers[nid] > 0 {
                rip_vecs[nid] = src_rip;
            }
            if node.keep_mx || mx_consumers[nid] > 0 {
                mx_vecs[nid] = src_mx;
            }
        } else {
            // Resolve combined input stream for non-source / multi-edge nodes.
            let is_combination = matches!(
                node.op,
                DagNodeOp::PassThrough {
                    is_combination: true,
                    ..
                }
            );
            let empty_is_zero = matches!(
                node.op,
                DagNodeOp::PassThrough {
                    empty_is_zero: true,
                    ..
                }
            );

            let combined_ref: Option<StreamRef<'_>> = match &node.op {
                DagNodeOp::LossSource { .. } | DagNodeOp::ExternalStream { .. } => None,
                _ => {
                    if single_linear {
                        let src = node.edges[0].source;
                        Some(
                            ev_streams[src]
                                .as_ref()
                                .ok_or_else(|| {
                                    format!("Missing upstream stream for node {}", node.node_id)
                                })?
                                .clone(),
                        )
                    } else if !node.edges.is_empty() {
                        let mut comb = vec![0.0_f64; n_rows];
                        for e in &node.edges {
                            let src_s = ev_streams[e.source]
                                .as_ref()
                                .ok_or_else(|| {
                                    format!("Missing upstream stream for node {}", node.node_id)
                                })?
                                .as_slice();
                            let w = e.sign * e.weight;
                            if (w - 1.0).abs() < 1e-12 {
                                for (dst, &v) in comb.iter_mut().zip(src_s.iter()) {
                                    *dst += v;
                                }
                            } else if (w + 1.0).abs() < 1e-12 {
                                for (dst, &v) in comb.iter_mut().zip(src_s.iter()) {
                                    *dst -= v;
                                }
                            } else {
                                for (dst, &v) in comb.iter_mut().zip(src_s.iter()) {
                                    *dst += w * v;
                                }
                            }
                        }
                        if !is_combination {
                            for v in &mut comb {
                                if *v < 0.0 {
                                    *v = 0.0;
                                }
                            }
                        }
                        Some(StreamRef::Owned(Arc::new(comb)))
                    } else if empty_is_zero {
                        Some(StreamRef::Owned(Arc::new(vec![0.0_f64; n_rows])))
                    } else {
                        Some(StreamRef::Borrowed(base_losses))
                    }
                }
            };

            let out_ev: StreamRef<'_>;
            let mut out_ann: Option<Vec<f64>> = None;
            let mut out_rip: Option<Vec<f64>> = None;
            let mut out_mx: Option<Vec<f64>> = None;

            match &node.op {
                DagNodeOp::LossSource {
                    zero,
                    allowed_rp_ids,
                    external_idx,
                } => {
                    if *zero {
                        out_ev = StreamRef::Owned(Arc::new(vec![0.0_f64; n_rows]));
                    } else if let Some(ext_i) = external_idx {
                        let s = *external_streams.get(*ext_i).ok_or_else(|| {
                            format!("External stream index {ext_i} out of range for {}", node.node_id)
                        })?;
                        out_ev = StreamRef::Borrowed(s);
                    } else if let Some(ids) = allowed_rp_ids {
                        let mask = RpMask::from_ids(ids);
                        let masked: Vec<f64> = base_losses
                            .iter()
                            .zip(rp_ids.iter())
                            .map(|(&l, &rp)| if mask.contains(rp) { l } else { 0.0 })
                            .collect();
                        out_ev = StreamRef::Owned(Arc::new(masked));
                    } else {
                        out_ev = StreamRef::Borrowed(base_losses);
                    }
                }
                DagNodeOp::ExternalStream { external_idx } => {
                    let s = *external_streams.get(*external_idx).ok_or_else(|| {
                        format!(
                            "External stream index {external_idx} out of range for {}",
                            node.node_id
                        )
                    })?;
                    out_ev = StreamRef::Borrowed(s);
                }
                DagNodeOp::RegionPerilFilter {
                    allowed_rp_ids,
                    external_idx,
                } => {
                    let base_subj = combined_ref.unwrap();
                    let src_s = base_subj.as_slice();
                    let ratio_opt = match external_idx {
                        Some(ext_i) => Some(*external_streams.get(*ext_i).ok_or_else(|| {
                            format!(
                                "External stream index {ext_i} out of range for {}",
                                node.node_id
                            )
                        })?),
                        None => None,
                    };
                    match (ratio_opt, allowed_rp_ids) {
                        (Some(ratio_s), Some(ids)) => {
                            let mask = RpMask::from_ids(ids);
                            let masked: Vec<f64> = (0..n_rows)
                                .map(|i| {
                                    if mask.contains(rp_ids[i]) {
                                        src_s[i] * ratio_s[i]
                                    } else {
                                        0.0
                                    }
                                })
                                .collect();
                            out_ev = StreamRef::Owned(Arc::new(masked));
                        }
                        (Some(ratio_s), None) => {
                            let scaled: Vec<f64> = src_s
                                .iter()
                                .zip(ratio_s.iter())
                                .map(|(&v, &r)| v * r)
                                .collect();
                            out_ev = StreamRef::Owned(Arc::new(scaled));
                        }
                        (None, Some(ids)) => {
                            let mask = RpMask::from_ids(ids);
                            let masked: Vec<f64> = src_s
                                .iter()
                                .zip(rp_ids.iter())
                                .map(|(&l, &rp)| if mask.contains(rp) { l } else { 0.0 })
                                .collect();
                            out_ev = StreamRef::Owned(Arc::new(masked));
                        }
                        (None, None) => {
                            out_ev = base_subj;
                        }
                    }
                }
                DagNodeOp::DateWindowFilter { start_day, end_day } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let sd = *start_day;
                    let ed = *end_day;
                    let filtered: Vec<f64> = if sd <= ed {
                        src_s
                            .iter()
                            .zip(day_of_year.iter())
                            .map(|(&v, &d)| if (sd..=ed).contains(&d) { v } else { 0.0 })
                            .collect()
                    } else {
                        src_s
                            .iter()
                            .zip(day_of_year.iter())
                            .map(|(&v, &d)| if d >= sd || d <= ed { v } else { 0.0 })
                            .collect()
                    };
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::LossSizeFilter { min_loss, max_loss } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let min_l = *min_loss;
                    let filtered: Vec<f64> = match *max_loss {
                        Some(max_l) => src_s
                            .iter()
                            .map(|&v| if (min_l..=max_l).contains(&v) { v } else { 0.0 })
                            .collect(),
                        None => src_s
                            .iter()
                            .map(|&v| if v >= min_l { v } else { 0.0 })
                            .collect(),
                    };
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::EventOrderFilter { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let filtered = if parallel_inner || !trials_sorted {
                        eval_event_order_filter_parallel(trial_ids, src_s, num_trials, params)
                    } else {
                        eval_event_order_filter_seq(&offsets, src_s, num_trials, params)
                    };
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::Uplift {
                    factor,
                    additive_load,
                } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let f = *factor;
                    let add = *additive_load;
                    let lifted: Vec<f64> = src_s
                        .iter()
                        .map(|&v| if v > 0.0 { (v * f + add).max(0.0) } else { 0.0 })
                        .collect();
                    out_ev = StreamRef::Owned(Arc::new(lifted));
                }
                DagNodeOp::OccXl { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx, rip) = if parallel_inner || !trials_sorted {
                        eval_occ_xl_parallel(trial_ids, src_s, num_trials, params)
                    } else {
                        eval_occ_xl_seq(&offsets, src_s, num_trials, params)
                    };
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                    out_rip = Some(rip);
                }
                DagNodeOp::AggXl { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = if parallel_inner || !trials_sorted {
                        eval_agg_xl_parallel(trial_ids, src_s, num_trials, params)
                    } else {
                        eval_agg_xl_seq(&offsets, src_s, num_trials, params)
                    };
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::QuotaShare { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = if parallel_inner || !trials_sorted {
                        eval_quota_share_parallel(trial_ids, src_s, num_trials, params)
                    } else {
                        eval_quota_share_seq(&offsets, src_s, num_trials, params)
                    };
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::SurplusShare { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = if parallel_inner || !trials_sorted {
                        eval_surplus_share_parallel(trial_ids, src_s, num_trials, params)
                    } else {
                        eval_surplus_share_seq(&offsets, src_s, num_trials, params)
                    };
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::CascadingTower { layers } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx, rip) = if parallel_inner || !trials_sorted {
                        eval_cascading_parallel(trial_ids, src_s, num_trials, layers)
                    } else {
                        eval_cascading_seq(&offsets, src_s, num_trials, layers)
                    };
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                    out_rip = Some(rip);
                }
                DagNodeOp::IlwOption {
                    trigger,
                    exhaustion,
                    cap,
                    trigger_type,
                } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let need_mx_here = node.keep_mx || mx_consumers[nid] > 0;
                    let (ev, ann, mx) = eval_ilw_option(
                        src_s,
                        trial_ids,
                        day_of_year,
                        event_ids,
                        &offsets,
                        trials_sorted,
                        num_trials,
                        *trigger,
                        *exhaustion,
                        *cap,
                        trigger_type,
                        need_mx_here,
                    );
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    if need_mx_here {
                        out_mx = Some(mx);
                    }
                }
                DagNodeOp::PassThrough { .. } => {
                    out_ev = combined_ref.unwrap();
                    if node.keep_ann || ann_consumers[nid] > 0 {
                        out_ann = Some(compute_ann_only(trial_ids, out_ev.as_slice(), num_trials));
                    }
                    if node.keep_mx || mx_consumers[nid] > 0 {
                        out_mx = Some(compute_mx_only(trial_ids, out_ev.as_slice(), num_trials));
                    }
                    if node.keep_rip || rip_consumers[nid] > 0 {
                        let mut rip_acc: Option<Vec<f64>> = None;
                        for e in &node.edges {
                            if let Some(src_r) = &rip_vecs[e.source] {
                                let acc = rip_acc.get_or_insert_with(|| vec![0.0_f64; num_trials]);
                                let w = e.sign * e.weight;
                                for (dst, &v) in acc.iter_mut().zip(src_r.iter()) {
                                    *dst += w * v;
                                }
                            }
                        }
                        out_rip = rip_acc;
                    }
                }
            }

            // Compute ann / mx lazily only when requested by this node or a downstream PassThrough.
            if (node.keep_ann || ann_consumers[nid] > 0) && out_ann.is_none() {
                out_ann = Some(compute_ann_only(trial_ids, out_ev.as_slice(), num_trials));
            }
            if (node.keep_mx || mx_consumers[nid] > 0) && out_mx.is_none() {
                out_mx = Some(compute_mx_only(trial_ids, out_ev.as_slice(), num_trials));
            }

            if node.keep_ev || remaining_uses[nid] > 0 {
                ev_streams[nid] = Some(out_ev);
            }
            if node.keep_ann || ann_consumers[nid] > 0 {
                ann_vecs[nid] = out_ann.map(Arc::new);
            }
            if node.keep_rip || rip_consumers[nid] > 0 {
                rip_vecs[nid] = out_rip.map(Arc::new);
            }
            if node.keep_mx || mx_consumers[nid] > 0 {
                mx_vecs[nid] = out_mx.map(Arc::new);
            }
        }

        // Release upstream event streams immediately once their final consumer has finished.
        for e in &node.edges {
            remaining_uses[e.source] = remaining_uses[e.source].saturating_sub(1);
            if remaining_uses[e.source] == 0 && !plan.nodes[e.source].keep_ev {
                ev_streams[e.source] = None;
            }
        }
    }

    let mut annual = Vec::new();
    let mut rip = Vec::new();
    let mut events = Vec::new();
    let mut occurrence = Vec::new();

    for (nid, node) in plan.nodes.iter().enumerate() {
        if node.keep_ann {
            let v = match ann_vecs[nid].take() {
                Some(arc) => Arc::try_unwrap(arc).unwrap_or_else(|a| (*a).clone()),
                None => vec![0.0_f64; num_trials],
            };
            annual.push((node.node_id.clone(), v));
        }
        if node.keep_rip {
            let v = match rip_vecs[nid].take() {
                Some(arc) => Arc::try_unwrap(arc).unwrap_or_else(|a| (*a).clone()),
                None => vec![0.0_f64; num_trials],
            };
            rip.push((node.node_id.clone(), v));
        }
        if node.keep_ev {
            let v = match ev_streams[nid].take() {
                Some(StreamRef::Owned(arc)) => {
                    Arc::try_unwrap(arc).unwrap_or_else(|a| (*a).clone())
                }
                Some(s) => s.to_vec(),
                None => vec![0.0_f64; n_rows],
            };
            events.push((node.node_id.clone(), v));
        }
        if node.keep_mx {
            let v = match mx_vecs[nid].take() {
                Some(arc) => Arc::try_unwrap(arc).unwrap_or_else(|a| (*a).clone()),
                None => vec![0.0_f64; num_trials],
            };
            occurrence.push((node.node_id.clone(), v));
        }
    }

    Ok(DagEvalOutput {
        annual,
        rip,
        events,
        occurrence,
    })
}

/// One deal input for parallel batch DAG evaluation.
pub struct BatchDagInput<'a> {
    pub plan: &'a DagPlan,
    pub trial_ids: &'a [u32],
    pub event_ids: &'a [u64],
    pub day_of_year: &'a [u16],
    pub rp_ids: &'a [i32],
    pub base_losses: &'a [f64],
    pub num_trials: usize,
    pub external_streams: Vec<&'a [f64]>,
}

/// Evaluate a batch of independent programme DAGs in parallel across Rayon worker threads.
pub fn eval_dags_batch_core(inputs: &[BatchDagInput<'_>]) -> Result<Vec<DagEvalOutput>, String> {
    let parallel_inner = inputs.len() <= 1;
    inputs
        .par_iter()
        .map(|inp| {
            eval_dag_core(
                inp.plan,
                inp.trial_ids,
                inp.event_ids,
                inp.day_of_year,
                inp.rp_ids,
                inp.base_losses,
                inp.num_trials,
                &inp.external_streams,
                parallel_inner,
            )
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_eval_dag_core_filter_occ_passthrough_and_ilw() {
        let trial_ids = vec![1u32, 1, 2, 2, 3];
        let event_ids = vec![101u64, 102, 201, 202, 301];
        let days = vec![180u16, 210, 190, 220, 250];
        let rp_ids = vec![0i32, 1, 0, 0, 0];
        let base_losses = vec![60.0, 80.0, 40.0, 90.0, 120.0];

        let plan = DagPlan {
            nodes: vec![
                DagNodePlan {
                    node_id: "src".into(),
                    edges: vec![],
                    op: DagNodeOp::LossSource {
                        zero: false,
                        allowed_rp_ids: None,
                        external_idx: None,
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: false,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "flt".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::RegionPerilFilter {
                        allowed_rp_ids: Some(vec![0]),
                        external_idx: None,
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: false,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "occ".into(),
                    edges: vec![DagEdgePlan {
                        source: 1,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::OccXl {
                        params: OccXlParams {
                            occ_limit: 50.0,
                            occ_attachment: 50.0,
                            occ_franchise: 0.0,
                            reinstatements: Some(1.0),
                            rip_rate: 1.0,
                            deposit_premium: 10.0,
                            placed_share: 0.5,
                        },
                    },
                    keep_ann: true,
                    keep_rip: true,
                    keep_ev: true,
                    keep_mx: true,
                },
                DagNodePlan {
                    node_id: "out".into(),
                    edges: vec![DagEdgePlan {
                        source: 2,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::PassThrough {
                        is_combination: false,
                        empty_is_zero: true,
                    },
                    keep_ann: true,
                    keep_rip: true,
                    keep_ev: true,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "ilw".into(),
                    edges: vec![DagEdgePlan {
                        source: 1,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::IlwOption {
                        trigger: 50.0,
                        exhaustion: 100.0,
                        cap: 20.0,
                        trigger_type: "PRO_RATA".into(),
                    },
                    keep_ann: true,
                    keep_rip: false,
                    keep_ev: true,
                    keep_mx: true,
                },
            ],
        };

        let out = eval_dag_core(
            &plan,
            &trial_ids,
            &event_ids,
            &days,
            &rp_ids,
            &base_losses,
            3,
            &[],
            false,
        )
        .unwrap();

        let occ_ann = &out.annual.iter().find(|(id, _)| id == "occ").unwrap().1;
        let out_ann = &out.annual.iter().find(|(id, _)| id == "out").unwrap().1;
        assert_eq!(occ_ann, out_ann);
        // Trial 1: 60 xs 50 => 10 * 0.5 = 5.0 (event 2 filtered out because rp_id=1)
        // Trial 2: 40 (0), 90 xs 50 => 40 * 0.5 = 20.0
        // Trial 3: 120 xs 50 => 50 * 0.5 = 25.0
        assert!((occ_ann[0] - 5.0).abs() < 1e-9);
        assert!((occ_ann[1] - 20.0).abs() < 1e-9);
        assert!((occ_ann[2] - 25.0).abs() < 1e-9);

        let ilw_ann = &out.annual.iter().find(|(id, _)| id == "ilw").unwrap().1;
        // Trial 1: (60-50)/50 * 20 = 4.0; Trial 2: (90-50)/50 * 20 = 16.0; Trial 3: min(1, 70/50) * 20 = 20.0
        assert!((ilw_ann[0] - 4.0).abs() < 1e-9);
        assert!((ilw_ann[1] - 16.0).abs() < 1e-9);
        assert!((ilw_ann[2] - 20.0).abs() < 1e-9);

        // Verify batch parallel execution matches single execution identically
        let batch_out = eval_dags_batch_core(&[
            BatchDagInput {
                plan: &plan,
                trial_ids: &trial_ids,
                event_ids: &event_ids,
                day_of_year: &days,
                rp_ids: &rp_ids,
                base_losses: &base_losses,
                num_trials: 3,
                external_streams: vec![],
            },
            BatchDagInput {
                plan: &plan,
                trial_ids: &trial_ids,
                event_ids: &event_ids,
                day_of_year: &days,
                rp_ids: &rp_ids,
                base_losses: &base_losses,
                num_trials: 3,
                external_streams: vec![],
            },
        ])
        .unwrap();
        assert_eq!(batch_out.len(), 2);
        assert_eq!(batch_out[0].annual, out.annual);
        assert_eq!(batch_out[1].annual, out.annual);
    }
}
