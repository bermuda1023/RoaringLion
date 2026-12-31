//! Whole-DAG and Parallel Multi-Deal Batch Executor with L1-Cache Pipeline Fusion (Rayon).
//!
//! Eliminates per-node Python/NumPy/FFI round-trips AND intermediate event-vector RAM traffic
//! across 500-deal portfolio rollups, deal analytics, optimizer builds, and UNL snapshots:
//! - Single-deal evaluation (`eval_dag_core(..., parallel_inner=true)`) uses Rayon across
//!   trial chunks inside heavy treaty nodes.
//! - Multi-deal batch evaluation (`eval_dags_batch_core`) uses Rayon across deals with
//!   `parallel_inner=false` so each CPU core executes an entire deal DAG in L1/L2 cache with
//!   zero Python/GIL overhead.
//! - **L1-Cache Pipeline Fusion:** Linear chains of elementwise filter/uplift/FX nodes
//!   (`RegionPerilFilter`, `DateWindowFilter`, `Uplift`, `FxConversion`) feeding directly into
//!   a treaty term (`OccXl`, `AggXl`, `QuotaShare`, `SurplusShare`, `CascadingTower`) are fused
//!   into a single per-trial register pass using a tiny reusable L1 buffer (~512 B) — avoiding
//!   multi-megabyte intermediate `Vec<f64>` allocations while preserving bit-for-bit `f64` math.
//! - **Dead-Output Elision:** When a treaty node's event stream is not retained (`!keep_ev` and
//!   no downstream consumers, e.g. optimizer matrix builds), per-event output buffers are elided
//!   entirely via a tiny reusable scratch buffer.

use std::collections::HashMap;
use std::sync::Arc;

use rayon::prelude::*;
use serde::Deserialize;

use crate::terms::{
    build_trial_offsets, eval_agg_xl_parallel_with_events, eval_agg_xl_period,
    eval_cascading_parallel_with_events, eval_cascading_period,
    eval_event_order_filter_parallel_with_events, eval_event_order_period, eval_loss_size_period,
    eval_occ_xl_parallel_with_events, eval_occ_xl_period, eval_period_by_event,
    eval_quota_share_parallel_with_events, eval_quota_share_period,
    eval_surplus_share_parallel_with_events, eval_surplus_share_period, has_duplicate_events,
    AggXlParams, EventOrderParams, OccXlParams, QuotaShareParams, SurplusShareParams,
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
    FxConversion {
        rate: f64,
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

/// Compiled elementwise stage fused directly into a downstream treaty term's per-trial loop.
enum FusedStage<'a> {
    RpMask {
        mask: Option<RpMask>,
        ratio: Option<&'a [f64]>,
    },
    DateWindow {
        start_day: u16,
        end_day: u16,
    },
    Uplift {
        factor: f64,
        additive_load: f64,
    },
    FxConversion {
        rate: f64,
    },
}

#[inline]
fn apply_fused_stages(
    mut v: f64,
    idx: usize,
    rp_ids: &[i32],
    day_of_year: &[u16],
    stages: &[FusedStage<'_>],
) -> f64 {
    for st in stages {
        match st {
            FusedStage::RpMask { mask, ratio } => {
                if let Some(r) = ratio {
                    v *= r[idx];
                }
                if let Some(m) = mask {
                    if !m.contains(rp_ids[idx]) {
                        v = 0.0;
                    }
                }
            }
            FusedStage::DateWindow { start_day, end_day } => {
                let d = day_of_year[idx];
                let ok = if *start_day <= *end_day {
                    (*start_day..=*end_day).contains(&d)
                } else {
                    d >= *start_day || d <= *end_day
                };
                if !ok {
                    v = 0.0;
                }
            }
            FusedStage::Uplift {
                factor,
                additive_load,
            } => {
                v = if v > 0.0 {
                    (v * *factor + *additive_load).max(0.0)
                } else {
                    0.0
                };
            }
            FusedStage::FxConversion { rate } => {
                v *= *rate;
            }
        }
    }
    v
}

#[inline]
fn is_single_linear(edges: &[DagEdgePlan]) -> bool {
    edges.len() == 1
        && (edges[0].sign - 1.0).abs() < 1e-12
        && (edges[0].weight - 1.0).abs() < 1e-12
}

#[inline]
fn is_fusible_stage_op(op: &DagNodeOp) -> bool {
    matches!(
        op,
        DagNodeOp::RegionPerilFilter { .. }
            | DagNodeOp::DateWindowFilter { .. }
            | DagNodeOp::Uplift { .. }
            | DagNodeOp::FxConversion { .. }
    )
}

#[inline]
fn is_fusible_term_op(op: &DagNodeOp) -> bool {
    matches!(
        op,
        DagNodeOp::OccXl { .. }
            | DagNodeOp::AggXl { .. }
            | DagNodeOp::QuotaShare { .. }
            | DagNodeOp::SurplusShare { .. }
            | DagNodeOp::CascadingTower { .. }
    )
}

fn compile_fused_stages<'a>(
    stage_indices: &[usize],
    plan: &DagPlan,
    external_streams: &[&'a [f64]],
) -> Result<Vec<FusedStage<'a>>, String> {
    let mut out = Vec::with_capacity(stage_indices.len());
    for &si in stage_indices {
        let node = &plan.nodes[si];
        match &node.op {
            DagNodeOp::RegionPerilFilter {
                allowed_rp_ids,
                external_idx,
            } => {
                let ratio = match external_idx {
                    Some(ext_i) => Some(*external_streams.get(*ext_i).ok_or_else(|| {
                        format!(
                            "External stream index {ext_i} out of range for {}",
                            node.node_id
                        )
                    })?),
                    None => None,
                };
                let mask = allowed_rp_ids.as_ref().map(|ids| RpMask::from_ids(ids));
                out.push(FusedStage::RpMask { mask, ratio });
            }
            DagNodeOp::DateWindowFilter { start_day, end_day } => {
                out.push(FusedStage::DateWindow {
                    start_day: *start_day,
                    end_day: *end_day,
                });
            }
            DagNodeOp::Uplift {
                factor,
                additive_load,
            } => {
                out.push(FusedStage::Uplift {
                    factor: *factor,
                    additive_load: *additive_load,
                });
            }
            DagNodeOp::FxConversion { rate } => {
                out.push(FusedStage::FxConversion { rate: *rate });
            }
            _ => return Err(format!("Unsupported fused stage node {}", node.node_id)),
        }
    }
    Ok(out)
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
fn compute_mx_only(
    trial_ids: &[u32],
    event_ids: &[u64],
    ev: &[f64],
    num_trials: usize,
    offsets: Option<&[usize]>,
) -> Vec<f64> {
    let mut mx = vec![0.0_f64; num_trials];
    if ev.is_empty() || num_trials == 0 {
        return mx;
    }
    if let Some(offs) = offsets {
        if offs.len() == num_trials + 1 {
            let mut uniq_eids: Vec<u64> = Vec::with_capacity(16);
            let mut ev_totals: Vec<f64> = Vec::with_capacity(16);
            for t in 0..num_trials {
                let s = offs[t];
                let e = offs[t + 1];
                if s >= e {
                    continue;
                }
                let eids = &event_ids[s..e];
                if !has_duplicate_events(eids) {
                    let mut m = 0.0_f64;
                    for &v in &ev[s..e] {
                        if v > m {
                            m = v;
                        }
                    }
                    mx[t] = m;
                } else {
                    uniq_eids.clear();
                    ev_totals.clear();
                    let len = e - s;
                    if len <= 32 {
                        for idx in s..e {
                            let eid = event_ids[idx];
                            if let Some(pos) = uniq_eids.iter().position(|&x| x == eid) {
                                ev_totals[pos] += ev[idx];
                            } else {
                                uniq_eids.push(eid);
                                ev_totals.push(ev[idx]);
                            }
                        }
                    } else {
                        let mut map: HashMap<u64, usize> = HashMap::with_capacity(len);
                        for idx in s..e {
                            let eid = event_ids[idx];
                            if let Some(&pos) = map.get(&eid) {
                                ev_totals[pos] += ev[idx];
                            } else {
                                map.insert(eid, ev_totals.len());
                                ev_totals.push(ev[idx]);
                            }
                        }
                    }
                    let mut m = 0.0_f64;
                    for &v in &ev_totals {
                        if v > m {
                            m = v;
                        }
                    }
                    mx[t] = m;
                }
            }
            return mx;
        }
    }
    let mut totals: HashMap<(u32, u64), f64> = HashMap::with_capacity(ev.len());
    for ((&t, &eid), &v) in trial_ids.iter().zip(event_ids.iter()).zip(ev.iter()) {
        if t >= 1 && (t as usize) <= num_trials {
            *totals.entry((t, eid)).or_insert(0.0) += v;
        }
    }
    for ((t, _), v) in totals {
        let slot = &mut mx[(t - 1) as usize];
        if v > *slot {
            *slot = v;
        }
    }
    mx
}

/// Evaluate one treaty term (optionally fused with upstream filter/uplift stages) across all trials.
///
/// - When `parallel_inner` is true (single-deal call), trial chunks execute across Rayon threads.
/// - When `parallel_inner` is false (batch call where Rayon already parallelizes across deals),
///   runs sequentially in L1/L2 cache with zero intermediate chunk copies.
/// - When `want_ev` is false, per-event output allocation is skipped completely via a tiny scratch buffer.
/// - Multi-row events sharing the same `(trial_id, event_id)` are collapsed to one event total
///   before applying non-linear treaty terms and attributed proportionally back to rows.
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn eval_term_fused(
    op: &DagNodeOp,
    offsets: &[usize],
    event_ids: &[u64],
    root_losses: &[f64],
    rp_ids: &[i32],
    day_of_year: &[u16],
    stages: &[FusedStage<'_>],
    num_trials: usize,
    want_ev: bool,
    parallel_inner: bool,
) -> (Option<Vec<f64>>, Vec<f64>, Vec<f64>, Option<Vec<f64>>) {
    let has_rip = matches!(op, DagNodeOp::OccXl { .. } | DagNodeOp::CascadingTower { .. });

    #[inline]
    fn eval_period_dispatch(
        op: &DagNodeOp,
        in_slice: &[f64],
        out_slice: &mut [f64],
    ) -> (f64, f64, f64) {
        match op {
            DagNodeOp::OccXl { params } => eval_occ_xl_period(in_slice, params, out_slice),
            DagNodeOp::AggXl { params } => {
                let (a, m) = eval_agg_xl_period(in_slice, params, out_slice);
                (a, m, 0.0)
            }
            DagNodeOp::QuotaShare { params } => {
                let (a, m) = eval_quota_share_period(in_slice, params, out_slice);
                (a, m, 0.0)
            }
            DagNodeOp::SurplusShare { params } => {
                let (a, m) = eval_surplus_share_period(in_slice, params, out_slice);
                (a, m, 0.0)
            }
            DagNodeOp::CascadingTower { layers } => {
                eval_cascading_period(in_slice, layers, out_slice)
            }
            _ => unreachable!("eval_term_fused only accepts treaty term ops"),
        }
    }

    if !parallel_inner {
        let mut ev = if want_ev {
            vec![0.0_f64; root_losses.len()]
        } else {
            Vec::new()
        };
        let mut ann = vec![0.0_f64; num_trials];
        let mut mx = vec![0.0_f64; num_trials];
        let mut rip = if has_rip {
            vec![0.0_f64; num_trials]
        } else {
            Vec::new()
        };
        let mut in_buf: Vec<f64> = Vec::with_capacity(64);
        let mut scratch_out: Vec<f64> = Vec::with_capacity(64);

        for t in 0..num_trials {
            let s = offsets[t];
            let e = offsets[t + 1];
            if s >= e {
                continue;
            }
            let len = e - s;
            let in_slice: &[f64] = if stages.is_empty() {
                &root_losses[s..e]
            } else {
                in_buf.clear();
                for i in s..e {
                    in_buf.push(apply_fused_stages(
                        root_losses[i],
                        i,
                        rp_ids,
                        day_of_year,
                        stages,
                    ));
                }
                &in_buf
            };
            let (a, m, r) = if want_ev {
                eval_period_by_event(in_slice, Some(&event_ids[s..e]), &mut ev[s..e], |ls, out| {
                    eval_period_dispatch(op, ls, out)
                })
            } else {
                scratch_out.resize(len, 0.0);
                eval_period_by_event(
                    in_slice,
                    Some(&event_ids[s..e]),
                    &mut scratch_out[..len],
                    |ls, out| eval_period_dispatch(op, ls, out),
                )
            };
            ann[t] = a;
            mx[t] = m;
            if has_rip {
                rip[t] = r;
            }
        }
        return (
            if want_ev { Some(ev) } else { None },
            ann,
            mx,
            if has_rip { Some(rip) } else { None },
        );
    }

    // Parallel over trial chunks for single-deal calls.
    let chunk_size = (num_trials / (rayon::current_num_threads() * 4).max(1)).max(256);
    let results: Vec<(usize, usize, Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>)> = (0..num_trials)
        .step_by(chunk_size)
        .collect::<Vec<_>>()
        .into_par_iter()
        .map(|t_start| {
            let t_end = (t_start + chunk_size).min(num_trials);
            let ev_start = offsets[t_start];
            let ev_end = offsets[t_end];
            let mut local_ev = if want_ev {
                vec![0.0_f64; ev_end - ev_start]
            } else {
                Vec::new()
            };
            let mut local_ann = vec![0.0_f64; t_end - t_start];
            let mut local_max = vec![0.0_f64; t_end - t_start];
            let mut local_rip = if has_rip {
                vec![0.0_f64; t_end - t_start]
            } else {
                Vec::new()
            };
            let mut in_buf: Vec<f64> = Vec::with_capacity(64);
            let mut scratch_out: Vec<f64> = Vec::with_capacity(64);

            for t in t_start..t_end {
                let s = offsets[t];
                let e = offsets[t + 1];
                if s >= e {
                    continue;
                }
                let len = e - s;
                let in_slice: &[f64] = if stages.is_empty() {
                    &root_losses[s..e]
                } else {
                    in_buf.clear();
                    for i in s..e {
                        in_buf.push(apply_fused_stages(
                            root_losses[i],
                            i,
                            rp_ids,
                            day_of_year,
                            stages,
                        ));
                    }
                    &in_buf
                };
                let (a, m, r) = if want_ev {
                    eval_period_by_event(
                        in_slice,
                        Some(&event_ids[s..e]),
                        &mut local_ev[(s - ev_start)..(e - ev_start)],
                        |ls, out| eval_period_dispatch(op, ls, out),
                    )
                } else {
                    scratch_out.resize(len, 0.0);
                    eval_period_by_event(
                        in_slice,
                        Some(&event_ids[s..e]),
                        &mut scratch_out[..len],
                        |ls, out| eval_period_dispatch(op, ls, out),
                    )
                };
                local_ann[t - t_start] = a;
                local_max[t - t_start] = m;
                if has_rip {
                    local_rip[t - t_start] = r;
                }
            }
            (t_start, ev_start, local_ev, local_ann, local_max, local_rip)
        })
        .collect();

    let mut ev = if want_ev {
        vec![0.0_f64; root_losses.len()]
    } else {
        Vec::new()
    };
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    let mut rip = if has_rip {
        vec![0.0_f64; num_trials]
    } else {
        Vec::new()
    };

    for (t_start, ev_start, local_ev, local_ann, local_max, local_rip) in results {
        if want_ev && !local_ev.is_empty() {
            ev[ev_start..(ev_start + local_ev.len())].copy_from_slice(&local_ev);
        }
        let t_len = local_ann.len();
        ann[t_start..(t_start + t_len)].copy_from_slice(&local_ann);
        mx[t_start..(t_start + t_len)].copy_from_slice(&local_max);
        if has_rip {
            rip[t_start..(t_start + t_len)].copy_from_slice(&local_rip);
        }
    }

    (
        if want_ev { Some(ev) } else { None },
        ann,
        mx,
        if has_rip { Some(rip) } else { None },
    )
}

fn eval_event_order_filter_seq(
    offsets: &[usize],
    event_ids: &[u64],
    losses: &[f64],
    num_trials: usize,
    params: &EventOrderParams,
) -> Vec<f64> {
    let mut out = vec![0.0_f64; losses.len()];
    for t in 0..num_trials {
        let s = offsets[t];
        let e = offsets[t + 1];
        if s < e {
            eval_event_order_period(&losses[s..e], Some(&event_ids[s..e]), params, &mut out[s..e]);
        }
    }
    out
}

#[allow(clippy::too_many_arguments)]
fn eval_loss_size_filter_all(
    trial_ids: &[u32],
    event_ids: &[u64],
    losses: &[f64],
    offsets: &[usize],
    trials_sorted: bool,
    num_trials: usize,
    min_loss: f64,
    max_loss: Option<f64>,
) -> Vec<f64> {
    let n = losses.len();
    let mut out = vec![0.0_f64; n];
    if n == 0 {
        return out;
    }
    if trials_sorted && offsets.len() == num_trials + 1 {
        for t in 0..num_trials {
            let s = offsets[t];
            let e = offsets[t + 1];
            if s < e {
                eval_loss_size_period(
                    &losses[s..e],
                    Some(&event_ids[s..e]),
                    min_loss,
                    max_loss,
                    &mut out[s..e],
                );
            }
        }
        return out;
    }
    let mut totals: HashMap<(u32, u64), f64> = HashMap::with_capacity(n);
    for i in 0..n {
        *totals.entry((trial_ids[i], event_ids[i])).or_insert(0.0) += losses[i];
    }
    for i in 0..n {
        let tot = totals[&(trial_ids[i], event_ids[i])];
        let ok = match max_loss {
            Some(mx) => (min_loss..=mx).contains(&tot),
            None => tot >= min_loss,
        };
        if ok {
            out[i] = losses[i];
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
        if trials_sorted && offsets.len() == num_trials + 1 {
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
                } else if !has_duplicate_events(&event_ids[s..e]) {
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
                } else {
                    // Collapse multi-row events within the trial before applying trigger/exhaustion.
                    let mut groups: Vec<(u64, u16, usize, f64, f64, Vec<usize>)> = Vec::new();
                    for idx in s..e {
                        let eid = event_ids[idx];
                        let v = subject[idx];
                        let pos = v.max(0.0);
                        if let Some(g) = groups.iter_mut().find(|g| g.0 == eid) {
                            if day_of_year[idx] < g.1 {
                                g.1 = day_of_year[idx];
                            }
                            g.3 += v;
                            g.4 += pos;
                            g.5.push(idx);
                        } else {
                            groups.push((eid, day_of_year[idx], idx, v, pos, vec![idx]));
                        }
                    }
                    groups.sort_unstable_by(|a, b| {
                        a.1.cmp(&b.1).then_with(|| a.0.cmp(&b.0)).then_with(|| a.2.cmp(&b.2))
                    });
                    for (_eid, _day, _first, tot, pos_sum, rows) in groups {
                        let raw = ((tot - trigger) / denom).clamp(0.0, 1.0) * cap;
                        let rem = (cap - used).max(0.0);
                        let pay = raw.min(rem);
                        used += pay;
                        if pay > max_v {
                            max_v = pay;
                        }
                        if pay > 0.0 {
                            let cnt = rows.len() as f64;
                            for idx in rows {
                                ev[idx] = if pos_sum > 1e-12 {
                                    pay * (subject[idx].max(0.0) / pos_sum)
                                } else {
                                    pay / cnt
                                };
                            }
                        }
                    }
                }
                ann[t] = used;
                if want_mx {
                    mx[t] = max_v;
                }
            }
        } else {
            let mut groups: HashMap<(u32, u64), (u16, usize, f64, f64, Vec<usize>)> =
                HashMap::with_capacity(n);
            for idx in 0..n {
                let key = (trial_ids[idx], event_ids[idx]);
                let v = subject[idx];
                let pos = v.max(0.0);
                groups
                    .entry(key)
                    .and_modify(|g| {
                        if day_of_year[idx] < g.0 {
                            g.0 = day_of_year[idx];
                        }
                        g.2 += v;
                        g.3 += pos;
                        g.4.push(idx);
                    })
                    .or_insert_with(|| (day_of_year[idx], idx, v, pos, vec![idx]));
            }
            let mut items: Vec<_> = groups.into_iter().collect();
            items.sort_unstable_by(|a, b| {
                a.0 .0
                    .cmp(&b.0 .0)
                    .then_with(|| a.1 .0.cmp(&b.1 .0))
                    .then_with(|| a.0 .1.cmp(&b.0 .1))
                    .then_with(|| a.1 .1.cmp(&b.1 .1))
            });
            let mut cur_t: Option<u32> = None;
            let mut used = 0.0_f64;
            for ((tr, _eid), (_day, _first, tot, pos_sum, rows)) in items {
                if cur_t != Some(tr) {
                    cur_t = Some(tr);
                    used = 0.0;
                }
                let raw = ((tot - trigger) / denom).clamp(0.0, 1.0) * cap;
                let rem = (cap - used).max(0.0);
                let pay = raw.min(rem);
                used += pay;
                if pay > 0.0 {
                    let cnt = rows.len() as f64;
                    for idx in rows {
                        ev[idx] = if pos_sum > 1e-12 {
                            pay * (subject[idx].max(0.0) / pos_sum)
                        } else {
                            pay / cnt
                        };
                    }
                }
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
                    ev[i] = ann[ti] * (subject[i] / t_sum.max(1e-12));
                }
            }
        }
        if want_mx {
            let offs_opt = if trials_sorted && offsets.len() == num_trials + 1 {
                Some(offsets)
            } else {
                None
            };
            mx = compute_mx_only(trial_ids, event_ids, &ev, num_trials, offs_opt);
        }
        return (ev, ann, mx);
    }

    if ttype == "SECOND_EVENT" {
        let mut ev_totals: HashMap<(u32, u64), (f64, f64, Vec<usize>)> = HashMap::with_capacity(n);
        for i in 0..n {
            let tr = trial_ids[i];
            if tr >= 1 && (tr as usize) <= num_trials {
                let v = subject[i];
                let pos = v.max(0.0);
                ev_totals
                    .entry((tr, event_ids[i]))
                    .and_modify(|g| {
                        g.0 += v;
                        g.1 += pos;
                        g.2.push(i);
                    })
                    .or_insert_with(|| (v, pos, vec![i]));
            }
        }
        let mut counts = vec![0u32; num_trials];
        for (&(tr, _), (tot, _, _)) in &ev_totals {
            if *tot >= trigger {
                counts[(tr - 1) as usize] += 1;
            }
        }
        for (dst, &cnt) in ann.iter_mut().zip(counts.iter()) {
            if cnt >= 2 {
                *dst = cap;
            }
        }
        for ((tr, _), (tot, pos_sum, rows)) in ev_totals {
            if tot >= trigger {
                let ti = (tr - 1) as usize;
                let c = counts[ti];
                if c >= 2 {
                    let ev_pay = cap / (c as f64);
                    let cnt = rows.len() as f64;
                    for idx in rows {
                        ev[idx] = if pos_sum > 1e-12 {
                            ev_pay * (subject[idx].max(0.0) / pos_sum)
                        } else {
                            ev_pay / cnt
                        };
                    }
                    if want_mx && ev_pay > mx[ti] {
                        mx[ti] = ev_pay;
                    }
                }
            }
        }
        return (ev, ann, mx);
    }

    // Default: BINARY occurrence ILW (first triggering event in each trial pays `cap`)
    if trials_sorted && offsets.len() == num_trials + 1 {
        for t in 0..num_trials {
            let s = offsets[t];
            let e = offsets[t + 1];
            if s >= e {
                continue;
            }
            if !has_duplicate_events(&event_ids[s..e]) {
                for i in s..e {
                    if subject[i] >= trigger {
                        ev[i] = cap;
                        ann[t] = cap;
                        if want_mx {
                            mx[t] = cap;
                        }
                        break;
                    }
                }
            } else {
                let mut groups: Vec<(u64, f64, f64, Vec<usize>)> = Vec::new();
                for i in s..e {
                    let eid = event_ids[i];
                    let v = subject[i];
                    let pos = v.max(0.0);
                    if let Some(g) = groups.iter_mut().find(|g| g.0 == eid) {
                        g.1 += v;
                        g.2 += pos;
                        g.3.push(i);
                    } else {
                        groups.push((eid, v, pos, vec![i]));
                    }
                }
                for (_eid, tot, pos_sum, rows) in groups {
                    if tot >= trigger {
                        let cnt = rows.len() as f64;
                        for idx in rows {
                            ev[idx] = if pos_sum > 1e-12 {
                                cap * (subject[idx].max(0.0) / pos_sum)
                            } else {
                                cap / cnt
                            };
                        }
                        ann[t] = cap;
                        if want_mx {
                            mx[t] = cap;
                        }
                        break;
                    }
                }
            }
        }
    } else {
        let mut per_trial: Vec<Vec<(u64, f64, f64, Vec<usize>)>> = vec![Vec::new(); num_trials];
        for i in 0..n {
            let tr = trial_ids[i];
            if tr >= 1 && (tr as usize) <= num_trials {
                let ti = (tr - 1) as usize;
                let eid = event_ids[i];
                let v = subject[i];
                let pos = v.max(0.0);
                if let Some(g) = per_trial[ti].iter_mut().find(|g| g.0 == eid) {
                    g.1 += v;
                    g.2 += pos;
                    g.3.push(i);
                } else {
                    per_trial[ti].push((eid, v, pos, vec![i]));
                }
            }
        }
        for (ti, groups) in per_trial.into_iter().enumerate() {
            for (_eid, tot, pos_sum, rows) in groups {
                if tot >= trigger {
                    let cnt = rows.len() as f64;
                    for idx in rows {
                        ev[idx] = if pos_sum > 1e-12 {
                            cap * (subject[idx].max(0.0) / pos_sum)
                        } else {
                            cap / cnt
                        };
                    }
                    ann[ti] = cap;
                    if want_mx {
                        mx[ti] = cap;
                    }
                    break;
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
        n.keep_mx
            || matches!(
                n.op,
                DagNodeOp::OccXl { .. }
                    | DagNodeOp::AggXl { .. }
                    | DagNodeOp::QuotaShare { .. }
                    | DagNodeOp::SurplusShare { .. }
                    | DagNodeOp::CascadingTower { .. }
                    | DagNodeOp::EventOrderFilter { .. }
                    | DagNodeOp::LossSizeFilter { .. }
                    | DagNodeOp::IlwOption { .. }
            )
    });
    let trials_sorted = if needs_offsets {
        trial_ids
            .iter()
            .all(|&t| t >= 1 && (t as usize) <= num_trials)
            && trial_ids.windows(2).all(|w| w[0] <= w[1])
    } else {
        true
    };
    let offsets = if needs_offsets && trials_sorted {
        build_trial_offsets(trial_ids, num_trials)
    } else {
        Vec::new()
    };
    let offsets_opt: Option<&[usize]> = if trials_sorted && offsets.len() == num_trials + 1 {
        Some(&offsets)
    } else {
        None
    };

    // Identify single-consumer filter/uplift chains that fuse directly into downstream treaty terms.
    // Because every skipped node has `remaining_uses == 1` and `keep_* == false`, chains are
    // guaranteed node-disjoint and preserve exact IEEE-754 `f64` outputs with zero RAM traffic.
    let mut fused_skip = vec![false; n_nodes];
    let mut fused_chains: Vec<Option<(usize, Vec<usize>)>> = vec![None; n_nodes];
    if trials_sorted {
        for (nid, node) in plan.nodes.iter().enumerate() {
            if !is_fusible_term_op(&node.op) || !is_single_linear(&node.edges) {
                continue;
            }
            let mut chain_rev: Vec<usize> = Vec::new();
            let mut cur = node.edges[0].source;
            while remaining_uses[cur] == 1 && !fused_skip[cur] {
                let cn = &plan.nodes[cur];
                if cn.keep_ev || cn.keep_ann || cn.keep_rip || cn.keep_mx {
                    break;
                }
                if is_fusible_stage_op(&cn.op) && is_single_linear(&cn.edges) {
                    chain_rev.push(cur);
                    cur = cn.edges[0].source;
                } else {
                    break;
                }
            }
            if !chain_rev.is_empty() {
                for &si in &chain_rev {
                    fused_skip[si] = true;
                }
                chain_rev.reverse();
                fused_chains[nid] = Some((cur, chain_rev));
            }
        }
    }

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
        if fused_skip[nid] {
            continue;
        }

        // Fast zero-allocation fused path for treaty terms (both with and without fused filter/uplift chains).
        if trials_sorted && is_fusible_term_op(&node.op) {
            let want_ev = node.keep_ev || remaining_uses[nid] > 0;
            let (root_src_opt, stage_indices): (Option<usize>, Vec<usize>) =
                match fused_chains[nid].take() {
                    Some((root_idx, st_idx)) => (Some(root_idx), st_idx),
                    None => (None, Vec::new()),
                };

            let stages = if stage_indices.is_empty() {
                Vec::new()
            } else {
                compile_fused_stages(&stage_indices, plan, external_streams)?
            };

            let input_ref: StreamRef<'_> = if let Some(root_idx) = root_src_opt {
                ev_streams[root_idx]
                    .as_ref()
                    .ok_or_else(|| {
                        format!(
                            "Missing fused root upstream stream for node {}",
                            node.node_id
                        )
                    })?
                    .clone()
            } else if is_single_linear(&node.edges) {
                let src = node.edges[0].source;
                ev_streams[src]
                    .as_ref()
                    .ok_or_else(|| format!("Missing upstream stream for node {}", node.node_id))?
                    .clone()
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
                for v in &mut comb {
                    if *v < 0.0 {
                        *v = 0.0;
                    }
                }
                StreamRef::Owned(Arc::new(comb))
            } else {
                StreamRef::Borrowed(base_losses)
            };

            let (opt_ev, ann, mx, opt_rip) = eval_term_fused(
                &node.op,
                &offsets,
                event_ids,
                input_ref.as_slice(),
                rp_ids,
                day_of_year,
                &stages,
                num_trials,
                want_ev,
                parallel_inner,
            );

            if want_ev {
                if let Some(ev) = opt_ev {
                    ev_streams[nid] = Some(StreamRef::Owned(Arc::new(ev)));
                }
            }
            if node.keep_ann || ann_consumers[nid] > 0 {
                ann_vecs[nid] = Some(Arc::new(ann));
            }
            if node.keep_rip || rip_consumers[nid] > 0 {
                rip_vecs[nid] = opt_rip.map(Arc::new);
            }
            if node.keep_mx || mx_consumers[nid] > 0 {
                mx_vecs[nid] = Some(Arc::new(mx));
            }

            if let Some(root_idx) = root_src_opt {
                remaining_uses[root_idx] = remaining_uses[root_idx].saturating_sub(1);
                if remaining_uses[root_idx] == 0 && !plan.nodes[root_idx].keep_ev {
                    ev_streams[root_idx] = None;
                }
            } else {
                for e in &node.edges {
                    remaining_uses[e.source] = remaining_uses[e.source].saturating_sub(1);
                    if remaining_uses[e.source] == 0 && !plan.nodes[e.source].keep_ev {
                        ev_streams[e.source] = None;
                    }
                }
            }
            continue;
        }

        let single_linear = is_single_linear(&node.edges);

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
                    event_ids,
                    src_ev.as_slice(),
                    num_trials,
                    offsets_opt,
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
                            format!(
                                "External stream index {ext_i} out of range for {}",
                                node.node_id
                            )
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
                    let filtered = eval_loss_size_filter_all(
                        trial_ids,
                        event_ids,
                        src_s,
                        &offsets,
                        trials_sorted,
                        num_trials,
                        *min_loss,
                        *max_loss,
                    );
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::EventOrderFilter { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let filtered = if parallel_inner || !trials_sorted {
                        eval_event_order_filter_parallel_with_events(
                            trial_ids,
                            Some(event_ids),
                            src_s,
                            num_trials,
                            params,
                        )
                    } else {
                        eval_event_order_filter_seq(&offsets, event_ids, src_s, num_trials, params)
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
                DagNodeOp::FxConversion { rate } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let r = *rate;
                    let converted: Vec<f64> = src_s.iter().map(|&v| v * r).collect();
                    out_ev = StreamRef::Owned(Arc::new(converted));
                }
                DagNodeOp::OccXl { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx, rip) = eval_occ_xl_parallel_with_events(
                        trial_ids,
                        Some(event_ids),
                        src_s,
                        num_trials,
                        params,
                    );
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                    out_rip = Some(rip);
                }
                DagNodeOp::AggXl { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = eval_agg_xl_parallel_with_events(
                        trial_ids,
                        Some(event_ids),
                        src_s,
                        num_trials,
                        params,
                    );
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::QuotaShare { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = eval_quota_share_parallel_with_events(
                        trial_ids,
                        Some(event_ids),
                        src_s,
                        num_trials,
                        params,
                    );
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::SurplusShare { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx) = eval_surplus_share_parallel_with_events(
                        trial_ids,
                        Some(event_ids),
                        src_s,
                        num_trials,
                        params,
                    );
                    out_ev = StreamRef::Owned(Arc::new(ev));
                    out_ann = Some(ann);
                    out_mx = Some(mx);
                }
                DagNodeOp::CascadingTower { layers } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let (ev, ann, mx, rip) = eval_cascading_parallel_with_events(
                        trial_ids,
                        Some(event_ids),
                        src_s,
                        num_trials,
                        layers,
                    );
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
                        out_mx = Some(compute_mx_only(
                            trial_ids,
                            event_ids,
                            out_ev.as_slice(),
                            num_trials,
                            offsets_opt,
                        ));
                    }
                    if node.keep_rip || rip_consumers[nid] > 0 {
                        let mut rip_acc: Option<Vec<f64>> = None;
                        for e in &node.edges {
                            if let Some(src_r) = &rip_vecs[e.source] {
                                let acc =
                                    rip_acc.get_or_insert_with(|| vec![0.0_f64; num_trials]);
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
                out_mx = Some(compute_mx_only(
                    trial_ids,
                    event_ids,
                    out_ev.as_slice(),
                    num_trials,
                    offsets_opt,
                ));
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
        assert!((occ_ann[0] - 5.0).abs() < 1e-9);
        assert!((occ_ann[1] - 20.0).abs() < 1e-9);
        assert!((occ_ann[2] - 25.0).abs() < 1e-9);

        let ilw_ann = &out.annual.iter().find(|(id, _)| id == "ilw").unwrap().1;
        assert!((ilw_ann[0] - 4.0).abs() < 1e-9);
        assert!((ilw_ann[1] - 16.0).abs() < 1e-9);
        assert!((ilw_ann[2] - 20.0).abs() < 1e-9);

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

    #[test]
    fn test_fused_filter_uplift_chain_matches_unfused_bit_for_bit() {
        let trial_ids = vec![1u32, 1, 2, 2, 3, 3];
        let event_ids = vec![11u64, 12, 21, 22, 31, 32];
        let days = vec![160u16, 220, 120, 260, 200, 310];
        let rp_ids = vec![0i32, 1, 0, 0, 0, 0];
        let base_losses = vec![45.0, 90.0, 70.0, 85.0, 15.0, 140.0];
        let ratio = vec![0.8_f64; 6];

        // Build identical chains; in `unfused_plan`, `keep_ev: true` on stages disables fusion.
        let make_plan = |keep_stages: bool, keep_term_ev: bool| DagPlan {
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
                    node_id: "rp".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::RegionPerilFilter {
                        allowed_rp_ids: Some(vec![0]),
                        external_idx: Some(0),
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: keep_stages,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "dt".into(),
                    edges: vec![DagEdgePlan {
                        source: 1,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::DateWindowFilter {
                        start_day: 150,
                        end_day: 320,
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: keep_stages,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "sz".into(),
                    edges: vec![DagEdgePlan {
                        source: 2,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::LossSizeFilter {
                        min_loss: 20.0,
                        max_loss: Some(200.0),
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: keep_stages,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "up".into(),
                    edges: vec![DagEdgePlan {
                        source: 3,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::Uplift {
                        factor: 1.25,
                        additive_load: 2.0,
                    },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: keep_stages,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "occ".into(),
                    edges: vec![DagEdgePlan {
                        source: 4,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::OccXl {
                        params: OccXlParams {
                            occ_limit: 50.0,
                            occ_attachment: 30.0,
                            occ_franchise: 0.0,
                            reinstatements: Some(1.0),
                            rip_rate: 1.0,
                            deposit_premium: 8.0,
                            placed_share: 0.5,
                        },
                    },
                    keep_ann: true,
                    keep_rip: true,
                    keep_ev: keep_term_ev,
                    keep_mx: true,
                },
            ],
        };

        let unfused = eval_dag_core(
            &make_plan(true, true),
            &trial_ids,
            &event_ids,
            &days,
            &rp_ids,
            &base_losses,
            3,
            &[&ratio],
            false,
        )
        .unwrap();

        for par in [false, true] {
            for keep_term_ev in [true, false] {
                let fused = eval_dag_core(
                    &make_plan(false, keep_term_ev),
                    &trial_ids,
                    &event_ids,
                    &days,
                    &rp_ids,
                    &base_losses,
                    3,
                    &[&ratio],
                    par,
                )
                .unwrap();
                assert_eq!(fused.annual, unfused.annual);
                assert_eq!(fused.rip, unfused.rip);
                assert_eq!(fused.occurrence, unfused.occurrence);
                if keep_term_ev {
                    let f_ev = &fused.events.iter().find(|(id, _)| id == "occ").unwrap().1;
                    let u_ev = &unfused.events.iter().find(|(id, _)| id == "occ").unwrap().1;
                    assert_eq!(f_ev, u_ev);
                } else {
                    assert!(fused.events.is_empty());
                }
            }
        }
    }

    #[test]
    fn test_eval_dag_multi_region_event_and_fx_conversion() {
        // Trial 1 has ONE event (id=900) split across two regions: 60 + 60 = 120.
        // Trial 2 has ONE event (id=901) in one region: 80.
        let trial_ids = vec![1u32, 1, 2];
        let event_ids = vec![900u64, 900, 901];
        let days = vec![240u16, 240, 250];
        let rp_ids = vec![0i32, 1, 0];
        let base_losses = vec![60.0, 60.0, 80.0];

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
                    keep_mx: true,
                },
                DagNodePlan {
                    node_id: "occ".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::OccXl {
                        params: OccXlParams {
                            occ_limit: 50.0,
                            occ_attachment: 100.0,
                            occ_franchise: 0.0,
                            reinstatements: Some(1.0),
                            rip_rate: 0.0,
                            deposit_premium: 10.0,
                            placed_share: 1.0,
                        },
                    },
                    keep_ann: true,
                    keep_rip: false,
                    keep_ev: true,
                    keep_mx: true,
                },
                DagNodePlan {
                    node_id: "fx".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::FxConversion { rate: 0.5 },
                    keep_ann: true,
                    keep_rip: false,
                    keep_ev: false,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "occ_fx".into(),
                    edges: vec![DagEdgePlan {
                        source: 2,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::OccXl {
                        params: OccXlParams {
                            occ_limit: 50.0,
                            occ_attachment: 50.0,
                            occ_franchise: 0.0,
                            reinstatements: Some(1.0),
                            rip_rate: 0.0,
                            deposit_premium: 10.0,
                            placed_share: 1.0,
                        },
                    },
                    keep_ann: true,
                    keep_rip: false,
                    keep_ev: false,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "fx_fused".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::FxConversion { rate: 0.5 },
                    keep_ann: false,
                    keep_rip: false,
                    keep_ev: false,
                    keep_mx: false,
                },
                DagNodePlan {
                    node_id: "occ_fx_fused".into(),
                    edges: vec![DagEdgePlan {
                        source: 4,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::OccXl {
                        params: OccXlParams {
                            occ_limit: 50.0,
                            occ_attachment: 50.0,
                            occ_franchise: 0.0,
                            reinstatements: Some(1.0),
                            rip_rate: 0.0,
                            deposit_premium: 10.0,
                            placed_share: 1.0,
                        },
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
            2,
            &[],
            false,
        )
        .unwrap();

        let src_mx = &out.occurrence.iter().find(|(id, _)| id == "src").unwrap().1;
        assert!((src_mx[0] - 120.0).abs() < 1e-9);
        assert!((src_mx[1] - 80.0).abs() < 1e-9);

        let occ_ann = &out.annual.iter().find(|(id, _)| id == "occ").unwrap().1;
        let occ_ev = &out.events.iter().find(|(id, _)| id == "occ").unwrap().1;
        assert!((occ_ann[0] - 20.0).abs() < 1e-9);
        assert!((occ_ann[1] - 0.0).abs() < 1e-9);
        assert!((occ_ev[0] - 10.0).abs() < 1e-9);
        assert!((occ_ev[1] - 10.0).abs() < 1e-9);

        // FX rate 0.5 turns 60+60=120 into 30+30=60 -> 50 xs 50 pays 10 (both unfused and fused)
        let occ_fx_ann = &out.annual.iter().find(|(id, _)| id == "occ_fx").unwrap().1;
        assert!((occ_fx_ann[0] - 10.0).abs() < 1e-9);
        assert!((occ_fx_ann[1] - 0.0).abs() < 1e-9);
        let occ_fx_fused_ann = &out
            .annual
            .iter()
            .find(|(id, _)| id == "occ_fx_fused")
            .unwrap()
            .1;
        let occ_fx_fused_ev = &out
            .events
            .iter()
            .find(|(id, _)| id == "occ_fx_fused")
            .unwrap()
            .1;
        assert!((occ_fx_fused_ann[0] - 10.0).abs() < 1e-9);
        assert!((occ_fx_fused_ann[1] - 0.0).abs() < 1e-9);
        assert!((occ_fx_fused_ev[0] - 5.0).abs() < 1e-9);
        assert!((occ_fx_fused_ev[1] - 5.0).abs() < 1e-9);
    }
}
