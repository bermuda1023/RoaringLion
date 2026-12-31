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

/// Exact inverse Beta CDF via monotone 52-step bisection (~2e-16 precision on `[0, 1]`).
#[inline]
pub fn beta_ppf(u: f64, a: f64, b: f64, ln_beta: f64) -> f64 {
    let uc = u.clamp(1e-12, 1.0 - 1e-12);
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

#[inline]
fn beta_params(mean: f64, sd: f64, cap: f64) -> Option<(f64, f64, f64)> {
    if cap <= 0.0 || mean <= 0.0 {
        return None;
    }
    let mu = (mean / cap).clamp(1e-12, 1.0 - 1e-12);
    let var = (sd.max(0.0) / cap).powi(2);
    let max_var = mu * (1.0 - mu);
    if var <= 1e-22 || max_var <= 1e-22 {
        return None;
    }
    let var_clamped = var.min(max_var * 0.999);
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

/// Parallel Rayon ELT -> YELT Beta simulator with shared catalogue occurrence caching.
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
        let already_sorted = existing_occ_events.windows(2).all(|w| w[0] <= w[1]);
        if already_sorted {
            (
                existing_occ_events,
                existing_occ_trials,
                existing_occ_days,
                existing_occ_z_corr,
            )
        } else {
            let mut order: Vec<usize> = (0..e_len).collect();
            order.par_sort_unstable_by_key(|&i| (existing_occ_events[i], existing_occ_trials[i]));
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

    // 3. Collect unique unseen event_ids that need new shared occurrences generated
    let mut unseen_events: Vec<(u64, f64, u16)> = Vec::new();
    let mut unseen_seen: HashMap<u64, usize> = HashMap::new();
    for &i in &active_indices {
        let eid = event_ids[i];
        if existing_ranges.contains_key(&eid) || unseen_seen.contains_key(&eid) {
            continue;
        }
        let idx = unseen_events.len();
        unseen_seen.insert(eid, idx);
        unseen_events.push((eid, annual_rates[i], days[i]));
    }

    // 4. Generate shared occurrences in parallel across all unseen unique events
    let n_trials_u32 = num_trials as u32;
    let n_trials_f64 = num_trials as f64;
    let generated_slices: Vec<EventOccSlice> = unseen_events
        .par_iter()
        .map(|&(eid, rate, day)| {
            let mut rng = Rng::from_seed(mix_seed2(catalog_seed, eid));
            let total = rng.next_poisson(rate * n_trials_f64);
            if total == 0 {
                return EventOccSlice {
                    event_id: eid,
                    trials: Vec::new(),
                    days: Vec::new(),
                    z_corr: Vec::new(),
                };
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
            EventOccSlice {
                event_id: eid,
                trials,
                days: days_v,
                z_corr,
            }
        })
        .collect();

    // 5. Evaluate Beta secondary uncertainty in parallel across every active ELT row
    // Multiple area/state rows for the SAME event_id automatically share the exact same
    // (trials, days, z_corr) slice while drawing independent z_i from `(deal_seed, eid, row_idx)`.
    let row_outputs: Vec<(Vec<u32>, Vec<u64>, Vec<u16>, Vec<i32>, Vec<f64>)> = active_indices
        .par_iter()
        .map(|&i| {
            let eid = event_ids[i];
            let (tr_slice, dy_slice, zc_slice): (&[u32], &[u16], &[f64]) =
                if let Some(&(s, e)) = existing_ranges.get(&eid) {
                    (&ex_tr[s..e], &ex_dy[s..e], &ex_zc[s..e])
                } else if let Some(&u_idx) = unseen_seen.get(&eid) {
                    let g = &generated_slices[u_idx];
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
            let cap_in = max_losses[i];
            let cap = if cap_in > 0.0 && cap_in.is_finite() {
                cap_in
            } else {
                (mean_raw + 8.0 * total_sd).max(mean_raw * 1.01)
            };
            let mean = mean_raw.min(cap);

            let mut losses_out = Vec::with_capacity(total);
            if let Some((a, b, cap_used)) = beta_params(mean, total_sd, cap) {
                let ln_beta = ln_gamma(a) + ln_gamma(b) - ln_gamma(a + b);
                let rho = if total_sd <= 1e-12 {
                    0.0
                } else {
                    (sdc / total_sd).clamp(0.0, 1.0)
                };
                let sqrt_rho = rho.sqrt();
                let sqrt_1m_rho = (1.0 - rho).max(0.0).sqrt();
                let mut rng = Rng::from_seed(mix_seed3(deal_seed, eid, i as u64));
                for &zc in zc_slice {
                    let zi = rng.next_normal();
                    let z = sqrt_rho * zc + sqrt_1m_rho * zi;
                    let u = norm_cdf(z);
                    let sev = (cap_used * beta_ppf(u, a, b, ln_beta)).min(cap_used);
                    losses_out.push(sev);
                }
            } else {
                losses_out.resize(total, mean);
            }

            let ev_out = vec![eid; total];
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

    // 6. Flatten simulated YELT rows and parallel-sort canonically by (trial, day, event, rp)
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
        )
    });

    let trial_ids: Vec<u32> = order.par_iter().map(|&i| flat_trials[i]).collect();
    let out_events: Vec<u64> = order.par_iter().map(|&i| flat_events[i]).collect();
    let day_of_year: Vec<u16> = order.par_iter().map(|&i| flat_days[i]).collect();
    let out_rps: Vec<i32> = order.par_iter().map(|&i| flat_rps[i]).collect();
    let losses: Vec<f64> = order.par_iter().map(|&i| flat_losses[i]).collect();

    // 7. Flatten newly generated occurrences for persistence
    let new_occ_total: usize = generated_slices.iter().map(|g| g.trials.len()).sum();
    let mut new_occ_trials = Vec::with_capacity(new_occ_total);
    let mut new_occ_events = Vec::with_capacity(new_occ_total);
    let mut new_occ_days = Vec::with_capacity(new_occ_total);
    let mut new_occ_z_corr = Vec::with_capacity(new_occ_total);
    for g in generated_slices {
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

/// Group `(trial_id, event_id)` pairs into a sorted vector of `((trial_id, event_id), summed_loss)`.
fn sum_by_trial_event_sorted(
    trials: &[u32],
    events: &[u64],
    losses: &[f64],
) -> Vec<((u32, u64), f64)> {
    let n = losses.len();
    if n == 0 {
        return Vec::new();
    }
    let mut order: Vec<usize> = (0..n).collect();
    order.par_sort_unstable_by_key(|&i| (trials[i], events[i]));

    let mut out: Vec<((u32, u64), f64)> = Vec::new();
    let mut i = 0usize;
    while i < n {
        let key = (trials[order[i]], events[order[i]]);
        let mut sum = 0.0_f64;
        while i < n && (trials[order[i]], events[order[i]]) == key {
            sum += losses[order[i]];
            i += 1;
        }
        out.push((key, sum));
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
    if area_trials.len() != area_events.len() || area_trials.len() != area_losses.len() {
        return Err("Area arrays must have identical length.".to_string());
    }
    if all_trials.len() != all_events.len() || all_trials.len() != all_losses.len() {
        return Err("Portfolio ALL arrays must have identical length.".to_string());
    }
    if area_losses.is_empty() || all_losses.is_empty() {
        return Ok(area_losses.to_vec());
    }

    let (all_totals, area_totals) = rayon::join(
        || sum_by_trial_event_sorted(all_trials, all_events, all_losses),
        || sum_by_trial_event_sorted(area_trials, area_events, area_losses),
    );

    let out: Vec<f64> = (0..area_losses.len())
        .into_par_iter()
        .map(|i| {
            let key = (area_trials[i], area_events[i]);
            let base = area_losses[i];
            if let Ok(all_pos) = all_totals.binary_search_by_key(&key, |&(k, _)| k) {
                let target = all_totals[all_pos].1;
                if let Ok(area_pos) = area_totals.binary_search_by_key(&key, |&(k, _)| k) {
                    let denom = area_totals[area_pos].1;
                    if denom > 1e-15 {
                        return base * (target / denom);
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
}
