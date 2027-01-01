//! Whole-DAG and Parallel Multi-Deal Batch Executor with L1-Cache Pipeline Fusion (Rayon).
//!
//! Eliminates per-node Python/NumPy/FFI round-trips AND intermediate event-vector RAM traffic
//! across 500-deal portfolio rollups, deal analytics, optimizer builds, and UNL snapshots:
//! - Single-deal evaluation (`eval_dag_core(..., parallel_inner=true)`) uses Rayon across
//!   trial chunks inside heavy treaty nodes.
//! - Multi-deal batch evaluation (`eval_dags_batch_core`) uses Rayon across deals with
//!   `parallel_inner=false` so each CPU core executes an entire deal DAG in L1/L2 cache with
//!   zero Python/GIL overhead.
//! - **L1-Cache Pipeline Fusion:** Linear chains of filter/uplift/FX nodes
//!   (`RegionPerilFilter`, `DateWindowFilter`, `LossSizeFilter`, `Uplift`, `FxConversion`) feeding directly into
//!   a treaty term (`OccXl`, `AggXl`, `QuotaShare`, `SurplusShare`, `CascadingTower`) are fused
//!   into a single per-trial register pass using a tiny reusable L1 buffer (~512 B) — avoiding
//!   multi-megabyte intermediate `Vec<f64>` allocations while preserving bit-for-bit `f64` math.
//! - **Dead-Output Elision:** When a treaty node's event stream is not retained (`!keep_ev` and
//!   no downstream consumers, e.g. optimizer matrix builds), per-event output buffers are elided
//!   entirely via a tiny reusable scratch buffer.

use std::sync::Arc;

use rayon::prelude::*;
use serde::Deserialize;

use crate::occurrence::{
    check_finite, check_trial_ids, date_window_rows, eval_rows_trials, eval_term_trials, gather,
    loss_size_rows, max_occurrence_by_trial, scatter_rows, scan_table, stable_trial_perm,
    uplift_additive_rows, uplift_row, NoStage, OccGrouping, OccScratch,
};
use crate::terms::{
    eval_agg_xl_period, eval_cascading_period, eval_event_order_filter_on,
    eval_loss_size_filter_on, eval_occ_xl_period, eval_quota_share_period,
    eval_surplus_share_period, AggXlParams, EventOrderParams, OccXlParams, QuotaShareParams,
    SurplusShareParams,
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
    /// Keeps an occurrence when its total is inside `min_loss..=max_loss`.
    LossSize {
        min_loss: f64,
        max_loss: Option<f64>,
    },
    Uplift {
        factor: f64,
        additive_load: f64,
    },
    FxConversion {
        rate: f64,
    },
}

impl FusedStage<'_> {
    /// True when the stage reads the occurrence total, so it cannot be done row by row in a
    /// trial where an occurrence has more than one row. A size filter always does. An uplift
    /// does when it has an additive load: the load is added once per occurrence.
    #[inline]
    fn needs_occurrence(&self) -> bool {
        match self {
            FusedStage::DateWindow { .. } | FusedStage::LossSize { .. } => true,
            FusedStage::Uplift { additive_load, .. } => *additive_load != 0.0,
            _ => false,
        }
    }
}

/// Apply a chain of stages to one row. Right for every stage when the row is its own
/// occurrence, and for the stages that do not read the occurrence total in any trial.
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
            FusedStage::LossSize { min_loss, max_loss } => {
                let ok = match max_loss {
                    Some(mx) => (*min_loss..=*mx).contains(&v),
                    None => v >= *min_loss,
                };
                if !ok {
                    v = 0.0;
                }
            }
            FusedStage::Uplift {
                factor,
                additive_load,
            } => {
                v = uplift_row(v, *factor, *additive_load);
            }
            FusedStage::FxConversion { rate } => {
                v *= *rate;
            }
        }
    }
    v
}

/// Apply a chain of stages to the rows of one trial and leave the result in `buf`.
///
/// `rows` are the trial's root rows, starting at table row `s`. `nocc == 0` means the trial is
/// plain (one row per occurrence): the whole chain runs row by row in one pass. In a mapped
/// trial the stages that read the occurrence total (`needs_occurrence`) sum the rows of each
/// occurrence first; the row-by-row stages between them still run in one pass each.
#[allow(clippy::too_many_arguments)]
#[inline]
fn apply_fused_stages_trial(
    s: usize,
    rows: &[f64],
    nocc: usize,
    row_occ: &[u32],
    rp_ids: &[i32],
    day_of_year: &[u16],
    stages: &[FusedStage<'_>],
    any_occurrence_stage: bool,
    buf: &mut Vec<f64>,
    scratch: &mut Vec<f64>,
) {
    buf.clear();
    if nocc == 0 || !any_occurrence_stage {
        for (k, &v) in rows.iter().enumerate() {
            buf.push(apply_fused_stages(v, s + k, rp_ids, day_of_year, stages));
        }
        return;
    }
    let mut i = 0usize;
    while i < stages.len() {
        // Row-by-row stages up to the next stage that reads the occurrence total.
        let mut j = i;
        while j < stages.len() && !stages[j].needs_occurrence() {
            j += 1;
        }
        if i == 0 {
            // First run: read the trial's rows and write the buffer in one pass.
            for (k, &v) in rows.iter().enumerate() {
                buf.push(apply_fused_stages(v, s + k, rp_ids, day_of_year, &stages[..j]));
            }
        } else if j > i {
            for (k, v) in buf.iter_mut().enumerate() {
                *v = apply_fused_stages(*v, s + k, rp_ids, day_of_year, &stages[i..j]);
            }
        }
        if j == stages.len() {
            break;
        }
        match &stages[j] {
            FusedStage::DateWindow { start_day, end_day } => {
                date_window_rows(
                    buf,
                    &day_of_year[s..s + rows.len()],
                    row_occ,
                    nocc,
                    *start_day,
                    *end_day,
                    scratch,
                );
            }
            FusedStage::LossSize { min_loss, max_loss } => {
                loss_size_rows(buf, row_occ, nocc, *min_loss, *max_loss, scratch);
            }
            FusedStage::Uplift {
                factor,
                additive_load,
            } => {
                uplift_additive_rows(buf, row_occ, nocc, *factor, *additive_load, scratch);
            }
            _ => {}
        }
        i = j + 1;
    }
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
            | DagNodeOp::LossSizeFilter { .. }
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
            DagNodeOp::LossSizeFilter { min_loss, max_loss } => {
                out.push(FusedStage::LossSize {
                    min_loss: *min_loss,
                    max_loss: *max_loss,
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

/// Evaluate one treaty term (optionally fused with upstream filter/uplift stages) across all trials.
///
/// - When `parallel_inner` is true (single-deal call), trial chunks execute across Rayon threads.
/// - When `parallel_inner` is false (batch call where Rayon already parallelizes across deals),
///   runs sequentially in L1/L2 cache with zero intermediate chunk copies.
/// - When `want_ev` is false, per-event output allocation is skipped completely via a tiny scratch buffer.
/// - Rows of one occurrence `(trial_id, event_id, day_of_year)` are summed to the occurrence total
///   before the term is applied, and the result is shared back to the rows. The grouping `g` is
///   built once per loss table and shared by every node.
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn eval_term_fused(
    op: &DagNodeOp,
    g: &OccGrouping,
    root_losses: &[f64],
    rp_ids: &[i32],
    day_of_year: &[u16],
    stages: &[FusedStage<'_>],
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

    let period = |ls: &[f64], out: &mut [f64]| eval_period_dispatch(op, ls, out);
    let out = if stages.is_empty() {
        eval_term_trials(g, root_losses, want_ev, parallel_inner, None::<&NoStage>, &period)
    } else {
        let any_occurrence_stage = stages.iter().any(|st| st.needs_occurrence());
        let stage = |s: usize,
                     rows: &[f64],
                     nocc: usize,
                     row_occ: &[u32],
                     buf: &mut Vec<f64>,
                     scratch: &mut Vec<f64>| {
            apply_fused_stages_trial(
                s,
                rows,
                nocc,
                row_occ,
                rp_ids,
                day_of_year,
                stages,
                any_occurrence_stage,
                buf,
                scratch,
            )
        };
        eval_term_trials(g, root_losses, want_ev, parallel_inner, Some(&stage), &period)
    };
    (
        out.ev,
        out.ann,
        out.mx,
        if has_rip { Some(out.rip) } else { None },
    )
}

/// Native Rust ILW Option evaluator across all 4 trigger types.
///
/// Triggers look at the occurrence total `(trial_id, event_id, day_of_year)`. Occurrences are
/// taken in day order, then by first row, as laid down by the table's grouping `g`. The three
/// occurrence triggers run through the same per-trial pass as the treaty terms: the grouping is
/// reused, nothing is allocated per occurrence, and the trials are split across Rayon workers
/// when `parallel` is set. A payout is shared across the rows of its occurrence in proportion to
/// each row's positive loss.
///
/// Returns `(per-row payout, annual payout, largest occurrence payout)`. The per-row vector is
/// empty when `want_ev` is false and the largest-occurrence vector is empty when `want_mx` is
/// false.
#[allow(clippy::too_many_arguments)]
fn eval_ilw_option(
    subject: &[f64],
    trial_ids: &[u32],
    g: &OccGrouping,
    trigger: f64,
    exhaustion: f64,
    cap: f64,
    trigger_type: &str,
    want_ev: bool,
    want_mx: bool,
    parallel: bool,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let n = subject.len();
    let num_trials = g.num_trials();
    let zeros = |want: bool, len: usize| if want { vec![0.0_f64; len] } else { Vec::new() };

    let ttype = trigger_type.to_ascii_uppercase();
    if cap <= 0.0 {
        return (zeros(want_ev, n), vec![0.0_f64; num_trials], zeros(want_mx, num_trials));
    }
    if n == 0 {
        let mut ann = vec![0.0_f64; num_trials];
        if ttype == "AGGREGATE" && exhaustion <= trigger && trigger <= 0.0 {
            ann.fill(cap);
        }
        return (Vec::new(), ann, zeros(want_mx, num_trials));
    }

    if ttype == "AGGREGATE" {
        // The trigger is the trial total, so no occurrence grouping is needed for the payout.
        let mut ev = vec![0.0_f64; n];
        let mut ann = vec![0.0_f64; num_trials];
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
        // Attribute annual payout pro-rata across positive rows only so no event payout
        // exceeds the contractual cap when subtractive combination rows are present.
        let mut pos_sum = vec![0.0_f64; num_trials];
        let mut row_cnt = vec![0usize; num_trials];
        for (&t, &v) in trial_ids.iter().zip(subject.iter()) {
            if t >= 1 && (t as usize) <= num_trials {
                let ti = (t - 1) as usize;
                if v > 0.0 {
                    pos_sum[ti] += v;
                }
                row_cnt[ti] += 1;
            }
        }
        for i in 0..n {
            let tr = trial_ids[i];
            if tr >= 1 && (tr as usize) <= num_trials {
                let ti = (tr - 1) as usize;
                if ann[ti] > 0.0 {
                    if pos_sum[ti] > 1e-12 {
                        ev[i] = ann[ti] * (subject[i].max(0.0) / pos_sum[ti]);
                    } else if row_cnt[ti] > 0 {
                        ev[i] = ann[ti] / (row_cnt[ti] as f64);
                    }
                }
            }
        }
        let mx = if want_mx {
            max_occurrence_by_trial(g, &ev)
        } else {
            Vec::new()
        };
        return (ev, ann, mx);
    }

    // The occurrence triggers. Each closure gets the occurrence totals of one trial, in order,
    // writes one payout per occurrence and returns (annual payout, largest payout, 0).
    let out = if ttype == "PRO_RATA" && exhaustion > trigger {
        // Each occurrence pays its share of the cap, up to what is left of the cap.
        let denom = exhaustion - trigger;
        let period = |totals: &[f64], pay: &mut [f64]| {
            let mut used = 0.0_f64;
            let mut max_v = 0.0_f64;
            for (p_out, &tot) in pay.iter_mut().zip(totals.iter()) {
                let raw = ((tot - trigger) / denom).clamp(0.0, 1.0) * cap;
                let rem = (cap - used).max(0.0);
                let p = raw.min(rem);
                *p_out = p;
                used += p;
                if p > max_v {
                    max_v = p;
                }
            }
            (used, max_v, 0.0)
        };
        eval_term_trials(g, subject, want_ev, parallel, None::<&NoStage>, &period)
    } else if ttype == "SECOND_EVENT" {
        // Pays the cap when two or more occurrences reach the trigger, split evenly across them.
        let period = |totals: &[f64], pay: &mut [f64]| {
            let hits = totals.iter().filter(|&&tot| tot >= trigger).count();
            if hits < 2 {
                pay.fill(0.0);
                return (0.0, 0.0, 0.0);
            }
            let each = cap / (hits as f64);
            for (p_out, &tot) in pay.iter_mut().zip(totals.iter()) {
                *p_out = if tot >= trigger { each } else { 0.0 };
            }
            (cap, each, 0.0)
        };
        eval_term_trials(g, subject, want_ev, parallel, None::<&NoStage>, &period)
    } else {
        // BINARY: the first occurrence of the trial that reaches the trigger pays the cap.
        let period = |totals: &[f64], pay: &mut [f64]| {
            pay.fill(0.0);
            match totals.iter().position(|&tot| tot >= trigger) {
                Some(hit) => {
                    pay[hit] = cap;
                    (cap, cap, 0.0)
                }
                None => (0.0, 0.0, 0.0),
            }
        };
        eval_term_trials(g, subject, want_ev, parallel, None::<&NoStage>, &period)
    };
    (
        out.ev.unwrap_or_default(),
        out.ann,
        if want_mx { out.mx } else { Vec::new() },
    )
}

/// True when a node of the plan needs the per-trial row ranges and the occurrence grouping.
fn plan_needs_grouping(plan: &DagPlan) -> bool {
    plan.nodes.iter().any(|n| {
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
                    | DagNodeOp::DateWindowFilter { .. }
                    | DagNodeOp::IlwOption { .. }
            )
            // An additive uplift load is added once per occurrence.
            || matches!(n.op, DagNodeOp::Uplift { additive_load, .. } if additive_load != 0.0)
    })
}

/// Evaluate a complete topologically-sorted DAG in a single Rust pass.
///
/// The occurrence grouping of the loss table is worked out once here and reused by every
/// node. A table whose trial ids are not sorted is sorted once (stable) and the per-row
/// outputs are returned in the caller's row order.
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
    eval_dag_core_shared(
        plan,
        trial_ids,
        event_ids,
        day_of_year,
        rp_ids,
        base_losses,
        num_trials,
        external_streams,
        parallel_inner,
        None,
    )
}

/// Same as `eval_dag_core`, with an optional grouping already built for this exact table
/// (same `trial_ids`, `event_ids`, `day_of_year` and `num_trials`). The batch entry point
/// builds one grouping per distinct table and shares it across the deals.
#[allow(clippy::too_many_arguments)]
pub fn eval_dag_core_shared(
    plan: &DagPlan,
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    base_losses: &[f64],
    num_trials: usize,
    external_streams: &[&[f64]],
    parallel_inner: bool,
    shared: Option<&SharedTable>,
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
        check_finite(ext).map_err(|e| format!("External stream {ext_i}: {e}"))?;
    }
    check_finite(base_losses)?;
    if !plan_needs_grouping(plan) {
        check_trial_ids(trial_ids, num_trials)?;
        return eval_dag_sorted(
            plan,
            trial_ids,
            event_ids,
            day_of_year,
            rp_ids,
            base_losses,
            num_trials,
            external_streams,
            parallel_inner,
            None,
        );
    }
    let owned;
    let table: &SharedTable = match shared {
        Some(t) => {
            if t.grouping.num_trials() != num_trials || t.grouping.offsets[num_trials] != n_rows {
                return Err("Shared occurrence grouping does not belong to this loss table".to_string());
            }
            t
        }
        None => {
            owned = SharedTable::prepare(trial_ids, event_ids, day_of_year, num_trials, parallel_inner)?;
            &owned
        }
    };
    let Some((perm, t_s, e_s, d_s)) = &table.sorted else {
        return eval_dag_sorted(
            plan,
            trial_ids,
            event_ids,
            day_of_year,
            rp_ids,
            base_losses,
            num_trials,
            external_streams,
            parallel_inner,
            Some(&table.grouping),
        );
    };

    // Trial ids out of order: the key columns were put in trial order once (stable). Put this
    // deal's own columns in the same order, evaluate, and put the per-row outputs back in the
    // caller's row order.
    let r_s = gather(rp_ids, perm);
    let b_s = gather(base_losses, perm);
    let ext_owned: Vec<Vec<f64>> = external_streams.iter().map(|x| gather(x, perm)).collect();
    let ext_refs: Vec<&[f64]> = ext_owned.iter().map(|v| v.as_slice()).collect();
    let mut out = eval_dag_sorted(
        plan,
        t_s,
        e_s,
        d_s,
        &r_s,
        &b_s,
        num_trials,
        &ext_refs,
        parallel_inner,
        Some(&table.grouping),
    )?;
    for (_, v) in out.events.iter_mut() {
        *v = scatter_rows(v, perm);
    }
    Ok(out)
}

/// The key columns of one loss table, checked and grouped once. Every deal of a batch that
/// reads the table shares it.
pub struct SharedTable {
    /// Set when the trial ids were not sorted: the row order used, and the three key columns
    /// (trial, event id, day) in that order.
    sorted: Option<(Vec<u32>, Vec<u32>, Vec<u64>, Vec<u16>)>,
    /// Occurrence grouping of the table in trial order.
    grouping: OccGrouping,
}

impl SharedTable {
    /// Check the trial ids, sort the keys by trial once if needed, and group the rows into
    /// occurrences on `(trial_id, event_id, day_of_year)`.
    pub fn prepare(
        trial_ids: &[u32],
        event_ids: &[u64],
        day_of_year: &[u16],
        num_trials: usize,
        parallel: bool,
    ) -> Result<Self, String> {
        let scan = scan_table(trial_ids, Some(event_ids), Some(day_of_year), num_trials)?;
        if scan.sorted {
            let grouping = OccGrouping::build(scan, Some(event_ids), Some(day_of_year), parallel);
            return Ok(Self {
                sorted: None,
                grouping,
            });
        }
        let perm = stable_trial_perm(trial_ids, &scan.offsets);
        let t_s = gather(trial_ids, &perm);
        let e_s = gather(event_ids, &perm);
        let d_s = gather(day_of_year, &perm);
        let scan_sorted = scan_table(&t_s, Some(&e_s), Some(&d_s), num_trials)?;
        let grouping = OccGrouping::build(scan_sorted, Some(&e_s), Some(&d_s), parallel);
        Ok(Self {
            sorted: Some((perm, t_s, e_s, d_s)),
            grouping,
        })
    }
}

/// DAG evaluation on a table whose trial ids are sorted. `grouping` is `None` only when no node
/// of the plan needs it.
#[allow(clippy::too_many_arguments)]
fn eval_dag_sorted(
    plan: &DagPlan,
    trial_ids: &[u32],
    // Not read here: every node that needs occurrences takes them from `grouping`.
    _event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    base_losses: &[f64],
    num_trials: usize,
    external_streams: &[&[f64]],
    parallel_inner: bool,
    grouping: Option<&OccGrouping>,
) -> Result<DagEvalOutput, String> {
    let n_rows = base_losses.len();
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
    let missing_grouping =
        || "Internal error: this node needs the occurrence grouping but none was built".to_string();

    // Identify single-consumer filter/uplift chains that fuse directly into downstream treaty terms.
    // Because every skipped node has `remaining_uses == 1` and `keep_* == false`, chains are
    // guaranteed node-disjoint and preserve exact IEEE-754 `f64` outputs with zero RAM traffic.
    let mut fused_skip = vec![false; n_nodes];
    let mut fused_chains: Vec<Option<(usize, Vec<usize>)>> = vec![None; n_nodes];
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

    let mut ev_streams: Vec<Option<StreamRef<'_>>> = vec![None; n_nodes];
    let mut ann_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];
    let mut rip_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];
    let mut mx_vecs: Vec<Option<Arc<Vec<f64>>>> = vec![None; n_nodes];

    // Propagate demand backwards so PassThrough nodes only ask upstream sources for `ann`,
    // `rip`, or `mx` when they (or a downstream PassThrough) actually keep that output.
    // Prevents non-layer 1-edge PassThrough graphs (`!plan_needs_grouping`) from demanding `mx`.
    let mut rip_consumers = vec![0usize; n_nodes];
    let mut ann_consumers = vec![0usize; n_nodes];
    let mut mx_consumers = vec![0usize; n_nodes];
    let mut need_ann: Vec<bool> = plan.nodes.iter().map(|n| n.keep_ann).collect();
    let mut need_rip: Vec<bool> = plan.nodes.iter().map(|n| n.keep_rip).collect();
    let mut need_mx: Vec<bool> = plan.nodes.iter().map(|n| n.keep_mx).collect();
    for nid in (0..n_nodes).rev() {
        let node = &plan.nodes[nid];
        if let DagNodeOp::PassThrough { .. } = node.op {
            for e in &node.edges {
                if need_rip[nid] {
                    rip_consumers[e.source] += 1;
                    need_rip[e.source] = true;
                }
                if node.edges.len() == 1 {
                    if need_ann[nid] {
                        ann_consumers[e.source] += 1;
                        need_ann[e.source] = true;
                    }
                    if need_mx[nid] {
                        mx_consumers[e.source] += 1;
                        need_mx[e.source] = true;
                    }
                }
            }
        }
    }

    for (nid, node) in plan.nodes.iter().enumerate() {
        if fused_skip[nid] {
            continue;
        }

        // Fast zero-allocation fused path for treaty terms (both with and without fused filter/uplift chains).
        if is_fusible_term_op(&node.op) {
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
                // Keep signed row contributions intact until `eval_term_trials` sums each
                // occurrence, so multi-edge and weighted inputs match 1-edge COMBINATION.
                StreamRef::Owned(Arc::new(comb))
            } else {
                StreamRef::Borrowed(base_losses)
            };

            let (opt_ev, ann, mx, opt_rip) = eval_term_fused(
                &node.op,
                grouping.ok_or_else(missing_grouping)?,
                input_ref.as_slice(),
                rp_ids,
                day_of_year,
                &stages,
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
                None if node.keep_mx || mx_consumers[nid] > 0 => Some(Arc::new(
                    max_occurrence_by_trial(grouping.ok_or_else(missing_grouping)?, src_ev.as_slice()),
                )),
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
                        let keep_signed = is_combination
                            || matches!(
                                node.op,
                                DagNodeOp::IlwOption { .. }
                                    | DagNodeOp::LossSizeFilter { .. }
                                    | DagNodeOp::EventOrderFilter { .. }
                                    | DagNodeOp::DateWindowFilter { .. }
                                    | DagNodeOp::Uplift { .. }
                            );
                        if !keep_signed {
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
                    let filtered: Vec<f64> = if let Some(grp) = grouping {
                        eval_rows_trials(
                            grp,
                            n_rows,
                            parallel_inner,
                            &|s: usize,
                              e: usize,
                              nocc: usize,
                              row_occ: &[u32],
                              dst: &mut [f64],
                              sc: &mut OccScratch| {
                                dst.copy_from_slice(&src_s[s..e]);
                                if nocc == 0 {
                                    for (v, &d) in dst.iter_mut().zip(day_of_year[s..e].iter()) {
                                        let ok = if sd <= ed {
                                            (sd..=ed).contains(&d)
                                        } else {
                                            d >= sd || d <= ed
                                        };
                                        if !ok {
                                            *v = 0.0;
                                        }
                                    }
                                } else {
                                    date_window_rows(
                                        dst,
                                        &day_of_year[s..e],
                                        row_occ,
                                        nocc,
                                        sd,
                                        ed,
                                        &mut sc.totals,
                                    );
                                }
                            },
                        )
                    } else if sd <= ed {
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
                    let filtered = eval_loss_size_filter_on(
                        grouping.ok_or_else(missing_grouping)?,
                        src_s,
                        *min_loss,
                        *max_loss,
                        parallel_inner,
                    );
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::EventOrderFilter { params } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let filtered = eval_event_order_filter_on(
                        grouping.ok_or_else(missing_grouping)?,
                        src_s,
                        params,
                        parallel_inner,
                    );
                    out_ev = StreamRef::Owned(Arc::new(filtered));
                }
                DagNodeOp::Uplift {
                    factor,
                    additive_load,
                } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let f = *factor;
                    let add = *additive_load;
                    let lifted: Vec<f64> = if add == 0.0 {
                        // A plain factor is the same per row and per occurrence.
                        src_s.iter().map(|&v| uplift_row(v, f, 0.0)).collect()
                    } else {
                        // The load is added once per occurrence and shared across its rows.
                        eval_rows_trials(
                            grouping.ok_or_else(missing_grouping)?,
                            n_rows,
                            parallel_inner,
                            &|s: usize,
                              e: usize,
                              nocc: usize,
                              row_occ: &[u32],
                              dst: &mut [f64],
                              sc: &mut OccScratch| {
                                if nocc == 0 {
                                    for (d, &v) in dst.iter_mut().zip(src_s[s..e].iter()) {
                                        *d = uplift_row(v, f, add);
                                    }
                                } else {
                                    dst.copy_from_slice(&src_s[s..e]);
                                    uplift_additive_rows(dst, row_occ, nocc, f, add, &mut sc.totals);
                                }
                            },
                        )
                    };
                    out_ev = StreamRef::Owned(Arc::new(lifted));
                }
                DagNodeOp::FxConversion { rate } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let r = *rate;
                    let converted: Vec<f64> = src_s.iter().map(|&v| v * r).collect();
                    out_ev = StreamRef::Owned(Arc::new(converted));
                }
                DagNodeOp::OccXl { .. }
                | DagNodeOp::AggXl { .. }
                | DagNodeOp::QuotaShare { .. }
                | DagNodeOp::SurplusShare { .. }
                | DagNodeOp::CascadingTower { .. } => {
                    // Treaty terms are always handled by the fused path above.
                    return Err(format!(
                        "Internal error: treaty term node {} reached the generic path",
                        node.node_id
                    ));
                }
                DagNodeOp::IlwOption {
                    trigger,
                    exhaustion,
                    cap,
                    trigger_type,
                } => {
                    let src_s = combined_ref.as_ref().unwrap().as_slice();
                    let need_mx_here = node.keep_mx || mx_consumers[nid] > 0;
                    // The per-row payouts are only built when this node keeps them or another
                    // node reads them.
                    let need_ev_here = node.keep_ev || remaining_uses[nid] > 0;
                    let (ev, ann, mx) = eval_ilw_option(
                        src_s,
                        trial_ids,
                        grouping.ok_or_else(missing_grouping)?,
                        *trigger,
                        *exhaustion,
                        *cap,
                        trigger_type,
                        need_ev_here,
                        need_mx_here,
                        parallel_inner,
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
                        out_mx = Some(max_occurrence_by_trial(
                            grouping.ok_or_else(missing_grouping)?,
                            out_ev.as_slice(),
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
                out_mx = Some(max_occurrence_by_trial(
                    grouping.ok_or_else(missing_grouping)?,
                    out_ev.as_slice(),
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
///
/// Deals that read the same loss table (the same `trial_ids`, `event_ids` and `day_of_year`
/// arrays and the same trial count) share one occurrence grouping, built once before the deals
/// are spread across the workers.
pub fn eval_dags_batch_core(inputs: &[BatchDagInput<'_>]) -> Result<Vec<DagEvalOutput>, String> {
    let parallel_inner = inputs.len() <= 1;

    // Identity of a table: where its three key columns live, their length and the trial count.
    type TableKey = (usize, usize, usize, usize, usize);
    let mut keys: Vec<TableKey> = Vec::new();
    let mut table_of: Vec<Option<usize>> = Vec::with_capacity(inputs.len());
    for inp in inputs {
        let n = inp.trial_ids.len();
        if !plan_needs_grouping(inp.plan) || inp.event_ids.len() != n || inp.day_of_year.len() != n {
            table_of.push(None);
            continue;
        }
        let key: TableKey = (
            inp.trial_ids.as_ptr() as usize,
            inp.event_ids.as_ptr() as usize,
            inp.day_of_year.as_ptr() as usize,
            n,
            inp.num_trials,
        );
        let slot = match keys.iter().position(|k| *k == key) {
            Some(p) => p,
            None => {
                keys.push(key);
                keys.len() - 1
            }
        };
        table_of.push(Some(slot));
    }
    // One check, one sort if needed and one grouping per distinct table. A table with a bad
    // trial id gets nothing shared: each of its deals then reports the error itself.
    let mut tables: Vec<Option<SharedTable>> = Vec::with_capacity(keys.len());
    for slot in 0..keys.len() {
        let first = table_of
            .iter()
            .position(|t| *t == Some(slot))
            .map(|i| &inputs[i]);
        let shared = first.and_then(|inp| {
            SharedTable::prepare(
                inp.trial_ids,
                inp.event_ids,
                inp.day_of_year,
                inp.num_trials,
                true,
            )
            .ok()
        });
        tables.push(shared);
    }

    inputs
        .par_iter()
        .zip(table_of.par_iter())
        .map(|(inp, slot)| {
            let shared = slot.and_then(|s| tables[s].as_ref());
            eval_dag_core_shared(
                inp.plan,
                inp.trial_ids,
                inp.event_ids,
                inp.day_of_year,
                inp.rp_ids,
                inp.base_losses,
                inp.num_trials,
                &inp.external_streams,
                parallel_inner,
                shared,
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

    // ── Occurrence-level stages and ILW, against brute force ────────────────────────────

    fn test_node(id: &str, op: DagNodeOp, source: Option<usize>, keep: bool) -> DagNodePlan {
        DagNodePlan {
            node_id: id.into(),
            edges: source
                .map(|s| {
                    vec![DagEdgePlan {
                        source: s,
                        sign: 1.0,
                        weight: 1.0,
                    }]
                })
                .unwrap_or_default(),
            op,
            keep_ann: keep,
            keep_rip: false,
            keep_ev: keep,
            keep_mx: keep,
        }
    }

    /// A seeded table: 60 trials, occurrences of 1 to 4 rows, sorted by (trial, day, event id).
    /// Rows of one occurrence share the day and sit in different region-perils.
    #[allow(clippy::type_complexity)]
    fn split_table() -> (Vec<u32>, Vec<u64>, Vec<u16>, Vec<i32>, Vec<f64>, usize) {
        let mut state = 0x9E37_79B9_7F4A_7C15u64;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let num_trials = 60usize;
        let (mut tr, mut ev, mut dy, mut rp, mut ls) = (vec![], vec![], vec![], vec![], vec![]);
        for t in 1..=num_trials as u32 {
            let n_occ = (next() % 7) as u16;
            for k in 0..n_occ {
                // Days grow inside the trial; every other occurrence shares the day of the
                // one before it, so day ties are covered too.
                let day = 10 + 40 * (k / 2);
                let event = 1000 * (t as u64) + k as u64;
                let rows = 1 + (next() % 4) as i32;
                for r in 0..rows {
                    tr.push(t);
                    ev.push(event);
                    dy.push(day);
                    rp.push(r);
                    ls.push(1.0 + (next() % 4000) as f64 / 100.0);
                }
            }
        }
        (tr, ev, dy, rp, ls, num_trials)
    }

    /// Row lists of the occurrences of each trial, in table order (the table is sorted).
    fn brute_occurrences(tr: &[u32], ev: &[u64], dy: &[u16], num_trials: usize) -> Vec<Vec<Vec<usize>>> {
        let mut out: Vec<Vec<Vec<usize>>> = vec![Vec::new(); num_trials];
        for i in 0..tr.len() {
            let t = (tr[i] - 1) as usize;
            let same = i > 0 && tr[i - 1] == tr[i] && ev[i - 1] == ev[i] && dy[i - 1] == dy[i];
            if same {
                out[t].last_mut().unwrap().push(i);
            } else {
                out[t].push(vec![i]);
            }
        }
        out
    }

    fn find<'a>(pairs: &'a [(String, Vec<f64>)], id: &str) -> &'a [f64] {
        &pairs.iter().find(|(k, _)| k == id).unwrap().1
    }

    fn assert_close(got: &[f64], want: &[f64], what: &str) {
        assert_eq!(got.len(), want.len(), "{what}: length");
        for (i, (g, w)) in got.iter().zip(want.iter()).enumerate() {
            assert!((g - w).abs() < 1e-9, "{what}: row {i}: got {g}, want {w}");
        }
    }

    #[test]
    fn test_ilw_triggers_match_brute_force_per_occurrence() {
        let (tr, ev, dy, rp, ls, num_trials) = split_table();
        let occs = brute_occurrences(&tr, &ev, &dy, num_trials);
        let (trigger, exhaustion, cap) = (45.0, 95.0, 20.0);
        let kinds = ["BINARY", "PRO_RATA", "SECOND_EVENT"];
        let mut nodes = vec![test_node(
            "src",
            DagNodeOp::LossSource {
                zero: false,
                allowed_rp_ids: None,
                external_idx: None,
            },
            None,
            false,
        )];
        for kind in kinds {
            nodes.push(test_node(
                kind,
                DagNodeOp::IlwOption {
                    trigger,
                    exhaustion,
                    cap,
                    trigger_type: kind.into(),
                },
                Some(0),
                true,
            ));
        }
        let plan = DagPlan { nodes };

        for parallel in [false, true] {
            let out = eval_dag_core(&plan, &tr, &ev, &dy, &rp, &ls, num_trials, &[], parallel).unwrap();
            for kind in kinds {
                let mut want_ev = vec![0.0; ls.len()];
                let mut want_ann = vec![0.0; num_trials];
                let mut want_mx = vec![0.0; num_trials];
                for (t, trial) in occs.iter().enumerate() {
                    let totals: Vec<f64> = trial.iter().map(|rows| rows.iter().map(|&i| ls[i]).sum()).collect();
                    let hits = totals.iter().filter(|&&x| x >= trigger).count();
                    let mut used = 0.0;
                    let mut paid_first = false;
                    for (rows, &tot) in trial.iter().zip(totals.iter()) {
                        let pay = match kind {
                            "PRO_RATA" => {
                                let raw: f64 = ((tot - trigger) / (exhaustion - trigger)).clamp(0.0, 1.0) * cap;
                                raw.min((cap - used).max(0.0))
                            }
                            "SECOND_EVENT" => {
                                if hits >= 2 && tot >= trigger {
                                    cap / hits as f64
                                } else {
                                    0.0
                                }
                            }
                            _ => {
                                if tot >= trigger && !paid_first {
                                    paid_first = true;
                                    cap
                                } else {
                                    0.0
                                }
                            }
                        };
                        used += pay;
                        if pay > want_mx[t] {
                            want_mx[t] = pay;
                        }
                        for &i in rows {
                            want_ev[i] = pay * ls[i] / tot;
                        }
                    }
                    want_ann[t] = if kind == "SECOND_EVENT" && hits >= 2 { cap } else { used };
                }
                assert!(want_ann.iter().any(|&a| a > 0.0), "{kind}: nothing triggers");
                assert_close(find(&out.events, kind), &want_ev, &format!("{kind} per-row parallel={parallel}"));
                assert_close(find(&out.annual, kind), &want_ann, &format!("{kind} annual parallel={parallel}"));
                assert_close(find(&out.occurrence, kind), &want_mx, &format!("{kind} largest parallel={parallel}"));
            }
        }
    }

    #[test]
    fn test_fused_size_filter_and_additive_uplift_act_on_the_occurrence() {
        let (tr, ev, dy, rp, ls, num_trials) = split_table();
        let occs = brute_occurrences(&tr, &ev, &dy, num_trials);
        let (min_loss, max_loss, factor, load) = (20.0, 90.0, 1.2, 6.0);
        let occ = OccXlParams {
            occ_limit: 40.0,
            occ_attachment: 25.0,
            occ_franchise: 0.0,
            reinstatements: Some(1.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: 1.0,
        };

        // Brute force: size filter on the occurrence total, then the load once per occurrence.
        let mut want_stream = vec![0.0; ls.len()];
        for trial in &occs {
            for rows in trial {
                let tot: f64 = rows.iter().map(|&i| ls[i]).sum();
                if tot < min_loss || tot > max_loss {
                    continue;
                }
                let scaled: f64 = rows.iter().map(|&i| ls[i] * factor).sum();
                for &i in rows {
                    want_stream[i] = ls[i] * factor + load * (ls[i] * factor / scaled);
                }
            }
        }
        // A per-row filter or a per-row load would give another stream.
        let per_row: Vec<f64> = ls
            .iter()
            .map(|&v| if (min_loss..=max_loss).contains(&v) { v * factor + load } else { 0.0 })
            .collect();
        assert!(per_row.iter().zip(want_stream.iter()).any(|(a, b)| (a - b).abs() > 1e-6));

        let build = |keep_stages: bool| DagPlan {
            nodes: vec![
                test_node(
                    "src",
                    DagNodeOp::LossSource {
                        zero: false,
                        allowed_rp_ids: None,
                        external_idx: None,
                    },
                    None,
                    false,
                ),
                test_node(
                    "lsf",
                    DagNodeOp::LossSizeFilter {
                        min_loss,
                        max_loss: Some(max_loss),
                    },
                    Some(0),
                    keep_stages,
                ),
                test_node(
                    "upl",
                    DagNodeOp::Uplift {
                        factor,
                        additive_load: load,
                    },
                    Some(1),
                    keep_stages,
                ),
                test_node("occ", DagNodeOp::OccXl { params: occ.clone() }, Some(2), true),
            ],
        };
        for parallel in [false, true] {
            // Stages kept: nothing is fused, every node runs on its own.
            let unfused = eval_dag_core(&build(true), &tr, &ev, &dy, &rp, &ls, num_trials, &[], parallel).unwrap();
            assert_close(find(&unfused.events, "upl"), &want_stream, "unfused uplift stream");
            // Stages not kept: both are fused into the layer's per-trial pass.
            let fused = eval_dag_core(&build(false), &tr, &ev, &dy, &rp, &ls, num_trials, &[], parallel).unwrap();
            for (name, a, b) in [
                ("per-row", find(&fused.events, "occ"), find(&unfused.events, "occ")),
                ("annual", find(&fused.annual, "occ"), find(&unfused.annual, "occ")),
                ("largest", find(&fused.occurrence, "occ"), find(&unfused.occurrence, "occ")),
            ] {
                assert_close(a, b, &format!("fused vs unfused {name} parallel={parallel}"));
            }
            assert!(find(&fused.annual, "occ").iter().any(|&a| a > 0.0));
        }
    }

    #[test]
    fn test_non_layer_passthrough_without_keep_mx_does_not_crash() {
        // C-02 regression: LossSource -> PassThrough with keep_mx=false has !plan_needs_grouping.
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
                    node_id: "out".into(),
                    edges: vec![DagEdgePlan {
                        source: 0,
                        sign: 1.0,
                        weight: 1.0,
                    }],
                    op: DagNodeOp::PassThrough {
                        is_combination: false,
                        empty_is_zero: false,
                    },
                    keep_ann: true,
                    keep_rip: false,
                    keep_ev: true,
                    keep_mx: false,
                },
            ],
        };
        let out = eval_dag_core(&plan, &[1, 2], &[10, 20], &[100, 200], &[0, 0], &[15.0, 25.0], 2, &[], false)
            .expect("non-layer PassThrough with keep_mx=false must not crash");
        assert_close(find(&out.annual, "out"), &[15.0, 25.0], "passthrough annual");
        assert_close(find(&out.events, "out"), &[15.0, 25.0], "passthrough events");
    }

    #[test]
    fn test_aggregate_ilw_caps_event_payout_with_negative_rows() {
        // H-06.1 regression: subject [-50, +150] (sum = 100) into cap=20 must emit [0, 20], never [-10, +30].
        let plan = DagPlan {
            nodes: vec![
                test_node(
                    "src",
                    DagNodeOp::LossSource {
                        zero: false,
                        allowed_rp_ids: None,
                        external_idx: None,
                    },
                    None,
                    false,
                ),
                test_node(
                    "ilw",
                    DagNodeOp::IlwOption {
                        trigger: 50.0,
                        exhaustion: 100.0,
                        cap: 20.0,
                        trigger_type: "AGGREGATE".into(),
                    },
                    Some(0),
                    true,
                ),
            ],
        };
        let out = eval_dag_core(&plan, &[1, 1], &[10, 20], &[100, 200], &[0, 0], &[-50.0, 150.0], 1, &[], false).unwrap();
        assert_close(find(&out.annual, "ilw"), &[20.0], "agg ilw annual");
        assert_close(find(&out.events, "ilw"), &[0.0, 20.0], "agg ilw events");
        assert_close(find(&out.occurrence, "ilw"), &[20.0], "agg ilw max_occ <= cap");
    }
}
