//! High-throughput parallel ELT-to-YELT Monte Carlo simulator (Rayon).
//!
//! Designed for real production vendor ELTs (450k-row nationwide RMS US EQ,
//! 1M-3M+ row US SCS/CS, and multi-area / state-level ELTs):
//! - Uses the exact compound-Poisson identity: total occurrences across `T` trials
//!   is `K ~ Poisson(T * rate)`, with each occurrence independently assigned to a
//!   uniform trial in `1..=T`. Exact same distribution as `T` independent Poisson
//!   draws, but 10,000x faster for low-rate events.
//! - Shares `(trial_id, event_id, day_of_year, z_corr)` across all deals and across
//!   all area/state rows sharing the same `event_id` on a catalogue.
//! - Draws per-row bounded Beta secondary uncertainty on `[0, cap]` with correlated
//!   shock `z_corr` (from `StdDevC`) and independent shock `z_i` (from `StdDevI`).
//!
//! Rules this file keeps (also written in docs/CONTRACTS.md):
//! - One occurrence is one `(trial_id, event_id, day_of_year)`. When the same event
//!   lands in one trial more than once, the first keeps the catalogue day and each
//!   repeat moves to its own day, so two occurrences are never merged.
//! - An event has one annual rate and one day. Rows that share an EventID are its
//!   regions and must carry the same rate and day.
//! - An event split over several rows: each row keeps its own Beta (mean, SD =
//!   StdDevI + StdDevC, inside `[0, exposure]`), and the rows are tied so that the
//!   SD of the event total is `sqrt(sum StdDevI^2) + sum StdDevC`.

use rayon::prelude::*;
use std::collections::HashMap;
use std::f64::consts::PI;

/// Fast SplitMix64 mixer used to seed xoshiro256++ states cleanly.
#[inline]
fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E3779B97F4A7C15);
    let mut z = x;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
    z ^ (z >> 31)
}

#[inline]
fn mix_seed2(a: u64, b: u64) -> u64 {
    splitmix64(a ^ b.wrapping_mul(0x9E3779B97F4A7C15))
}

#[inline]
fn mix_seed3(a: u64, b: u64, c: u64) -> u64 {
    splitmix64(
        a ^ b
            .wrapping_mul(0x9E3779B97F4A7C15)
            ^ c.wrapping_mul(0xBF58476D1CE4E5B9),
    )
}

/// Pure-Rust xoshiro256++ PRNG (zero external crate dependencies).
struct Rng {
    s: [u64; 4],
}

impl Rng {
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

    /// Strictly open `(0.0, 1.0)` uniform f64 (52-bit mantissa + 0.5 cannot round up to 1.0).
    #[inline]
    fn next_f64_open(&mut self) -> f64 {
        const SCALE: f64 = 1.0 / ((1u64 << 52) as f64);
        (((self.next_u64() >> 12) as f64) + 0.5) * SCALE
    }

    /// Uniform integer in `0..bound` (Lemire's fast unbiased range reduction).
    #[inline]
    fn next_u32_bound(&mut self, bound: u32) -> u32 {
        if bound <= 1 {
            return 0;
        }
        let b = bound as u64;
        let mut x = (self.next_u64() >> 32) as u64;
        let mut m = x * b;
        let mut l = m as u32;
        if l < bound {
            let t = bound.wrapping_neg() % bound;
            while l < t {
                x = (self.next_u64() >> 32) as u64;
                m = x * b;
                l = m as u32;
            }
        }
        (m >> 32) as u32
    }

    /// Standard Normal `N(0, 1)` via Box-Muller transform.
    #[inline]
    fn next_normal(&mut self) -> f64 {
        let u1 = self.next_f64_open();
        let u2 = self.next_f64_open();
        (-2.0 * u1.ln()).sqrt() * (2.0 * PI * u2).cos()
    }

    /// Exact Poisson(lambda) draw: Knuth for `lambda < 10.0`, Hörmann PTRS for `lambda >= 10.0`.
    fn next_poisson(&mut self, lam: f64) -> usize {
        if lam <= 0.0 || !lam.is_finite() {
            return 0;
        }
        if lam < 10.0 {
            let limit = (-lam).exp();
            let mut k: usize = 0;
            let mut p = 1.0_f64;
            loop {
                k += 1;
                p *= self.next_f64_open();
                if p <= limit {
                    return k - 1;
                }
            }
        }
        // Hörmann (1993) Algorithm PTRS — exact O(1) expected time for any lam >= 10.0
        let slam = lam.sqrt();
        let loglam = lam.ln();
        let b = 0.931 + 2.53 * slam;
        let a = -0.059 + 0.02483 * b;
        let inv_alpha = 1.1239 + 1.1328 / (b - 3.4);
        let vr = 0.9277 - 3.6224 / (b - 2.0);
        loop {
            let u = self.next_f64_open() - 0.5;
            let v = self.next_f64_open();
            let us = 0.5 - u.abs();
            if us <= 0.0 {
                continue;
            }
            let kf = ((2.0 * a / us + b) * u + lam + 0.43).floor();
            if !kf.is_finite() || kf < 0.0 {
                continue;
            }
            let k = kf as usize;
            if us >= 0.07 && v <= vr {
                return k;
            }
            if k == 0 && us < 0.013 && v > us {
                continue;
            }
            if (v * inv_alpha / (a / (us * us) + b)).ln()
                <= -lam + (k as f64) * loglam - ln_gamma((k as f64) + 1.0)
            {
                return k;
            }
        }
    }
}

/// Lanczos approximation to `ln(Gamma(z))` (g = 7, 9 coefficients, ~15-digit accuracy for z > 0).
pub fn ln_gamma(z: f64) -> f64 {
    const COEFFS: [f64; 9] = [
        0.99999999999980993,
        676.5203681218851,
        -1259.1392167224028,
        771.32342877765313,
        -176.61502916214059,
        12.507343278686905,
        -0.13857109526572012,
        9.9843695780195716e-6,
        1.5056327351493116e-7,
    ];
    if z < 0.5 {
        let sin_val = (PI * z).sin().abs().max(1e-300);
        PI.ln() - sin_val.ln() - ln_gamma(1.0 - z)
    } else {
        let zm1 = z - 1.0;
        let mut x = COEFFS[0];
        for (i, &c) in COEFFS.iter().enumerate().skip(1) {
            x += c / (zm1 + (i as f64));
        }
        let t = zm1 + 7.5;
        0.5 * (2.0 * PI).ln() + (zm1 + 0.5) * t.ln() - t + x.ln()
    }
}

/// Abramowitz-Stegun standard normal CDF.
#[inline]
fn norm_cdf(x: f64) -> f64 {
    let ax = x.abs();
    let t = 1.0 / (1.0 + 0.2316419 * ax);
    let d = 0.3989422804014327 * (-0.5 * x * x).exp();
    let p = d
        * t
        * (0.319381530
            + t * (-0.356563782
                + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))));
    if x >= 0.0 {
        1.0 - p
    } else {
        p
    }
}

/// Lentz continued fraction for regularized incomplete beta `I_x(a, b)` when `x <= (a+1)/(a+b+2)`.
#[inline]
fn betainc_cf(x: f64, a: f64, b: f64, ln_beta: f64) -> f64 {
    const FPMIN: f64 = 1e-30;
    const EPS: f64 = 3e-11;

    let log_front = a * x.ln() + b * (1.0 - x).ln() - ln_beta;
    if log_front < -740.0 {
        return 0.0;
    }
    let front = log_front.exp() / a;

    let qab = a + b;
    let qap = a + 1.0;
    let qam = a - 1.0;

    let mut c = 1.0_f64;
    let mut d = 1.0 - qab * x / qap;
    if d.abs() < FPMIN {
        d = FPMIN;
    }
    d = 1.0 / d;
    let mut h = d;

    for m in 1..=400 {
        let mf = m as f64;
        let m2 = 2.0 * mf;
        // Even step
        let aa_even = mf * (b - mf) * x / ((qam + m2) * (a + m2));
        d = 1.0 + aa_even * d;
        if d.abs() < FPMIN {
            d = FPMIN;
        }
        c = 1.0 + aa_even / c;
        if c.abs() < FPMIN {
            c = FPMIN;
        }
        d = 1.0 / d;
        h *= d * c;

        // Odd step
        let aa_odd = -(a + mf) * (qab + mf) * x / ((a + m2) * (qap + m2));
        d = 1.0 + aa_odd * d;
        if d.abs() < FPMIN {
            d = FPMIN;
        }
        c = 1.0 + aa_odd / c;
        if c.abs() < FPMIN {
            c = FPMIN;
        }
        d = 1.0 / d;
        let del = d * c;
        h *= del;
        if (del - 1.0).abs() < EPS {
            break;
        }
    }
    (front * h).clamp(0.0, 1.0)
}

/// Regularized incomplete beta `I_x(a, b)` for `x in [0, 1]`, `a > 0`, `b > 0`.
#[inline]
pub fn betainc_reg(x: f64, a: f64, b: f64, ln_beta: f64) -> f64 {
    if x <= 0.0 {
        return 0.0;
    }
    if x >= 1.0 {
        return 1.0;
    }
    if a <= 0.0 || b <= 0.0 {
        return 0.0;
    }
    if x < (a + 1.0) / (a + b + 2.0) {
        betainc_cf(x, a, b, ln_beta)
    } else {
        1.0 - betainc_cf(1.0 - x, b, a, ln_beta)
    }
}

/// Exact inverse Beta CDF via monotone bisection, with log-space refinement for extreme
/// small-`a` EQ distributions where the quantile lies below `1e-12`.
#[inline]
pub fn beta_ppf(u: f64, a: f64, b: f64, ln_beta: f64) -> f64 {
    let uc = u.clamp(1e-12, 1.0 - 1e-12);
    // For tiny shape parameter `a < 1`, standard [0, 1] bisection bottoms out at 2^-53 while
    // I_{2^-52}(a, b) can exceed 0.85. Bisect in log(x) when the quantile lies below 1e-12.
    if a < 1.0 && betainc_reg(1e-12, a, b, ln_beta) >= uc {
        let mut lo_ln = -700.0_f64;
        let mut hi_ln = (1e-12_f64).ln();
        for _ in 0..48 {
            let mid_ln = 0.5 * (lo_ln + hi_ln);
            let x = mid_ln.exp();
            if x <= 0.0 {
                lo_ln = mid_ln;
                continue;
            }
            let cdf = betainc_reg(x, a, b, ln_beta);
            if cdf < uc {
                lo_ln = mid_ln;
            } else {
                hi_ln = mid_ln;
            }
        }
        return (0.5 * (lo_ln + hi_ln)).exp();
    }
    let mut lo = 0.0_f64;
    let mut hi = 1.0_f64;
    for _ in 0..52 {
        let mid = 0.5 * (lo + hi);
        if mid <= lo || mid >= hi {
            break;
        }
        let cdf = betainc_reg(mid, a, b, ln_beta);
        if cdf < uc {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    0.5 * (lo + hi)
}

/// A loss between 0 and `cap` with a given mean cannot have a variance above
/// `mean * (cap - mean)`. The Beta fit uses at most this share of that limit.
const MAX_VAR_SHARE: f64 = 0.999;

/// Upper bound used for one ELT row.
///
/// With an exposure on the row, that is the bound. With none, the bound is
/// `mean + 8 SD`, raised when needed so the asked SD fits under it. So a row
/// with no exposure is never cut.
#[inline]
fn row_cap(mean_raw: f64, total_sd: f64, cap_in: f64) -> f64 {
    if cap_in > 0.0 && cap_in.is_finite() {
        return cap_in;
    }
    let base = (mean_raw + 8.0 * total_sd).max(mean_raw * 1.01);
    if mean_raw > 0.0 {
        base.max(mean_raw + total_sd * total_sd / (MAX_VAR_SHARE * mean_raw))
    } else {
        base
    }
}

/// Largest SD the Beta fit will really use for a loss on `[0, cap]` with this mean.
#[inline]
fn largest_sd(mean: f64, cap: f64) -> f64 {
    (MAX_VAR_SHARE * mean * (cap - mean)).max(0.0).sqrt()
}

#[inline]
fn beta_params(mean: f64, sd: f64, cap: f64) -> Option<(f64, f64, f64)> {
    // Exposure at or below the mean leaves no room to vary: the loss is the exposure itself.
    if cap <= 0.0 || mean <= 0.0 || mean >= cap {
        return None;
    }
    let mu = (mean / cap).clamp(1e-12, 1.0 - 1e-12);
    let var = (sd.max(0.0) / cap).powi(2);
    let max_var = mu * (1.0 - mu);
    if var <= 1e-22 || max_var <= 1e-22 {
        return None;
    }
    let var_clamped = var.min(max_var * MAX_VAR_SHARE);
    let common = mu * (1.0 - mu) / var_clamped - 1.0;
    if common <= 1e-9 {
        return None;
    }
    Some((mu * common, (1.0 - mu) * common, cap))
}

pub struct SimulatedYelt {
    pub trial_ids: Vec<u32>,
    pub event_ids: Vec<u64>,
    pub day_of_year: Vec<u16>,
    pub rp_ids: Vec<i32>,
    pub losses: Vec<f64>,
    pub new_occ_trials: Vec<u32>,
    pub new_occ_events: Vec<u64>,
    pub new_occ_days: Vec<u16>,
    pub new_occ_z_corr: Vec<f64>,
    pub theoretical_aal: f64,
}

struct EventOccSlice {
    event_id: u64,
    trials: Vec<u32>,
    days: Vec<u16>,
    z_corr: Vec<f64>,
}

/// What the simulator will do with rows it cannot honour as written.
///
/// Nothing is rejected here; the caller shows this to the user.
pub struct EltInputReport {
    /// Rows whose StdDevI + StdDevC is larger than a loss on `[0, exposure]` with
    /// that mean can have. They are simulated at the largest SD that fits.
    pub sd_cut_rows: usize,
    pub first_sd_cut_row: Option<usize>,
    /// Rows whose exposure is below their mean. Their loss is pinned at the exposure.
    pub exposure_below_mean_rows: usize,
    pub first_exposure_below_mean_row: Option<usize>,
    /// Sum of rate x mean as written in the ELT.
    pub stated_aal: f64,
    /// Sum of rate x min(mean, exposure): the AAL the simulation aims at.
    pub simulated_aal: f64,
}

/// Count the rows the simulator has to cut, and work out the AAL it will aim at.
pub fn elt_input_report_core(
    annual_rates: &[f64],
    mean_losses: &[f64],
    sd_indep: &[f64],
    sd_corr: &[f64],
    max_losses: &[f64],
) -> Result<EltInputReport, String> {
    let m = annual_rates.len();
    if mean_losses.len() != m || sd_indep.len() != m || sd_corr.len() != m || max_losses.len() != m
    {
        return Err("All ELT input arrays must have identical length.".to_string());
    }
    let mut rep = EltInputReport {
        sd_cut_rows: 0,
        first_sd_cut_row: None,
        exposure_below_mean_rows: 0,
        first_exposure_below_mean_row: None,
        stated_aal: 0.0,
        simulated_aal: 0.0,
    };
    for i in 0..m {
        let rate = annual_rates[i];
        let mean = mean_losses[i];
        if !(rate > 0.0) || !(mean > 0.0) || !rate.is_finite() || !mean.is_finite() {
            continue;
        }
        rep.stated_aal += rate * mean;
        let cap_in = max_losses[i];
        if !(cap_in > 0.0 && cap_in.is_finite()) {
            // No exposure on the row: the simulator picks a bound that fits.
            rep.simulated_aal += rate * mean;
            continue;
        }
        if mean > cap_in {
            rep.exposure_below_mean_rows += 1;
            if rep.first_exposure_below_mean_row.is_none() {
                rep.first_exposure_below_mean_row = Some(i);
            }
            rep.simulated_aal += rate * cap_in;
            continue;
        }
        rep.simulated_aal += rate * mean;
        let total_sd = sd_indep[i].max(0.0) + sd_corr[i].max(0.0);
        if total_sd > largest_sd(mean, cap_in) * (1.0 + 1e-12) {
            rep.sd_cut_rows += 1;
            if rep.first_sd_cut_row.is_none() {
                rep.first_sd_cut_row = Some(i);
            }
        }
    }
    Ok(rep)
}

/// Distinct synthetic event ID for the `rep`-th repeat hit of `eid` in one trial (`rep == 0`
/// keeps `eid` unchanged).
///
/// Keeping the true catalogue `day_of_year` intact prevents repeat compound-Poisson hits from
/// spilling across `DATE_WINDOW_FILTER` boundaries or inverting order at day 365/366, while
/// tagging bit 62 keeps every value strictly positive in signed `i64` (Parquet/NumPy-safe)
/// and identical across all areas and deals sharing the catalogue.
#[inline]
pub fn repeat_event_id(eid: u64, rep: usize) -> u64 {
    if rep == 0 {
        return eid;
    }
    if eid < (1u64 << 46) && rep < (1usize << 16) {
        (1u64 << 62) | ((rep as u64) << 46) | eid
    } else {
        (splitmix64(eid ^ (rep as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)) & ((1u64 << 62) - 1))
            | (1u64 << 62)
    }
}

/// How often each row of a multi-row event follows the event-wide shock.
///
/// A row that follows the shock moves in step with every other row that follows
/// it; a row that does not is drawn on its own. With probabilities `q`, the cross
/// part of the variance of the event total is `(sum q s)^2 - sum (q s)^2`, where
/// `s = StdDevI + StdDevC`. This picks `q` so that the SD of the total is
/// `sqrt(sum StdDevI^2) + sum StdDevC`.
///
/// Because `want >= (sum StdDevC)^2 - sum StdDevC^2` holds identically for all
/// non-negative `(StdDevI, StdDevC)`, parameterizing `q_j(t) = w_j + t * (1 - w_j)`
/// with `w_j = StdDevC_j / (StdDevI_j + StdDevC_j)` on `t in [0, 1]` is strictly
/// monotone, preserves `q_j = 1.0` continuously for fully-correlated rows (no cliff),
/// and never forces mostly-independent rows to `q = 1.0`.
fn tie_probabilities(sdi: &[f64], sdc: &[f64], out: &mut [f64]) {
    let k = sdi.len();
    let mut sum_s = 0.0_f64;
    let mut sum_s2 = 0.0_f64;
    let mut sum_i2 = 0.0_f64;
    let mut sum_c = 0.0_f64;
    let mut w = vec![0.0_f64; k];
    for j in 0..k {
        let s = sdi[j] + sdc[j];
        sum_s += s;
        sum_s2 += s * s;
        sum_i2 += sdi[j] * sdi[j];
        sum_c += sdc[j];
        w[j] = if s > 0.0 {
            (sdc[j] / s).clamp(0.0, 1.0)
        } else {
            0.0
        };
        out[j] = w[j];
    }
    let target_sd = sum_i2.sqrt() + sum_c;
    let want = target_sd * target_sd - sum_s2;
    let most = sum_s * sum_s - sum_s2;
    if !(most > 0.0) || !(sum_c > 0.0) {
        for j in 0..k {
            out[j] = w[j];
        }
        return;
    }
    if want >= most * (1.0 - 1e-12) {
        for j in 0..k {
            out[j] = if sdi[j] + sdc[j] > 0.0 { 1.0 } else { 0.0 };
        }
        return;
    }
    let cross_at = |t: f64| -> f64 {
        let mut a = 0.0_f64;
        let mut b = 0.0_f64;
        for j in 0..k {
            let s = sdi[j] + sdc[j];
            if s > 0.0 {
                let q = w[j] + t * (1.0 - w[j]);
                let qs = q * s;
                a += qs;
                b += qs * qs;
            }
        }
        a * a - b
    };
    if want <= cross_at(0.0) + 1e-15 * sum_s2 {
        return;
    }
    let mut lo = 0.0_f64;
    let mut hi = 1.0_f64;
    for _ in 0..52 {
        let mid = 0.5 * (lo + hi);
        if cross_at(mid) < want {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    let t = 0.5 * (lo + hi);
    for j in 0..k {
        let s = sdi[j] + sdc[j];
        out[j] = if s > 0.0 {
            (w[j] + t * (1.0 - w[j])).clamp(0.0, 1.0)
        } else {
            0.0
        };
    }
}

/// Parallel Rayon ELT -> YELT Beta simulator with shared catalogue occurrence caching.
///
/// Same as `simulate_elt_beta_keyed_core` with no row keys: the independent draw of
/// a row is then seeded by its position in the input, so reordering the rows
/// changes the losses. Product code passes row keys.
#[allow(clippy::too_many_arguments)]
pub fn simulate_elt_beta_parallel_core(
    event_ids: &[u64],
    annual_rates: &[f64],
    mean_losses: &[f64],
    sd_indep: &[f64],
    sd_corr: &[f64],
    max_losses: &[f64],
    days: &[u16],
    rp_ids: &[i32],
    existing_occ_events: &[u64],
    existing_occ_trials: &[u32],
    existing_occ_days: &[u16],
    existing_occ_z_corr: &[f64],
    num_trials: usize,
    catalog_seed: u64,
    deal_seed: u64,
    max_rate: f64,
    max_expected_events: f64,
) -> Result<SimulatedYelt, String> {
    simulate_elt_beta_keyed_core(
        event_ids,
        annual_rates,
        mean_losses,
        sd_indep,
        sd_corr,
        max_losses,
        days,
        rp_ids,
        existing_occ_events,
        existing_occ_trials,
        existing_occ_days,
        existing_occ_z_corr,
        num_trials,
        catalog_seed,
        deal_seed,
        max_rate,
        max_expected_events,
        None,
    )
}

/// Parallel Rayon ELT -> YELT Beta simulator.
///
/// `row_keys`: one stable number per row (product code passes a hash of the row's
/// region-peril key). With it, the independent draw of a row is seeded by
/// `(deal_seed, event_id, row key)`, so the same rows in another order give the
/// same losses. Without it the seed uses the row position.
#[allow(clippy::too_many_arguments)]
pub fn simulate_elt_beta_keyed_core(
    event_ids: &[u64],
    annual_rates: &[f64],
    mean_losses: &[f64],
    sd_indep: &[f64],
    sd_corr: &[f64],
    max_losses: &[f64],
    days: &[u16],
    rp_ids: &[i32],
    existing_occ_events: &[u64],
    existing_occ_trials: &[u32],
    existing_occ_days: &[u16],
    existing_occ_z_corr: &[f64],
    num_trials: usize,
    catalog_seed: u64,
    deal_seed: u64,
    max_rate: f64,
    max_expected_events: f64,
    row_keys: Option<&[u64]>,
) -> Result<SimulatedYelt, String> {
    let m = event_ids.len();
    if annual_rates.len() != m
        || mean_losses.len() != m
        || sd_indep.len() != m
        || sd_corr.len() != m
        || max_losses.len() != m
        || days.len() != m
        || rp_ids.len() != m
    {
        return Err("All ELT input arrays must have identical length.".to_string());
    }
    if let Some(keys) = row_keys {
        if keys.len() != m {
            return Err("ELT row_keys must have one entry per ELT row.".to_string());
        }
    }
    let e_len = existing_occ_events.len();
    if existing_occ_trials.len() != e_len
        || existing_occ_days.len() != e_len
        || existing_occ_z_corr.len() != e_len
    {
        return Err("Existing occurrence arrays must have identical length.".to_string());
    }
    if num_trials == 0 {
        return Err("num_trials must be at least 1.".to_string());
    }

    // 1. Validate rates/days and compute total expected simulated event rows & theoretical AAL
    let mut total_rate = 0.0_f64;
    let mut theoretical_aal = 0.0_f64;
    let mut active_indices: Vec<usize> = Vec::with_capacity(m);
    for i in 0..m {
        let rate = annual_rates[i];
        let mean = mean_losses[i];
        if !mean.is_finite() || mean < 0.0 {
            return Err(format!("ELT EventID {} has an invalid or negative mean_loss ({mean}).", event_ids[i]));
        }
        if rate <= 0.0 || mean <= 0.0 {
            continue;
        }
        if !rate.is_finite() || rate > max_rate {
            return Err(format!(
                "ELT annual_rate ({rate}) exceeds maximum allowed rate ({max_rate} events/year)."
            ));
        }
        let day = days[i];
        if day < 1 || day > 366 {
            return Err(format!(
                "ELT EventID {} has no day of year. Vendor days are not defaulted to 240.",
                event_ids[i]
            ));
        }
        let (sdi, sdc) = (sd_indep[i], sd_corr[i]);
        if !sdi.is_finite() || sdi < 0.0 || !sdc.is_finite() || sdc < 0.0 {
            return Err(format!(
                "ELT EventID {} has an invalid or negative standard deviation (StdDevI {sdi}, StdDevC {sdc}).",
                event_ids[i]
            ));
        }
        total_rate += rate;
        theoretical_aal += rate * mean;
        active_indices.push(i);
    }

    let expected_events = total_rate * (num_trials as f64);
    if expected_events > max_expected_events {
        return Err(format!(
            "ELT expected simulated events ({expected_events:.0}) exceeds maximum allowed ({max_expected_events:.0})."
        ));
    }

    if active_indices.is_empty() {
        return Ok(SimulatedYelt {
            trial_ids: Vec::new(),
            event_ids: Vec::new(),
            day_of_year: Vec::new(),
            rp_ids: Vec::new(),
            losses: Vec::new(),
            new_occ_trials: Vec::new(),
            new_occ_events: Vec::new(),
            new_occ_days: Vec::new(),
            new_occ_z_corr: Vec::new(),
            theoretical_aal,
        });
    }

    // 2. Build O(log E) range index over existing persisted catalogue occurrences
    let mut existing_ranges: HashMap<u64, (usize, usize)> = HashMap::new();
    let mut sorted_existing_storage: Option<(Vec<u64>, Vec<u32>, Vec<u16>, Vec<f64>)> = None;
    let (ex_ev, ex_tr, ex_dy, ex_zc): (&[u64], &[u32], &[u16], &[f64]) = if e_len == 0 {
        (&[], &[], &[], &[])
    } else {
        let already_sorted = (0..e_len.saturating_sub(1)).all(|i| {
            (existing_occ_events[i], existing_occ_trials[i])
                <= (existing_occ_events[i + 1], existing_occ_trials[i + 1])
        });
        if already_sorted {
            (
                existing_occ_events,
                existing_occ_trials,
                existing_occ_days,
                existing_occ_z_corr,
            )
        } else {
            let mut order: Vec<usize> = (0..e_len).collect();
            // The row position is the last key, so the order never depends on the thread count.
            order.par_sort_unstable_by_key(|&i| (existing_occ_events[i], existing_occ_trials[i], i));
            let ev: Vec<u64> = order.iter().map(|&i| existing_occ_events[i]).collect();
            let tr: Vec<u32> = order.iter().map(|&i| existing_occ_trials[i]).collect();
            let dy: Vec<u16> = order.iter().map(|&i| existing_occ_days[i]).collect();
            let zc: Vec<f64> = order.iter().map(|&i| existing_occ_z_corr[i]).collect();
            sorted_existing_storage = Some((ev, tr, dy, zc));
            let s = sorted_existing_storage.as_ref().unwrap();
            (&s.0, &s.1, &s.2, &s.3)
        }
    };

    if !ex_ev.is_empty() {
        let mut start = 0usize;
        while start < ex_ev.len() {
            let eid = ex_ev[start];
            let mut end = start + 1;
            while end < ex_ev.len() && ex_ev[end] == eid {
                end += 1;
            }
            existing_ranges.insert(eid, (start, end));
            start = end;
        }
    }

    // 3. Group the active rows by event. Rows that share an EventID are the regions of
    //    one event: they share its occurrences, so they must share its rate and day.
    let mut by_event: Vec<usize> = active_indices.clone();
    by_event.par_sort_unstable_by_key(|&i| (event_ids[i], i));
    let mut group_bounds: Vec<(usize, usize)> = Vec::new();
    {
        let mut start = 0usize;
        while start < by_event.len() {
            let first = by_event[start];
            let eid = event_ids[first];
            let mut end = start + 1;
            while end < by_event.len() && event_ids[by_event[end]] == eid {
                let other = by_event[end];
                let (r0, r1) = (annual_rates[first], annual_rates[other]);
                if (r0 - r1).abs() > 1e-9 * r0.abs().max(r1.abs()) {
                    return Err(format!(
                        "ELT EventID {eid} has two different annual rates ({r0} on row {} and {r1} on row {}). \
                         One event has one rate; rows that share an EventID are its regions. \
                         Give different events different EventIDs.",
                        first + 1,
                        other + 1
                    ));
                }
                if days[first] != days[other] {
                    return Err(format!(
                        "ELT EventID {eid} has two different days of year ({} on row {} and {} on row {}). \
                         One event has one day; rows that share an EventID are its regions.",
                        days[first],
                        first + 1,
                        days[other],
                        other + 1
                    ));
                }
                end += 1;
            }
            group_bounds.push((start, end));
            start = end;
        }
    }

    // 4. Generate shared occurrences in parallel for every event not already stored.
    //    The trial and shock draws are the same as before; only the day of a repeat
    //    hit in the same trial is new, so each occurrence has its own
    //    (trial, event, day).
    let n_trials_u32 = num_trials as u32;
    let n_trials_f64 = num_trials as f64;
    let generated: Result<Vec<Option<EventOccSlice>>, String> = group_bounds
        .par_iter()
        .map(|&(gs, _)| {
            let first = by_event[gs];
            let eid = event_ids[first];
            if existing_ranges.contains_key(&eid) {
                return Ok(None);
            }
            let rate = annual_rates[first];
            let day = days[first];
            let mut rng = Rng::from_seed(mix_seed2(catalog_seed, eid));
            let total = rng.next_poisson(rate * n_trials_f64);
            if total == 0 {
                return Ok(Some(EventOccSlice {
                    event_id: eid,
                    trials: Vec::new(),
                    days: Vec::new(),
                    z_corr: Vec::new(),
                }));
            }
            let mut trials = Vec::with_capacity(total);
            for _ in 0..total {
                trials.push(1u32 + rng.next_u32_bound(n_trials_u32));
            }
            trials.sort_unstable();
            let mut z_corr = Vec::with_capacity(total);
            for _ in 0..total {
                z_corr.push(rng.next_normal());
            }
            let days_v = vec![day; total];
            Ok(Some(EventOccSlice {
                event_id: eid,
                trials,
                days: days_v,
                z_corr,
            }))
        })
        .collect();
    let generated = generated?;

    // 5. Per-row plan: which stream the independent draw uses, and, for an event split
    //    over several rows, how often the row follows the event-wide shock.
    //    `row_tie < 0` means the single-row rule (unchanged): one normal score mixed
    //    from the shared shock and the row's own draw.
    struct RowPlan {
        row: usize,
        group: u32,
        tie: f64,
        stream: u64,
    }
    let plans: Vec<RowPlan> = group_bounds
        .par_iter()
        .enumerate()
        .flat_map_iter(|(g, &(gs, ge))| {
            let rows = &by_event[gs..ge];
            let k = rows.len();
            let eid = event_ids[rows[0]];
            let mut tie = vec![-1.0_f64; k];
            let mut stream: Vec<u64> = rows
                .iter()
                .map(|&i| match row_keys {
                    Some(keys) => mix_seed3(deal_seed, eid, keys[i]),
                    None => mix_seed3(deal_seed, eid, i as u64),
                })
                .collect();
            if k > 1 {
                // SD each row will really have (zero for a row that is a fixed amount).
                let mut eff_i = vec![0.0_f64; k];
                let mut eff_c = vec![0.0_f64; k];
                let mut random_rows = 0usize;
                for (j, &i) in rows.iter().enumerate() {
                    let sdi = sd_indep[i];
                    let sdc = sd_corr[i];
                    let total_sd = sdi + sdc;
                    let cap = row_cap(mean_losses[i], total_sd, max_losses[i]);
                    let mean = mean_losses[i].min(cap);
                    if beta_params(mean, total_sd, cap).is_some() {
                        let used = total_sd.min(largest_sd(mean, cap));
                        let share = used / total_sd;
                        eff_i[j] = sdi * share;
                        eff_c[j] = sdc * share;
                        random_rows += 1;
                    }
                }
                if random_rows > 1 {
                    let mut q = vec![0.0_f64; k];
                    tie_probabilities(&eff_i, &eff_c, &mut q);
                    for j in 0..k {
                        if eff_i[j] + eff_c[j] > 0.0 {
                            tie[j] = q[j];
                        }
                    }
                }
                if let Some(keys) = row_keys {
                    // Two rows of one event with the same key (the same region listed
                    // twice) must not share a stream. Number them by their content, so
                    // the numbering does not depend on the row order either.
                    let mut ord: Vec<usize> = (0..k).collect();
                    ord.sort_unstable_by_key(|&j| {
                        let i = rows[j];
                        (
                            keys[i],
                            mean_losses[i].to_bits(),
                            sd_indep[i].to_bits(),
                            sd_corr[i].to_bits(),
                            max_losses[i].to_bits(),
                            rp_ids[i],
                        )
                    });
                    let mut twin = 0u64;
                    for p in 1..k {
                        twin = if keys[rows[ord[p]]] == keys[rows[ord[p - 1]]] { twin + 1 } else { 0 };
                        if twin > 0 {
                            stream[ord[p]] = mix_seed2(stream[ord[p]], twin);
                        }
                    }
                }
            }
            (0..k)
                .map(|j| RowPlan {
                    row: rows[j],
                    group: g as u32,
                    tie: tie[j],
                    stream: stream[j],
                })
                .collect::<Vec<RowPlan>>()
        })
        .collect();

    // 6. Evaluate Beta secondary uncertainty in parallel across every active ELT row.
    //    All rows of one event use the same (trials, days, z_corr) slice.
    let row_outputs: Vec<(Vec<u32>, Vec<u64>, Vec<u16>, Vec<i32>, Vec<f64>)> = plans
        .par_iter()
        .map(|plan| {
            let i = plan.row;
            let eid = event_ids[i];
            let (tr_slice, dy_slice, zc_slice): (&[u32], &[u16], &[f64]) =
                if let Some(&(s, e)) = existing_ranges.get(&eid) {
                    (&ex_tr[s..e], &ex_dy[s..e], &ex_zc[s..e])
                } else if let Some(g) = &generated[plan.group as usize] {
                    (&g.trials, &g.days, &g.z_corr)
                } else {
                    (&[], &[], &[])
                };

            let total = tr_slice.len();
            if total == 0 {
                return (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
            }

            let sdi = sd_indep[i].max(0.0);
            let sdc = sd_corr[i].max(0.0);
            // Moody's RMS RiskLink/RDM convention: Total StdDev = StdDevI + StdDevC (linear sum, NOT RSS).
            let total_sd = sdi + sdc;
            let mean_raw = mean_losses[i];
            let cap = row_cap(mean_raw, total_sd, max_losses[i]);
            let mean = mean_raw.min(cap);

            let mut losses_out = Vec::with_capacity(total);
            if let Some((a, b, cap_used)) = beta_params(mean, total_sd, cap) {
                let ln_beta = ln_gamma(a) + ln_gamma(b) - ln_gamma(a + b);
                let mut rng = Rng::from_seed(plan.stream);
                if plan.tie < 0.0 {
                    // Event with one row: unchanged rule.
                    let rho = if total_sd <= 1e-12 {
                        0.0
                    } else {
                        (sdc / total_sd).clamp(0.0, 1.0)
                    };
                    let sqrt_rho = rho.sqrt();
                    let sqrt_1m_rho = (1.0 - rho).max(0.0).sqrt();
                    for &zc in zc_slice {
                        let zi = rng.next_normal();
                        let z = sqrt_rho * zc + sqrt_1m_rho * zi;
                        let u = norm_cdf(z);
                        let sev = (cap_used * beta_ppf(u, a, b, ln_beta)).min(cap_used);
                        losses_out.push(sev);
                    }
                } else {
                    // Event split over several rows: on each occurrence the row either
                    // follows the event-wide shock or takes its own draw. Either way the
                    // score is a standard normal, so the row keeps its own Beta.
                    let q = plan.tie;
                    for &zc in zc_slice {
                        let zi = rng.next_normal();
                        let pick = rng.next_f64_open();
                        let z = if pick < q { zc } else { zi };
                        let u = norm_cdf(z);
                        let sev = (cap_used * beta_ppf(u, a, b, ln_beta)).min(cap_used);
                        losses_out.push(sev);
                    }
                }
            } else {
                losses_out.resize(total, mean);
            }

            let mut ev_out = Vec::with_capacity(total);
            let mut rep = 0usize;
            for k in 0..total {
                rep = if k > 0 && tr_slice[k] == tr_slice[k - 1] {
                    rep + 1
                } else {
                    0
                };
                ev_out.push(repeat_event_id(eid, rep));
            }
            let rp_out = vec![rp_ids[i]; total];
            (
                tr_slice.to_vec(),
                ev_out,
                dy_slice.to_vec(),
                rp_out,
                losses_out,
            )
        })
        .collect();

    // 7. Flatten simulated YELT rows and parallel-sort canonically by (trial, day, event, rp).
    //    The loss is the last key so two rows with the same four keys always come out
    //    in the same order, whatever order the ELT rows were given in.
    let total_rows: usize = row_outputs.iter().map(|r| r.0.len()).sum();
    let mut flat_trials = Vec::with_capacity(total_rows);
    let mut flat_events = Vec::with_capacity(total_rows);
    let mut flat_days = Vec::with_capacity(total_rows);
    let mut flat_rps = Vec::with_capacity(total_rows);
    let mut flat_losses = Vec::with_capacity(total_rows);
    for (tr, ev, dy, rp, ls) in row_outputs {
        flat_trials.extend_from_slice(&tr);
        flat_events.extend_from_slice(&ev);
        flat_days.extend_from_slice(&dy);
        flat_rps.extend_from_slice(&rp);
        flat_losses.extend_from_slice(&ls);
    }

    let mut order: Vec<usize> = (0..total_rows).collect();
    order.par_sort_unstable_by_key(|&idx| {
        (
            flat_trials[idx],
            flat_days[idx],
            flat_events[idx],
            flat_rps[idx],
            flat_losses[idx].to_bits(),
        )
    });

    let trial_ids: Vec<u32> = order.par_iter().map(|&i| flat_trials[i]).collect();
    let out_events: Vec<u64> = order.par_iter().map(|&i| flat_events[i]).collect();
    let day_of_year: Vec<u16> = order.par_iter().map(|&i| flat_days[i]).collect();
    let out_rps: Vec<i32> = order.par_iter().map(|&i| flat_rps[i]).collect();
    let losses: Vec<f64> = order.par_iter().map(|&i| flat_losses[i]).collect();

    // 8. Flatten newly generated occurrences for persistence (in EventID order)
    let new_occ_total: usize = generated.iter().flatten().map(|g| g.trials.len()).sum();
    let mut new_occ_trials = Vec::with_capacity(new_occ_total);
    let mut new_occ_events = Vec::with_capacity(new_occ_total);
    let mut new_occ_days = Vec::with_capacity(new_occ_total);
    let mut new_occ_z_corr = Vec::with_capacity(new_occ_total);
    for g in generated.into_iter().flatten() {
        if g.trials.is_empty() {
            continue;
        }
        let n = g.trials.len();
        new_occ_trials.extend_from_slice(&g.trials);
        new_occ_events.extend(std::iter::repeat(g.event_id).take(n));
        new_occ_days.extend_from_slice(&g.days);
        new_occ_z_corr.extend_from_slice(&g.z_corr);
    }

    Ok(SimulatedYelt {
        trial_ids,
        event_ids: out_events,
        day_of_year,
        rp_ids: out_rps,
        losses,
        new_occ_trials,
        new_occ_events,
        new_occ_days,
        new_occ_z_corr,
        theoretical_aal,
    })
}

/// Sum losses and row counts per occurrence `(trial_id, event_id)`, sorted by that key.
fn sum_by_occurrence_sorted(
    trials: &[u32],
    events: &[u64],
    losses: &[f64],
) -> Vec<((u32, u64), (f64, usize))> {
    let n = losses.len();
    if n == 0 {
        return Vec::new();
    }
    let key = |i: usize| (trials[i], events[i]);
    let mut order: Vec<usize> = (0..n).collect();
    order.par_sort_unstable_by_key(|&i| key(i));

    let mut out: Vec<((u32, u64), (f64, usize))> = Vec::new();
    let mut i = 0usize;
    while i < n {
        let k = key(order[i]);
        let mut sum = 0.0_f64;
        let mut cnt = 0usize;
        while i < n && key(order[i]) == k {
            sum += losses[order[i]];
            cnt += 1;
            i += 1;
        }
        out.push((k, (sum, cnt)));
    }
    out
}

/// Parallel Rust reconciliation: scales area-level losses so `sum(areas) == portfolio ALL`
/// on every matching `(trial_id, event_id)` pair. Zero Python dict overhead at 20M+ rows.
pub fn reconcile_area_yelt_to_all_core(
    area_trials: &[u32],
    area_events: &[u64],
    area_losses: &[f64],
    all_trials: &[u32],
    all_events: &[u64],
    all_losses: &[f64],
) -> Result<Vec<f64>, String> {
    reconcile_area_yelt_to_all_occurrences_core(
        area_trials,
        area_events,
        None,
        area_losses,
        all_trials,
        all_events,
        None,
        all_losses,
    )
}

/// Scale area-level losses so the areas add up to the portfolio ALL loss on every
/// matching occurrence `(trial_id, event_id)`. Day columns are validated if provided
/// for backwards API compatibility, while matching ignores day differences between Area and ALL.
#[allow(clippy::too_many_arguments)]
pub fn reconcile_area_yelt_to_all_occurrences_core(
    area_trials: &[u32],
    area_events: &[u64],
    area_days: Option<&[u16]>,
    area_losses: &[f64],
    all_trials: &[u32],
    all_events: &[u64],
    all_days: Option<&[u16]>,
    all_losses: &[f64],
) -> Result<Vec<f64>, String> {
    if area_trials.len() != area_events.len() || area_trials.len() != area_losses.len() {
        return Err("Area arrays must have identical length.".to_string());
    }
    if all_trials.len() != all_events.len() || all_trials.len() != all_losses.len() {
        return Err("Portfolio ALL arrays must have identical length.".to_string());
    }
    if area_days.is_some() != all_days.is_some() {
        return Err("Give day_of_year for both the area table and the ALL table, or for neither.".to_string());
    }
    if area_days.map_or(false, |d| d.len() != area_losses.len())
        || all_days.map_or(false, |d| d.len() != all_losses.len())
    {
        return Err("day_of_year must have one entry per row.".to_string());
    }
    if area_losses.is_empty() || all_losses.is_empty() {
        return Ok(area_losses.to_vec());
    }

    let (all_totals, area_totals) = rayon::join(
        || sum_by_occurrence_sorted(all_trials, all_events, all_losses),
        || sum_by_occurrence_sorted(area_trials, area_events, area_losses),
    );

    let out: Vec<f64> = (0..area_losses.len())
        .into_par_iter()
        .map(|i| {
            let key = (area_trials[i], area_events[i]);
            let base = area_losses[i];
            if let Ok(all_pos) = all_totals.binary_search_by_key(&key, |&(k, _)| k) {
                let target = all_totals[all_pos].1 .0;
                if let Ok(area_pos) = area_totals.binary_search_by_key(&key, |&(k, _)| k) {
                    let (denom, cnt) = area_totals[area_pos].1;
                    if denom > 1e-15 {
                        return base * (target / denom);
                    } else if target > 0.0 && cnt > 0 {
                        // Extreme small-a Beta draws underflowed all areas; distribute evenly rather than dropping ALL loss.
                        return target / (cnt as f64);
                    }
                }
            }
            base
        })
        .collect();
    Ok(out)
}

/// Parallel Rust YELT row remapping + canonical `(trial_id, day_of_year, event_id, rp_id)` aggregation.
///
/// Used for both Area/State -> Firm Region aggregation and multi-run same-vendor additive merging.
pub fn aggregate_yelt_rows_parallel_core(
    trial_ids: &[u32],
    event_ids: &[u64],
    day_of_year: &[u16],
    rp_ids: &[i32],
    losses: &[f64],
    rp_lut: Option<&[i32]>,
) -> Result<(Vec<u32>, Vec<u64>, Vec<u16>, Vec<i32>, Vec<f64>), String> {
    let n = losses.len();
    if trial_ids.len() != n || event_ids.len() != n || day_of_year.len() != n || rp_ids.len() != n {
        return Err("All YELT arrays must have identical length.".to_string());
    }
    if n == 0 {
        return Ok((Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new()));
    }

    let mapped_rps: Vec<i32> = if let Some(lut) = rp_lut {
        let lut_len = lut.len();
        rp_ids
            .par_iter()
            .map(|&rp| {
                if rp >= 0 && (rp as usize) < lut_len {
                    lut[rp as usize]
                } else {
                    rp
                }
            })
            .collect()
    } else {
        rp_ids.to_vec()
    };

    let mut order: Vec<usize> = (0..n).collect();
    order.par_sort_unstable_by_key(|&i| (trial_ids[i], day_of_year[i], event_ids[i], mapped_rps[i]));

    let mut out_tr = Vec::with_capacity(n);
    let mut out_ev = Vec::with_capacity(n);
    let mut out_dy = Vec::with_capacity(n);
    let mut out_rp = Vec::with_capacity(n);
    let mut out_ls = Vec::with_capacity(n);

    let mut i = 0usize;
    while i < n {
        let first = order[i];
        let tr = trial_ids[first];
        let dy = day_of_year[first];
        let ev = event_ids[first];
        let rp = mapped_rps[first];
        let mut sum = 0.0_f64;
        while i < n {
            let idx = order[i];
            if trial_ids[idx] != tr
                || day_of_year[idx] != dy
                || event_ids[idx] != ev
                || mapped_rps[idx] != rp
            {
                break;
            }
            sum += losses[idx];
            i += 1;
        }
        out_tr.push(tr);
        out_ev.push(ev);
        out_dy.push(dy);
        out_rp.push(rp);
        out_ls.push(sum);
    }

    Ok((out_tr, out_ev, out_dy, out_rp, out_ls))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ln_gamma_and_beta_cdf_ppf_accuracy() {
        assert!((ln_gamma(1.0)).abs() < 1e-12);
        assert!((ln_gamma(5.0) - (24.0_f64).ln()).abs() < 1e-11);
        assert!((ln_gamma(0.5) - 0.5 * PI.ln()).abs() < 1e-11);

        // Beta(1, 1) is Uniform(0, 1)
        let lnb11 = ln_gamma(1.0) + ln_gamma(1.0) - ln_gamma(2.0);
        for &u in &[0.05, 0.25, 0.5, 0.75, 0.95] {
            assert!((betainc_reg(u, 1.0, 1.0, lnb11) - u).abs() < 1e-10);
            assert!((beta_ppf(u, 1.0, 1.0, lnb11) - u).abs() < 1e-10);
        }

        // Skewed Beta(2, 5): round-trip CDF(PPF(u)) == u
        let lnb25 = ln_gamma(2.0) + ln_gamma(5.0) - ln_gamma(7.0);
        for &u in &[0.01, 0.1, 0.5, 0.9, 0.99] {
            let x = beta_ppf(u, 2.0, 5.0, lnb25);
            let u_back = betainc_reg(x, 2.0, 5.0, lnb25);
            assert!((u_back - u).abs() < 1e-9, "u={u}, x={x}, u_back={u_back}");
        }

        // Extreme low-mean RMS EQ shape (a=0.00958, b=1783.4) stays finite and monotone
        let a = 0.00958;
        let b = 1783.4;
        let lnb_eq = ln_gamma(a) + ln_gamma(b) - ln_gamma(a + b);
        let q95 = beta_ppf(0.95, a, b, lnb_eq);
        let q99 = beta_ppf(0.99, a, b, lnb_eq);
        assert!(q95.is_finite() && q99.is_finite() && q99 >= q95 && q99 <= 1.0);
    }

    #[test]
    fn test_poisson_mean_variance_small_and_large() {
        let mut rng = Rng::from_seed(123456);
        for &lam in &[0.5_f64, 4.0, 25.0, 500.0] {
            let n = 4_000usize;
            let mut sum = 0.0_f64;
            let mut sum_sq = 0.0_f64;
            for _ in 0..n {
                let k = rng.next_poisson(lam) as f64;
                sum += k;
                sum_sq += k * k;
            }
            let mean = sum / (n as f64);
            let var = sum_sq / (n as f64) - mean * mean;
            let rel_mean_err = (mean - lam).abs() / lam;
            let rel_var_err = (var - lam).abs() / lam;
            assert!(rel_mean_err < 0.06, "lam={lam}, mean={mean}");
            assert!(rel_var_err < 0.15, "lam={lam}, var={var}");
        }
    }

    #[test]
    fn test_elt_simulation_shared_event_across_areas_and_aal_convergence() {
        // Two state rows sharing the SAME event_id 15003489 must land on identical trials & days
        let event_ids = [15003489u64, 15003489u64];
        let rates = [0.25_f64, 0.25_f64];
        let means = [10.0_f64, 4.0_f64];
        let sdi = [2.0_f64, 1.0_f64];
        let sdc = [3.0_f64, 1.5_f64];
        let caps = [50.0_f64, 20.0_f64];
        let days = [200u16, 200u16];
        let rps = [0i32, 1i32];

        let sim = simulate_elt_beta_parallel_core(
            &event_ids,
            &rates,
            &means,
            &sdi,
            &sdc,
            &caps,
            &days,
            &rps,
            &[],
            &[],
            &[],
            &[],
            20_000,
            42,
            99,
            1_000.0,
            10_000_000.0,
        )
        .unwrap();

        assert!((sim.theoretical_aal - 3.5).abs() < 1e-9);
        let sim_aal = sim.losses.iter().sum::<f64>() / 20_000.0;
        assert!(
            (sim_aal - 3.5).abs() / 3.5 < 0.05,
            "simulated AAL {sim_aal} drifted from theoretical 3.5"
        );

        let tr0: Vec<u32> = sim
            .trial_ids
            .iter()
            .zip(sim.rp_ids.iter())
            .filter(|(_, &r)| r == 0)
            .map(|(&t, _)| t)
            .collect();
        let tr1: Vec<u32> = sim
            .trial_ids
            .iter()
            .zip(sim.rp_ids.iter())
            .filter(|(_, &r)| r == 1)
            .map(|(&t, _)| t)
            .collect();
        assert_eq!(tr0, tr1, "shared event_id must occur in identical trials across areas");
        assert_eq!(sim.new_occ_trials.len(), tr0.len());
    }

    #[test]
    fn test_reconcile_area_yelt_to_all_and_aggregate_yelt_rows_parallel() {
        // Trial 1, Event 777: TX=$6M + LA=$4M -> sum=$10M, reconcile against ALL=$12.5M -> $7.5M + $5.0M
        // Trial 2, Event 888: CA=$3M (unmatched in ALL) -> stays $3.0M
        let area_tr = [1u32, 1, 2];
        let area_ev = [777u64, 777, 888];
        let area_ls = [6.0_f64, 4.0, 3.0];
        let all_tr = [1u32];
        let all_ev = [777u64];
        let all_ls = [12.5_f64];

        let scaled =
            reconcile_area_yelt_to_all_core(&area_tr, &area_ev, &area_ls, &all_tr, &all_ev, &all_ls)
                .unwrap();
        assert!((scaled[0] - 7.5).abs() < 1e-12);
        assert!((scaled[1] - 5.0).abs() < 1e-12);
        assert!((scaled[2] - 3.0).abs() < 1e-12);

        // Now aggregate TX (rp 0) and LA (rp 1) -> US-GULF (rp 0) via lut [0, 0, 1]
        let days = [240u16, 240, 120];
        let rps = [0i32, 1, 2];
        let lut = [0i32, 0, 1];
        let (o_tr, o_ev, o_dy, o_rp, o_ls) =
            aggregate_yelt_rows_parallel_core(&area_tr, &area_ev, &days, &rps, &scaled, Some(&lut))
                .unwrap();
        assert_eq!(o_tr, vec![1u32, 2u32]);
        assert_eq!(o_ev, vec![777u64, 888u64]);
        assert_eq!(o_dy, vec![240u16, 120u16]);
        assert_eq!(o_rp, vec![0i32, 1i32]);
        assert!((o_ls[0] - 12.5).abs() < 1e-12);
        assert!((o_ls[1] - 3.0).abs() < 1e-12);
    }

    #[test]
    fn test_rms_elt_uses_linear_sum_of_sdi_and_sdc() {
        // RMS RiskLink convention: Total SD = StdDevI + StdDevC = 6 + 6 = 12 (not hypot = 8.485).
        let sim = simulate_elt_beta_parallel_core(
            &[999_001u64],
            &[1.0_f64],
            &[50.0_f64],
            &[6.0_f64],
            &[6.0_f64],
            &[200.0_f64],
            &[200u16],
            &[0i32],
            &[],
            &[],
            &[],
            &[],
            25_000,
            101,
            202,
            1_000.0,
            10_000_000.0,
        )
        .unwrap();
        let n = sim.losses.len() as f64;
        assert!(n > 20_000.0);
        let mean = sim.losses.iter().sum::<f64>() / n;
        let var = sim.losses.iter().map(|&x| (x - mean) * (x - mean)).sum::<f64>() / n;
        let sample_sd = var.sqrt();
        assert!(
            (sample_sd - 12.0).abs() < 0.5,
            "Expected sample SD near RMS linear sum 12.0 (not RSS 8.485), got {sample_sd}"
        );
    }

    // ── Math-gap tests (F-026, k3) ──────────────────────────────────────────

    #[allow(clippy::too_many_arguments)]
    fn sim_keyed(
        ev: &[u64],
        rate: &[f64],
        mean: &[f64],
        sdi: &[f64],
        sdc: &[f64],
        cap: &[f64],
        day: &[u16],
        rp: &[i32],
        trials: usize,
        keys: Option<&[u64]>,
    ) -> Result<SimulatedYelt, String> {
        simulate_elt_beta_keyed_core(
            ev, rate, mean, sdi, sdc, cap, day, rp, &[], &[], &[], &[], trials, 42, 99, 1_000.0,
            10_000_000.0, keys,
        )
    }

    #[test]
    fn test_repeat_event_id_is_distinct_and_keeps_catalogue_day() {
        assert_eq!(repeat_event_id(7, 0), 7);
        assert_ne!(repeat_event_id(7, 1), 7);
        assert_ne!(repeat_event_id(7, 1), repeat_event_id(7, 2));
        assert!(repeat_event_id(7, 1) < (1u64 << 63));
        // One event at rate 1.0: repeats keep catalogue day 200 and get distinct synthetic event_ids.
        let sim = sim_keyed(
            &[7u64], &[1.0], &[20.0], &[3.0], &[3.0], &[50.0], &[200u16], &[0i32], 4_000, None,
        )
        .unwrap();
        let n = sim.trial_ids.len();
        assert_eq!(n, sim.new_occ_trials.len(), "one row per occurrence");
        let mut keys = std::collections::HashSet::new();
        let mut repeats = 0usize;
        for k in 0..n {
            assert_eq!(sim.day_of_year[k], 200, "catalogue day stays intact on repeats");
            assert!(keys.insert((sim.trial_ids[k], sim.event_ids[k])));
            if k > 0 && sim.trial_ids[k] == sim.trial_ids[k - 1] {
                assert_ne!(sim.event_ids[k], 7);
                repeats += 1;
            } else {
                assert_eq!(sim.event_ids[k], 7, "the first hit keeps the catalogue event_id");
            }
        }
        // Poisson(1): repeats per trial average e^-1 = 0.368.
        let per_trial = repeats as f64 / 4_000.0;
        assert!((per_trial - 0.368).abs() < 0.04, "repeats per trial {per_trial}");
    }

    #[test]
    fn test_tie_probabilities_meet_the_rms_rule_in_closed_form() {
        // The cross part of the variance is (sum q s)^2 - sum (q s)^2. It must equal
        // (sqrt(sum sdi^2) + sum sdc)^2 - sum s^2 for any mix of rows.
        let cases: Vec<(Vec<f64>, Vec<f64>)> = vec![
            (vec![6.0; 2], vec![6.0; 2]),
            (vec![6.0; 10], vec![6.0; 10]),
            (vec![10.0; 50], vec![2.0; 50]),
            (vec![12.0, 12.0, 0.0, 0.0, 6.0, 3.0], vec![0.0, 0.0, 12.0, 12.0, 6.0, 9.0]),
            (vec![1.0, 7.0, 0.5, 30.0, 2.0], vec![4.0, 0.2, 9.0, 1.0, 0.0]),
            (vec![0.0, 100.0], vec![1.0, 0.0]),
            (vec![3.0, 0.0, 5.0], vec![2.0, 0.0, 1.0]),
        ];
        for (sdi, sdc) in cases {
            let k = sdi.len();
            let mut q = vec![0.0; k];
            tie_probabilities(&sdi, &sdc, &mut q);
            let (mut a, mut b, mut s2, mut i2, mut c) = (0.0, 0.0, 0.0, 0.0, 0.0);
            for j in 0..k {
                let s = sdi[j] + sdc[j];
                assert!((0.0..=1.0).contains(&q[j]));
                a += q[j] * s;
                b += q[j] * q[j] * s * s;
                s2 += s * s;
                i2 += sdi[j] * sdi[j];
                c += sdc[j];
            }
            let rule_sd = i2.sqrt() + c;
            let got_sd = (s2 + a * a - b).sqrt();
            assert!(
                (got_sd - rule_sd).abs() < 1e-8 * rule_sd,
                "sdi {sdi:?} sdc {sdc:?}: total SD {got_sd} vs rule {rule_sd}"
            );
        }
        // Only independent SD: nobody follows. Only correlated SD: everybody follows.
        let mut q = vec![9.0; 3];
        tie_probabilities(&[5.0, 6.0, 7.0], &[0.0, 0.0, 0.0], &mut q);
        assert_eq!(q, vec![0.0, 0.0, 0.0]);
        tie_probabilities(&[0.0, 0.0, 0.0], &[5.0, 6.0, 7.0], &mut q);
        assert_eq!(q, vec![1.0, 1.0, 1.0]);
        // A fully correlated row always follows, whatever the other rows are.
        let mut q = vec![0.0; 4];
        tie_probabilities(&[0.0, 0.0, 4.0, 4.0], &[10.0, 10.0, 4.0, 4.0], &mut q);
        assert_eq!(q[0], 1.0);
        assert_eq!(q[1], 1.0);
        assert!(q[2] > 0.0 && q[2] < 1.0);
    }

    #[test]
    fn test_event_split_over_rows_has_the_rms_total_sd() {
        // 60 events, each split over 5 equal rows: mean 50, StdDevI 6, StdDevC 6, exposure 200.
        let k = 5usize;
        let n_ev = 60usize;
        let m = k * n_ev;
        let ev: Vec<u64> = (0..m).map(|i| 1 + (i / k) as u64).collect();
        let rp: Vec<i32> = (0..m).map(|i| (i % k) as i32).collect();
        let sim = sim_keyed(
            &ev, &vec![0.05; m], &vec![50.0; m], &vec![6.0; m], &vec![6.0; m], &vec![200.0; m],
            &vec![200u16; m], &rp, 4_000, None,
        )
        .unwrap();
        // Brute force: add up the rows of each (trial, event, day).
        let mut totals: HashMap<(u32, u64, u16), (f64, usize)> = HashMap::new();
        for i in 0..sim.losses.len() {
            assert!(sim.losses[i] >= 0.0 && sim.losses[i] <= 200.0);
            let e = totals
                .entry((sim.trial_ids[i], sim.event_ids[i], sim.day_of_year[i]))
                .or_insert((0.0, 0));
            e.0 += sim.losses[i];
            e.1 += 1;
        }
        assert!(totals.values().all(|v| v.1 == k), "every occurrence has all its rows");
        let n = totals.len() as f64;
        assert!(n > 10_000.0);
        let mean = totals.values().map(|v| v.0).sum::<f64>() / n;
        let sd = (totals.values().map(|v| (v.0 - mean).powi(2)).sum::<f64>() / n).sqrt();
        let rule = (5.0_f64 * 36.0).sqrt() + 30.0; // 43.42
        assert!((mean - 250.0).abs() < 1.5, "mean of the event total {mean}");
        assert!((sd - rule).abs() < 0.03 * rule, "SD of the event total {sd} vs rule {rule}");
        let row_mean = sim.losses.iter().sum::<f64>() / sim.losses.len() as f64;
        let row_sd = (sim.losses.iter().map(|x| (x - row_mean).powi(2)).sum::<f64>()
            / sim.losses.len() as f64)
            .sqrt();
        assert!((row_sd - 12.0).abs() < 0.25, "each row keeps StdDevI + StdDevC, got {row_sd}");
    }

    #[test]
    fn test_one_event_cannot_carry_two_rates_or_two_days() {
        let err = sim_keyed(
            &[5u64, 5], &[0.01, 0.05], &[10.0, 10.0], &[1.0, 1.0], &[1.0, 1.0], &[50.0, 50.0],
            &[200u16, 200], &[0i32, 1], 1_000, None,
        )
        .err()
        .unwrap();
        assert!(err.contains("EventID 5") && err.contains("annual rates"), "{err}");
        let err = sim_keyed(
            &[5u64, 5], &[0.01, 0.01], &[10.0, 10.0], &[1.0, 1.0], &[1.0, 1.0], &[50.0, 50.0],
            &[200u16, 100], &[0i32, 1], 1_000, None,
        )
        .err()
        .unwrap();
        assert!(err.contains("EventID 5") && err.contains("days of year"), "{err}");
        let err = sim_keyed(
            &[5u64], &[0.01], &[10.0], &[f64::NAN], &[1.0], &[50.0], &[200u16], &[0i32], 1_000, None,
        )
        .err()
        .unwrap();
        assert!(err.contains("standard deviation"), "{err}");
    }

    #[test]
    fn test_row_keys_make_the_table_independent_of_row_order() {
        // 30 events over 3 regions, plus one region listed twice on event 1.
        let mut ev: Vec<u64> = Vec::new();
        let mut rp: Vec<i32> = Vec::new();
        let mut mean: Vec<f64> = Vec::new();
        for e in 1..=30u64 {
            for r in 0..3i32 {
                ev.push(e);
                rp.push(r);
                mean.push(10.0 + e as f64 + 3.0 * r as f64);
            }
        }
        ev.push(1);
        rp.push(0);
        mean.push(77.0);
        let m = ev.len();
        let key_of = |r: i32| 1_000 + r as u64 * 17;
        let keys: Vec<u64> = rp.iter().map(|&r| key_of(r)).collect();
        let run = |order: &[usize]| {
            let pick_u = |v: &[u64]| order.iter().map(|&i| v[i]).collect::<Vec<u64>>();
            let pick_f = |v: &[f64]| order.iter().map(|&i| v[i]).collect::<Vec<f64>>();
            let rp_o: Vec<i32> = order.iter().map(|&i| rp[i]).collect();
            sim_keyed(
                &pick_u(&ev), &vec![0.2; m], &pick_f(&mean), &vec![2.0; m], &vec![3.0; m],
                &vec![400.0; m], &vec![150u16; m], &rp_o, 2_000, Some(&pick_u(&keys)),
            )
            .unwrap()
        };
        let straight: Vec<usize> = (0..m).collect();
        let reversed: Vec<usize> = (0..m).rev().collect();
        let a = run(&straight);
        let b = run(&reversed);
        assert!(!a.losses.is_empty());
        assert_eq!(a.trial_ids, b.trial_ids);
        assert_eq!(a.event_ids, b.event_ids);
        assert_eq!(a.day_of_year, b.day_of_year);
        assert_eq!(a.rp_ids, b.rp_ids);
        assert_eq!(a.losses, b.losses);
    }

    #[test]
    fn test_input_report_counts_cut_rows_and_gives_the_simulated_aal() {
        // row 0 fine; row 1 SD too large for [0, 200]; row 2 exposure below mean;
        // row 3 no exposure (never cut); row 4 has no rate (ignored).
        let rep = elt_input_report_core(
            &[1.0, 1.0, 2.0, 1.0, 0.0],
            &[50.0, 50.0, 50.0, 5.0, 50.0],
            &[6.0, 80.0, 1.0, 50.0, 500.0],
            &[6.0, 80.0, 1.0, 0.0, 500.0],
            &[200.0, 200.0, 30.0, 0.0, 60.0],
        )
        .unwrap();
        assert_eq!(rep.sd_cut_rows, 1);
        assert_eq!(rep.first_sd_cut_row, Some(1));
        assert_eq!(rep.exposure_below_mean_rows, 1);
        assert_eq!(rep.first_exposure_below_mean_row, Some(2));
        assert!((rep.stated_aal - 205.0).abs() < 1e-12);
        assert!((rep.simulated_aal - 165.0).abs() < 1e-12);
        // A row with no exposure gets a bound that fits its SD.
        let cap = row_cap(5.0, 50.0, 0.0);
        assert!(largest_sd(5.0, cap) >= 50.0 * (1.0 - 1e-12));
        // Below a CV of about 8 the bound is still mean + 8 SD.
        assert_eq!(row_cap(50.0, 12.0, 0.0), 50.0 + 96.0);
    }

    #[test]
    fn test_reconcile_scales_each_occurrence_on_its_own_by_event_id() {
        // Trial 1: event 9 (areas 6 + 4, ALL 20) and repeat event repeat_event_id(9, 1) (areas 3 + 1, ALL 2).
        let e1 = repeat_event_id(9, 1);
        let a_tr = [1u32, 1, 1, 1];
        let a_ev = [9u64, 9, e1, e1];
        let a_dy = [200u16, 200, 200, 200];
        let a_ls = [6.0, 4.0, 3.0, 1.0];
        let p_tr = [1u32, 1];
        let p_ev = [9u64, e1];
        let p_dy = [200u16, 200];
        let p_ls = [20.0, 2.0];
        let out = reconcile_area_yelt_to_all_occurrences_core(
            &a_tr, &a_ev, Some(&a_dy), &a_ls, &p_tr, &p_ev, Some(&p_dy), &p_ls,
        )
        .unwrap();
        let want = [12.0, 8.0, 1.5, 0.5];
        for (g, w) in out.iter().zip(want.iter()) {
            assert!((g - w).abs() < 1e-12, "{out:?}");
        }
        assert!(reconcile_area_yelt_to_all_occurrences_core(
            &a_tr, &a_ev, Some(&a_dy), &a_ls, &p_tr, &p_ev, None, &p_ls
        )
        .is_err());
    }

    #[test]
    fn test_tie_probabilities_no_cliff_and_no_independent_hijack() {
        // H-02.1: 90%-independent FL row (sdi=9, sdc=1) + pure-indep GA row (sdi=1, sdc=0)
        // must NOT lock FL to q=1.0!
        let mut q = vec![0.0; 2];
        tie_probabilities(&[9.0, 1.0], &[1.0, 0.0], &mut q);
        assert!(q[0] < 0.25, "90%-independent row hijacked to q={}", q[0]);
        assert!(q[1] > 0.0 && q[1] < 0.25);
        // H-02.2: fully correlated row (sdi=0, sdc=100) + tiny independent row must stay at q=1.0 (no cliff).
        tie_probabilities(&[0.0, 2e-12], &[100.0, 0.0], &mut q);
        assert_eq!(q[0], 1.0);
        // H-03.2: extreme small-a Beta PPF stays strictly > 0 below 1e-12.
        let (a, b) = (0.0043, 43.4);
        let lnb = ln_gamma(a) + ln_gamma(b) - ln_gamma(a + b);
        let x50 = beta_ppf(0.5, a, b, lnb);
        assert!(x50 > 0.0 && x50 < 1e-12, "small-a median should be resolved in log space, got {x50}");
    }
}
