use rayon::prelude::*;
use serde::{Deserialize, Deserializer, Serialize};

use crate::occurrence::{
    check_finite, eval_filter_trials, eval_rows_trials, eval_term_trials, NoStage, OccScratch,
    SortedTable, TermOutput, TrialGroups,
};

fn deserialize_null_default<'de, D, T>(deserializer: D) -> Result<T, D::Error>
where
    T: Default + Deserialize<'de>,
    D: Deserializer<'de>,
{
    Ok(Option::<T>::deserialize(deserializer)?.unwrap_or_default())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OccXlParams {
    pub occ_limit: f64,
    pub occ_attachment: f64,
    #[serde(default, deserialize_with = "deserialize_null_default")]
    pub occ_franchise: f64,
    /// None = unlimited reinstatements; Some(k) => total annual limit = (1.0 + k) * occ_limit
    #[serde(default)]
    pub reinstatements: Option<f64>,
    /// Reinstatement premium rate as fraction of deposit premium per full limit reinstated (e.g. 1.0 = 100% pro-rata)
    #[serde(default, deserialize_with = "deserialize_null_default")]
    pub rip_rate: f64,
    #[serde(default, deserialize_with = "deserialize_null_default")]
    pub deposit_premium: f64,
    pub placed_share: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AggXlParams {
    pub agg_limit: f64,
    pub agg_attachment: f64,
    pub per_event_franchise: f64,
    pub per_event_cap: Option<f64>,
    pub placed_share: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QuotaShareParams {
    pub cession_share: f64,
    pub event_cap: Option<f64>,
    /// Optional annual aggregate cession cap (enables AggregateQuotaShare)
    pub agg_cap: Option<f64>,
    pub placed_share: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SurplusShareParams {
    pub retention_line: f64,
    pub num_lines: f64,
    pub placed_share: f64,
    /// Sum insured the surplus lines are written against. `0` means the treaty is
    /// full: capacity is `(num_lines + 1) * retention_line`.
    #[serde(default)]
    pub subject_sum_insured: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EventOrderParams {
    /// 1-indexed inclusive min event order within trial (e.g. 2 for 2nd+ events)
    pub min_order: usize,
    /// 1-indexed inclusive max event order within trial (None = unbounded)
    pub max_order: Option<usize>,
    /// Minimum event loss required to count toward event order
    pub min_loss_threshold: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CurvePoint {
    pub loss_threshold: f64,
    pub factor: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpliftRule {
    /// -1 means wildcard (applies to all region_peril_ids)
    pub region_peril_id: i32,
    pub flat_severity_factor: f64,
    /// Optional piecewise-linear curve uplift sorted by loss_threshold ascending
    pub curve_points: Vec<CurvePoint>,
    pub additive_load: f64,
    pub min_loss: Option<f64>,
    pub max_loss: Option<f64>,
    /// Optional deterministic frequency thinning factor in (0, 1]; None or >= 1 keeps all events.
    #[serde(default)]
    pub frequency_factor: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LayerStateSnapshot {
    pub remaining_agg_limit: f64,
    pub agg_deductible_eroded: f64,
    pub reinstatements_used: f64,
    pub reinstatements_remaining: Option<f64>,
    pub exhausted: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SingleLossStep {
    pub event_index: usize,
    pub subject_loss: f64,
    pub loss_to_layer: f64,
    pub ceded_loss: f64,
    pub rip_due: f64,
    pub state_before: LayerStateSnapshot,
    pub state_after: LayerStateSnapshot,
}

#[inline]
pub fn interpolate_curve(loss: f64, points: &[CurvePoint]) -> f64 {
    if points.is_empty() {
        return 1.0;
    }
    if loss <= points[0].loss_threshold {
        return points[0].factor;
    }
    let last = &points[points.len() - 1];
    if loss >= last.loss_threshold {
        return last.factor;
    }
    for w in points.windows(2) {
        let p0 = &w[0];
        let p1 = &w[1];
        if loss >= p0.loss_threshold && loss <= p1.loss_threshold {
            let span = p1.loss_threshold - p0.loss_threshold;
            if span <= 0.0 {
                return p1.factor;
            }
            let t = (loss - p0.loss_threshold) / span;
            return p0.factor + t * (p1.factor - p0.factor);
        }
    }
    1.0
}

/// One uplift rule on a loss that is its own occurrence. `curve` gives the curve factor.
#[inline(always)]
fn apply_rule_scalar(loss: f64, rp_id: i32, r: &UpliftRule, curve: impl Fn(&UpliftRule) -> f64) -> f64 {
    if r.region_peril_id != -1 && r.region_peril_id != rp_id {
        return loss;
    }
    let mut out = loss * r.flat_severity_factor * curve(r) + r.additive_load;
    if let Some(mn) = r.min_loss {
        if out < mn {
            out = mn;
        }
    }
    if let Some(mx) = r.max_loss {
        if out > mx {
            out = mx;
        }
    }
    if out < 0.0 {
        0.0
    } else {
        out
    }
}

/// Uplift rules on a loss that is its own occurrence.
///
/// Every severity curve covering this row reads the same size: the loss as it stood when the
/// first curve rule covering this row was reached. Unrelated curve rules for other region-perils
/// never freeze the size for this row, and two curve rules covering this row never compound
/// through the size. `uplift_occurrence_rows` holds the same rule.
#[inline]
pub fn apply_uplift_scalar(loss: f64, rp_id: i32, rules: &[UpliftRule]) -> f64 {
    uplift_scalar_all(loss, rp_id, rules)
}

/// Apply all rules to a single-row occurrence, snapshotting `curve_size` lazily at the first
/// curve rule that actually covers `rp_id`.
#[inline(always)]
fn uplift_scalar_all(loss: f64, rp_id: i32, rules: &[UpliftRule]) -> f64 {
    if loss <= 0.0 {
        return 0.0;
    }
    let mut out = loss;
    let mut curve_size: Option<f64> = None;
    for r in rules {
        if r.region_peril_id != -1 && r.region_peril_id != rp_id {
            continue;
        }
        let curve_f = if r.curve_points.is_empty() {
            1.0
        } else {
            let sz = *curve_size.get_or_insert(out);
            interpolate_curve(sz, &r.curve_points)
        };
        out = apply_rule_scalar(out, rp_id, r, |_| curve_f);
    }
    if out < 0.0 {
        0.0
    } else {
        out
    }
}

/// Core single-period stateful OccXL pass.
/// Shared verbatim between stochastic YELT evaluation and deterministic / claims runs.
#[inline]
pub fn eval_occ_xl_period(
    losses: &[f64],
    params: &OccXlParams,
    out_ceded: &mut [f64],
) -> (f64, f64, f64) {
    let annual_cap = match params.reinstatements {
        Some(k) => (1.0 + k.max(0.0)) * params.occ_limit,
        None => f64::INFINITY,
    };
    let mut cum_layer_loss = 0.0_f64;
    let mut total_ceded = 0.0_f64;
    let mut max_occ_ceded = 0.0_f64;
    let mut total_rip = 0.0_f64;

    for (i, &gross) in losses.iter().enumerate() {
        if gross <= 0.0 || gross < params.occ_franchise {
            out_ceded[i] = 0.0;
            continue;
        }
        let raw_layer = (gross - params.occ_attachment).clamp(0.0, params.occ_limit.max(0.0));
        let remaining = (annual_cap - cum_layer_loss).max(0.0);
        let in_layer = raw_layer.min(remaining);
        cum_layer_loss += in_layer;

        // Pro-rata reinstatement premium applies to limit consumed up to reinstatable amount
        if in_layer > 0.0 && params.rip_rate > 0.0 && params.occ_limit > 0.0 {
            let reinstatable_cap = match params.reinstatements {
                Some(k) => k.max(0.0) * params.occ_limit,
                None => f64::INFINITY,
            };
            let prev_cum = cum_layer_loss - in_layer;
            let prev_reinstated = prev_cum.min(reinstatable_cap);
            let new_reinstated = cum_layer_loss.min(reinstatable_cap);
            let newly_reinstated = (new_reinstated - prev_reinstated).max(0.0);
            total_rip += (newly_reinstated / params.occ_limit)
                * params.rip_rate
                * params.deposit_premium
                * params.placed_share;
        }

        let ceded = in_layer * params.placed_share;
        out_ceded[i] = ceded;
        total_ceded += ceded;
        if ceded > max_occ_ceded {
            max_occ_ceded = ceded;
        }
    }

    (total_ceded, max_occ_ceded, total_rip)
}

/// Core single-period stateful AggXL pass.
/// Shared verbatim between stochastic YELT evaluation and deterministic / claims runs.
#[inline]
pub fn eval_agg_xl_period(
    losses: &[f64],
    params: &AggXlParams,
    out_ceded: &mut [f64],
) -> (f64, f64) {
    let mut cum_subject = 0.0_f64;
    let mut cum_layer = 0.0_f64;
    let mut total_ceded = 0.0_f64;
    let mut max_occ_ceded = 0.0_f64;

    for (i, &gross) in losses.iter().enumerate() {
        if gross <= 0.0 || gross < params.per_event_franchise {
            out_ceded[i] = 0.0;
            continue;
        }
        let capped = match params.per_event_cap {
            Some(c) => gross.min(c),
            None => gross,
        };
        cum_subject += capped;
        let target_layer = (cum_subject - params.agg_attachment).clamp(0.0, params.agg_limit.max(0.0));
        let in_layer = (target_layer - cum_layer).max(0.0);
        cum_layer += in_layer;

        let ceded = in_layer * params.placed_share;
        out_ceded[i] = ceded;
        total_ceded += ceded;
        if ceded > max_occ_ceded {
            max_occ_ceded = ceded;
        }
    }

    (total_ceded, max_occ_ceded)
}

/// Detailed deterministic trace for OccXL using identical logic to eval_occ_xl_period.
pub fn trace_occ_xl_deterministic(losses: &[f64], params: &OccXlParams) -> Vec<SingleLossStep> {
    let annual_cap = match params.reinstatements {
        Some(k) => (1.0 + k.max(0.0)) * params.occ_limit,
        None => f64::INFINITY,
    };
    let reinstatable_cap = match params.reinstatements {
        Some(k) => k.max(0.0) * params.occ_limit,
        None => f64::INFINITY,
    };
    let mut cum_layer_loss = 0.0_f64;
    let mut steps = Vec::with_capacity(losses.len());

    for (i, &gross) in losses.iter().enumerate() {
        let rem_before = if annual_cap.is_finite() {
            (annual_cap - cum_layer_loss).max(0.0)
        } else {
            f64::INFINITY
        };
        let used_reinst_before = if params.occ_limit > 0.0 {
            (cum_layer_loss.min(reinstatable_cap)) / params.occ_limit
        } else {
            0.0
        };
        let state_before = LayerStateSnapshot {
            remaining_agg_limit: if rem_before.is_finite() { rem_before } else { -1.0 },
            agg_deductible_eroded: 0.0,
            reinstatements_used: used_reinst_before,
            reinstatements_remaining: params.reinstatements.map(|k| (k - used_reinst_before).max(0.0)),
            exhausted: annual_cap.is_finite() && cum_layer_loss >= annual_cap - 1e-9,
        };

        let mut in_layer = 0.0;
        let mut rip_due = 0.0;
        if gross > 0.0 && gross >= params.occ_franchise {
            let raw_layer = (gross - params.occ_attachment).clamp(0.0, params.occ_limit.max(0.0));
            let remaining = (annual_cap - cum_layer_loss).max(0.0);
            in_layer = raw_layer.min(remaining);
            let prev_cum = cum_layer_loss;
            cum_layer_loss += in_layer;

            if in_layer > 0.0 && params.rip_rate > 0.0 && params.occ_limit > 0.0 {
                let prev_r = prev_cum.min(reinstatable_cap);
                let new_r = cum_layer_loss.min(reinstatable_cap);
                let newly_r = (new_r - prev_r).max(0.0);
                rip_due = (newly_r / params.occ_limit)
                    * params.rip_rate
                    * params.deposit_premium
                    * params.placed_share;
            }
        }

        let rem_after = if annual_cap.is_finite() {
            (annual_cap - cum_layer_loss).max(0.0)
        } else {
            f64::INFINITY
        };
        let used_reinst_after = if params.occ_limit > 0.0 {
            (cum_layer_loss.min(reinstatable_cap)) / params.occ_limit
        } else {
            0.0
        };
        let state_after = LayerStateSnapshot {
            remaining_agg_limit: if rem_after.is_finite() { rem_after } else { -1.0 },
            agg_deductible_eroded: 0.0,
            reinstatements_used: used_reinst_after,
            reinstatements_remaining: params.reinstatements.map(|k| (k - used_reinst_after).max(0.0)),
            exhausted: annual_cap.is_finite() && cum_layer_loss >= annual_cap - 1e-9,
        };

        steps.push(SingleLossStep {
            event_index: i,
            subject_loss: gross,
            loss_to_layer: in_layer,
            ceded_loss: in_layer * params.placed_share,
            rip_due,
            state_before,
            state_after,
        });
    }

    steps
}

/// Detailed deterministic trace for AggXL using identical logic to eval_agg_xl_period.
pub fn trace_agg_xl_deterministic(losses: &[f64], params: &AggXlParams) -> Vec<SingleLossStep> {
    let mut cum_subject = 0.0_f64;
    let mut cum_layer = 0.0_f64;
    let mut steps = Vec::with_capacity(losses.len());

    for (i, &gross) in losses.iter().enumerate() {
        let state_before = LayerStateSnapshot {
            remaining_agg_limit: (params.agg_limit - cum_layer).max(0.0),
            agg_deductible_eroded: cum_subject.min(params.agg_attachment),
            reinstatements_used: 0.0,
            reinstatements_remaining: None,
            exhausted: cum_layer >= params.agg_limit - 1e-9,
        };

        let mut in_layer = 0.0;
        if gross > 0.0 && gross >= params.per_event_franchise {
            let capped = match params.per_event_cap {
                Some(c) => gross.min(c),
                None => gross,
            };
            cum_subject += capped;
            let target_layer = (cum_subject - params.agg_attachment).clamp(0.0, params.agg_limit.max(0.0));
            in_layer = (target_layer - cum_layer).max(0.0);
            cum_layer += in_layer;
        }

        let state_after = LayerStateSnapshot {
            remaining_agg_limit: (params.agg_limit - cum_layer).max(0.0),
            agg_deductible_eroded: cum_subject.min(params.agg_attachment),
            reinstatements_used: 0.0,
            reinstatements_remaining: None,
            exhausted: cum_layer >= params.agg_limit - 1e-9,
        };

        steps.push(SingleLossStep {
            event_index: i,
            subject_loss: gross,
            loss_to_layer: in_layer,
            ceded_loss: in_layer * params.placed_share,
            rip_due: 0.0,
            state_before,
            state_after,
        });
    }

    steps
}

/// Compute trial CSR offsets `[0..=num_trials]` for a YELT sorted by `trial_id` (1-indexed: 1..=num_trials).
pub fn build_trial_offsets(trial_ids: &[u32], num_trials: usize) -> Vec<usize> {
    let mut counts = vec![0usize; num_trials];
    for &t in trial_ids {
        if t >= 1 && (t as usize) <= num_trials {
            counts[(t - 1) as usize] += 1;
        }
    }
    let mut offsets = Vec::with_capacity(num_trials + 1);
    let mut acc = 0usize;
    offsets.push(0);
    for c in counts {
        acc += c;
        offsets.push(acc);
    }
    offsets
}

/// Event-Order Filter for one plain trial (one row per occurrence, in order).
#[inline]
pub fn event_order_plain(losses: &[f64], params: &EventOrderParams, out: &mut [f64]) {
    let mut rank = 0usize;
    for (i, &g) in losses.iter().enumerate() {
        if g > 0.0 && g >= params.min_loss_threshold {
            rank += 1;
            let in_max = params.max_order.map(|m| rank <= m).unwrap_or(true);
            out[i] = if rank >= params.min_order && in_max {
                g
            } else {
                0.0
            };
        } else {
            out[i] = 0.0;
        }
    }
}

/// Event-Order Filter on occurrence totals (already in day order): one keep flag per occurrence.
#[inline]
pub fn event_order_keep(totals: &[f64], params: &EventOrderParams, keep: &mut Vec<bool>) {
    let mut rank = 0usize;
    for &tot in totals {
        let mut k = false;
        if tot > 0.0 && tot >= params.min_loss_threshold {
            rank += 1;
            let in_max = params.max_order.map(|m| rank <= m).unwrap_or(true);
            k = rank >= params.min_order && in_max;
        }
        keep.push(k);
    }
}

#[inline]
fn loss_size_ok(v: f64, min_loss: f64, max_loss: Option<f64>) -> bool {
    match max_loss {
        Some(mx) => (min_loss..=mx).contains(&v),
        None => v >= min_loss,
    }
}

/// Event-Order Filter over a whole table, using the table's occurrence grouping.
pub fn eval_event_order_filter_on<G: TrialGroups + ?Sized>(
    g: &G,
    losses: &[f64],
    params: &EventOrderParams,
    parallel: bool,
) -> Vec<f64> {
    eval_filter_trials(
        g,
        losses,
        parallel,
        &|ls: &[f64], out: &mut [f64]| event_order_plain(ls, params, out),
        &|totals: &[f64], keep: &mut Vec<bool>| event_order_keep(totals, params, keep),
    )
}

/// Loss-Size Filter over a whole table: an occurrence is kept or dropped as a whole, on its total.
pub fn eval_loss_size_filter_on<G: TrialGroups + ?Sized>(
    g: &G,
    losses: &[f64],
    min_loss: f64,
    max_loss: Option<f64>,
    parallel: bool,
) -> Vec<f64> {
    eval_filter_trials(
        g,
        losses,
        parallel,
        &|ls: &[f64], out: &mut [f64]| {
            for (o, &v) in out.iter_mut().zip(ls.iter()) {
                *o = if loss_size_ok(v, min_loss, max_loss) { v } else { 0.0 };
            }
        },
        &|totals: &[f64], keep: &mut Vec<bool>| {
            keep.extend(totals.iter().map(|&t| loss_size_ok(t, min_loss, max_loss)));
        },
    )
}

/// Run one treaty term over a whole table given as raw columns.
///
/// Rows are grouped into occurrences on `(trial_id, event_id, day_of_year)` once. A table whose
/// trial ids are not sorted is sorted once (stable) and the per-row result is returned in the
/// caller's row order. `event_ids = None` means the caller asked for per-row terms.
fn run_single_term<P>(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    period: P,
) -> Result<TermOutput, String>
where
    P: Fn(&[f64], &mut [f64]) -> (f64, f64, f64) + Sync,
{
    if trial_ids.len() != losses.len() {
        return Err(format!(
            "trial_ids length ({}) does not match losses length ({})",
            trial_ids.len(),
            losses.len()
        ));
    }
    let tab = SortedTable::new(trial_ids, event_ids, day_of_year, num_trials)?;
    let ls = tab.sorted_rows(losses);
    let mut out = eval_term_trials(&tab.groups(), &ls, true, true, None::<&NoStage>, &period);
    out.ev = out.ev.map(|v| tab.unsort_rows(v));
    Ok(out)
}

/// The old entry points took no day column and could not fail. They keep that shape for
/// existing callers: a length mismatch on `event_ids` means per-row, and a trial id outside
/// `1..=num_trials` stops the run instead of returning wrong numbers.
fn legacy_term<P>(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    period: P,
) -> TermOutput
where
    P: Fn(&[f64], &mut [f64]) -> (f64, f64, f64) + Sync,
{
    let event_ids = event_ids.filter(|arr| arr.len() == losses.len());
    run_single_term(trial_ids, event_ids, None, losses, num_trials, period)
        .unwrap_or_else(|e| panic!("{e}"))
}

/// OccXL over a whole table, per occurrence `(trial_id, event_id, day_of_year)`.
/// Returns `(per-row ceded, annual ceded, largest occurrence ceded, reinstatement premium)`.
#[allow(clippy::type_complexity)]
pub fn eval_occ_xl_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    params: &OccXlParams,
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>), String> {
    let o = run_single_term(trial_ids, event_ids, day_of_year, losses, num_trials, |ls, out| {
        eval_occ_xl_period(ls, params, out)
    })?;
    Ok((o.ev.unwrap_or_default(), o.ann, o.mx, o.rip))
}

/// Parallel OccXL evaluation across all trials using Rayon (with optional per-event aggregation).
/// Occurrences are keyed on `(trial_id, event_id)`; use `eval_occ_xl_occurrences` to pass the day.
pub fn eval_occ_xl_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    params: &OccXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    let o = legacy_term(trial_ids, event_ids, losses, num_trials, |ls, out| {
        eval_occ_xl_period(ls, params, out)
    });
    (o.ev.unwrap_or_default(), o.ann, o.mx, o.rip)
}

/// Parallel OccXL evaluation across all trials using Rayon, one row = one occurrence.
pub fn eval_occ_xl_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    params: &OccXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    eval_occ_xl_parallel_with_events(trial_ids, None, losses, num_trials, params)
}

/// AggXL over a whole table, per occurrence `(trial_id, event_id, day_of_year)`.
pub fn eval_agg_xl_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    params: &AggXlParams,
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>), String> {
    let o = run_single_term(trial_ids, event_ids, day_of_year, losses, num_trials, |ls, out| {
        let (a, m) = eval_agg_xl_period(ls, params, out);
        (a, m, 0.0)
    })?;
    Ok((o.ev.unwrap_or_default(), o.ann, o.mx))
}

/// Parallel AggXL evaluation across all trials using Rayon (with optional per-event aggregation).
pub fn eval_agg_xl_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    params: &AggXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let o = legacy_term(trial_ids, event_ids, losses, num_trials, |ls, out| {
        let (a, m) = eval_agg_xl_period(ls, params, out);
        (a, m, 0.0)
    });
    (o.ev.unwrap_or_default(), o.ann, o.mx)
}

/// Parallel AggXL evaluation across all trials using Rayon.
pub fn eval_agg_xl_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    params: &AggXlParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    eval_agg_xl_parallel_with_events(trial_ids, None, losses, num_trials, params)
}

/// Deterministic 64-bit SplitMix64 hash keep-check matching `uplift_frequency.py`.
#[inline]
fn splitmix64_u64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^ (x >> 31)
}

#[inline]
pub fn frequency_keep_event(event_id: u64, factor: f64) -> bool {
    if factor >= 1.0 - 1e-9 {
        return true;
    }
    let scaled = factor.clamp(0.0, 1.0);
    let threshold = (scaled * 10_000.0).round_ties_even() as u64;
    (splitmix64_u64(event_id) % 10_000u64) < threshold
}

/// Deterministic 64-bit occurrence keep-check keyed on `(trial_id, event_id)`, used when an
/// `event_id` repeats across trials (e.g. ELT-simulated YELTs or rule-numbered tables) so each
/// occurrence thins independently while multi-region rows of the same occurrence stay together.
#[inline]
pub fn frequency_keep_occurrence(trial_id: u32, event_id: u64, factor: f64) -> bool {
    if factor >= 1.0 - 1e-9 {
        return true;
    }
    let scaled = factor.clamp(0.0, 1.0);
    let threshold = (scaled * 10_000.0).round_ties_even() as u64;
    let key = event_id ^ (trial_id as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15);
    (splitmix64_u64(key) % 10_000u64) < threshold
}

/// True when any `event_id` appears in more than one distinct trial (e.g. ELT-simulated YELTs).
fn has_cross_trial_event_repeats(trial_ids: &[u32], event_ids: &[u64]) -> bool {
    let mut seen: std::collections::HashMap<u64, u32> = std::collections::HashMap::new();
    for (&t, &e) in trial_ids.iter().zip(event_ids.iter()) {
        if let Some(&prev_t) = seen.get(&e) {
            if prev_t != t {
                return true;
            }
        } else {
            seen.insert(e, t);
        }
    }
    false
}

/// Parallel uplift evaluation across all YELT rows.
pub fn apply_uplifts_parallel(losses: &[f64], rp_ids: &[i32], rules: &[UpliftRule]) -> Vec<f64> {
    losses
        .par_iter()
        .zip(rp_ids.par_iter())
        .map(|(&l, &rp)| uplift_scalar_all(l, rp, rules))
        .collect()
}

/// Fused parallel uplift + deterministic frequency thinning in a single memory pass.
/// Thinning runs before uplift so zeroed rows stay zero.
pub fn apply_uplifts_and_thin_parallel(
    losses: &[f64],
    event_ids: &[u64],
    rp_ids: &[i32],
    rules: &[UpliftRule],
) -> Vec<f64> {
    let thinning_rules: Vec<(i32, f64)> = rules
        .iter()
        .filter_map(|r| {
            let f = r.frequency_factor?;
            if f < 1.0 - 1e-9 {
                Some((r.region_peril_id, f))
            } else {
                None
            }
        })
        .collect();
    if thinning_rules.is_empty() || event_ids.len() != losses.len() || rp_ids.len() != losses.len() {
        return apply_uplifts_parallel(losses, rp_ids, rules);
    }
    let n = losses.len();
    (0..n)
        .into_par_iter()
        .map(|i| {
            let rp = rp_ids[i];
            let eid = event_ids[i];
            for &(rule_rp, factor) in &thinning_rules {
                if (rule_rp == -1 || rule_rp == rp) && !frequency_keep_event(eid, factor) {
                    return 0.0;
                }
            }
            uplift_scalar_all(losses[i], rp, rules)
        })
        .collect()
}

/// True when a rule's result depends on the size of the loss: it has a severity curve, an
/// additive load or a min/max clamp. A flat factor alone gives the same answer row by row.
#[inline]
fn rule_reads_size(r: &UpliftRule) -> bool {
    !r.curve_points.is_empty()
        || r.additive_load != 0.0
        || r.min_loss.is_some()
        || r.max_loss.is_some()
}

/// Uplift rules on the rows `s..e` of one mapped trial, written to `out`.
///
/// A rule's size threshold is about the occurrence, not a single row. For each rule, in order:
/// 1. The size of an occurrence is the total of its rows (all region-perils) as it stood when
///    the first curve rule of the set was reached. Every later curve rule reads that same size,
///    so curves keyed to different regions do not compound through the size and their order
///    does not matter. Calibration relies on this: it writes one curve once per region key.
/// 2. Every row the rule covers (its region-peril, or all rows for the wildcard) is multiplied
///    by `flat_severity_factor` times the curve factor read at that size.
/// 3. The additive load is added once to the covered total of the occurrence, and `min_loss` /
///    `max_loss` clamp that covered total. The change is shared across the covered rows in
///    proportion to their positive loss (evenly when none is positive).
/// A row with no positive loss stays zero and is not counted. A row is floored at zero at the
/// end. An occurrence with a single row gets exactly `apply_uplift_scalar`.
fn uplift_occurrence_rows(
    losses: &[f64],
    rp_ids: &[i32],
    row_occ: &[u32],
    nocc: usize,
    rules: &[UpliftRule],
    out: &mut [f64],
    sc: &mut OccScratch,
) {
    // Per occurrence: `size` is the total of all its live rows before any curve, `covered` the total of
    // the rows the rule covers after the factor, `covered_pos` the positive part of that, and
    // `count` the number of covered rows.
    let OccScratch {
        totals: size,
        pos: covered,
        ceded: covered_pos,
        in_buf: count,
        ..
    } = sc;
    out.copy_from_slice(losses);
    let live = |j: usize| losses[j] > 0.0;
    size.clear();
    size.resize(nocc, 0.0);
    let mut occ_size_read = vec![false; nocc];
    for r in rules {
        let covers = |j: usize| live(j) && (r.region_peril_id == -1 || r.region_peril_id == rp_ids[j]);
        if !(0..losses.len()).any(&covers) {
            continue;
        }
        // Snapshot `size[o]` lazily only for occurrences that this curve rule actually covers,
        // so unrelated peril curve rules never freeze the size of other occurrences.
        if !r.curve_points.is_empty() {
            let mut any_needed = false;
            for j in 0..losses.len() {
                if covers(j) && !occ_size_read[row_occ[j] as usize] {
                    any_needed = true;
                    break;
                }
            }
            if any_needed {
                let mut touched = vec![false; nocc];
                for j in 0..losses.len() {
                    if covers(j) {
                        let o = row_occ[j] as usize;
                        if !occ_size_read[o] {
                            touched[o] = true;
                        }
                    }
                }
                for j in 0..losses.len() {
                    if live(j) {
                        let o = row_occ[j] as usize;
                        if touched[o] {
                            size[o] += out[j];
                        }
                    }
                }
                for o in 0..nocc {
                    if touched[o] {
                        occ_size_read[o] = true;
                    }
                }
            }
        }
        covered.clear();
        covered.resize(nocc, 0.0);
        covered_pos.clear();
        covered_pos.resize(nocc, 0.0);
        count.clear();
        count.resize(nocc, 0.0);
        for j in 0..losses.len() {
            if covers(j) {
                let o = row_occ[j] as usize;
                let curve_f = interpolate_curve(size[o], &r.curve_points);
                out[j] = out[j] * r.flat_severity_factor * curve_f;
                covered[o] += out[j];
                covered_pos[o] += out[j].max(0.0);
                count[o] += 1.0;
            }
        }
        if r.additive_load == 0.0 && r.min_loss.is_none() && r.max_loss.is_none() {
            continue;
        }
        for j in 0..losses.len() {
            if !covers(j) {
                continue;
            }
            let o = row_occ[j] as usize;
            let mut target = covered[o] + r.additive_load;
            if let Some(mn) = r.min_loss {
                if target < mn {
                    target = mn;
                }
            }
            if let Some(mx) = r.max_loss {
                if target > mx {
                    target = mx;
                }
            }
            if count[o] == 1.0 {
                out[j] = target.max(0.0);
            } else {
                let change = target - covered[o];
                let share = if covered_pos[o] > 0.0 {
                    out[j].max(0.0) / covered_pos[o]
                } else {
                    1.0 / count[o]
                };
                out[j] = (out[j] + change * share).max(0.0);
            }
        }
    }
    for (j, v) in out.iter_mut().enumerate() {
        if !live(j) || *v < 0.0 {
            *v = 0.0;
        }
    }
}

/// Uplift rules and frequency thinning over a whole loss table, per occurrence
/// `(trial_id, event_id, day_of_year)`.
///
/// A rule's severity curve, additive load and min/max clamp read the occurrence, not a single
/// row (see `uplift_occurrence_rows`). Rules with a flat factor only are applied row by row,
/// which gives the same numbers. A table whose trial ids are not sorted is sorted once and the
/// result comes back in the caller's row order.
pub fn apply_uplifts_and_thin_occurrences(
    losses: &[f64],
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: Option<&[u16]>,
    rp_ids: &[i32],
    rules: &[UpliftRule],
    num_trials: usize,
) -> Result<Vec<f64>, String> {
    let n = losses.len();
    if trial_ids.len() != n || event_ids.len() != n || rp_ids.len() != n {
        return Err(format!(
            "uplift columns must have one value per loss row ({n}): trial_ids {}, event_ids {}, rp_ids {}",
            trial_ids.len(),
            event_ids.len(),
            rp_ids.len()
        ));
    }
    let thinning_rules: Vec<(i32, f64)> = rules
        .iter()
        .filter_map(|r| {
            let f = r.frequency_factor?;
            if f < 1.0 - 1e-9 {
                Some((r.region_peril_id, f))
            } else {
                None
            }
        })
        .collect();
    let use_trial_key = !thinning_rules.is_empty() && has_cross_trial_event_repeats(trial_ids, event_ids);

    if !rules.iter().any(rule_reads_size) {
        if thinning_rules.is_empty() || !use_trial_key {
            // A loss that is not a number stays one here, and the next term refuses it.
            return Ok(apply_uplifts_and_thin_parallel(losses, event_ids, rp_ids, rules));
        }
        let out: Vec<f64> = (0..n)
            .into_par_iter()
            .map(|i| {
                let rp = rp_ids[i];
                let tr = trial_ids[i];
                let eid = event_ids[i];
                for &(rule_rp, factor) in &thinning_rules {
                    if (rule_rp == -1 || rule_rp == rp) && !frequency_keep_occurrence(tr, eid, factor) {
                        return 0.0;
                    }
                }
                uplift_scalar_all(losses[i], rp, rules)
            })
            .collect();
        return Ok(out);
    }
    // Below, a row with no positive loss becomes zero, which would hide a NaN.
    check_finite(losses)?;
    let tab = SortedTable::new(trial_ids, Some(event_ids), day_of_year, num_trials)?;
    let trs = &*tab.trial_ids;
    let ls_raw = tab.sorted_rows(losses);
    let rps = tab.sorted_rows(rp_ids);
    let evs = tab.sorted_rows(event_ids);
    // Run frequency thinning BEFORE occurrence severity curves so thinned-out region rows
    // do not inflate the occurrence total seen by surviving regions' curves.
    let ls_thinned: Option<Vec<f64>> = if !thinning_rules.is_empty() {
        Some(
            (0..n)
                .into_par_iter()
                .map(|i| {
                    let v = ls_raw[i];
                    if v <= 0.0 {
                        return v;
                    }
                    let rp = rps[i];
                    let eid = evs[i];
                    let tr = trs[i];
                    for &(rule_rp, factor) in &thinning_rules {
                        if rule_rp == -1 || rule_rp == rp {
                            let keep = if use_trial_key {
                                frequency_keep_occurrence(tr, eid, factor)
                            } else {
                                frequency_keep_event(eid, factor)
                            };
                            if !keep {
                                return 0.0;
                            }
                        }
                    }
                    v
                })
                .collect(),
        )
    } else {
        None
    };
    let ls: &[f64] = match &ls_thinned {
        Some(v) => v.as_slice(),
        None => &ls_raw,
    };
    let out = eval_rows_trials(
        &tab.groups(),
        n,
        true,
        &|s: usize, e: usize, nocc: usize, row_occ: &[u32], dst: &mut [f64], sc: &mut OccScratch| {
            if nocc == 0 {
                for (k, d) in dst.iter_mut().enumerate() {
                    *d = uplift_scalar_all(ls[s + k], rps[s + k], rules);
                }
            } else {
                uplift_occurrence_rows(&ls[s..e], &rps[s..e], row_occ, nocc, rules, dst, sc);
            }
        },
    );
    Ok(tab.unsort_rows(out))
}

/// Core single-period QuotaShare / AggregateQuotaShare pass.
#[inline]
pub fn eval_quota_share_period(
    losses: &[f64],
    params: &QuotaShareParams,
    out_ceded: &mut [f64],
) -> (f64, f64) {
    let mut cum_ceded = 0.0_f64;
    let mut max_occ = 0.0_f64;
    let agg_cap = params.agg_cap.unwrap_or(f64::INFINITY);

    for (i, &gross) in losses.iter().enumerate() {
        if gross <= 0.0 {
            out_ceded[i] = 0.0;
            continue;
        }
        let mut raw = gross * params.cession_share;
        if let Some(ec) = params.event_cap {
            raw = raw.min(ec);
        }
        let remaining = (agg_cap - cum_ceded).max(0.0);
        let in_layer = raw.min(remaining);
        cum_ceded += in_layer;
        let ceded = in_layer * params.placed_share;
        out_ceded[i] = ceded;
        if ceded > max_occ {
            max_occ = ceded;
        }
    }
    (cum_ceded * params.placed_share, max_occ)
}

/// Quota Share over a whole table, per occurrence `(trial_id, event_id, day_of_year)`.
pub fn eval_quota_share_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    params: &QuotaShareParams,
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>), String> {
    let o = run_single_term(trial_ids, event_ids, day_of_year, losses, num_trials, |ls, out| {
        let (a, m) = eval_quota_share_period(ls, params, out);
        (a, m, 0.0)
    })?;
    Ok((o.ev.unwrap_or_default(), o.ann, o.mx))
}

pub fn eval_quota_share_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    params: &QuotaShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let o = legacy_term(trial_ids, event_ids, losses, num_trials, |ls, out| {
        let (a, m) = eval_quota_share_period(ls, params, out);
        (a, m, 0.0)
    });
    (o.ev.unwrap_or_default(), o.ann, o.mx)
}

pub fn eval_quota_share_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    params: &QuotaShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    eval_quota_share_parallel_with_events(trial_ids, None, losses, num_trials, params)
}

/// Ceding share of a proportional surplus treaty.
///
/// `V` is the subject sum insured, or `(L + 1) * R` when that sum is not given.
/// `theta = min(L / (L + 1), max(0, (V - R) / V))` when `V > 0`, else `L / (L + 1)`.
fn surplus_cession_share(params: &SurplusShareParams) -> f64 {
    let lines = params.num_lines;
    let retention = params.retention_line;
    if lines <= 0.0 || retention <= 0.0 {
        return 0.0;
    }
    let full_capacity = (lines + 1.0) * retention;
    let sum_insured = if params.subject_sum_insured > 0.0 {
        params.subject_sum_insured
    } else {
        full_capacity
    };
    let full_share = lines / (lines + 1.0);
    if sum_insured > 0.0 {
        full_share.min(((sum_insured - retention) / sum_insured).max(0.0))
    } else {
        full_share
    }
}

/// One event of proportional surplus: `min(L * R, theta * X) * placed_share`.
/// Non-positive loss, non-positive lines, or a non-positive retention cedes nothing.
fn surplus_event_payout(loss: f64, params: &SurplusShareParams, theta: f64) -> f64 {
    if params.num_lines <= 0.0 || params.retention_line <= 0.0 || loss <= 0.0 || theta <= 0.0 {
        return 0.0;
    }
    let cap = params.num_lines * params.retention_line;
    cap.min(theta * loss) * params.placed_share
}

pub fn eval_surplus_share_period(
    losses: &[f64],
    params: &SurplusShareParams,
    out_ceded: &mut [f64],
) -> (f64, f64) {
    let theta = surplus_cession_share(params);
    let mut total = 0.0_f64;
    let mut max_occ = 0.0_f64;
    for (i, &loss) in losses.iter().enumerate() {
        let pay = surplus_event_payout(loss, params, theta);
        out_ceded[i] = pay;
        total += pay;
        if pay > max_occ {
            max_occ = pay;
        }
    }
    (total, max_occ)
}

/// Surplus Share over a whole table, per occurrence `(trial_id, event_id, day_of_year)`.
pub fn eval_surplus_share_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    params: &SurplusShareParams,
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>), String> {
    let o = run_single_term(trial_ids, event_ids, day_of_year, losses, num_trials, |ls, out| {
        let (a, m) = eval_surplus_share_period(ls, params, out);
        (a, m, 0.0)
    })?;
    Ok((o.ev.unwrap_or_default(), o.ann, o.mx))
}

/// Parallel proportional Surplus Share (with optional per-event aggregation).
pub fn eval_surplus_share_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    params: &SurplusShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let o = legacy_term(trial_ids, event_ids, losses, num_trials, |ls, out| {
        let (a, m) = eval_surplus_share_period(ls, params, out);
        (a, m, 0.0)
    });
    (o.ev.unwrap_or_default(), o.ann, o.mx)
}

/// Parallel proportional Surplus Share. Each event cedes `theta` of the loss,
/// capped at `num_lines * retention_line`, then multiplied by the placed share.
pub fn eval_surplus_share_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    params: &SurplusShareParams,
) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    eval_surplus_share_parallel_with_events(trial_ids, None, losses, num_trials, params)
}

/// Event-Order Filter over a whole table, per occurrence `(trial_id, event_id, day_of_year)`:
/// keeps only occurrences whose rank in day order inside the trial (among occurrences at or
/// above `min_loss_threshold`) falls in `[min_order, max_order]`.
pub fn eval_event_order_filter_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    params: &EventOrderParams,
) -> Result<Vec<f64>, String> {
    if trial_ids.len() != losses.len() {
        return Err(format!(
            "trial_ids length ({}) does not match losses length ({})",
            trial_ids.len(),
            losses.len()
        ));
    }
    let tab = SortedTable::new(trial_ids, event_ids, day_of_year, num_trials)?;
    let ls = tab.sorted_rows(losses);
    let out = eval_event_order_filter_on(&tab.groups(), &ls, params, true);
    Ok(tab.unsort_rows(out))
}

/// Parallel Event-Order Filter (with optional per-event aggregation): keeps only events whose
/// chronological rank within the trial (among events >= min_loss_threshold) falls in [min_order, max_order].
pub fn eval_event_order_filter_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    params: &EventOrderParams,
) -> Vec<f64> {
    let event_ids = event_ids.filter(|arr| arr.len() == losses.len());
    eval_event_order_filter_occurrences(trial_ids, event_ids, None, losses, num_trials, params)
        .unwrap_or_else(|e| panic!("{e}"))
}

/// Parallel Event-Order Filter: keeps only events whose chronological rank within the trial
/// (among events >= min_loss_threshold) falls in [min_order, max_order].
pub fn eval_event_order_filter_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    params: &EventOrderParams,
) -> Vec<f64> {
    eval_event_order_filter_parallel_with_events(trial_ids, None, losses, num_trials, params)
}

/// Single-period Cascading / Drop-Down Tower.
///
/// Layers are evaluated bottom-up by ascending `occ_attachment` (ties keep input order).
/// Each layer drops only by the per-occurrence limit shortfall `(occ_limit - avail_this_occ)`
/// of lower layers on this occurrence, so:
/// - Retained corridors stay intact whenever lower layers still have reinstated occurrence limit.
/// - Exhausting multiple reinstatements never over-drops upper layers by more than a lower layer's
///   single-occurrence thickness.
/// - A franchise block on a lower layer still advances the cursor to its effective attachment so
///   upper layers never drop to ground-up $0.
pub fn eval_cascading_period(
    losses: &[f64],
    layers: &[OccXlParams],
    out_total_ceded: &mut [f64],
) -> (f64, f64, f64) {
    let m = layers.len();
    if m == 0 {
        out_total_ceded.fill(0.0);
        return (0.0, 0.0, 0.0);
    }
    // Sort tranches bottom-up by attachment (stable on ties) if out of order.
    let mut order: Vec<usize> = (0..m).collect();
    if layers.windows(2).any(|w| w[1].occ_attachment.max(0.0) < w[0].occ_attachment.max(0.0)) {
        order.sort_by(|&a, &b| {
            layers[a]
                .occ_attachment
                .max(0.0)
                .total_cmp(&layers[b].occ_attachment.max(0.0))
                .then_with(|| a.cmp(&b))
        });
    }
    let mut cum_used = vec![0.0_f64; m];
    let annual_caps: Vec<f64> = order
        .iter()
        .map(|&idx| {
            let p = &layers[idx];
            match p.reinstatements {
                Some(k) => (1.0 + k.max(0.0)) * p.occ_limit.max(0.0),
                None => f64::INFINITY,
            }
        })
        .collect();
    let mut total_ceded = 0.0_f64;
    let mut max_occ = 0.0_f64;
    let mut total_rip = 0.0_f64;

    for (ev_idx, &gross) in losses.iter().enumerate() {
        let mut ev_ceded = 0.0_f64;
        let mut eroded_below = 0.0_f64;
        let mut cursor = 0.0_f64;
        for pos in 0..m {
            let p = &layers[order[pos]];
            let occ_lim = p.occ_limit.max(0.0);
            let rem_before = if annual_caps[pos].is_finite() {
                (annual_caps[pos] - cum_used[pos]).max(0.0)
            } else {
                f64::INFINITY
            };
            let avail_this_occ = occ_lim.min(rem_before);
            // Only the missing single-occurrence limit thickness of this layer drops upper layers.
            let shortfall_here = (occ_lim - avail_this_occ).max(0.0);
            let attachment = p.occ_attachment.max(0.0);
            let a_eff = if pos == 0 {
                attachment
            } else {
                cursor.max((attachment - eroded_below).max(0.0))
            };
            let franchise_blocks = p.occ_franchise > 0.0 && gross < p.occ_franchise;
            if !franchise_blocks {
                let in_layer = if avail_this_occ > 1e-12 {
                    (gross - a_eff).clamp(0.0, avail_this_occ)
                } else {
                    0.0
                };
                if in_layer > 0.0 {
                    let prev_cum = cum_used[pos];
                    cum_used[pos] += in_layer;
                    if p.rip_rate > 0.0 && occ_lim > 0.0 {
                        let r_cap = match p.reinstatements {
                            Some(k) => k.max(0.0) * occ_lim,
                            None => f64::INFINITY,
                        };
                        let newly_r = (cum_used[pos].min(r_cap) - prev_cum.min(r_cap)).max(0.0);
                        total_rip +=
                            (newly_r / occ_lim) * p.rip_rate * p.deposit_premium * p.placed_share;
                    }
                    ev_ceded += in_layer * p.placed_share;
                }
                cursor = cursor.max(a_eff + in_layer);
            } else {
                // Even when franchise blocks this layer, upper layers cannot drop below `a_eff`.
                cursor = cursor.max(a_eff);
            }
            eroded_below += shortfall_here;
        }
        out_total_ceded[ev_idx] = ev_ceded;
        total_ceded += ev_ceded;
        if ev_ceded > max_occ {
            max_occ = ev_ceded;
        }
    }
    (total_ceded, max_occ, total_rip)
}

/// Cascading tower over a whole table, per occurrence `(trial_id, event_id, day_of_year)`.
#[allow(clippy::type_complexity)]
pub fn eval_cascading_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    layers: &[OccXlParams],
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>), String> {
    let o = run_single_term(trial_ids, event_ids, day_of_year, losses, num_trials, |ls, out| {
        eval_cascading_period(ls, layers, out)
    })?;
    Ok((o.ev.unwrap_or_default(), o.ann, o.mx, o.rip))
}

pub fn eval_cascading_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    layers: &[OccXlParams],
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    let o = legacy_term(trial_ids, event_ids, losses, num_trials, |ls, out| {
        eval_cascading_period(ls, layers, out)
    });
    (o.ev.unwrap_or_default(), o.ann, o.mx, o.rip)
}

pub fn eval_cascading_parallel(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    layers: &[OccXlParams],
) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    eval_cascading_parallel_with_events(trial_ids, None, losses, num_trials, layers)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_occ_xl_reinstatement_and_parity() {
        let params = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 100.0,
            occ_franchise: 0.0,
            reinstatements: Some(1.0),
            rip_rate: 1.0,
            deposit_premium: 10.0,
            placed_share: 0.5,
        };
        // Three events in one year: 130 (30 in layer), 160 (50 in layer -> 80 cum), 150 (50 raw -> capped at 20 remaining)
        let losses = vec![130.0, 160.0, 150.0];
        let mut out = vec![0.0; 3];
        let (ann, mx, rip) = eval_occ_xl_period(&losses, &params, &mut out);
        assert!((out[0] - 15.0).abs() < 1e-9);
        assert!((out[1] - 25.0).abs() < 1e-9);
        assert!((out[2] - 10.0).abs() < 1e-9);
        assert!((ann - 50.0).abs() < 1e-9);
        assert!((mx - 25.0).abs() < 1e-9);
        // 1 full reinstatement (50) reinstated => 1.0 * 1.0 * 10.0 * 0.5 = 5.0
        assert!((rip - 5.0).abs() < 1e-9);

        // Deterministic trace must match stochastic period pass identically
        let trace = trace_occ_xl_deterministic(&losses, &params);
        let trace_ann: f64 = trace.iter().map(|s| s.ceded_loss).sum();
        let trace_rip: f64 = trace.iter().map(|s| s.rip_due).sum();
        assert!((trace_ann - ann).abs() < 1e-9);
        assert!((trace_rip - rip).abs() < 1e-9);
        assert!(trace[2].state_after.exhausted);
    }

    #[test]
    fn test_agg_xl_erosion_and_parity() {
        let params = AggXlParams {
            agg_limit: 50.0,
            agg_attachment: 50.0,
            per_event_franchise: 5.0,
            per_event_cap: Some(40.0),
            placed_share: 1.0,
        };
        // Events: 4 (below franchise -> 0), 30 (cum 30, 0 in layer), 45 (capped 40 -> cum 70, 20 in layer), 40 (cum 110 -> 30 remaining in layer)
        let losses = vec![4.0, 30.0, 45.0, 40.0];
        let mut out = vec![0.0; 4];
        let (ann, mx) = eval_agg_xl_period(&losses, &params, &mut out);
        assert!((out[0] - 0.0).abs() < 1e-9);
        assert!((out[1] - 0.0).abs() < 1e-9);
        assert!((out[2] - 20.0).abs() < 1e-9);
        assert!((out[3] - 30.0).abs() < 1e-9);
        assert!((ann - 50.0).abs() < 1e-9);
        assert!((mx - 30.0).abs() < 1e-9);

        let trace = trace_agg_xl_deterministic(&losses, &params);
        let trace_ann: f64 = trace.iter().map(|s| s.ceded_loss).sum();
        assert!((trace_ann - ann).abs() < 1e-9);
        assert!(trace[3].state_after.exhausted);
    }

    #[test]
    fn test_agg_quota_share_and_event_order_and_cascading() {
        // Aggregate Quota Share: 25% share, event cap 15, agg cap 25
        let qs = QuotaShareParams {
            cession_share: 0.25,
            event_cap: Some(15.0),
            agg_cap: Some(25.0),
            placed_share: 1.0,
        };
        let mut qs_out = vec![0.0; 3];
        let (qs_ann, _) = eval_quota_share_period(&[80.0, 60.0, 40.0], &qs, &mut qs_out);
        // 80*0.25=20->cap 15; 60*0.25=15->capped to 10 remaining; 40->0
        assert!((qs_out[0] - 15.0).abs() < 1e-9);
        assert!((qs_out[1] - 10.0).abs() < 1e-9);
        assert!((qs_out[2] - 0.0).abs() < 1e-9);
        assert!((qs_ann - 25.0).abs() < 1e-9);

        // Event order filter: keep 2nd+ events >= 10
        let eo = EventOrderParams {
            min_order: 2,
            max_order: None,
            min_loss_threshold: 10.0,
        };
        let filtered = eval_event_order_filter_parallel(&[1, 1, 1], &[5.0, 20.0, 30.0], 1, &eo);
        assert_eq!(filtered, vec![0.0, 0.0, 30.0]);

        // Contiguous cascading tower: Layer 1 = 30 xs 50 (0 reinst), Layer 2 = 40 xs 80 (0 reinst).
        // Event 1 = 80 exhausts Layer 1 (30) and leaves the $80 attachment of Layer 2 untouched.
        // Event 2 = 70 drops Layer 2 by the eroded $30, to $50, and pays 20.
        let layers = vec![
            OccXlParams {
                occ_limit: 30.0,
                occ_attachment: 50.0,
                occ_franchise: 0.0,
                reinstatements: Some(0.0),
                rip_rate: 0.0,
                deposit_premium: 5.0,
                placed_share: 1.0,
            },
            OccXlParams {
                occ_limit: 40.0,
                occ_attachment: 80.0,
                occ_franchise: 0.0,
                reinstatements: Some(0.0),
                rip_rate: 0.0,
                deposit_premium: 4.0,
                placed_share: 1.0,
            },
        ];
        let mut casc_out = vec![0.0; 2];
        let (c_ann, _, _) = eval_cascading_period(&[80.0, 70.0], &layers, &mut casc_out);
        assert!((casc_out[0] - 30.0).abs() < 1e-9);
        assert!((casc_out[1] - 20.0).abs() < 1e-9);
        assert!((c_ann - 50.0).abs() < 1e-9);
    }

    fn xl(limit: f64, attachment: f64, franchise: f64, share: f64) -> OccXlParams {
        OccXlParams {
            occ_limit: limit,
            occ_attachment: attachment,
            occ_franchise: franchise,
            reinstatements: Some(0.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: share,
        }
    }

    #[test]
    fn test_surplus_share_is_proportional_not_excess_of_loss() {
        let full = SurplusShareParams {
            retention_line: 25.0,
            num_lines: 4.0,
            placed_share: 1.0,
            subject_sum_insured: 0.0,
        };
        // Full capacity V = 125, theta = 4/5. A $15 loss cedes 12, not zero.
        // A $100 loss cedes 80, capped at L*R = 100. A $200 loss hits that cap.
        let (ev, ann, mx) = eval_surplus_share_parallel(&[1, 1, 1], &[15.0, 100.0, 200.0], 1, &full);
        assert!((ev[0] - 12.0).abs() < 1e-9);
        assert!((ev[1] - 80.0).abs() < 1e-9);
        assert!((ev[2] - 100.0).abs() < 1e-9);
        assert!((ann[0] - 192.0).abs() < 1e-9);
        assert!((mx[0] - 100.0).abs() < 1e-9);

        let partial = SurplusShareParams {
            retention_line: 25.0,
            num_lines: 4.0,
            placed_share: 0.5,
            subject_sum_insured: 50.0,
        };
        // V = 50, theta = min(0.8, 0.5) = 0.5. $40 loss cedes min(100, 20) * 0.5 = 10.
        let (ev, _, _) = eval_surplus_share_parallel(&[1], &[40.0], 1, &partial);
        assert!((ev[0] - 10.0).abs() < 1e-9);

        let retained = SurplusShareParams {
            retention_line: 25.0,
            num_lines: 4.0,
            placed_share: 1.0,
            subject_sum_insured: 20.0,
        };
        let (ev, _, _) = eval_surplus_share_parallel(&[1], &[100.0], 1, &retained);
        assert!(ev[0].abs() < 1e-12);

        let dead = SurplusShareParams {
            retention_line: 0.0,
            num_lines: 4.0,
            placed_share: 1.0,
            subject_sum_insured: 0.0,
        };
        let (ev, _, _) = eval_surplus_share_parallel(&[1], &[100.0], 1, &dead);
        assert!(ev[0].abs() < 1e-12);
    }

    #[test]
    fn test_cascading_preserves_corridor_then_drops_and_respects_franchise() {
        // $10M xs $10M and $10M xs $30M. The $20M–$30M corridor stays with the cedent
        // until Layer 1's $10M has been eroded.
        let both = vec![xl(10.0, 10.0, 0.0, 1.0), xl(10.0, 30.0, 0.0, 1.0)];
        let mut out = vec![0.0; 2];
        let (ann, _, _) = eval_cascading_period(&[25.0, 25.0], &both, &mut out);
        assert!((out[0] - 10.0).abs() < 1e-9, "event 1 ceded {}", out[0]);
        assert!((out[1] - 5.0).abs() < 1e-9, "event 2 ceded {}", out[1]);
        assert!((ann - 15.0).abs() < 1e-9);

        // Event 1 is only Layer 1: silencing Layer 2 does not change that $10M.
        let layer1_only = vec![xl(10.0, 10.0, 0.0, 1.0), xl(10.0, 30.0, 0.0, 0.0)];
        let mut only1 = vec![0.0; 2];
        eval_cascading_period(&[25.0, 25.0], &layer1_only, &mut only1);
        assert!((only1[0] - 10.0).abs() < 1e-9);
        assert!(only1[1].abs() < 1e-12);

        // Event 1 pays nothing from Layer 2, and event 2's $5M is Layer 2 after the drop.
        let layer2_only = vec![xl(10.0, 10.0, 0.0, 0.0), xl(10.0, 30.0, 0.0, 1.0)];
        let mut only2 = vec![0.0; 2];
        eval_cascading_period(&[25.0, 25.0], &layer2_only, &mut only2);
        assert!(only2[0].abs() < 1e-12, "layer 2 must not fill the corridor");
        assert!((only2[1] - 5.0).abs() < 1e-9, "layer 2 drops by the eroded 10");

        // A franchise above the gross loss pays nothing and does not erode the layer.
        let franchised = vec![xl(10.0, 10.0, 30.0, 1.0)];
        let mut fr = vec![0.0; 2];
        eval_cascading_period(&[25.0, 40.0], &franchised, &mut fr);
        assert!(fr[0].abs() < 1e-12);
        assert!((fr[1] - 10.0).abs() < 1e-9);
    }

    #[test]
    fn test_occ_xl_missing_or_null_deposit_premium_defaults_to_zero() {
        let missing: OccXlParams = serde_json::from_str(
            r#"{"occ_limit": 50.0, "occ_attachment": 80.0, "placed_share": 1.0}"#,
        )
        .unwrap();
        let nulled: OccXlParams = serde_json::from_str(
            r#"{"occ_limit": 50.0, "occ_attachment": 80.0, "deposit_premium": null, "rip_rate": null, "occ_franchise": null, "placed_share": 1.0}"#,
        )
        .unwrap();
        assert_eq!(missing.deposit_premium, 0.0);
        assert_eq!(nulled.deposit_premium, 0.0);
        let losses = vec![110.0, 120.0];
        let mut out_a = vec![0.0; 2];
        let mut out_b = vec![0.0; 2];
        let (ann_a, _, rip_a) = eval_occ_xl_period(&losses, &missing, &mut out_a);
        let (ann_b, _, rip_b) = eval_occ_xl_period(&losses, &nulled, &mut out_b);
        assert!((ann_a - 70.0).abs() < 1e-9);
        assert!((ann_a - ann_b).abs() < 1e-9);
        assert_eq!(rip_a, 0.0);
        assert_eq!(rip_b, 0.0);
    }

    #[test]
    fn test_multi_row_same_event_aggregates_before_treaty_terms() {
        // One event (event_id = 777) split across two regions (60 + 60 = 120) through 50 xs 100
        // MUST pay 20 (10 + 10 attributed back to rows), NOT 0!
        let occ = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 100.0,
            occ_franchise: 0.0,
            reinstatements: Some(1.0),
            rip_rate: 1.0,
            deposit_premium: 10.0,
            placed_share: 1.0,
        };
        let (ev, ann, mx, rip) = eval_occ_xl_parallel_with_events(
            &[1, 1],
            Some(&[777, 777]),
            &[60.0, 60.0],
            1,
            &occ,
        );
        assert!((ann[0] - 20.0).abs() < 1e-9);
        assert!((mx[0] - 20.0).abs() < 1e-9);
        assert!((ev[0] - 10.0).abs() < 1e-9);
        assert!((ev[1] - 10.0).abs() < 1e-9);
        assert!((rip[0] - 4.0).abs() < 1e-9);

        // AggXL with per_event_franchise = 100 and per_event_cap = 110 on (60 + 60 = 120)
        let agg = AggXlParams {
            agg_limit: 50.0,
            agg_attachment: 100.0,
            per_event_franchise: 100.0,
            per_event_cap: Some(110.0),
            placed_share: 1.0,
        };
        let (a_ev, a_ann, a_mx) = eval_agg_xl_parallel_with_events(
            &[1, 1],
            Some(&[777, 777]),
            &[60.0, 60.0],
            1,
            &agg,
        );
        assert!((a_ann[0] - 10.0).abs() < 1e-9);
        assert!((a_mx[0] - 10.0).abs() < 1e-9);
        assert!((a_ev[0] - 5.0).abs() < 1e-9);
        assert!((a_ev[1] - 5.0).abs() < 1e-9);

        // EventOrderFilter: 2nd+ event >= 50 -> (60+60) is ONE 1st event, next event (70) is 2nd!
        let eo = EventOrderParams {
            min_order: 2,
            max_order: None,
            min_loss_threshold: 50.0,
        };
        let eo_out = eval_event_order_filter_parallel_with_events(
            &[1, 1, 1],
            Some(&[777, 777, 888]),
            &[60.0, 60.0, 70.0],
            1,
            &eo,
        );
        assert_eq!(eo_out, vec![0.0, 0.0, 70.0]);

        // Non-adjacent duplicate event_ids [777, 888, 777] + zero-sum duplicates + >32 rows HashMap branch
        let (na_ev, na_ann, _, _) = eval_occ_xl_parallel_with_events(
            &[1, 1, 1],
            Some(&[777, 888, 777]),
            &[60.0, 50.0, 60.0],
            1,
            &occ,
        );
        assert!((na_ann[0] - 20.0).abs() < 1e-9);
        assert!((na_ev[0] - 10.0).abs() < 1e-9);
        assert!((na_ev[1] - 0.0).abs() < 1e-9);
        assert!((na_ev[2] - 10.0).abs() < 1e-9);

        let (z_ev, z_ann, _, _) = eval_occ_xl_parallel_with_events(
            &[1, 1],
            Some(&[999, 999]),
            &[0.0, 0.0],
            1,
            &occ,
        );
        assert_eq!(z_ann[0], 0.0);
        assert_eq!(z_ev, vec![0.0, 0.0]);

        // >32 rows in one trial (HashMap branch): 40 rows of event 555 at 3.0 each = 120 -> cedes 20
        let big_trials = vec![1_u32; 40];
        let big_eids = vec![555_u64; 40];
        let big_losses = vec![3.0_f64; 40];
        let (big_ev, big_ann, _, _) = eval_occ_xl_parallel_with_events(
            &big_trials,
            Some(&big_eids),
            &big_losses,
            1,
            &occ,
        );
        assert!((big_ann[0] - 20.0).abs() < 1e-9);
        assert!((big_ev.iter().sum::<f64>() - 20.0).abs() < 1e-9);
    }

    #[test]
    fn curve_rules_of_one_set_read_the_size_before_any_curve() {
        let curve = vec![
            CurvePoint { loss_threshold: 100.0, factor: 1.0 },
            CurvePoint { loss_threshold: 200.0, factor: 2.0 },
        ];
        let rule = |rp: i32, curve: &[CurvePoint], flat: f64| UpliftRule {
            region_peril_id: rp,
            flat_severity_factor: flat,
            curve_points: curve.to_vec(),
            additive_load: 0.0,
            min_loss: None,
            max_loss: None,
            frequency_factor: None,
        };
        let run = |rules: &[UpliftRule], losses: &[f64], rps: &[i32]| {
            let n = losses.len();
            apply_uplifts_and_thin_occurrences(
                losses, &vec![1; n], &vec![5; n], Some(&vec![200; n]), rps, rules, 1,
            )
            .unwrap()
        };
        // One storm, 60 in region 0 and 60 in region 1. Size 120 reads the factor 1.2.
        for order in [[0, 1], [1, 0]] {
            let rules: Vec<UpliftRule> = order.iter().map(|&r| rule(r, &curve, 1.0)).collect();
            let out = run(&rules, &[60.0, 60.0], &[0, 1]);
            assert!((out[0] - 72.0).abs() < 1e-12 && (out[1] - 72.0).abs() < 1e-12, "{out:?}");
        }
        // A flat rule in front of the curves is part of the size, one behind the first is not.
        let out = run(&[rule(0, &[], 2.0), rule(0, &curve, 1.0), rule(1, &curve, 1.0)], &[60.0, 60.0], &[0, 1]);
        assert!((out[0] - 120.0 * 1.8).abs() < 1e-12 && (out[1] - 60.0 * 1.8).abs() < 1e-12, "{out:?}");
        // An unrelated peril curve rule (rp=1) does NOT freeze size for an rp=0 occurrence:
        // flat ALL 1.5x runs first (120 -> 180), then rp=0 curve reads size=180 (factor 1.8 -> 324).
        let rules = [rule(1, &curve, 1.0), rule(-1, &[], 1.5), rule(0, &curve, 1.0)];
        let lone = run(&rules, &[120.0], &[0]);
        let split = run(&rules, &[70.0, 50.0], &[0, 0]);
        assert!((lone[0] - 120.0 * 1.5 * 1.8).abs() < 1e-12, "{lone:?}");
        assert!((split[0] + split[1] - lone[0]).abs() < 1e-12, "{split:?}");
    }

    #[test]
    fn test_cascading_reinstatement_corridor_and_franchise_cursor_and_order() {
        // C-03.1: Layer 1 = 50 xs 50 with 1 reinstatement (cap=100); Layer 2 = 50 xs 120 ($20M corridor).
        // Event 1 ($100M) uses $50M of L1; Event 2 ($105M) still has $50M of L1 reinstated so L2 must NOT drop into corridor.
        // Event 3 ($105M) sees L1 exhausted (shortfall=$50M) so L2 drops to $70M (keeping $20M corridor) and pays $35M.
        let l1 = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 50.0,
            occ_franchise: 0.0,
            reinstatements: Some(1.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: 1.0,
        };
        let l2 = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 120.0,
            occ_franchise: 0.0,
            reinstatements: Some(0.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: 1.0,
        };
        let mut out_asc = vec![0.0; 3];
        let mut out_desc = vec![0.0; 3];
        eval_cascading_period(&[100.0, 105.0, 105.0], &[l1.clone(), l2.clone()], &mut out_asc);
        eval_cascading_period(&[100.0, 105.0, 105.0], &[l2, l1], &mut out_desc);
        assert!((out_asc[0] - 50.0).abs() < 1e-9);
        assert!((out_asc[1] - 50.0).abs() < 1e-9, "corridor breached on event 2: {}", out_asc[1]);
        assert!((out_asc[2] - 35.0).abs() < 1e-9, "drop-down event 3: {}", out_asc[2]);
        assert_eq!(out_asc, out_desc, "cascading tower must not depend on input tranche order");

        // C-03.2: Franchise block on exhausted Layer 1 (50 xs 50, franchise 50) must NOT drop Layer 2 (50 xs 100) to $0 ground-up.
        let f1 = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 50.0,
            occ_franchise: 50.0,
            reinstatements: Some(0.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: 1.0,
        };
        let f2 = OccXlParams {
            occ_limit: 50.0,
            occ_attachment: 100.0,
            occ_franchise: 0.0,
            reinstatements: Some(0.0),
            rip_rate: 0.0,
            deposit_premium: 0.0,
            placed_share: 1.0,
        };
        let mut out_fr = vec![0.0; 2];
        eval_cascading_period(&[100.0, 30.0], &[f1, f2], &mut out_fr);
        assert!((out_fr[0] - 50.0).abs() < 1e-9);
        assert!(out_fr[1].abs() < 1e-9, "franchise block dropped L2 to ground-up: {}", out_fr[1]);
    }
}
