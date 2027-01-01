use rayon::prelude::*;
use serde::{Deserialize, Serialize};

use crate::occurrence::{
    check_finite, check_trial_ids, scan_table, GroupScratch, LazyGroups, OccScratch, TrialGroups,
};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EpPoint {
    pub return_period: f64,
    pub probability: f64,
    pub var: f64,
    pub tvar: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SummaryStats {
    pub el: f64,
    pub sd: f64,
    pub max_val: f64,
    pub ep_points: Vec<EpPoint>,
}

/// Compute mean, sd, max, and exact VaR + TVaR at given return periods from a dense N-trial vector.
pub fn compute_ep_stats(values: &[f64], return_periods: &[f64]) -> SummaryStats {
    let n = values.len();
    if n == 0 {
        return SummaryStats {
            el: 0.0,
            sd: 0.0,
            max_val: 0.0,
            ep_points: vec![],
        };
    }
    let nf = n as f64;
    let sum: f64 = values.par_iter().sum();
    let mean = sum / nf;
    let var_sum: f64 = values.par_iter().map(|&x| (x - mean) * (x - mean)).sum();
    let sd = (var_sum / nf).sqrt();

    let mut sorted = values.to_vec();
    sorted.par_sort_unstable_by(|a, b| b.total_cmp(a)); // descending: index 0 is worst trial
    let max_val = sorted[0];

    let mut prefix = Vec::with_capacity(n + 1);
    prefix.push(0.0_f64);
    let mut running = 0.0_f64;
    for &v in &sorted {
        running += v;
        prefix.push(running);
    }

    let ep_points = return_periods
        .iter()
        .map(|&rp| {
            let p = 1.0 / rp;
            // Exact tail count k = max(1, round(p * N)) for TVaR, index k-1 for VaR
            let k = ((p * nf).round() as usize).clamp(1, n);
            let var_val = sorted[k - 1];
            let tvar_val = prefix[k] / (k as f64);
            EpPoint {
                return_period: rp,
                probability: p,
                var: var_val,
                tvar: tvar_val,
            }
        })
        .collect();

    SummaryStats {
        el: mean,
        sd,
        max_val,
        ep_points,
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct EpPairPoint {
    pub return_period: f64,
    pub probability: f64,
    pub oep: f64,
    pub oep_tvar: f64,
    pub aep: f64,
    pub aep_tvar: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct EpSplitSlice {
    pub key: String,
    pub dimension: String,
    pub aal: f64,
    pub sd: f64,
    pub max_occ: f64,
    pub max_year: f64,
    pub ep_points: Vec<EpPairPoint>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PortfolioEpSplits {
    pub curve: Vec<EpPairPoint>,
    pub by_region: Vec<EpSplitSlice>,
    pub by_peril: Vec<EpSplitSlice>,
    pub by_region_peril: Vec<EpSplitSlice>,
}

fn pair_points(oep: &SummaryStats, aep: &SummaryStats, return_periods: &[f64]) -> Vec<EpPairPoint> {
    let oep_by: std::collections::HashMap<u64, &EpPoint> = oep
        .ep_points
        .iter()
        .map(|p| (p.return_period.to_bits(), p))
        .collect();
    let aep_by: std::collections::HashMap<u64, &EpPoint> = aep
        .ep_points
        .iter()
        .map(|p| (p.return_period.to_bits(), p))
        .collect();
    return_periods
        .iter()
        .map(|&rp| {
            let op = oep_by.get(&rp.to_bits());
            let ap = aep_by.get(&rp.to_bits());
            EpPairPoint {
                return_period: rp,
                probability: 1.0 / rp,
                oep: op.map(|p| p.var).unwrap_or(0.0),
                oep_tvar: op.map(|p| p.tvar).unwrap_or(0.0),
                aep: ap.map(|p| p.var).unwrap_or(0.0),
                aep_tvar: ap.map(|p| p.tvar).unwrap_or(0.0),
            }
        })
        .collect()
}

fn slice_from_vectors(
    key: String,
    dimension: &str,
    aep: &[f64],
    oep: &[f64],
    return_periods: &[f64],
) -> EpSplitSlice {
    let aep_stats = compute_ep_stats(aep, return_periods);
    let oep_stats = compute_ep_stats(oep, return_periods);
    EpSplitSlice {
        key,
        dimension: dimension.to_string(),
        aal: aep_stats.el,
        sd: aep_stats.sd,
        max_occ: oep_stats.max_val,
        max_year: aep_stats.max_val,
        ep_points: pair_points(&oep_stats, &aep_stats, return_periods),
    }
}

fn zero_curve(return_periods: &[f64]) -> Vec<EpPairPoint> {
    return_periods
        .iter()
        .map(|&rp| EpPairPoint {
            return_period: rp,
            probability: 1.0 / rp,
            oep: 0.0,
            oep_tvar: 0.0,
            aep: 0.0,
            aep_tvar: 0.0,
        })
        .collect()
}

fn region_of(key: &str) -> &str {
    key.split_once('-').map(|(head, _)| head).unwrap_or(key)
}

fn peril_of(key: &str) -> &str {
    key.rsplit_once('-').map(|(_, tail)| tail).unwrap_or(key)
}

#[allow(dead_code)]
fn fold_event_nets(
    nets: &std::collections::HashMap<(u32, u64), f64>,
    num_trials: usize,
) -> (Vec<f64>, Vec<f64>) {
    let mut aep = vec![0.0_f64; num_trials];
    let mut oep = vec![0.0_f64; num_trials];
    let mut seen = vec![false; num_trials];
    for (&(trial_id, _), &net) in nets {
        if trial_id == 0 {
            continue;
        }
        let trial = (trial_id as usize) - 1;
        if trial >= num_trials {
            continue;
        }
        aep[trial] += net;
        // The first event sets occurrence, even when that net is negative.
        // A later event replaces it only when it is larger. A trial with no
        // events stays at zero.
        if !seen[trial] || net > oep[trial] {
            oep[trial] = net;
            seen[trial] = true;
        }
    }
    (aep, oep)
}

/// Occurrence is the largest event in each trial, after rows that share
/// `(trial_id, event_id)` have been summed. Aggregate is the full-year sum.
/// Region and peril occurrence use the same rule on `(trial_id, event_id, region)`
/// and `(trial_id, event_id, peril)`, so one event that touches several perils is
/// one occurrence, and a negative retro hedge nets against the assumed loss on
/// that same event before the maximum is taken.
/// `region_peril_keys[rp_id]` is the key, split on the first `-` for region and the last `-` for peril.
pub fn compute_portfolio_ep_splits(
    events: &[f64],
    trial_ids: &[u32],
    event_ids: &[u64],
    rp_ids: &[i32],
    num_trials: usize,
    return_periods: &[f64],
    region_peril_keys: &[String],
) -> Result<PortfolioEpSplits, String> {
    compute_portfolio_ep_splits_with_regions(
        events,
        trial_ids,
        event_ids,
        rp_ids,
        num_trials,
        return_periods,
        region_peril_keys,
        None,
    )
}

pub fn compute_portfolio_ep_splits_with_regions(
    events: &[f64],
    trial_ids: &[u32],
    event_ids: &[u64],
    rp_ids: &[i32],
    num_trials: usize,
    return_periods: &[f64],
    region_peril_keys: &[String],
    region_overrides: Option<&[String]>,
) -> Result<PortfolioEpSplits, String> {
    compute_portfolio_ep_splits_occurrences(
        events,
        trial_ids,
        event_ids,
        None,
        rp_ids,
        num_trials,
        return_periods,
        region_peril_keys,
        region_overrides,
    )
}

/// Same as `compute_portfolio_ep_splits_with_regions`, with the day column. With it, an
/// occurrence is the set of rows sharing `(trial_id, event_id, day_of_year)`, so the same event
/// id on two days of one trial is two occurrences. Without it the key is `(trial_id, event_id)`.
#[allow(clippy::too_many_arguments)]
pub fn compute_portfolio_ep_splits_occurrences(
    events: &[f64],
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: Option<&[u16]>,
    rp_ids: &[i32],
    num_trials: usize,
    return_periods: &[f64],
    region_peril_keys: &[String],
    region_overrides: Option<&[String]>,
) -> Result<PortfolioEpSplits, String> {
    if events.len() != trial_ids.len() || events.len() != event_ids.len() || events.len() != rp_ids.len() {
        return Err("event, trial, event-id, and region-peril arrays must be the same length".to_string());
    }
    if let Some(d) = day_of_year {
        if d.len() != events.len() {
            return Err("day-of-year array must be the same length as the event array".to_string());
        }
    }
    if num_trials == 0 || return_periods.is_empty() {
        check_trial_ids(trial_ids, num_trials)?;
        return Ok(PortfolioEpSplits {
            curve: zero_curve(return_periods),
            by_region: vec![],
            by_peril: vec![],
            by_region_peril: vec![],
        });
    }

    #[derive(Clone, Copy)]
    struct CompactEventRow {
        trial: u32,
        rp_idx: i32,
        day: u16,
        event_id: u64,
        loss: f64,
    }

    struct BucketResult {
        b_start: usize,
        local_len: usize,
        total_aep: Vec<f64>,
        total_oep: Vec<f64>,
        reg_aep: Vec<f64>,
        reg_oep: Vec<f64>,
        peril_aep: Vec<f64>,
        peril_oep: Vec<f64>,
        rp_aep: Vec<f64>,
        rp_oep: Vec<f64>,
    }

    let num_buckets = (rayon::current_num_threads() * 4).clamp(1, 64).min(num_trials);
    let chunk_size = (num_trials + num_buckets - 1) / num_buckets;
    let actual_buckets = (num_trials + chunk_size - 1) / chunk_size;

    let mut buckets: Vec<Vec<CompactEventRow>> = (0..actual_buckets).map(|_| Vec::new()).collect();
    let mut rp_seen = vec![false; region_peril_keys.len()];
    let mut any = false;

    for i in 0..events.len() {
        let trial_id = trial_ids[i];
        if trial_id == 0 || (trial_id as usize) > num_trials {
            // A row that belongs to no trial is an error, not a dropped loss.
            check_trial_ids(trial_ids, num_trials)?;
        }
        let loss = events[i];
        if loss == 0.0 {
            continue;
        }
        if !loss.is_finite() {
            check_finite(events)?;
        }
        let trial = (trial_id as usize) - 1;
        any = true;
        let raw_rp = rp_ids[i];
        let rp_idx = if raw_rp >= 0 && (raw_rp as usize) < region_peril_keys.len() {
            rp_seen[raw_rp as usize] = true;
            raw_rp
        } else {
            -1
        };
        buckets[trial / chunk_size].push(CompactEventRow {
            trial: trial as u32,
            rp_idx,
            day: day_of_year.map(|d| d[i]).unwrap_or(0),
            event_id: event_ids[i],
            loss,
        });
    }

    if !any {
        return Ok(PortfolioEpSplits {
            curve: zero_curve(return_periods),
            by_region: vec![],
            by_peril: vec![],
            by_region_peril: vec![],
        });
    }

    let mut present: Vec<usize> = rp_seen
        .iter()
        .enumerate()
        .filter_map(|(idx, seen)| if *seen { Some(idx) } else { None })
        .collect();
    present.sort_unstable();

    let num_present = present.len();
    let mut rp_to_present = vec![usize::MAX; region_peril_keys.len()];
    let mut region_order: Vec<String> = Vec::new();
    let mut region_index: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    let mut peril_order: Vec<String> = Vec::new();
    let mut peril_index: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    let mut present_to_region = vec![0usize; num_present];
    let mut present_to_peril = vec![0usize; num_present];

    for (p_slot, &rp) in present.iter().enumerate() {
        rp_to_present[rp] = p_slot;
        let key = &region_peril_keys[rp];
        let region = region_overrides
            .and_then(|ov| ov.get(rp))
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .unwrap_or_else(|| region_of(key).to_string());
        let ridx = if let Some(&idx) = region_index.get(&region) {
            idx
        } else {
            let idx = region_order.len();
            region_index.insert(region.clone(), idx);
            region_order.push(region);
            idx
        };
        present_to_region[p_slot] = ridx;
        let peril = peril_of(key).to_string();
        let pidx = if let Some(&idx) = peril_index.get(&peril) {
            idx
        } else {
            let idx = peril_order.len();
            peril_index.insert(peril.clone(), idx);
            peril_order.push(peril);
            idx
        };
        present_to_peril[p_slot] = pidx;
    }

    let num_regions = region_order.len();
    let num_perils = peril_order.len();

    // Pass 2: Zero-HashMap parallel sort-merge per trial bucket (L2/L3 cache-resident).
    let bucket_results: Vec<BucketResult> = buckets
        .into_par_iter()
        .enumerate()
        .map(|(b, mut rows)| {
            let b_start = b * chunk_size;
            let b_end = ((b + 1) * chunk_size).min(num_trials);
            let local_len = b_end.saturating_sub(b_start);

            let mut total_aep = vec![0.0_f64; local_len];
            let mut total_oep = vec![f64::NEG_INFINITY; local_len];
            let mut reg_aep = vec![0.0_f64; num_regions * local_len];
            let mut reg_oep = vec![f64::NEG_INFINITY; num_regions * local_len];
            let mut peril_aep = vec![0.0_f64; num_perils * local_len];
            let mut peril_oep = vec![f64::NEG_INFINITY; num_perils * local_len];
            let mut rp_aep = vec![0.0_f64; num_present * local_len];
            let mut rp_oep = vec![f64::NEG_INFINITY; num_present * local_len];

            if !rows.is_empty() && local_len > 0 {
                rows.sort_unstable_by_key(|r| (r.trial, r.event_id, r.day, r.rp_idx));

                let mut reg_evt_sum = vec![0.0_f64; num_regions];
                let mut reg_evt_seen = vec![false; num_regions];
                let mut reg_touched: Vec<usize> = Vec::with_capacity(num_regions.min(16));
                let mut peril_evt_sum = vec![0.0_f64; num_perils];
                let mut peril_evt_seen = vec![false; num_perils];
                let mut peril_touched: Vec<usize> = Vec::with_capacity(num_perils.min(8));

                let mut i = 0usize;
                let n = rows.len();
                while i < n {
                    let cur_trial = rows[i].trial;
                    let cur_event = rows[i].event_id;
                    let cur_day = rows[i].day;
                    let local_t = (cur_trial as usize) - b_start;
                    let mut evt_total = 0.0_f64;

                    while i < n
                        && rows[i].trial == cur_trial
                        && rows[i].event_id == cur_event
                        && rows[i].day == cur_day
                    {
                        let cur_rp = rows[i].rp_idx;
                        let mut rp_net = 0.0_f64;
                        while i < n
                            && rows[i].trial == cur_trial
                            && rows[i].event_id == cur_event
                            && rows[i].day == cur_day
                            && rows[i].rp_idx == cur_rp
                        {
                            rp_net += rows[i].loss;
                            i += 1;
                        }
                        evt_total += rp_net;

                        if cur_rp >= 0 {
                            let p_slot = rp_to_present[cur_rp as usize];
                            if p_slot != usize::MAX {
                                let rp_off = p_slot * local_len + local_t;
                                rp_aep[rp_off] += rp_net;
                                if rp_net > rp_oep[rp_off] {
                                    rp_oep[rp_off] = rp_net;
                                }

                                let r_slot = present_to_region[p_slot];
                                if !reg_evt_seen[r_slot] {
                                    reg_evt_seen[r_slot] = true;
                                    reg_touched.push(r_slot);
                                }
                                reg_evt_sum[r_slot] += rp_net;

                                let pe_slot = present_to_peril[p_slot];
                                if !peril_evt_seen[pe_slot] {
                                    peril_evt_seen[pe_slot] = true;
                                    peril_touched.push(pe_slot);
                                }
                                peril_evt_sum[pe_slot] += rp_net;
                            }
                        }
                    }

                    total_aep[local_t] += evt_total;
                    if evt_total > total_oep[local_t] {
                        total_oep[local_t] = evt_total;
                    }
                    for r_slot in reg_touched.drain(..) {
                        let net = reg_evt_sum[r_slot];
                        reg_evt_sum[r_slot] = 0.0;
                        reg_evt_seen[r_slot] = false;
                        let off = r_slot * local_len + local_t;
                        reg_aep[off] += net;
                        if net > reg_oep[off] {
                            reg_oep[off] = net;
                        }
                    }
                    for pe_slot in peril_touched.drain(..) {
                        let net = peril_evt_sum[pe_slot];
                        peril_evt_sum[pe_slot] = 0.0;
                        peril_evt_seen[pe_slot] = false;
                        let off = pe_slot * local_len + local_t;
                        peril_aep[off] += net;
                        if net > peril_oep[off] {
                            peril_oep[off] = net;
                        }
                    }
                }
            }

            for v in &mut total_oep {
                if *v == f64::NEG_INFINITY {
                    *v = 0.0;
                }
            }
            for v in &mut reg_oep {
                if *v == f64::NEG_INFINITY {
                    *v = 0.0;
                }
            }
            for v in &mut peril_oep {
                if *v == f64::NEG_INFINITY {
                    *v = 0.0;
                }
            }
            for v in &mut rp_oep {
                if *v == f64::NEG_INFINITY {
                    *v = 0.0;
                }
            }

            BucketResult {
                b_start,
                local_len,
                total_aep,
                total_oep,
                reg_aep,
                reg_oep,
                peril_aep,
                peril_oep,
                rp_aep,
                rp_oep,
            }
        })
        .collect();

    // Pass 3: Stitch contiguous bucket segments and compute EP curves in parallel.
    let mut total_aep = vec![0.0_f64; num_trials];
    let mut total_oep = vec![0.0_f64; num_trials];
    for br in &bucket_results {
        if br.local_len > 0 {
            let end = br.b_start + br.local_len;
            total_aep[br.b_start..end].copy_from_slice(&br.total_aep);
            total_oep[br.b_start..end].copy_from_slice(&br.total_oep);
        }
    }
    let curve = {
        let aep_stats = compute_ep_stats(&total_aep, return_periods);
        let oep_stats = compute_ep_stats(&total_oep, return_periods);
        pair_points(&oep_stats, &aep_stats, return_periods)
    };

    let by_region: Vec<EpSplitSlice> = region_order
        .into_par_iter()
        .enumerate()
        .map(|(r_slot, key)| {
            let mut aep = vec![0.0_f64; num_trials];
            let mut oep = vec![0.0_f64; num_trials];
            for br in &bucket_results {
                if br.local_len > 0 {
                    let src_s = r_slot * br.local_len;
                    let src_e = src_s + br.local_len;
                    let dst_e = br.b_start + br.local_len;
                    aep[br.b_start..dst_e].copy_from_slice(&br.reg_aep[src_s..src_e]);
                    oep[br.b_start..dst_e].copy_from_slice(&br.reg_oep[src_s..src_e]);
                }
            }
            slice_from_vectors(key, "REGION", &aep, &oep, return_periods)
        })
        .collect();

    let by_peril: Vec<EpSplitSlice> = peril_order
        .into_par_iter()
        .enumerate()
        .map(|(pe_slot, key)| {
            let mut aep = vec![0.0_f64; num_trials];
            let mut oep = vec![0.0_f64; num_trials];
            for br in &bucket_results {
                if br.local_len > 0 {
                    let src_s = pe_slot * br.local_len;
                    let src_e = src_s + br.local_len;
                    let dst_e = br.b_start + br.local_len;
                    aep[br.b_start..dst_e].copy_from_slice(&br.peril_aep[src_s..src_e]);
                    oep[br.b_start..dst_e].copy_from_slice(&br.peril_oep[src_s..src_e]);
                }
            }
            slice_from_vectors(key, "PERIL", &aep, &oep, return_periods)
        })
        .collect();

    let by_region_peril: Vec<EpSplitSlice> = present
        .into_par_iter()
        .enumerate()
        .map(|(p_slot, rp)| {
            let mut aep = vec![0.0_f64; num_trials];
            let mut oep = vec![0.0_f64; num_trials];
            for br in &bucket_results {
                if br.local_len > 0 {
                    let src_s = p_slot * br.local_len;
                    let src_e = src_s + br.local_len;
                    let dst_e = br.b_start + br.local_len;
                    aep[br.b_start..dst_e].copy_from_slice(&br.rp_aep[src_s..src_e]);
                    oep[br.b_start..dst_e].copy_from_slice(&br.rp_oep[src_s..src_e]);
                }
            }
            slice_from_vectors(region_peril_keys[rp].clone(), "REGION_PERIL", &aep, &oep, return_periods)
        })
        .collect();

    Ok(PortfolioEpSplits {
        curve,
        by_region,
        by_peril,
        by_region_peril,
    })
}

/// Acerbi–Tasche conditional expectation on the tied quantile.
///
/// `idx` is trials sorted by portfolio loss, worst first. `q` is the loss at
/// rank `k`. Trials strictly above `q` are taken in full. The remaining tail
/// count is spread evenly across every trial tied at `q`, so the allocation
/// does not depend on which tied trials an unstable sort happened to keep.
fn euler_tail_allocation(
    layer_matrix: &[f64],
    port: &[f64],
    idx: &[usize],
    num_layers: usize,
    num_trials: usize,
    k: usize,
) -> (f64, f64, Vec<f64>) {
    let q = port[idx[k - 1]];
    let mut n_gt = 0usize;
    while n_gt < num_trials && port[idx[n_gt]] > q {
        n_gt += 1;
    }
    let mut eq_end = n_gt;
    while eq_end < num_trials && port[idx[eq_end]] == q {
        eq_end += 1;
    }
    let n_eq = eq_end - n_gt;
    let k_rem = k.saturating_sub(n_gt);
    let port_tvar = if n_eq == 0 {
        idx[..k].iter().map(|&t| port[t]).sum::<f64>() / (k as f64)
    } else {
        let mut sum_gt = 0.0_f64;
        for i in 0..n_gt {
            sum_gt += port[idx[i]];
        }
        (sum_gt + (k_rem as f64) * q) / (k as f64)
    };
    let frac = if n_eq == 0 {
        0.0
    } else {
        (k_rem as f64) / (n_eq as f64)
    };
    let co_tvars: Vec<f64> = (0..num_layers)
        .into_par_iter()
        .map(|l| {
            let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
            if n_eq == 0 {
                return idx[..k].iter().map(|&t| row[t]).sum::<f64>() / (k as f64);
            }
            let mut sum_gt = 0.0_f64;
            for i in 0..n_gt {
                sum_gt += row[idx[i]];
            }
            let mut sum_eq = 0.0_f64;
            for i in n_gt..eq_end {
                sum_eq += row[idx[i]];
            }
            (sum_gt + frac * sum_eq) / (k as f64)
        })
        .collect();
    (q, port_tvar, co_tvars)
}

fn portfolio_and_order(layer_matrix: &[f64], num_layers: usize, num_trials: usize) -> (Vec<f64>, Vec<usize>) {
    let mut port = vec![0.0_f64; num_trials];
    for l in 0..num_layers {
        let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
        for t in 0..num_trials {
            port[t] += row[t];
        }
    }
    let mut idx: Vec<usize> = (0..num_trials).collect();
    idx.par_sort_unstable_by(|&a, &b| port[b].total_cmp(&port[a]));
    (port, idx)
}

/// Exact Euler / Co-TVaR allocation across `num_layers` layers for `num_trials` trials.
/// `layer_matrix` is row-major `[num_layers][num_trials]`.
/// Guaranteed: sum(co_tvar[i]) == portfolio_tvar to floating-point precision,
/// including when the quantile is tied.
pub fn compute_euler_cotvar(
    layer_matrix: &[f64],
    num_layers: usize,
    num_trials: usize,
    return_period: f64,
) -> (f64, f64, Vec<f64>) {
    if num_layers == 0 || num_trials == 0 {
        return (0.0, 0.0, vec![]);
    }
    let (port, idx) = portfolio_and_order(layer_matrix, num_layers, num_trials);
    let p = 1.0 / return_period;
    let k = ((p * (num_trials as f64)).round() as usize).clamp(1, num_trials);
    euler_tail_allocation(layer_matrix, &port, &idx, num_layers, num_trials, k)
}

/// Compute exact Euler Co-TVaR across multiple return periods with a single parallel sort.
pub fn compute_euler_cotvar_multi(
    layer_matrix: &[f64],
    num_layers: usize,
    num_trials: usize,
    return_periods: &[f64],
) -> Vec<(f64, f64, Vec<f64>)> {
    if num_layers == 0 || num_trials == 0 {
        return return_periods.iter().map(|_| (0.0, 0.0, vec![])).collect();
    }
    let (port, idx) = portfolio_and_order(layer_matrix, num_layers, num_trials);

    return_periods
        .iter()
        .map(|&rp| {
            let p = 1.0 / rp;
            let k = ((p * (num_trials as f64)).round() as usize).clamp(1, num_trials);
            euler_tail_allocation(layer_matrix, &port, &idx, num_layers, num_trials, k)
        })
        .collect()
}

/// Compute exact (VaR, TVaR) across all trials directly from a row-major float32 layer matrix
/// and float64 weights using Rayon parallelism, avoiding any (M, N) float64 copy.
pub fn compute_portfolio_tvar_weighted_f32(
    mat_f32: &[f32],
    num_layers: usize,
    num_trials: usize,
    weights: &[f64],
    return_periods: &[f64],
) -> Vec<(f64, f64)> {
    if num_layers == 0 || num_trials == 0 || return_periods.is_empty() {
        return return_periods.iter().map(|_| (0.0, 0.0)).collect();
    }
    let active: Vec<(usize, f64)> = weights
        .iter()
        .enumerate()
        .take(num_layers)
        .filter_map(|(i, &w)| if w.abs() > 1e-12 { Some((i, w)) } else { None })
        .collect();
    if active.is_empty() {
        return return_periods.iter().map(|_| (0.0, 0.0)).collect();
    }

    let port_loss: Vec<f64> = (0..num_trials)
        .into_par_iter()
        .map(|t| {
            let mut acc = 0.0_f64;
            for &(i, w) in &active {
                acc += w * (mat_f32[i * num_trials + t] as f64);
            }
            acc
        })
        .collect();

    let nf = num_trials as f64;
    let max_k = return_periods
        .iter()
        .map(|&rp| ((nf / rp.max(1.0)).round() as usize).clamp(1, num_trials))
        .max()
        .unwrap_or(1);

    let mut work = port_loss;
    if max_k < num_trials {
        work.select_nth_unstable_by(max_k - 1, |a, b| b.total_cmp(a));
        work.truncate(max_k);
    }
    work.par_sort_unstable_by(|a, b| b.total_cmp(a));

    return_periods
        .iter()
        .map(|&rp| {
            let k = ((nf / rp.max(1.0)).round() as usize).clamp(1, work.len());
            let var_val = work[k - 1];
            let tvar_val = work[..k].iter().sum::<f64>() / (k as f64);
            (var_val, tvar_val)
        })
        .collect()
}

/// Evaluate a batch of Cat XL occurrence retro covers `(attachment, limit, annual_cap)` in parallel
/// across all trials using Rayon, optionally collapsing multi-row events sharing `(trial_id, event_id)`.
pub fn eval_retro_cat_xl_batch_parallel_with_events(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    event_subject: &[f64],
    num_trials: usize,
    specs: &[(f64, f64, f64)],
) -> Result<Vec<Vec<f64>>, String> {
    eval_retro_cat_xl_batch_occurrences(trial_ids, event_ids, None, event_subject, num_trials, specs)
}

/// Cat XL retro covers per occurrence. Rows sharing `(trial_id, event_id, day_of_year)` are
/// summed to one occurrence before the attachment and limit apply. The rows are collapsed once
/// and every cover in the batch reads the collapsed table.
/// `event_ids = None` means per-row. `day_of_year = None` groups on `(trial_id, event_id)` only.
pub fn eval_retro_cat_xl_batch_occurrences(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    event_subject: &[f64],
    num_trials: usize,
    specs: &[(f64, f64, f64)],
) -> Result<Vec<Vec<f64>>, String> {
    if trial_ids.len() != event_subject.len() {
        return Err(format!(
            "trial_ids length ({}) does not match losses length ({})",
            trial_ids.len(),
            event_subject.len()
        ));
    }
    check_finite(event_subject)?;
    if num_trials == 0 || specs.is_empty() {
        check_trial_ids(trial_ids, num_trials)?;
        return Ok(vec![vec![0.0; num_trials]; specs.len()]);
    }
    let collapsed: Option<(Vec<u32>, Vec<f64>)> = match event_ids {
        Some(eids) if eids.len() == trial_ids.len() && eids.len() == event_subject.len() => {
            let days = day_of_year.filter(|d| d.len() == eids.len());
            // A trial id outside 1..=num_trials stops here with an error.
            match scan_table(trial_ids, Some(eids), days, num_trials)? {
                // Every trial already has one row per occurrence: read the table as it is.
                scan if scan.sorted && !scan.needs_map => None,
                scan if scan.sorted => {
                    let groups = LazyGroups {
                        offsets: &scan.offsets,
                        event_ids: Some(eids),
                        day_of_year: days,
                    };
                    let n = trial_ids.len();
                    let mut c_trials: Vec<u32> = Vec::with_capacity(n);
                    let mut c_losses: Vec<f64> = Vec::with_capacity(n);
                    let mut sc = OccScratch::default();
                    let mut gs = GroupScratch::default();
                    for t in 0..num_trials {
                        let s = scan.offsets[t];
                        let e = scan.offsets[t + 1];
                        if s >= e {
                            continue;
                        }
                        let (nocc, ro) = groups.trial(t, &mut gs);
                        if nocc == 0 {
                            c_trials.resize(c_trials.len() + (e - s), (t + 1) as u32);
                            c_losses.extend_from_slice(&event_subject[s..e]);
                        } else {
                            sc.sum_totals(&event_subject[s..e], ro, nocc);
                            c_trials.resize(c_trials.len() + nocc, (t + 1) as u32);
                            c_losses.extend_from_slice(&sc.totals);
                        }
                    }
                    Some((c_trials, c_losses))
                }
                // Trial ids not sorted: collapse by key instead.
                _ => {
                    let mut index_map: std::collections::HashMap<(u32, u64, u16), usize> =
                        std::collections::HashMap::with_capacity(trial_ids.len());
                    let mut c_trials: Vec<u32> = Vec::with_capacity(trial_ids.len());
                    let mut c_losses: Vec<f64> = Vec::with_capacity(trial_ids.len());
                    for (i, ((&t, &e), &l)) in trial_ids
                        .iter()
                        .zip(eids.iter())
                        .zip(event_subject.iter())
                        .enumerate()
                    {
                        let d = days.map(|d| d[i]).unwrap_or(0);
                        if let Some(&pos) = index_map.get(&(t, e, d)) {
                            c_losses[pos] += l;
                        } else {
                            index_map.insert((t, e, d), c_trials.len());
                            c_trials.push(t);
                            c_losses.push(l);
                        }
                    }
                    Some((c_trials, c_losses))
                }
            }
        }
        _ => {
            check_trial_ids(trial_ids, num_trials)?;
            None
        }
    };

    let (eff_trials, eff_losses): (&[u32], &[f64]) = match &collapsed {
        Some((ct, cl)) => (ct.as_slice(), cl.as_slice()),
        None => (trial_ids, event_subject),
    };

    let out = specs
        .par_iter()
        .map(|&(attachment, limit, annual_cap)| {
            let mut ann = vec![0.0_f64; num_trials];
            if limit <= 0.0 || annual_cap <= 0.0 {
                return ann;
            }
            for (&tid, &ev) in eff_trials.iter().zip(eff_losses.iter()) {
                if ev > attachment && tid >= 1 {
                    let idx = (tid - 1) as usize;
                    if idx < num_trials {
                        let rec = (ev - attachment).min(limit);
                        let next = ann[idx] + rec;
                        ann[idx] = if next > annual_cap { annual_cap } else { next };
                    }
                }
            }
            ann
        })
        .collect();
    Ok(out)
}

/// Evaluate a batch of Cat XL occurrence retro covers `(attachment, limit, annual_cap)` in parallel
/// across all trials using Rayon.
pub fn eval_retro_cat_xl_batch_parallel(
    trial_ids: &[u32],
    event_subject: &[f64],
    num_trials: usize,
    specs: &[(f64, f64, f64)],
) -> Result<Vec<Vec<f64>>, String> {
    eval_retro_cat_xl_batch_parallel_with_events(trial_ids, None, event_subject, num_trials, specs)
}

/// Exact symmetric sample covariance matrix of row-major `f32` layer losses `[num_layers][num_trials]`,
/// computed in parallel via Rayon without allocating an `(M, N)` `f64` copy.
pub fn compute_loss_covariance_f32(
    mat_f32: &[f32],
    num_layers: usize,
    num_trials: usize,
) -> Vec<f64> {
    if num_layers == 0 || num_trials == 0 {
        return vec![0.0; num_layers * num_layers];
    }
    let nf = num_trials as f64;
    let means: Vec<f64> = (0..num_layers)
        .into_par_iter()
        .map(|i| {
            let row = &mat_f32[i * num_trials..(i + 1) * num_trials];
            let mut s = 0.0_f64;
            for &v in row {
                s += v as f64;
            }
            s / nf
        })
        .collect();

    // Compute upper-triangle pairs (i, j) with i <= j in parallel.
    let pairs: Vec<(usize, usize)> = (0..num_layers)
        .flat_map(|i| (i..num_layers).map(move |j| (i, j)))
        .collect();

    let pair_vals: Vec<f64> = pairs
        .par_iter()
        .map(|&(i, j)| {
            let ri = &mat_f32[i * num_trials..(i + 1) * num_trials];
            let rj = &mat_f32[j * num_trials..(j + 1) * num_trials];
            let mi = means[i];
            let mj = means[j];
            let mut acc = 0.0_f64;
            for t in 0..num_trials {
                acc += (ri[t] as f64 - mi) * (rj[t] as f64 - mj);
            }
            acc / nf
        })
        .collect();

    let mut cov = vec![0.0_f64; num_layers * num_layers];
    for (&(i, j), &val) in pairs.iter().zip(pair_vals.iter()) {
        cov[i * num_layers + j] = val;
        cov[j * num_layers + i] = val;
    }
    cov
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_euler_cotvar_additivity() {
        let num_trials = 1000;
        let num_layers = 4;
        let mut mat = vec![0.0_f64; num_layers * num_trials];
        for l in 0..num_layers {
            for t in 0..num_trials {
                mat[l * num_trials + t] = ((t * (l + 3)) % 97) as f64 * (l as f64 + 1.0);
            }
        }
        let (_var, port_tvar, co_tvars) = compute_euler_cotvar(&mat, num_layers, num_trials, 100.0);
        let sum_co: f64 = co_tvars.iter().sum();
        assert!((sum_co - port_tvar).abs() < 1e-9);

        let rps = [50.0, 100.0, 250.0];
        let multi = compute_euler_cotvar_multi(&mat, num_layers, num_trials, &rps);
        for (i, &rp) in rps.iter().enumerate() {
            let (sv, st, sc) = compute_euler_cotvar(&mat, num_layers, num_trials, rp);
            let (mv, mt, mc) = &multi[i];
            assert!((sv - mv).abs() < 1e-12);
            assert!((st - mt).abs() < 1e-12);
            assert!((mc.iter().sum::<f64>() - mt).abs() < 1e-9);
            for (a, b) in sc.iter().zip(mc.iter()) {
                assert!((a - b).abs() < 1e-12);
            }
        }
    }

    #[test]
    fn test_portfolio_ep_oep_is_max_and_aep_is_sum() {
        let events = [10.0, 3.0, 4.0];
        let trials = [1_u32, 1, 2];
        let rps = [0_i32, 0, 1];
        let keys = vec!["US-FL-WS".to_string(), "JP-TY-WS".to_string()];
        let event_ids = [11_u64, 12, 13];
        let splits = compute_portfolio_ep_splits(&events, &trials, &event_ids, &rps, 2, &[10.0], &keys).unwrap();
        let total = &splits.curve[0];
        // Two trials. The worse aggregate year is 13, the worse occurrence is 10.
        assert!((total.aep - 13.0).abs() < 1e-9);
        assert!((total.oep - 10.0).abs() < 1e-9);
        assert_eq!(splits.by_region.len(), 2);
        assert_eq!(splits.by_peril.len(), 1);
        assert_eq!(splits.by_peril[0].key, "WS");
        assert!((splits.by_peril[0].aal - 8.5).abs() < 1e-9);
        let us = splits.by_region.iter().find(|s| s.key == "US").unwrap();
        assert!((us.ep_points[0].oep - 10.0).abs() < 1e-9);
        assert!((us.ep_points[0].aep - 13.0).abs() < 1e-9);
    }

    #[test]
    fn test_portfolio_oep_nets_same_event_and_retro_hedge() {
        // One hurricane is split across two regions and a retro hedge on the same
        // (trial, event). A second, smaller event sits in the same trial.
        // Assumed 10 + 8, hedge -6, other event 5.
        let events = [10.0_f64, 8.0, -6.0, 5.0];
        let trials = [1_u32, 1, 1, 1];
        let event_ids = [7_u64, 7, 7, 8];
        let rps = [0_i32, 1, 0, 0];
        let keys = vec!["US-FL-HU".to_string(), "US-TX-HU".to_string()];
        let splits = compute_portfolio_ep_splits(&events, &trials, &event_ids, &rps, 1, &[1.0], &keys).unwrap();
        let total = &splits.curve[0];
        // Netted occurrence is max(12, 5) = 12. Aggregate is 17.
        assert!((total.oep - 12.0).abs() < 1e-9);
        assert!((total.aep - 17.0).abs() < 1e-9);
        assert!(total.oep <= total.aep + 1e-9);
        let us = splits.by_region.iter().find(|s| s.key == "US").unwrap();
        assert!((us.ep_points[0].oep - 12.0).abs() < 1e-9);
        let hu = splits.by_peril.iter().find(|s| s.key == "HU").unwrap();
        assert!((hu.ep_points[0].oep - 12.0).abs() < 1e-9);
        let fl = splits.by_region_peril.iter().find(|s| s.key == "US-FL-HU").unwrap();
        // Florida nets 10 - 6 + 5 = 9 on two events, so the occurrence is max(4, 5) = 5.
        assert!((fl.ep_points[0].oep - 5.0).abs() < 1e-9);
        assert!((fl.ep_points[0].aep - 9.0).abs() < 1e-9);
    }

    #[test]
    fn test_euler_cotvar_tasche_ties_are_additive_and_symmetric() {
        // Three-way tie at the quantile. k = 2 of 4 trials (return period 2).
        // CoTVaR_A = (2/3 * (6+4+2)) / 2 = 4
        // CoTVaR_B = (2/3 * (4+6+8)) / 2 = 6
        // TVaR = 10. The old top-k slice would have depended on sort order.
        let num_trials = 4usize;
        let a = [6.0_f64, 4.0, 2.0, 0.0];
        let b = [4.0_f64, 6.0, 8.0, 0.0];
        let mut mat = vec![0.0_f64; 2 * num_trials];
        mat[..num_trials].copy_from_slice(&a);
        mat[num_trials..].copy_from_slice(&b);
        let (var, tvar, co) = compute_euler_cotvar(&mat, 2, num_trials, 2.0);
        assert!((var - 10.0).abs() < 1e-12);
        assert!((tvar - 10.0).abs() < 1e-12);
        assert!((co[0] - 4.0).abs() < 1e-12);
        assert!((co[1] - 6.0).abs() < 1e-12);
        assert!((co.iter().sum::<f64>() - tvar).abs() < 1e-12);

        // Identical capped layers split the tied tail exactly in half, in either trial order.
        let capped = [8.0_f64, 8.0, 8.0, 1.0, 0.0];
        let mut same = vec![0.0_f64; 2 * capped.len()];
        same[..capped.len()].copy_from_slice(&capped);
        same[capped.len()..].copy_from_slice(&capped);
        let (_v, tv, co_same) = compute_euler_cotvar(&same, 2, capped.len(), 2.5);
        assert!((co_same[0] - co_same[1]).abs() < 1e-12);
        assert!((co_same[0] - 8.0).abs() < 1e-12);
        assert!((co_same.iter().sum::<f64>() - tv).abs() < 1e-12);

        let order = [2usize, 0, 4, 1, 3];
        let mut shuffled = vec![0.0_f64; same.len()];
        for l in 0..2 {
            for (dst, &src) in order.iter().enumerate() {
                shuffled[l * capped.len() + dst] = same[l * capped.len() + src];
            }
        }
        let (_sv, stv, sco) = compute_euler_cotvar(&shuffled, 2, capped.len(), 2.5);
        assert!((stv - tv).abs() < 1e-12);
        assert!((sco[0] - co_same[0]).abs() < 1e-12);
        assert!((sco[1] - co_same[1]).abs() < 1e-12);
    }

    #[test]
    fn test_fold_event_nets_keeps_a_negative_first_event() {
        let mut nets = std::collections::HashMap::new();
        // Trial ids are 1-based. A trial with no events stays at zero.
        nets.insert((1u32, 1u64), -4.0);
        nets.insert((2u32, 1u64), -6.0);
        nets.insert((2u32, 2u64), -1.0);
        let (aep, oep) = fold_event_nets(&nets, 3);
        assert!((oep[0] - (-4.0)).abs() < 1e-12);
        assert!((aep[0] - (-4.0)).abs() < 1e-12);
        assert!((oep[1] - (-1.0)).abs() < 1e-12);
        assert!((aep[1] - (-7.0)).abs() < 1e-12);
        assert!(oep[2].abs() < 1e-12);
        assert!(aep[2].abs() < 1e-12);
    }

    #[test]
    fn test_portfolio_ep_splits_with_custom_region_overrides_merges_multistate_event() {
        // One hurricane (event_id=77) hits both Texas ($6M, rp=0) and Louisiana ($4M, rp=1) in trial 1.
        // Under custom firm taxonomy mapping BOTH distinct rp_ids to "US-GULF", Gulf OEP and AEP must see one $10M event.
        let events = [6.0_f64, 4.0, 3.0];
        let trials = [1_u32, 1, 2];
        let event_ids = [77_u64, 77, 88];
        let rps = [0_i32, 1, 2];
        let keys = vec![
            "US-TX-WS".to_string(),
            "US-LA-WS".to_string(),
            "US-CA-EQ".to_string(),
        ];
        let region_overrides = vec![
            "US-GULF".to_string(),
            "US-GULF".to_string(),
            "US-CA".to_string(),
        ];

        let splits = compute_portfolio_ep_splits_with_regions(
            &events,
            &trials,
            &event_ids,
            &rps,
            2,
            &[2.0],
            &keys,
            Some(&region_overrides),
        )
        .unwrap();

        let gulf = splits.by_region.iter().find(|s| s.key == "US-GULF").unwrap();
        assert!((gulf.max_occ - 10.0).abs() < 1e-9);
        assert!((gulf.aal - 5.0).abs() < 1e-9);
        let ca = splits.by_region.iter().find(|s| s.key == "US-CA").unwrap();
        assert!((ca.max_occ - 3.0).abs() < 1e-9);
    }

    #[test]
    fn test_retro_cat_xl_batch_aggregates_multi_row_same_event() {
        // Multi-row event (trial 1, event 777: 60 + 60 = 120) through 50 xs 100 must pay 20.
        let trials = [1_u32, 1, 2];
        let eids = [777_u64, 777, 888];
        let subject = [60.0_f64, 60.0, 80.0];
        let out = eval_retro_cat_xl_batch_parallel_with_events(
            &trials,
            Some(&eids),
            &subject,
            2,
            &[(100.0, 50.0, 100.0)],
        ).unwrap();
        assert!((out[0][0] - 20.0).abs() < 1e-9);
        assert!((out[0][1] - 0.0).abs() < 1e-9);
    }
}
