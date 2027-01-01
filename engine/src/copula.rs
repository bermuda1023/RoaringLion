//! High-Throughput Parallel Copula Rank-Bridge (Iman-Conover) & YELT Reshaper Kernels (Rayon).
//!
//! Replaces NumPy/Python loops in `trial_map.py` and `yelt_reshaper.py`:
//! - `iman_conover_sources_core`: Acklam exact inverse normal CDF + parallel stable rank sort.
//! - `emit_mapped_years_core`: Single-pass CSR whole-year emission onto 100k book trials (with optional `group_losses`).
//! - `map_cross_vendor_perils_core`: Parallel per-peril cross-vendor Gaussian copula mapping +
//!   parallel trial-bucketed sort by `(trial_id, day_of_year, event_id)`.
//! - `sort_yelt_parallel_core`: Parallel trial-bucketed sort replacing single-threaded `np.lexsort`.
//! - `oep_aep_and_rps_core`: Single-pass OEP/AEP/multi-event-year & O(T) return-period quantiles.

use std::collections::HashMap;
use std::f64::consts::PI;

use rayon::prelude::*;

use crate::occurrence::{
    check_finite, check_trial_ids, trial_occurrences, GroupScratch, OccScratch,
};

#[inline]
fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E3779B97F4A7C15);
    let mut z = x;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
    z ^ (z >> 31)
}

struct FastRng {
    s: [u64; 4],
}

impl FastRng {
    fn from_seed(seed: u64) -> Self {
        let s0 = splitmix64(seed);
        let s1 = splitmix64(s0);
        let s2 = splitmix64(s1);
        let s3 = splitmix64(s2);
        Self {
            s: [s0, s1, s2, s3],
        }
    }

    #[inline]
    fn next_u64(&mut self) -> u64 {
        let result = (self.s[0].wrapping_add(self.s[3]))
            .rotate_left(23)
            .wrapping_add(self.s[0]);
        let t = self.s[1] << 17;
        self.s[2] ^= self.s[0];
        self.s[3] ^= self.s[1];
        self.s[1] ^= self.s[2];
        self.s[0] ^= self.s[3];
        self.s[2] ^= t;
        self.s[3] = self.s[3].rotate_left(45);
        result
    }

    #[inline]
    fn next_f64_open(&mut self) -> f64 {
        const SCALE: f64 = 1.0 / ((1u64 << 52) as f64);
        (((self.next_u64() >> 12) as f64) + 0.5) * SCALE
    }

    #[inline]
    fn next_normal_pair(&mut self) -> (f64, f64) {
        let u1 = self.next_f64_open();
        let u2 = self.next_f64_open();
        let r = (-2.0 * u1.ln()).sqrt();
        let theta = 2.0 * PI * u2;
        (r * theta.cos(), r * theta.sin())
    }
}

/// Acklam's inverse standard normal CDF (1e-9+ relative accuracy, matches `trial_map.py::_norm_ppf`).
#[inline]
pub fn acklam_norm_ppf(p: f64) -> f64 {
    const A: [f64; 6] = [
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ];
    const B: [f64; 5] = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ];
    const C: [f64; 6] = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    ];
    const D: [f64; 4] = [
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    ];
    const PLOW: f64 = 0.02425;
    const PHIGH: f64 = 1.0 - PLOW;

    let x = p.clamp(1e-12, 1.0 - 1e-12);
    if x < PLOW {
        let q = (-2.0 * x.ln()).sqrt();
        (((((C[0] * q + C[1]) * q + C[2]) * q + C[3]) * q + C[4]) * q + C[5])
            / ((((D[0] * q + D[1]) * q + D[2]) * q + D[3]) * q + 1.0)
    } else if x > PHIGH {
        let q = (-2.0 * (1.0 - x).ln()).sqrt();
        -(((((C[0] * q + C[1]) * q + C[2]) * q + C[3]) * q + C[4]) * q + C[5])
            / ((((D[0] * q + D[1]) * q + D[2]) * q + D[3]) * q + 1.0)
    } else {
        let q = x - 0.5;
        let r = q * q;
        (((((A[0] * r + A[1]) * r + A[2]) * r + A[3]) * r + A[4]) * r + A[5]) * q
            / (((((B[0] * r + B[1]) * r + B[2]) * r + B[3]) * r + B[4]) * r + 1.0)
    }
}

/// Stable parallel argsort of an `f64` slice (NaN-safe via `total_cmp`).
fn stable_argsort_f64(vals: &[f64]) -> Vec<u32> {
    let mut order: Vec<u32> = (0..vals.len() as u32).collect();
    order.par_sort_unstable_by(|&a, &b| {
        vals[a as usize]
            .total_cmp(&vals[b as usize])
            .then_with(|| a.cmp(&b))
    });
    order
}

/// Iman-Conover Gaussian copula rank mapping (`dest_year -> source_year`).
///
/// - `rho >= 1.0`: the source follows the target rank exactly. Target years that tie
///   (above all the years with no loss) are put in a seeded random order, never in
///   trial-number order, so two unrelated sets mapped onto the same target are not
///   forced together inside the tie.
/// - `0 < rho < 1`: Van der Waerden normal scores of target (with the same random
///   tie-break) mixed with independent Gaussian noise at correlation `rho`.
/// - `rho <= 0`, or no target of the right length: independent seeded random
///   permutation. With nothing to follow there is nothing to be tied to.
///
/// The result depends only on the inputs and the seed.
pub fn iman_conover_sources_core(
    source_annual: &[f64],
    target_annual: &[f64],
    rho: f64,
    seed: u64,
) -> Vec<i32> {
    let n = source_annual.len();
    if n == 0 {
        return Vec::new();
    }
    let src_order = stable_argsort_f64(source_annual);
    let mix = rho.clamp(0.0, 1.0);

    let score: Vec<f64> = if mix <= 1e-12 || target_annual.len() != n {
        let mut rng = FastRng::from_seed(seed);
        let mut out = Vec::with_capacity(n);
        while out.len() + 1 < n {
            let (z0, z1) = rng.next_normal_pair();
            out.push(z0);
            out.push(z1);
        }
        if out.len() < n {
            out.push(rng.next_normal_pair().0);
        }
        out
    } else {
        let mut rng = FastRng::from_seed(seed);
        let mut tie_noise = Vec::with_capacity(n);
        for _ in 0..n {
            tie_noise.push(rng.next_f64_open());
        }
        let mut order: Vec<u32> = (0..n as u32).collect();
        order.par_sort_unstable_by(|&a, &b| {
            target_annual[a as usize]
                .total_cmp(&target_annual[b as usize])
                .then_with(|| tie_noise[a as usize].total_cmp(&tie_noise[b as usize]))
                .then_with(|| a.cmp(&b))
        });

        let mut ranks = vec![0usize; n];
        for (r, &idx) in order.iter().enumerate() {
            ranks[idx as usize] = r;
        }

        if mix >= 1.0 - 1e-12 {
            // Exact rank match: the target rank itself is the score.
            ranks.iter().map(|&r| r as f64).collect()
        } else {
            let mut noise = Vec::with_capacity(n);
            while noise.len() + 1 < n {
                let (z0, z1) = rng.next_normal_pair();
                noise.push(z0);
                noise.push(z1);
            }
            if noise.len() < n {
                noise.push(rng.next_normal_pair().0);
            }

            let nf = n as f64;
            let sqrt_comp = (1.0 - mix * mix).max(0.0).sqrt();
            (0..n)
                .into_par_iter()
                .map(|i| {
                    let u = (ranks[i] as f64 + 0.5) / nf;
                    let tz = acklam_norm_ppf(u);
                    mix * tz + sqrt_comp * noise[i]
                })
                .collect()
        }
    };

    let dest_order = stable_argsort_f64(&score);
    let mut dest_to_src = vec![0i32; n];
    for (rank, &dest_idx) in dest_order.iter().enumerate() {
        dest_to_src[dest_idx as usize] = src_order[rank] as i32;
    }
    dest_to_src
}

fn expand_source_slots(rp_annual: &[f64], book_trials: usize) -> (Vec<i32>, f64) {
    let n = rp_annual.len();
    if n == 0 || book_trials == 0 {
        return (Vec::new(), 1.0);
    }
    if n == book_trials {
        return ((0..n as i32).collect(), 1.0);
    }
    if book_trials % n == 0 {
        let rep = book_trials / n;
        let mut slots = Vec::with_capacity(book_trials);
        for i in 0..n as i32 {
            for _ in 0..rep {
                slots.push(i);
            }
        }
        return (slots, 1.0);
    }
    let order = stable_argsort_f64(rp_annual);
    let nf = n as f64;
    let bf = book_trials as f64;
    let mut slots = Vec::with_capacity(book_trials);
    let mut mapped_sum = 0.0_f64;
    for d in 0..book_trials {
        let q = (d as f64 + 0.5) / bf;
        let idx = ((q * nf) as usize).min(n - 1);
        let src_yr = order[idx] as i32;
        slots.push(src_yr);
        mapped_sum += rp_annual[src_yr as usize];
    }
    let native_aal = rp_annual.iter().sum::<f64>() / nf;
    let mapped_aal = mapped_sum / bf;
    let scale = if mapped_aal > 0.0 {
        native_aal / mapped_aal
    } else {
        1.0
    };
    (slots, scale)
}

/// Largest change of loss size that `RegionScaling::WithinTolerance` accepts to keep a
/// region-peril's AAL exact. `REGION_SCALE_TOLERANCE` in `backend/app/engine/trial_map.py` is
/// the same number.
pub const REGION_SCALE_TOLERANCE: f64 = 0.02;

/// What to do with a region-peril whose AAL moves because native years are not used equally.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum RegionScaling {
    /// Always scale its losses so its AAL is exact.
    Exact,
    /// Scale only when the factor is within `REGION_SCALE_TOLERANCE` of 1. A region hit in a
    /// few years only would otherwise have every loss resized (up to about double), which
    /// moves an excess layer far more than the AAL drift it removes. Such a region keeps its
    /// loss sizes and its AAL drifts.
    WithinTolerance,
}

/// Emit whole native years onto `1..=source_year_for_dest.len()` destination trials in one pass.
/// Input rows MUST be sorted ascending by `trial_ids`.
///
/// `scale`: 1.0 when every native year is used equally often (the native trial count
/// divides the book). Any other value means the caller had to pick native years by
/// quantile, which does not use them equally. Then each region-peril gets its own
/// factor, so that its mapped AAL equals its native AAL; `scale` itself is only used
/// for a region-peril with no mapped loss. One factor for the whole table would keep
/// the total AAL but let each region drift by a few tenths of a percent. `scaling` says
/// whether a factor far from 1 is used (see `RegionScaling`).
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn emit_mapped_years_core(
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    losses: &[f64],
    group_cols: &[&[f64]],
    num_native_trials: usize,
    source_year_for_dest: &[i32],
    scale: f64,
    scaling: RegionScaling,
) -> Result<
    (
        Vec<u32>,
        Vec<u64>,
        Vec<u16>,
        Vec<i32>,
        Vec<f64>,
        Vec<Vec<f64>>,
    ),
    String,
> {
    let n = losses.len();
    if trial_ids.len() != n
        || event_ids.len() != n
        || day_of_year.len() != n
        || rp_ids.len() != n
    {
        return Err("YELT input column lengths do not match".to_string());
    }
    let n_groups = group_cols.len();
    for g in group_cols {
        if g.len() != n {
            return Err("Group loss column length must match losses length".to_string());
        }
    }
    let book_trials = source_year_for_dest.len();
    if n == 0 || book_trials == 0 || num_native_trials == 0 {
        return Ok((
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            vec![Vec::new(); n_groups],
        ));
    }

    // Sort by trial_id if input is unsorted so rows are never silently dropped.
    let is_sorted = trial_ids.windows(2).all(|w| w[0] <= w[1]);
    let sorted_storage: Option<(Vec<u32>, Vec<u64>, Vec<u16>, Vec<i32>, Vec<f64>, Vec<Vec<f64>>)> =
        if is_sorted {
            None
        } else {
            let mut idx: Vec<usize> = (0..n).collect();
            idx.sort_by_key(|&i| trial_ids[i]);
            let st: Vec<u32> = idx.iter().map(|&i| trial_ids[i]).collect();
            let se: Vec<u64> = idx.iter().map(|&i| event_ids[i]).collect();
            let sd: Vec<u16> = idx.iter().map(|&i| day_of_year[i]).collect();
            let sr: Vec<i32> = idx.iter().map(|&i| rp_ids[i]).collect();
            let sl: Vec<f64> = idx.iter().map(|&i| losses[i]).collect();
            let sg: Vec<Vec<f64>> = group_cols
                .iter()
                .map(|g| idx.iter().map(|&i| g[i]).collect())
                .collect();
            Some((st, se, sd, sr, sl, sg))
        };
    let (tr_in, ev_in, dy_in, rp_in, ls_in): (&[u32], &[u64], &[u16], &[i32], &[f64]) =
        match &sorted_storage {
            Some((st, se, sd, sr, sl, _)) => (st, se, sd, sr, sl),
            None => (trial_ids, event_ids, day_of_year, rp_ids, losses),
        };
    let grp_in: Vec<&[f64]> = match &sorted_storage {
        Some((_, _, _, _, _, sg)) => sg.iter().map(|v| v.as_slice()).collect(),
        None => group_cols.to_vec(),
    };

    // Build exact (start, end) spans for native years 1..=num_native_trials.
    let mut starts = vec![0usize; num_native_trials];
    let mut ends = vec![0usize; num_native_trials];
    let mut cursor = 0usize;
    for yr in 0..num_native_trials {
        let target = (yr + 1) as u32;
        while cursor < n && tr_in[cursor] < target {
            cursor += 1;
        }
        starts[yr] = cursor;
        while cursor < n && tr_in[cursor] == target {
            cursor += 1;
        }
        ends[yr] = cursor;
    }

    // Compute exact destination offsets for every book trial.
    let mut dest_offsets = Vec::with_capacity(book_trials + 1);
    let mut total_out = 0usize;
    dest_offsets.push(0);
    for &src_yr in source_year_for_dest {
        let cnt = if src_yr >= 0 && (src_yr as usize) < num_native_trials {
            ends[src_yr as usize] - starts[src_yr as usize]
        } else {
            0
        };
        total_out += cnt;
        dest_offsets.push(total_out);
    }

    if total_out == 0 {
        return Ok((
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            vec![Vec::new(); n_groups],
        ));
    }

    let apply_scale = (scale - 1.0).abs() > 1e-12;
    // One factor per region-peril (see the doc comment). `rp_factor[rp - rp_lo]`.
    let mut rp_lo = 0i64;
    let mut rp_factor: Vec<f64> = Vec::new();
    let mut rp_factor_map: HashMap<i32, f64> = HashMap::new();
    if apply_scale {
        let mut uses = vec![0u32; num_native_trials];
        for &src_yr in source_year_for_dest {
            if src_yr >= 0 && (src_yr as usize) < num_native_trials {
                uses[src_yr as usize] += 1;
            }
        }
        // Per region-peril: (native loss sum, mapped loss sum before scaling).
        let (mut lo, mut hi) = (i32::MAX, i32::MIN);
        for &rp in rp_in {
            lo = lo.min(rp);
            hi = hi.max(rp);
        }
        let nat = num_native_trials as f64;
        let book = book_trials as f64;
        let factor = |native_sum: f64, mapped_sum: f64| -> f64 {
            let f = if native_sum > 0.0 && mapped_sum > 0.0 {
                (native_sum / nat) / (mapped_sum / book)
            } else {
                scale
            };
            match scaling {
                RegionScaling::WithinTolerance if (f - 1.0).abs() > REGION_SCALE_TOLERANCE => 1.0,
                _ => f,
            }
        };
        if (hi as i64) - (lo as i64) < (1 << 20) {
            // Usual case: region-peril ids are small numbers, so a plain table is enough.
            rp_lo = lo as i64;
            let width = ((hi as i64) - (lo as i64) + 1) as usize;
            let mut native_sum = vec![0.0_f64; width];
            let mut mapped_sum = vec![0.0_f64; width];
            for yr in 0..num_native_trials {
                let w = uses[yr] as f64;
                for i in starts[yr]..ends[yr] {
                    let k = (rp_in[i] as i64 - rp_lo) as usize;
                    native_sum[k] += ls_in[i];
                    mapped_sum[k] += ls_in[i] * w;
                }
            }
            rp_factor = (0..width).map(|k| factor(native_sum[k], mapped_sum[k])).collect();
        } else {
            let mut sums: HashMap<i32, (f64, f64)> = HashMap::new();
            for yr in 0..num_native_trials {
                let w = uses[yr] as f64;
                for i in starts[yr]..ends[yr] {
                    let e = sums.entry(rp_in[i]).or_insert((0.0, 0.0));
                    e.0 += ls_in[i];
                    e.1 += ls_in[i] * w;
                }
            }
            for (&rp, &(native_sum, mapped_sum)) in &sums {
                rp_factor_map.insert(rp, factor(native_sum, mapped_sum));
            }
        }
    }
    let factor_of = |rp: i32| -> f64 {
        if rp_factor.is_empty() {
            rp_factor_map.get(&rp).copied().unwrap_or(scale)
        } else {
            rp_factor[(rp as i64 - rp_lo) as usize]
        }
    };
    let mut out_t = vec![0u32; total_out];
    let mut out_e = vec![0u64; total_out];
    let mut out_d = vec![0u16; total_out];
    let mut out_r = vec![0i32; total_out];
    let mut out_l = vec![0.0_f64; total_out];
    let mut out_g: Vec<Vec<f64>> = (0..n_groups).map(|_| vec![0.0_f64; total_out]).collect();

    for d in 0..book_trials {
        let src_yr = source_year_for_dest[d];
        if src_yr < 0 || (src_yr as usize) >= num_native_trials {
            continue;
        }
        let s = starts[src_yr as usize];
        let e = ends[src_yr as usize];
        if s >= e {
            continue;
        }
        let dst = dest_offsets[d];
        let len = e - s;
        let dest_trial = (d + 1) as u32;
        out_t[dst..dst + len].fill(dest_trial);
        out_e[dst..dst + len].copy_from_slice(&ev_in[s..e]);
        out_d[dst..dst + len].copy_from_slice(&dy_in[s..e]);
        out_r[dst..dst + len].copy_from_slice(&rp_in[s..e]);
        if apply_scale {
            for k in 0..len {
                let f = factor_of(rp_in[s + k]);
                out_l[dst + k] = ls_in[s + k] * f;
                for (dst_col, &src_col) in out_g.iter_mut().zip(grp_in.iter()) {
                    dst_col[dst + k] = src_col[s + k] * f;
                }
            }
        } else {
            out_l[dst..dst + len].copy_from_slice(&ls_in[s..e]);
            for (dst_col, &src_col) in out_g.iter_mut().zip(grp_in.iter()) {
                dst_col[dst..dst + len].copy_from_slice(&src_col[s..e]);
            }
        }
    }

    Ok((out_t, out_e, out_d, out_r, out_l, out_g))
}

#[derive(Clone, Copy)]
struct SortRow {
    trial_id: u32,
    day_of_year: u16,
    event_id: u64,
    orig_idx: u32,
}

/// Parallel trial-bucketed sort by `(trial_id, day_of_year, event_id)` (stable via `orig_idx`).
/// Replaces single-threaded `np.lexsort((event_ids, days, trial_ids))` across multi-million-row YELTs.
#[allow(clippy::type_complexity)]
pub fn sort_yelt_parallel_core(
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    losses: &[f64],
    group_cols: &[&[f64]],
    num_trials: usize,
) -> Result<
    (
        Vec<u32>,
        Vec<u64>,
        Vec<u16>,
        Vec<i32>,
        Vec<f64>,
        Vec<Vec<f64>>,
    ),
    String,
> {
    let n = losses.len();
    if trial_ids.len() != n
        || event_ids.len() != n
        || day_of_year.len() != n
        || rp_ids.len() != n
    {
        return Err("YELT input column lengths do not match".to_string());
    }
    let n_groups = group_cols.len();
    for g in group_cols {
        if g.len() != n {
            return Err("Group loss column length must match losses length".to_string());
        }
    }
    if n <= 1 {
        return Ok((
            trial_ids.to_vec(),
            event_ids.to_vec(),
            day_of_year.to_vec(),
            rp_ids.to_vec(),
            losses.to_vec(),
            group_cols.iter().map(|g| g.to_vec()).collect(),
        ));
    }

    let max_t = trial_ids
        .iter()
        .copied()
        .max()
        .unwrap_or(1)
        .max(num_trials as u32) as usize;
    let num_buckets = (rayon::current_num_threads() * 4).clamp(1, 256).min(max_t.max(1));
    let span = max_t + 1;
    let chunk = span.div_ceil(num_buckets).max(1);

    let mut counts = vec![0usize; num_buckets];
    for &t in trial_ids {
        let b = ((t as usize) / chunk).min(num_buckets - 1);
        counts[b] += 1;
    }

    let mut buckets: Vec<Vec<SortRow>> = counts.into_iter().map(Vec::with_capacity).collect();
    for i in 0..n {
        let t = trial_ids[i];
        let b = ((t as usize) / chunk).min(num_buckets - 1);
        buckets[b].push(SortRow {
            trial_id: t,
            day_of_year: day_of_year[i],
            event_id: event_ids[i],
            orig_idx: i as u32,
        });
    }

    buckets.par_iter_mut().for_each(|bucket| {
        bucket.sort_unstable_by(|a, b| {
            a.trial_id
                .cmp(&b.trial_id)
                .then_with(|| a.day_of_year.cmp(&b.day_of_year))
                .then_with(|| a.event_id.cmp(&b.event_id))
                .then_with(|| a.orig_idx.cmp(&b.orig_idx))
        });
    });

    let mut out_t = Vec::with_capacity(n);
    let mut out_e = Vec::with_capacity(n);
    let mut out_d = Vec::with_capacity(n);
    let mut out_r = Vec::with_capacity(n);
    let mut out_l = Vec::with_capacity(n);
    let mut out_g: Vec<Vec<f64>> = (0..n_groups).map(|_| Vec::with_capacity(n)).collect();

    for bucket in buckets {
        for row in bucket {
            let idx = row.orig_idx as usize;
            out_t.push(row.trial_id);
            out_e.push(row.event_id);
            out_d.push(row.day_of_year);
            out_r.push(rp_ids[idx]);
            out_l.push(losses[idx]);
            for (dst_col, &src_col) in out_g.iter_mut().zip(group_cols.iter()) {
                dst_col.push(src_col[idx]);
            }
        }
    }

    Ok((out_t, out_e, out_d, out_r, out_l, out_g))
}

/// Per-peril spec for `map_cross_vendor_perils_core`.
pub struct PerilCopulaSpec<'a> {
    pub rp_id: i32,
    pub rho: f64,
    pub seed: u64,
    pub target_annual: &'a [f64],
}

/// Multi-region event-preserving group spec for `map_cross_vendor_groups_core`.
/// All `rp_ids` in a group share one destination-year permutation so multi-region events
/// sharing `(trial_id, event_id)` are never split across different book years.
pub struct GroupCopulaSpec<'a> {
    pub rp_ids: Vec<i32>,
    pub rho: f64,
    pub seed: u64,
    pub target_annual: &'a [f64],
}

/// Parallel cross-vendor group Gaussian copula (Iman-Conover) mapping + parallel sort.
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn map_cross_vendor_groups_core(
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    losses: &[f64],
    group_cols: &[&[f64]],
    num_native_trials: usize,
    book_trials: usize,
    specs: &[GroupCopulaSpec<'_>],
) -> Result<
    (
        Vec<u32>,
        Vec<u64>,
        Vec<u16>,
        Vec<i32>,
        Vec<f64>,
        Vec<Vec<f64>>,
    ),
    String,
> {
    let n = losses.len();
    if trial_ids.len() != n
        || event_ids.len() != n
        || day_of_year.len() != n
        || rp_ids.len() != n
    {
        return Err("YELT input column lengths do not match".to_string());
    }
    let n_groups = group_cols.len();
    for g in group_cols {
        if g.len() != n {
            return Err("Group loss column length must match losses length".to_string());
        }
    }
    if n == 0 || specs.is_empty() || num_native_trials == 0 || book_trials == 0 {
        return Ok((
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            vec![Vec::new(); n_groups],
        ));
    }

    // Partition native row indices by connected rp group in a single linear pass.
    let mut rp_to_slot: HashMap<i32, usize> = HashMap::new();
    for (slot, sp) in specs.iter().enumerate() {
        for &rp_id in &sp.rp_ids {
            rp_to_slot.insert(rp_id, slot);
        }
    }
    let mut buckets: Vec<Vec<usize>> = vec![Vec::new(); specs.len()];
    for (i, &rp) in rp_ids.iter().enumerate() {
        if let Some(&slot) = rp_to_slot.get(&rp) {
            buckets[slot].push(i);
        }
    }

    // Process every group in parallel via Rayon: annualize -> expand -> Iman-Conover -> emit.
    let emitted_parts: Result<Vec<_>, String> = specs
        .par_iter()
        .zip(buckets.par_iter())
        .map(|(spec, indices)| {
            if indices.is_empty() {
                return Ok((
                    Vec::new(),
                    Vec::new(),
                    Vec::new(),
                    Vec::new(),
                    Vec::new(),
                    vec![Vec::new(); n_groups],
                ));
            }
            let m = indices.len();
            let mut sub_t = Vec::with_capacity(m);
            let mut sub_e = Vec::with_capacity(m);
            let mut sub_d = Vec::with_capacity(m);
            let mut sub_r = Vec::with_capacity(m);
            let mut sub_l = Vec::with_capacity(m);
            let mut sub_g: Vec<Vec<f64>> = (0..n_groups).map(|_| Vec::with_capacity(m)).collect();
            let mut rp_annual = vec![0.0_f64; num_native_trials];

            for &idx in indices {
                let tr = trial_ids[idx];
                let ls = losses[idx];
                sub_t.push(tr);
                sub_e.push(event_ids[idx]);
                sub_d.push(day_of_year[idx]);
                sub_r.push(rp_ids[idx]);
                sub_l.push(ls);
                for (dst_g, &src_g) in sub_g.iter_mut().zip(group_cols.iter()) {
                    dst_g.push(src_g[idx]);
                }
                if tr >= 1 && (tr as usize) <= num_native_trials {
                    rp_annual[(tr - 1) as usize] += ls;
                }
            }

            let (source_slots, scale) = expand_source_slots(&rp_annual, book_trials);
            let expanded_annual: Vec<f64> = source_slots
                .iter()
                .map(|&yr| rp_annual[yr as usize])
                .collect();
            let dest_to_slot =
                iman_conover_sources_core(&expanded_annual, spec.target_annual, spec.rho, spec.seed);
            let source_year_for_dest: Vec<i32> = dest_to_slot
                .iter()
                .map(|&slot| source_slots[slot as usize])
                .collect();

            let sub_g_slices: Vec<&[f64]> = sub_g.iter().map(|v| v.as_slice()).collect();
            emit_mapped_years_core(
                &sub_t,
                &sub_e,
                &sub_d,
                &sub_r,
                &sub_l,
                &sub_g_slices,
                num_native_trials,
                &source_year_for_dest,
                scale,
                RegionScaling::WithinTolerance,
            )
        })
        .collect();

    let parts = emitted_parts?;
    let non_empty: Vec<_> = parts.into_iter().filter(|p| !p.4.is_empty()).collect();
    if non_empty.is_empty() {
        return Ok((
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            vec![Vec::new(); n_groups],
        ));
    }
    if non_empty.len() == 1 {
        return Ok(non_empty.into_iter().next().unwrap());
    }

    let total: usize = non_empty.iter().map(|p| p.4.len()).sum();
    let mut all_t = Vec::with_capacity(total);
    let mut all_e = Vec::with_capacity(total);
    let mut all_d = Vec::with_capacity(total);
    let mut all_r = Vec::with_capacity(total);
    let mut all_l = Vec::with_capacity(total);
    let mut all_g: Vec<Vec<f64>> = (0..n_groups).map(|_| Vec::with_capacity(total)).collect();
    for (pt, pe, pd, pr, pl, pg) in non_empty {
        all_t.extend_from_slice(&pt);
        all_e.extend_from_slice(&pe);
        all_d.extend_from_slice(&pd);
        all_r.extend_from_slice(&pr);
        all_l.extend_from_slice(&pl);
        for (dst_g, src_g) in all_g.iter_mut().zip(pg.iter()) {
            dst_g.extend_from_slice(src_g);
        }
    }

    let all_g_slices: Vec<&[f64]> = all_g.iter().map(|v| v.as_slice()).collect();
    sort_yelt_parallel_core(
        &all_t,
        &all_e,
        &all_d,
        &all_r,
        &all_l,
        &all_g_slices,
        book_trials,
    )
}

/// Parallel cross-vendor per-peril Gaussian copula (Iman-Conover) mapping + parallel sort.
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn map_cross_vendor_perils_core(
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    losses: &[f64],
    group_cols: &[&[f64]],
    num_native_trials: usize,
    book_trials: usize,
    specs: &[PerilCopulaSpec<'_>],
) -> Result<
    (
        Vec<u32>,
        Vec<u64>,
        Vec<u16>,
        Vec<i32>,
        Vec<f64>,
        Vec<Vec<f64>>,
    ),
    String,
> {
    let group_specs: Vec<GroupCopulaSpec<'_>> = specs
        .iter()
        .map(|sp| GroupCopulaSpec {
            rp_ids: vec![sp.rp_id],
            rho: sp.rho,
            seed: sp.seed,
            target_annual: sp.target_annual,
        })
        .collect();
    map_cross_vendor_groups_core(
        trial_ids,
        event_ids,
        day_of_year,
        rp_ids,
        losses,
        group_cols,
        num_native_trials,
        book_trials,
        &group_specs,
    )
}

/// Single-pass OEP/AEP vectors, AAL, multi-event year %, and O(T) return-period quantiles.
/// When `event_ids` is supplied, multi-row events sharing `(trial_id, event_id)` are summed into
/// one occurrence before computing OEP and distinct multi-event year counts.
#[allow(clippy::type_complexity)]
pub fn oep_aep_and_rps_with_events_core(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    losses: &[f64],
    num_trials: usize,
    return_periods: &[f64],
) -> Result<(f64, f64, Vec<(f64, f64, f64)>), String> {
    oep_aep_and_rps_occurrences_core(trial_ids, event_ids, None, losses, num_trials, return_periods)
}

/// One pass over a table sorted by trial: per trial, the largest occurrence total, the sum,
/// and the number of occurrences. Returns the sum of all rows, or `None` (results unusable)
/// when the trial ids are not sorted or one is outside `1..=oep.len()`.
fn oep_aep_stream(
    trial_ids: &[u32],
    event_ids: &[u64],
    days: Option<&[u16]>,
    losses: &[f64],
    oep: &mut [f64],
    aep: &mut [f64],
    counts: &mut [u32],
) -> Option<f64> {
    let n = trial_ids.len();
    let num_trials = oep.len();
    let mut sc = OccScratch::default();
    let mut gs = GroupScratch::default();
    let mut sum_loss = 0.0_f64;
    let mut prev = 0u32;
    let mut s = 0usize;
    while s < n {
        let t = trial_ids[s];
        if t <= prev || (t as usize) > num_trials {
            return None;
        }
        prev = t;
        let mut e = s + 1;
        while e < n && trial_ids[e] == t {
            e += 1;
        }
        let ls = &losses[s..e];
        let (nocc, ro) = trial_occurrences(event_ids, days, s, e, &mut gs);
        let vals: &[f64] = if nocc == 0 {
            ls
        } else {
            sc.sum_totals(ls, ro, nocc);
            &sc.totals
        };
        for &l in ls {
            sum_loss += l;
        }
        let mut m = 0.0_f64;
        let mut a = 0.0_f64;
        let mut active_occ = 0u32;
        for &l in vals {
            if l > m {
                m = l;
            }
            if l > 0.0 {
                active_occ = active_occ.saturating_add(1);
            }
            a += l;
        }
        let ti = (t - 1) as usize;
        oep[ti] = m;
        aep[ti] = a;
        counts[ti] = active_occ;
        s = e;
    }
    Some(sum_loss)
}

/// OEP/AEP per occurrence. An occurrence is the set of rows sharing
/// `(trial_id, event_id, day_of_year)`; OEP is the largest occurrence total in the trial and a
/// multi-event year has two or more occurrences. `event_ids = None` means per-row.
/// `day_of_year = None` groups on `(trial_id, event_id)` only.
#[allow(clippy::type_complexity)]
pub fn oep_aep_and_rps_occurrences_core(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    losses: &[f64],
    num_trials: usize,
    return_periods: &[f64],
) -> Result<(f64, f64, Vec<(f64, f64, f64)>), String> {
    if num_trials == 0 && trial_ids.is_empty() {
        return Ok((
            0.0,
            0.0,
            return_periods.iter().map(|&rp| (rp, 0.0, 0.0)).collect(),
        ));
    }
    if trial_ids.len() != losses.len() {
        return Err(format!(
            "trial_ids length ({}) does not match losses length ({})",
            trial_ids.len(),
            losses.len()
        ));
    }
    let mut oep = vec![0.0_f64; num_trials];
    let mut aep = vec![0.0_f64; num_trials];
    let mut counts = vec![0u32; num_trials];
    let mut sum_loss = 0.0_f64;

    if let Some(eids) = event_ids.filter(|e| e.len() == trial_ids.len() && e.len() == losses.len()) {
        let days = day_of_year.filter(|d| d.len() == eids.len());
        match oep_aep_stream(trial_ids, eids, days, losses, &mut oep, &mut aep, &mut counts) {
            Some(total) => sum_loss = total,
            None => {
                // Trial ids are not sorted, or one is outside 1..=num_trials, which is an
                // error as in every other entry point. Otherwise the rows are put in trial
                // order once, keeping their order inside a trial.
                check_trial_ids(trial_ids, num_trials)?;
                oep.fill(0.0);
                aep.fill(0.0);
                counts.fill(0);
                let mut idx: Vec<u32> = (0..trial_ids.len() as u32).collect();
                idx.sort_by_key(|&i| trial_ids[i as usize]);
                let t_s: Vec<u32> = idx.iter().map(|&i| trial_ids[i as usize]).collect();
                let e_s: Vec<u64> = idx.iter().map(|&i| eids[i as usize]).collect();
                let d_s: Option<Vec<u16>> =
                    days.map(|d| idx.iter().map(|&i| d[i as usize]).collect());
                let l_s: Vec<f64> = idx.iter().map(|&i| losses[i as usize]).collect();
                let _ = oep_aep_stream(&t_s, &e_s, d_s.as_deref(), &l_s, &mut oep, &mut aep, &mut counts);
                sum_loss = losses.iter().sum();
            }
        }
    } else {
        for (&t, &l) in trial_ids.iter().zip(losses.iter()) {
            sum_loss += l;
            if t >= 1 && (t as usize) <= num_trials {
                let ti = (t - 1) as usize;
                if l > oep[ti] {
                    oep[ti] = l;
                }
                aep[ti] += l;
                if l > 0.0 {
                    counts[ti] = counts[ti].saturating_add(1);
                }
            } else {
                check_trial_ids(trial_ids, num_trials)?;
            }
        }
    }
    // One loss that is not a number makes the sum not a number, so this check costs nothing.
    if !sum_loss.is_finite() {
        check_finite(losses)?;
    }

    let aal = sum_loss / (num_trials as f64);
    let multi_cnt = counts.iter().filter(|&&c| c >= 2).count();
    let multi_pct = (multi_cnt as f64) / (num_trials as f64) * 100.0;

    // Sort once in parallel so all requested RPs resolve in O(1) without repeated copies.
    oep.par_sort_unstable_by(|a, b| a.total_cmp(b));
    aep.par_sort_unstable_by(|a, b| a.total_cmp(b));

    let rp_vals = return_periods
        .iter()
        .map(|&rp| {
            let k = if !rp.is_finite() || rp <= 0.0 {
                1usize
            } else {
                ((num_trials as f64) / rp)
                    .round()
                    .clamp(1.0, num_trials as f64) as usize
            };
            let idx = num_trials.saturating_sub(k).min(num_trials - 1);
            (rp, oep[idx], aep[idx])
        })
        .collect();

    Ok((aal, multi_pct, rp_vals))
}

/// Single-pass OEP/AEP vectors, AAL, multi-event year %, and O(T) return-period quantiles.
#[allow(clippy::type_complexity)]
pub fn oep_aep_and_rps_core(
    trial_ids: &[u32],
    losses: &[f64],
    num_trials: usize,
    return_periods: &[f64],
) -> Result<(f64, f64, Vec<(f64, f64, f64)>), String> {
    oep_aep_and_rps_with_events_core(trial_ids, None, losses, num_trials, return_periods)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_acklam_norm_ppf_symmetry_and_values() {
        assert!(acklam_norm_ppf(0.5).abs() < 1e-12);
        assert!((acklam_norm_ppf(0.975) - 1.95996398454).abs() < 1e-6);
        assert!((acklam_norm_ppf(0.025) + 1.95996398454).abs() < 1e-6);
        assert!((acklam_norm_ppf(0.99) - 2.32634787404).abs() < 1e-6);
    }

    #[test]
    fn test_iman_conover_and_cross_vendor_mapping_preserves_multiset() {
        let n = 500usize;
        let master: Vec<f64> = (0..n).map(|i| ((i * 37) % n) as f64 + 1.0).collect();
        let src: Vec<f64> = (0..n).map(|i| ((i * 19) % n) as f64 + 0.5).collect();

        // Comonotonic rho = 1.0 -> exact rank match
        let map_1 = iman_conover_sources_core(&src, &master, 1.0, 42);
        assert_eq!(map_1.len(), n);
        let mapped_1: Vec<f64> = map_1.iter().map(|&idx| src[idx as usize]).collect();
        let mut s1 = mapped_1.clone();
        let mut s0 = src.clone();
        s1.sort_by(|a, b| a.total_cmp(b));
        s0.sort_by(|a, b| a.total_cmp(b));
        assert_eq!(s1, s0);

        // Emit + sort + cross-vendor test
        let t_ids: Vec<u32> = (1..=10u32).collect();
        let e_ids: Vec<u64> = (101..=110u64).collect();
        let days: Vec<u16> = vec![200u16; 10];
        let rp_ids: Vec<i32> = vec![0, 0, 0, 0, 0, 1, 1, 1, 1, 1];
        let losses: Vec<f64> = vec![10.0, 20.0, 30.0, 40.0, 50.0, 5.0, 15.0, 25.0, 35.0, 45.0];
        let grp: Vec<f64> = losses.iter().map(|x| x * 0.5).collect();
        let target: Vec<f64> = (0..100).map(|i| (i % 13) as f64).collect();

        let (ot, _oe, _od, _or, ol, og) = map_cross_vendor_perils_core(
            &t_ids,
            &e_ids,
            &days,
            &rp_ids,
            &losses,
            &[&grp],
            10,
            100,
            &[
                PerilCopulaSpec {
                    rp_id: 0,
                    rho: 0.70,
                    seed: 123,
                    target_annual: &target,
                },
                PerilCopulaSpec {
                    rp_id: 1,
                    rho: 0.0,
                    seed: 456,
                    target_annual: &[],
                },
            ],
        )
        .unwrap();

        assert!(ot.windows(2).all(|w| w[0] <= w[1]));
        let sum_native: f64 = losses.iter().sum();
        let sum_mapped: f64 = ol.iter().sum();
        assert!((sum_mapped - sum_native * 10.0).abs() < 1e-9);
        assert_eq!(og.len(), 1);
        assert!((og[0].iter().sum::<f64>() - sum_mapped * 0.5).abs() < 1e-9);

        // OEP/AEP check
        let (aal, multi_pct, rps) = oep_aep_and_rps_core(&ot, &ol, 100, &[10.0, 50.0]).unwrap();
        assert!((aal - sum_native / 10.0).abs() < 1e-9);
        assert!(multi_pct >= 0.0);
        assert_eq!(rps.len(), 2);
        assert!(rps[1].1 >= rps[0].1);
    }

    #[test]
    fn test_cross_vendor_groups_preserve_multi_region_events_and_oep() {
        // Native trial 1 has ONE multi-region event (id=555) split across rp 0 (60) and rp 1 (60).
        // Native trials 2..=4 have single-row events.
        let t_ids = vec![1u32, 1, 2, 3, 4];
        let e_ids = vec![555u64, 555, 556, 557, 558];
        let days = vec![240u16, 240, 210, 220, 230];
        let rp_ids = vec![0i32, 1, 0, 1, 0];
        let losses = vec![60.0, 60.0, 10.0, 20.0, 30.0];
        let target: Vec<f64> = (0..8).map(|i| (i as f64) * 5.0).collect();

        let (ot, oe, _od, or, ol, _og) = map_cross_vendor_groups_core(
            &t_ids,
            &e_ids,
            &days,
            &rp_ids,
            &losses,
            &[],
            4,
            8,
            &[GroupCopulaSpec {
                rp_ids: vec![0, 1],
                rho: 0.70,
                seed: 99,
                target_annual: &target,
            }],
        )
        .unwrap();

        // Every copy of event 555 must have rp 0 and rp 1 in the EXACT same book year!
        let mut t_rp0: Vec<u32> = Vec::new();
        let mut t_rp1: Vec<u32> = Vec::new();
        for ((&t, &e), &r) in ot.iter().zip(oe.iter()).zip(or.iter()) {
            if e == 555 {
                if r == 0 {
                    t_rp0.push(t);
                } else if r == 1 {
                    t_rp1.push(t);
                }
            }
        }
        assert_eq!(t_rp0.len(), 2);
        assert_eq!(t_rp0, t_rp1, "multi-region event 555 must never be split across years");

        // Per-event OEP must see 120.0 (not 60.0) and 0% multi-event years (each year has 1 event).
        let (_aal, multi_pct, rps) =
            oep_aep_and_rps_with_events_core(&ot, Some(&oe), &ol, 8, &[4.0]).unwrap();
        assert!((rps[0].1 - 120.0).abs() < 1e-9, "OEP should be 120, got {}", rps[0].1);
        assert!((multi_pct - 0.0).abs() < 1e-9, "single multi-region event is 1 event/yr, got {multi_pct}%");
    }

    // ── Math-gap tests (F-026, k3) ──────────────────────────────────────────

    /// Spearman rank correlation of two equal-length vectors (ties broken by position).
    fn spearman(a: &[f64], b: &[f64]) -> f64 {
        let rank = |v: &[f64]| {
            let mut idx: Vec<usize> = (0..v.len()).collect();
            idx.sort_by(|&x, &y| v[x].total_cmp(&v[y]).then(x.cmp(&y)));
            let mut r = vec![0.0; v.len()];
            for (k, &i) in idx.iter().enumerate() {
                r[i] = k as f64;
            }
            r
        };
        let (ra, rb) = (rank(a), rank(b));
        let n = a.len() as f64;
        let m = (n - 1.0) / 2.0;
        let cov: f64 = ra.iter().zip(&rb).map(|(x, y)| (x - m) * (y - m)).sum();
        let var: f64 = ra.iter().map(|x| (x - m) * (x - m)).sum();
        cov / var
    }

    #[test]
    fn test_rho_one_breaks_target_ties_at_random_not_by_trial_number() {
        // Master: 80% of the years have no loss. Two unrelated sets, both mapped at rho = 1.
        let n = 5_000usize;
        let mut rng = FastRng::from_seed(2024);
        let master: Vec<f64> = (0..n)
            .map(|_| if rng.next_f64_open() < 0.8 { 0.0 } else { rng.next_f64_open() * 100.0 })
            .collect();
        let a: Vec<f64> = (0..n).map(|_| rng.next_f64_open()).collect();
        let b: Vec<f64> = (0..n).map(|_| rng.next_f64_open()).collect();
        let map_a = iman_conover_sources_core(&a, &master, 1.0, 11);
        let map_b = iman_conover_sources_core(&b, &master, 1.0, 22);
        // Same seed, same answer.
        assert_eq!(map_a, iman_conover_sources_core(&a, &master, 1.0, 11));
        let placed_a: Vec<f64> = map_a.iter().map(|&i| a[i as usize]).collect();
        let placed_b: Vec<f64> = map_b.iter().map(|&i| b[i as usize]).collect();
        // Each source year is used exactly once.
        let mut used = map_a.clone();
        used.sort_unstable();
        assert!(used.iter().enumerate().all(|(i, &v)| v as usize == i));
        // Where the master is strictly larger, the placed source is never smaller.
        let mut by_master: Vec<usize> = (0..n).collect();
        by_master.sort_by(|&x, &y| master[x].total_cmp(&master[y]));
        for w in by_master.windows(2) {
            if master[w[0]] < master[w[1]] {
                assert!(placed_a[w[0]] <= placed_a[w[1]]);
            }
        }
        // Inside the master's no-loss years the two sets are unrelated, and neither
        // follows the trial number.
        let zero: Vec<usize> = (0..n).filter(|&i| master[i] == 0.0).collect();
        let za: Vec<f64> = zero.iter().map(|&i| placed_a[i]).collect();
        let zb: Vec<f64> = zero.iter().map(|&i| placed_b[i]).collect();
        let zt: Vec<f64> = zero.iter().map(|&i| i as f64).collect();
        assert!(spearman(&za, &zb).abs() < 0.06, "A vs B in tied years {}", spearman(&za, &zb));
        assert!(spearman(&za, &zt).abs() < 0.06, "A vs trial number {}", spearman(&za, &zt));
        // With no target there is nothing to follow: not sorted by trial number either.
        let free = iman_conover_sources_core(&a, &[], 1.0, 5);
        let placed: Vec<f64> = free.iter().map(|&i| a[i as usize]).collect();
        let trial: Vec<f64> = (0..n).map(|i| i as f64).collect();
        assert!(spearman(&placed, &trial).abs() < 0.06);
    }

    #[test]
    fn test_trial_count_that_does_not_divide_the_book_keeps_each_region_aal() {
        // 300 native trials onto 1,000 book trials. Three regions tied by shared events.
        let native = 300usize;
        let book = 1_000usize;
        let mut rng = FastRng::from_seed(77);
        let (mut t, mut e, mut d, mut r, mut l) = (vec![], vec![], vec![], vec![], vec![]);
        let mut next_event = 1u64;
        for yr in 1..=native as u32 {
            let n_ev = (rng.next_f64_open() * 4.0) as usize;
            for _ in 0..n_ev {
                for rp in 0..3i32 {
                    if rng.next_f64_open() < 0.7 {
                        t.push(yr);
                        e.push(next_event);
                        d.push(200u16);
                        r.push(rp);
                        l.push(rng.next_f64_open() * (10.0 + 40.0 * rp as f64));
                    }
                }
                next_event += 1;
            }
        }
        let target: Vec<f64> = (0..book).map(|_| rng.next_f64_open()).collect();
        let (ot, oe, _od, or, ol, _og) = map_cross_vendor_groups_core(
            &t, &e, &d, &r, &l, &[], native, book,
            &[GroupCopulaSpec { rp_ids: vec![0, 1, 2], rho: 0.7, seed: 3, target_annual: &target }],
        )
        .unwrap();
        for rp in 0..3i32 {
            let nat: f64 = l.iter().zip(&r).filter(|(_, &x)| x == rp).map(|(v, _)| v).sum::<f64>()
                / native as f64;
            let map: f64 = ol.iter().zip(&or).filter(|(_, &x)| x == rp).map(|(v, _)| v).sum::<f64>()
                / book as f64;
            assert!((map - nat).abs() < 1e-9 * nat, "region {rp}: book AAL {map} vs native {nat}");
        }
        // Events stay whole: a book (trial, event) has the same region set as its native event.
        let mut native_regions: HashMap<u64, Vec<i32>> = HashMap::new();
        for i in 0..e.len() {
            native_regions.entry(e[i]).or_default().push(r[i]);
        }
        let mut book_regions: HashMap<(u32, u64), Vec<i32>> = HashMap::new();
        for i in 0..oe.len() {
            book_regions.entry((ot[i], oe[i])).or_default().push(or[i]);
        }
        for ((_, ev), mut regs) in book_regions {
            regs.sort_unstable();
            let mut want = native_regions[&ev].clone();
            want.sort_unstable();
            assert_eq!(regs, want);
        }
    }

    #[test]
    fn a_thinly_hit_region_keeps_its_loss_sizes_and_a_dense_one_keeps_its_aal() {
        // 7 native years onto 10 book years: region 0 in every year, region 1 in one year.
        let trials: Vec<u32> = (1..=7).chain(std::iter::once(7)).collect();
        let mut order: Vec<usize> = (0..8).collect();
        order.sort_by_key(|&i| trials[i]);
        let t: Vec<u32> = order.iter().map(|&i| trials[i]).collect();
        let rp: Vec<i32> = order.iter().map(|&i| i32::from(i == 7)).collect();
        let loss: Vec<f64> = rp.iter().map(|&r| if r == 1 { 500.0 } else { 10.0 }).collect();
        let ev: Vec<u64> = (1..=8).collect();
        let day = vec![200u16; 8];
        // Year 7 is used twice, years 1 and 2 twice, the rest once.
        let map: Vec<i32> = vec![0, 0, 1, 1, 2, 3, 4, 5, 6, 6];
        let run = |scaling| {
            emit_mapped_years_core(&t, &ev, &day, &rp, &loss, &[], 7, &map, 0.9, scaling).unwrap()
        };
        let kept = run(RegionScaling::WithinTolerance);
        for (r, l) in kept.3.iter().zip(kept.4.iter()) {
            assert_eq!(*l, if *r == 1 { 500.0 } else { 10.0 });
        }
        let exact = run(RegionScaling::Exact);
        let thin: f64 = exact.3.iter().zip(exact.4.iter()).filter(|(r, _)| **r == 1).map(|(_, l)| l).sum();
        assert!((thin / 10.0 - 500.0 / 7.0).abs() < 1e-9);
    }

    #[test]
    fn oep_refuses_trial_ids_outside_the_table_and_losses_that_are_not_numbers() {
        let ev = [1u64, 2, 3, 4];
        let day = [10u16, 20, 30, 40];
        let ls = [30.0, 200.0, 99.0, 20.0];
        for bad in [0u32, 7] {
            let t = [1u32, bad, 3, 3];
            for events in [Some(&ev[..]), None] {
                let days = events.map(|_| &day[..]);
                let err = oep_aep_and_rps_occurrences_core(&t, events, days, &ls, 3, &[10.0]);
                assert!(err.unwrap_err().contains("row 1"), "{bad}");
            }
        }
        let t = [1u32, 2, 3, 3];
        for v in [f64::NAN, f64::INFINITY] {
            let ls = [30.0, 200.0, v, 20.0];
            let err = oep_aep_and_rps_occurrences_core(&t, Some(&ev), Some(&day), &ls, 3, &[10.0]);
            assert!(err.unwrap_err().contains("loss at row 2"));
        }
        assert!(oep_aep_and_rps_occurrences_core(&[], None, None, &[], 0, &[10.0]).is_ok());
    }
}
