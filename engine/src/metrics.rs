use rayon::prelude::*;
use serde::{Deserialize, Serialize};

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

    let ep_points = return_periods
        .iter()
        .map(|&rp| {
            let p = 1.0 / rp;
            // Exact tail count k = max(1, round(p * N)) for TVaR, index k-1 for VaR
            let k = ((p * nf).round() as usize).clamp(1, n);
            let var_val = sorted[k - 1];
            let tvar_val = sorted[..k].iter().sum::<f64>() / (k as f64);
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

/// Occurrence is the largest event in each trial. Aggregate is the full-year sum.
/// Region and peril splits use the same two reductions on the events in that group.
/// `region_peril_keys[rp_id]` is the key, split on the first `-` for region and the last `-` for peril.
pub fn compute_portfolio_ep_splits(
    events: &[f64],
    trial_ids: &[u32],
    rp_ids: &[i32],
    num_trials: usize,
    return_periods: &[f64],
    region_peril_keys: &[String],
) -> Result<PortfolioEpSplits, String> {
    if events.len() != trial_ids.len() || events.len() != rp_ids.len() {
        return Err("event, trial, and region-peril arrays must be the same length".to_string());
    }
    if num_trials == 0 || return_periods.is_empty() {
        return Ok(PortfolioEpSplits {
            curve: zero_curve(return_periods),
            by_region: vec![],
            by_peril: vec![],
            by_region_peril: vec![],
        });
    }

    let mut total_aep = vec![0.0_f64; num_trials];
    let mut total_oep = vec![0.0_f64; num_trials];
    let mut by_rp: Vec<Option<(Vec<f64>, Vec<f64>)>> = vec![None; region_peril_keys.len()];
    let mut any = false;

    for i in 0..events.len() {
        let loss = events[i];
        if loss == 0.0 {
            continue;
        }
        let trial_id = trial_ids[i];
        if trial_id == 0 {
            continue;
        }
        let trial = (trial_id as usize) - 1;
        if trial >= num_trials {
            continue;
        }
        any = true;
        total_aep[trial] += loss;
        if loss > total_oep[trial] {
            total_oep[trial] = loss;
        }
        let rp = rp_ids[i];
        if rp < 0 {
            continue;
        }
        let rp_u = rp as usize;
        if rp_u >= region_peril_keys.len() {
            continue;
        }
        let slot = by_rp[rp_u].get_or_insert_with(|| (vec![0.0; num_trials], vec![0.0; num_trials]));
        slot.0[trial] += loss;
        if loss > slot.1[trial] {
            slot.1[trial] = loss;
        }
    }

    if !any {
        return Ok(PortfolioEpSplits {
            curve: zero_curve(return_periods),
            by_region: vec![],
            by_peril: vec![],
            by_region_peril: vec![],
        });
    }

    let mut present: Vec<usize> = by_rp
        .iter()
        .enumerate()
        .filter_map(|(idx, slot)| slot.as_ref().map(|_| idx))
        .collect();
    present.sort_unstable();

    let curve = {
        let aep_stats = compute_ep_stats(&total_aep, return_periods);
        let oep_stats = compute_ep_stats(&total_oep, return_periods);
        pair_points(&oep_stats, &aep_stats, return_periods)
    };

    fn region_of(key: &str) -> &str {
        key.split_once('-').map(|(head, _)| head).unwrap_or(key)
    }
    fn peril_of(key: &str) -> &str {
        key.rsplit_once('-').map(|(_, tail)| tail).unwrap_or(key)
    }

    let mut region_order: Vec<String> = Vec::new();
    let mut region_ids: std::collections::HashMap<String, Vec<usize>> = std::collections::HashMap::new();
    let mut peril_order: Vec<String> = Vec::new();
    let mut peril_ids: std::collections::HashMap<String, Vec<usize>> = std::collections::HashMap::new();
    for &rp in &present {
        let key = &region_peril_keys[rp];
        let region = region_of(key).to_string();
        if !region_ids.contains_key(&region) {
            region_order.push(region.clone());
        }
        region_ids.entry(region).or_default().push(rp);
        let peril = peril_of(key).to_string();
        if !peril_ids.contains_key(&peril) {
            peril_order.push(peril.clone());
        }
        peril_ids.entry(peril).or_default().push(rp);
    }

    fn combine(by_rp: &[Option<(Vec<f64>, Vec<f64>)>], ids: &[usize], num_trials: usize) -> (Vec<f64>, Vec<f64>) {
        let mut aep = vec![0.0_f64; num_trials];
        let mut oep = vec![0.0_f64; num_trials];
        for &id in ids {
            if let Some((ra, ro)) = &by_rp[id] {
                for t in 0..num_trials {
                    aep[t] += ra[t];
                    if ro[t] > oep[t] {
                        oep[t] = ro[t];
                    }
                }
            }
        }
        (aep, oep)
    }

    let by_region = region_order
        .into_iter()
        .map(|key| {
            let (aep, oep) = combine(&by_rp, &region_ids[&key], num_trials);
            slice_from_vectors(key, "REGION", &aep, &oep, return_periods)
        })
        .collect();
    let by_peril = peril_order
        .into_iter()
        .map(|key| {
            let (aep, oep) = combine(&by_rp, &peril_ids[&key], num_trials);
            slice_from_vectors(key, "PERIL", &aep, &oep, return_periods)
        })
        .collect();
    let by_region_peril = present
        .into_iter()
        .filter_map(|rp| {
            let slot = by_rp[rp].as_ref()?;
            Some(slice_from_vectors(
                region_peril_keys[rp].clone(),
                "REGION_PERIL",
                &slot.0,
                &slot.1,
                return_periods,
            ))
        })
        .collect();

    Ok(PortfolioEpSplits {
        curve,
        by_region,
        by_peril,
        by_region_peril,
    })
}

/// Exact Euler / Co-TVaR allocation across `num_layers` layers for `num_trials` trials.
/// `layer_matrix` is row-major `[num_layers][num_trials]`.
/// Guaranteed: sum(co_tvar[i]) == portfolio_tvar to floating-point precision.
pub fn compute_euler_cotvar(
    layer_matrix: &[f64],
    num_layers: usize,
    num_trials: usize,
    return_period: f64,
) -> (f64, f64, Vec<f64>) {
    if num_layers == 0 || num_trials == 0 {
        return (0.0, 0.0, vec![]);
    }
    // Portfolio total per trial
    let mut port = vec![0.0_f64; num_trials];
    for l in 0..num_layers {
        let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
        for t in 0..num_trials {
            port[t] += row[t];
        }
    }

    let mut idx: Vec<usize> = (0..num_trials).collect();
    idx.par_sort_unstable_by(|&a, &b| port[b].total_cmp(&port[a]));

    let p = 1.0 / return_period;
    let k = ((p * (num_trials as f64)).round() as usize).clamp(1, num_trials);
    let tail_indices = &idx[..k];

    let port_var = port[idx[k - 1]];
    let port_tvar = tail_indices.iter().map(|&t| port[t]).sum::<f64>() / (k as f64);

    let co_tvars: Vec<f64> = (0..num_layers)
        .into_par_iter()
        .map(|l| {
            let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
            let s: f64 = tail_indices.iter().map(|&t| row[t]).sum();
            s / (k as f64)
        })
        .collect();

    (port_var, port_tvar, co_tvars)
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
    let mut port = vec![0.0_f64; num_trials];
    for l in 0..num_layers {
        let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
        for t in 0..num_trials {
            port[t] += row[t];
        }
    }

    let mut idx: Vec<usize> = (0..num_trials).collect();
    idx.par_sort_unstable_by(|&a, &b| port[b].total_cmp(&port[a]));

    return_periods
        .iter()
        .map(|&rp| {
            let p = 1.0 / rp;
            let k = ((p * (num_trials as f64)).round() as usize).clamp(1, num_trials);
            let tail_indices = &idx[..k];
            let port_var = port[idx[k - 1]];
            let port_tvar = tail_indices.iter().map(|&t| port[t]).sum::<f64>() / (k as f64);
            let co_tvars: Vec<f64> = (0..num_layers)
                .into_par_iter()
                .map(|l| {
                    let row = &layer_matrix[l * num_trials..(l + 1) * num_trials];
                    let s: f64 = tail_indices.iter().map(|&t| row[t]).sum();
                    s / (k as f64)
                })
                .collect();
            (port_var, port_tvar, co_tvars)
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
/// across all trials using Rayon.
pub fn eval_retro_cat_xl_batch_parallel(
    trial_ids: &[u32],
    event_subject: &[f64],
    num_trials: usize,
    specs: &[(f64, f64, f64)],
) -> Vec<Vec<f64>> {
    if num_trials == 0 || specs.is_empty() {
        return vec![vec![0.0; num_trials]; specs.len()];
    }
    specs
        .par_iter()
        .map(|&(attachment, limit, annual_cap)| {
            let mut ann = vec![0.0_f64; num_trials];
            if limit <= 0.0 || annual_cap <= 0.0 {
                return ann;
            }
            for (&tid, &ev) in trial_ids.iter().zip(event_subject.iter()) {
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
        .collect()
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
        let splits = compute_portfolio_ep_splits(&events, &trials, &rps, 2, &[10.0], &keys).unwrap();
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
}
