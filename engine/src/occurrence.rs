//! Occurrence grouping, built once per loss table.
//!
//! An occurrence is the set of loss-table rows that share `(trial_id, event_id, day_of_year)`.
//! Rows of one occurrence can sit in different region-perils. Occurrence terms, filters,
//! triggers and OEP act on the occurrence total, never on a single row.
//!
//! Inside a trial, occurrences are ordered by day, then by the position of their first row.
//! When the day column is not given, the key is `(trial_id, event_id)` and the order is the
//! position of the first row.
//!
//! `OccGrouping` holds that grouping for one table. Every node, layer and deal that reads the
//! table reuses it. `LazyGroups` gives the same answer trial by trial without storing anything,
//! for a table that is read once (a single term, OEP/AEP, the retro batch). Both are a
//! `TrialGroups`, which is what the term and filter loops take.
//!
//! A trial whose rows are already one row per occurrence and already in order is "plain" and
//! costs nothing extra: the term loop reads the rows as they are.
//!
//! Trial ids must be in `1..=num_trials` (anything else is an error). A table whose trial ids
//! are not sorted is put in trial order once (`SortedTable`, or the DAG entry point) and the
//! per-row results are put back in the caller's row order.

use std::borrow::Cow;

use rayon::prelude::*;

/// Rows below this count are grouped on one thread.
const PARALLEL_BUILD_MIN_ROWS: usize = 200_000;

/// Result of the read-only pass over a table's key columns.
pub struct TableScan {
    /// Row range of each trial: rows `offsets[t]..offsets[t + 1]` belong to trial `t + 1`.
    pub offsets: Vec<usize>,
    /// True when the trial ids are in non-decreasing order.
    pub sorted: bool,
    /// True when at least one trial is not plain, so occurrences have to be worked out.
    /// Always false when the scan was made without event ids.
    pub needs_map: bool,
}

/// Read-only pass over the key columns: trial offsets, a check that the trial ids are sorted
/// and inside `1..=num_trials`, and whether every trial already has one row per occurrence in
/// (day, event id) order. A table that passes costs nothing more than this pass.
///
/// A trial id outside `1..=num_trials` is an error: such a row cannot be placed in any trial.
/// When `sorted` comes back false, sort the table by trial first and scan again.
pub fn scan_table(
    trial_ids: &[u32],
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
    num_trials: usize,
) -> Result<TableScan, String> {
    check_columns(trial_ids.len(), event_ids, day_of_year)?;
    let n = trial_ids.len();
    let mut counts = vec![0usize; num_trials + 1];
    let mut sorted = true;
    let mut needs_map = false;
    // Without event ids every row is its own occurrence, so there is nothing to look for.
    let mut look = event_ids.is_some();
    let mut prev = 0u32;
    let mut i = 0usize;
    // Walk the table one run of equal trial ids at a time.
    while i < n {
        let t = trial_ids[i];
        if t == 0 || (t as usize) > num_trials {
            return Err(bad_trial_id(t, i, num_trials));
        }
        let mut j = i + 1;
        if look {
            // Cheap test first: days that strictly grow mean one row per occurrence, in
            // order. Only a trial that fails it has its event ids read.
            let mut suspect = false;
            match (day_of_year, event_ids) {
                (Some(d), _) => {
                    while j < n && trial_ids[j] == t {
                        suspect |= d[j] <= d[j - 1];
                        j += 1;
                    }
                }
                (None, Some(ev)) => {
                    while j < n && trial_ids[j] == t {
                        suspect |= ev[j] <= ev[j - 1];
                        j += 1;
                    }
                }
                (None, None) => {}
            }
            if suspect && !trial_is_plain(event_ids.unwrap_or(&[]), day_of_year, i, j) {
                needs_map = true;
                // One trial that needs a mapping is enough: stop looking.
                look = false;
            }
        } else {
            while j < n && trial_ids[j] == t {
                j += 1;
            }
        }
        if t < prev {
            sorted = false;
        }
        prev = t;
        counts[t as usize] += j - i;
        i = j;
    }
    // Turn counts into offsets in place: counts[t] becomes the end of trial t.
    let mut acc = 0usize;
    for c in counts.iter_mut() {
        acc += *c;
        *c = acc;
    }
    Ok(TableScan {
        offsets: counts,
        sorted,
        needs_map: needs_map && sorted,
    })
}

fn bad_trial_id(t: u32, row: usize, num_trials: usize) -> String {
    format!(
        "trial_id {t} at row {row} is outside 1..={num_trials}; the loss table and its trial count do not match"
    )
}

/// True when `flag` is true for any block of the column. The two checks below are written
/// without a branch or a float compare so the compiler tests several values at a time: they
/// run on every call and must cost next to nothing.
#[inline]
fn any_block<T, F>(vals: &[T], flag: F) -> bool
where
    T: Sync,
    F: Fn(&[T]) -> bool + Sync,
{
    if vals.len() >= PARALLEL_BUILD_MIN_ROWS {
        vals.par_chunks(1 << 16).any(|c| flag(c))
    } else {
        flag(vals)
    }
}

/// Error when a trial id is outside `1..=num_trials`: such a row cannot be placed in any trial.
/// For entry points that do not go through `scan_table`.
pub fn check_trial_ids(trial_ids: &[u32], num_trials: usize) -> Result<(), String> {
    let outside = |t: u32| t == 0 || (t as usize) > num_trials;
    let hit = if num_trials < (1 << 31) {
        let nt = num_trials as u32;
        // `t - 1` or `nt - t` wraps into the top half of the number range exactly when `t` is
        // 0 or above `nt`.
        any_block(trial_ids, |c| {
            c.iter().fold(0u32, |acc, &t| acc | t.wrapping_sub(1) | nt.wrapping_sub(t)) >> 31 != 0
        })
    } else {
        trial_ids.contains(&0)
    };
    if !hit {
        return Ok(());
    }
    let i = trial_ids.iter().position(|&t| outside(t)).unwrap_or(0);
    Err(bad_trial_id(trial_ids[i], i, num_trials))
}

/// Error when a loss is NaN or infinite. Such a value has no meaning as a loss, and left in it
/// either spreads to every total or is skipped by a comparison.
pub fn check_finite(losses: &[f64]) -> Result<(), String> {
    // `v - v` is +0 (all bits clear) for every finite number and NaN for NaN and infinity.
    let hit = any_block(losses, |c| c.iter().fold(0u64, |acc, v| acc | (v - v).to_bits()) != 0);
    if !hit {
        return Ok(());
    }
    let i = losses.iter().position(|v| !v.is_finite()).unwrap_or(0);
    Err(format!(
        "loss at row {i} is {}; every loss must be a finite number",
        losses[i]
    ))
}

/// True when rows `s..e` (one trial) are one row per occurrence, already in (day, event id)
/// order: every row sorts strictly after the row above it.
#[inline]
fn trial_is_plain(event_ids: &[u64], days: Option<&[u16]>, s: usize, e: usize) -> bool {
    let mut bad = false;
    match days {
        Some(d) => {
            for k in (s + 1)..e {
                bad |= (d[k] < d[k - 1]) | ((d[k] == d[k - 1]) & (event_ids[k] <= event_ids[k - 1]));
            }
        }
        None => {
            for k in (s + 1)..e {
                bad |= event_ids[k] <= event_ids[k - 1];
            }
        }
    }
    !bad
}

/// Trial offsets and the sorted flag only (no occurrence columns).
pub fn trial_offsets_checked(
    trial_ids: &[u32],
    num_trials: usize,
) -> Result<(Vec<usize>, bool), String> {
    let scan = scan_table(trial_ids, None, None, num_trials)?;
    Ok((scan.offsets, scan.sorted))
}

/// Stable order of rows by trial, for a table whose trial ids are not sorted.
/// `perm[k]` is the original row that lands at sorted position `k`.
pub fn stable_trial_perm(trial_ids: &[u32], offsets: &[usize]) -> Vec<u32> {
    let mut next: Vec<usize> = offsets[..offsets.len() - 1].to_vec();
    let mut perm = vec![0u32; trial_ids.len()];
    for (i, &t) in trial_ids.iter().enumerate() {
        let slot = &mut next[(t - 1) as usize];
        perm[*slot] = i as u32;
        *slot += 1;
    }
    perm
}

#[inline]
pub fn gather<T: Copy>(src: &[T], perm: &[u32]) -> Vec<T> {
    perm.iter().map(|&p| src[p as usize]).collect()
}

/// Put per-row values computed on the sorted table back in the caller's row order.
#[inline]
pub fn scatter_rows(sorted_vals: &[f64], perm: &[u32]) -> Vec<f64> {
    let mut out = vec![0.0_f64; sorted_vals.len()];
    for (k, &p) in perm.iter().enumerate() {
        out[p as usize] = sorted_vals[k];
    }
    out
}

/// Small open-addressing table used to group the rows of one trial. Reused across trials.
#[derive(Default)]
struct TrialKeyTable {
    key_event: Vec<u64>,
    key_day: Vec<u16>,
    slot_group: Vec<u32>,
    group_day: Vec<u16>,
    sort_keys: Vec<u64>,
    rank: Vec<u32>,
    local: Vec<u32>,
    day_keys: Vec<u32>,
}

/// Longest run of rows on one day that `group_trial_by_day` matches pair by pair.
const DAY_RUN_PAIRWISE_MAX: usize = 24;

impl TrialKeyTable {
    /// Group rows `s..e` of one trial whose rows are not in day order.
    /// Returns the number of occurrences, or 0 when the trial turns out to be plain
    /// (one row per occurrence, already in order).
    fn group_trial(
        &mut self,
        event_ids: &[u64],
        days: Option<&[u16]>,
        s: usize,
        e: usize,
        row_occ: &mut [u32],
    ) -> u32 {
        if let Some(d) = days {
            if let Some(n) = self.group_trial_by_day(&event_ids[s..e], &d[s..e], row_occ) {
                return n;
            }
        }
        self.group_trial_hashed(event_ids, days, s, e, row_occ)
    }

    /// Sort the rows of one trial by (day, row), then match event ids inside each day.
    /// Occurrence ranks come out in day order, then first-row order, with no hashing.
    /// Returns `None` (nothing decided) for a very long trial or a day with many rows; the
    /// hashed version handles those.
    fn group_trial_by_day(&mut self, ev: &[u64], d: &[u16], row_occ: &mut [u32]) -> Option<u32> {
        let k = ev.len();
        if k > (u16::MAX as usize) {
            return None;
        }
        self.day_keys.clear();
        self.day_keys
            .extend(d.iter().enumerate().map(|(j, &day)| ((day as u32) << 16) | (j as u32)));
        self.day_keys.sort_unstable();
        let keys = &self.day_keys[..];
        let mut occ = 0u32;
        let mut i = 0usize;
        while i < k {
            let day = keys[i] >> 16;
            let mut j = i + 1;
            while j < k && (keys[j] >> 16) == day {
                j += 1;
            }
            if j - i == 1 {
                row_occ[(keys[i] & 0xFFFF) as usize] = occ;
                occ += 1;
            } else {
                if j - i > DAY_RUN_PAIRWISE_MAX {
                    return None;
                }
                // Rows i..j share the day and are in row order. A row joins the occurrence of
                // an earlier row with the same event id, or starts the next occurrence.
                for a in i..j {
                    let ra = (keys[a] & 0xFFFF) as usize;
                    let ea = ev[ra];
                    let mut found = u32::MAX;
                    for &kb in &keys[i..a] {
                        let rb = (kb & 0xFFFF) as usize;
                        if ev[rb] == ea {
                            found = row_occ[rb];
                            break;
                        }
                    }
                    if found == u32::MAX {
                        row_occ[ra] = occ;
                        occ += 1;
                    } else {
                        row_occ[ra] = found;
                    }
                }
            }
            i = j;
        }
        let identity =
            occ as usize == k && row_occ[..k].iter().enumerate().all(|(j, &r)| r as usize == j);
        Some(if identity { 0 } else { occ })
    }

    /// Group rows `s..e` of one trial on `(event_id, day)` with a small hash table and write
    /// each row's occurrence rank. Works for any trial. Returns the number of occurrences, or 0
    /// when the trial turns out to be plain.
    fn group_trial_hashed(
        &mut self,
        event_ids: &[u64],
        days: Option<&[u16]>,
        s: usize,
        e: usize,
        row_occ: &mut [u32],
    ) -> u32 {
        let k = e - s;
        let cap = (k * 2).next_power_of_two().max(8);
        let shift = 64 - cap.trailing_zeros();
        if self.slot_group.len() < cap {
            self.slot_group.resize(cap, u32::MAX);
            self.key_event.resize(cap, 0);
            self.key_day.resize(cap, 0);
        }
        self.slot_group[..cap].fill(u32::MAX);
        self.group_day.clear();
        self.local.clear();
        // Group ids are handed out in first-row order.
        for i in s..e {
            let eid = event_ids[i];
            let day = days.map(|d| d[i]).unwrap_or(0);
            let mut h = ((eid ^ ((day as u64) << 47)).wrapping_mul(0x9E37_79B9_7F4A_7C15) >> shift)
                as usize;
            let g = loop {
                let cur = self.slot_group[h];
                if cur == u32::MAX {
                    let g = self.group_day.len() as u32;
                    self.slot_group[h] = g;
                    self.key_event[h] = eid;
                    self.key_day[h] = day;
                    self.group_day.push(day);
                    break g;
                }
                if self.key_event[h] == eid && self.key_day[h] == day {
                    break cur;
                }
                h = (h + 1) & (cap - 1);
            };
            self.local.push(g);
        }
        let n_groups = self.group_day.len();
        // Order of occurrences: day first, then first row. Group id grows with the first row.
        self.sort_keys.clear();
        self.sort_keys.extend(
            self.group_day
                .iter()
                .enumerate()
                .map(|(g, &d)| ((d as u64) << 32) | (g as u64)),
        );
        self.rank.clear();
        self.rank.resize(n_groups, 0);
        if n_groups <= 48 {
            // Few occurrences: the rank of a key is the number of smaller keys. No branches.
            for g in 0..n_groups {
                let key = self.sort_keys[g];
                let mut r = 0u32;
                for &other in &self.sort_keys {
                    r += (other < key) as u32;
                }
                self.rank[g] = r;
            }
        } else {
            self.sort_keys.sort_unstable();
            for (r, &key) in self.sort_keys.iter().enumerate() {
                self.rank[(key & 0xFFFF_FFFF) as usize] = r as u32;
            }
        }
        let mut identity = n_groups == k;
        for (j, &g) in self.local.iter().enumerate() {
            let r = self.rank[g as usize];
            row_occ[j] = r;
            if r as usize != j {
                identity = false;
            }
        }
        if identity {
            0
        } else {
            n_groups as u32
        }
    }
}

/// The occurrence grouping of one loss table.
pub struct OccGrouping {
    /// Row range of each trial: rows `offsets[t]..offsets[t + 1]` belong to trial `t + 1`.
    pub offsets: Vec<usize>,
    /// False when every trial is plain. Then `trial_nocc` and `row_occ` are empty.
    pub any_mapped: bool,
    /// Per trial: 0 for a plain trial, else the number of occurrences in the trial.
    pub trial_nocc: Vec<u32>,
    /// Per row of a mapped trial: the occurrence's rank inside its trial (0-based, in day order).
    pub row_occ: Vec<u32>,
}

impl OccGrouping {
    #[inline]
    pub fn num_trials(&self) -> usize {
        self.offsets.len() - 1
    }

    /// Number of occurrences in a mapped trial, or 0 when the trial is plain.
    #[inline]
    pub fn nocc(&self, t: usize) -> usize {
        if self.any_mapped {
            self.trial_nocc[t] as usize
        } else {
            0
        }
    }

    /// Per-row grouping: every row is its own occurrence, in row order.
    /// Only for callers that ask for per-row terms on purpose.
    pub fn per_row(offsets: Vec<usize>) -> Self {
        Self {
            offsets,
            any_mapped: false,
            trial_nocc: Vec::new(),
            row_occ: Vec::new(),
        }
    }

    /// Build the grouping from the scan of a table whose trial ids are sorted.
    /// `event_ids = None` means per-row. `day_of_year = None` groups on `(trial, event)` only.
    /// The columns must be the ones the scan was made from.
    pub fn build(
        scan: TableScan,
        event_ids: Option<&[u64]>,
        day_of_year: Option<&[u16]>,
        parallel: bool,
    ) -> Self {
        let TableScan {
            offsets, needs_map, ..
        } = scan;
        let Some(eids) = event_ids else {
            return Self::per_row(offsets);
        };
        if !needs_map {
            return Self::per_row(offsets);
        }
        let num_trials = offsets.len() - 1;
        let n = eids.len();
        let mut trial_nocc = vec![0u32; num_trials];
        let mut row_occ = vec![0u32; n];
        let any_mapped = if parallel && n >= PARALLEL_BUILD_MIN_ROWS {
            let chunk = (num_trials / (rayon::current_num_threads() * 4).max(1)).max(1024);
            let mut parts: Vec<&mut [u32]> = Vec::with_capacity(num_trials / chunk + 1);
            let mut rest: &mut [u32] = &mut row_occ[..];
            let mut t0 = 0usize;
            while t0 < num_trials {
                let t1 = (t0 + chunk).min(num_trials);
                let (head, tail) =
                    std::mem::take(&mut rest).split_at_mut(offsets[t1] - offsets[t0]);
                parts.push(head);
                rest = tail;
                t0 = t1;
            }
            trial_nocc
                .par_chunks_mut(chunk)
                .zip(parts.into_par_iter())
                .enumerate()
                .map(|(c, (nocc, rows))| {
                    map_trials(&offsets, eids, day_of_year, c * chunk, nocc, rows)
                })
                .reduce(|| false, |a, b| a || b)
        } else {
            map_trials(&offsets, eids, day_of_year, 0, &mut trial_nocc, &mut row_occ)
        };
        if any_mapped {
            Self {
                offsets,
                any_mapped,
                trial_nocc,
                row_occ,
            }
        } else {
            Self::per_row(offsets)
        }
    }

    /// Check the trial ids and build the grouping. `Ok(None)` means the trial ids are not
    /// sorted: the caller must sort the table once (see `SortedTable`) and try again.
    pub fn for_sorted_table(
        trial_ids: &[u32],
        event_ids: Option<&[u64]>,
        day_of_year: Option<&[u16]>,
        num_trials: usize,
        parallel: bool,
    ) -> Result<Option<Self>, String> {
        let scan = scan_table(trial_ids, event_ids, day_of_year, num_trials)?;
        if !scan.sorted {
            return Ok(None);
        }
        Ok(Some(Self::build(scan, event_ids, day_of_year, parallel)))
    }
}

fn check_columns(
    n_rows: usize,
    event_ids: Option<&[u64]>,
    day_of_year: Option<&[u16]>,
) -> Result<(), String> {
    if let Some(e) = event_ids {
        if e.len() != n_rows {
            return Err(format!(
                "event_ids length ({}) does not match the number of rows ({n_rows})",
                e.len()
            ));
        }
    }
    if let Some(d) = day_of_year {
        if d.len() != n_rows {
            return Err(format!(
                "day_of_year length ({}) does not match the number of rows ({n_rows})",
                d.len()
            ));
        }
        if event_ids.is_none() {
            return Err(
                "day_of_year was given without event_ids; occurrences need both".to_string(),
            );
        }
    }
    Ok(())
}

/// Occurrence rank of each row of one trial (rows `s..e`), written to `rows`.
/// Returns the number of occurrences, or 0 when the trial is plain (`rows` is then unused).
#[inline]
fn rank_trial_rows(
    event_ids: &[u64],
    days: Option<&[u16]>,
    s: usize,
    e: usize,
    rows: &mut [u32],
    table: &mut TrialKeyTable,
) -> u32 {
    let len = e - s;
    if len <= 1 {
        return 0;
    }
    let ev = &event_ids[s..e];
    let rows = &mut rows[..len];
    // One pass writes the run number of each row and notes what the trial looks like.
    // `split`: two neighbouring rows share the key. `out_of_order`: a row sorts before the
    // row above it, so equal keys may be apart and day order is not row order.
    let mut split = false;
    let mut out_of_order = false;
    let mut occ = 0u32;
    rows[0] = 0;
    match days {
        Some(d) => {
            let d = &d[s..e];
            // Days that strictly grow: one row per occurrence, in order. Event ids not read.
            let mut suspect = false;
            for k in 1..len {
                suspect |= d[k] <= d[k - 1];
            }
            if !suspect {
                return 0;
            }
            for k in 1..len {
                let day_eq = d[k] == d[k - 1];
                let same = day_eq & (ev[k] == ev[k - 1]);
                split |= same;
                out_of_order |= (d[k] < d[k - 1]) | (day_eq & (ev[k] < ev[k - 1]));
                occ += (!same) as u32;
                rows[k] = occ;
            }
        }
        None => {
            for k in 1..len {
                let same = ev[k] == ev[k - 1];
                split |= same;
                out_of_order |= ev[k] < ev[k - 1];
                occ += (!same) as u32;
                rows[k] = occ;
            }
        }
    }
    if out_of_order {
        table.group_trial(event_ids, days, s, e, rows)
    } else if split {
        // Sorted, with at least one occurrence on two or more rows: runs of equal keys.
        occ + 1
    } else {
        0
    }
}

/// Work out the occurrence ranks for trials `t_base..t_base + trial_nocc.len()`.
/// `row_occ` covers exactly the rows of those trials. Returns true when a trial is mapped.
fn map_trials(
    offsets: &[usize],
    event_ids: &[u64],
    days: Option<&[u16]>,
    t_base: usize,
    trial_nocc: &mut [u32],
    row_occ: &mut [u32],
) -> bool {
    let row_base = offsets[t_base];
    let mut table = TrialKeyTable::default();
    let mut any = false;
    for (lt, nocc_slot) in trial_nocc.iter_mut().enumerate() {
        let s = offsets[t_base + lt];
        let e = offsets[t_base + lt + 1];
        let rows = &mut row_occ[(s - row_base)..(e - row_base)];
        let nocc = rank_trial_rows(event_ids, days, s, e, rows, &mut table);
        if nocc > 0 {
            *nocc_slot = nocc;
            any = true;
        }
    }
    any
}

/// Per-worker buffers for `TrialGroups::trial`.
#[derive(Default)]
pub struct GroupScratch {
    rows: Vec<u32>,
    table: TrialKeyTable,
}

/// Occurrences of one trial given as the row range `s..e` of a table: `(count, rank of each
/// row)`. A count of 0 means the trial is plain and the slice is empty.
#[inline]
pub fn trial_occurrences<'s>(
    event_ids: &[u64],
    day_of_year: Option<&[u16]>,
    s: usize,
    e: usize,
    scratch: &'s mut GroupScratch,
) -> (usize, &'s [u32]) {
    let len = e - s;
    if scratch.rows.len() < len {
        scratch.rows.resize(len, 0);
    }
    let nocc = rank_trial_rows(event_ids, day_of_year, s, e, &mut scratch.rows, &mut scratch.table);
    if nocc == 0 {
        (0, &[])
    } else {
        (nocc as usize, &scratch.rows[..len])
    }
}

/// Where a term gets the occurrences of a trial from.
///
/// Two sources give the same answer:
/// - `OccGrouping`: worked out once for the table and stored. Use it when many nodes, layers
///   or deals read the same table.
/// - `LazyGroups`: worked out trial by trial while the term runs, nothing stored. Use it when
///   the table is read once (the single-term entry points, OEP/AEP, the retro batch).
pub trait TrialGroups: Sync {
    /// Row range of each trial: rows `offsets[t]..offsets[t + 1]` belong to trial `t + 1`.
    fn offsets(&self) -> &[usize];

    #[inline]
    fn num_trials(&self) -> usize {
        self.offsets().len() - 1
    }

    /// Occurrences of trial index `t`: `(count, rank of each row)`. A count of 0 means the
    /// trial is plain (one row per occurrence, already in order) and the slice is empty.
    fn trial<'s>(&'s self, t: usize, scratch: &'s mut GroupScratch) -> (usize, &'s [u32]);
}

impl TrialGroups for OccGrouping {
    #[inline]
    fn offsets(&self) -> &[usize] {
        &self.offsets
    }

    #[inline]
    fn trial<'s>(&'s self, t: usize, _scratch: &'s mut GroupScratch) -> (usize, &'s [u32]) {
        let nocc = self.nocc(t);
        if nocc == 0 {
            (0, &[])
        } else {
            (nocc, &self.row_occ[self.offsets[t]..self.offsets[t + 1]])
        }
    }
}

/// Occurrences worked out trial by trial from the key columns. The table must be sorted by
/// trial (`offsets` from `scan_table`). `event_ids = None` means per-row.
pub struct LazyGroups<'a> {
    pub offsets: &'a [usize],
    pub event_ids: Option<&'a [u64]>,
    pub day_of_year: Option<&'a [u16]>,
}

impl TrialGroups for LazyGroups<'_> {
    #[inline]
    fn offsets(&self) -> &[usize] {
        self.offsets
    }

    #[inline]
    fn trial<'s>(&'s self, t: usize, scratch: &'s mut GroupScratch) -> (usize, &'s [u32]) {
        let Some(ev) = self.event_ids else {
            return (0, &[]);
        };
        trial_occurrences(ev, self.day_of_year, self.offsets[t], self.offsets[t + 1], scratch)
    }
}

/// A loss table with its rows in trial order. Borrows the caller's columns when they are
/// already sorted, and holds sorted copies when they are not.
pub struct SortedTable<'a> {
    perm: Option<Vec<u32>>,
    pub trial_ids: Cow<'a, [u32]>,
    pub event_ids: Option<Cow<'a, [u64]>>,
    pub day_of_year: Option<Cow<'a, [u16]>>,
    pub offsets: Vec<usize>,
}

impl<'a> SortedTable<'a> {
    /// Check the columns and sort by trial once if needed (stable, so the row order inside a
    /// trial is kept).
    pub fn new(
        trial_ids: &'a [u32],
        event_ids: Option<&'a [u64]>,
        day_of_year: Option<&'a [u16]>,
        num_trials: usize,
    ) -> Result<Self, String> {
        check_columns(trial_ids.len(), event_ids, day_of_year)?;
        // Offsets and the trial checks only; occurrences are found while the term runs.
        let scan = scan_table(trial_ids, None, None, num_trials)?;
        if scan.sorted {
            return Ok(Self {
                perm: None,
                trial_ids: Cow::Borrowed(trial_ids),
                event_ids: event_ids.map(Cow::Borrowed),
                day_of_year: day_of_year.map(Cow::Borrowed),
                offsets: scan.offsets,
            });
        }
        let perm = stable_trial_perm(trial_ids, &scan.offsets);
        Ok(Self {
            trial_ids: Cow::Owned(gather(trial_ids, &perm)),
            event_ids: event_ids.map(|e| Cow::Owned(gather(e, &perm))),
            day_of_year: day_of_year.map(|d| Cow::Owned(gather(d, &perm))),
            // Sorting by trial does not change how many rows each trial has.
            offsets: scan.offsets,
            perm: Some(perm),
        })
    }

    /// The occurrences of this table, worked out trial by trial as they are read.
    #[inline]
    pub fn groups(&self) -> LazyGroups<'_> {
        LazyGroups {
            offsets: &self.offsets,
            event_ids: self.event_ids.as_deref(),
            day_of_year: self.day_of_year.as_deref(),
        }
    }

    #[inline]
    pub fn was_sorted(&self) -> bool {
        self.perm.is_none()
    }

    /// A per-row column in the sorted row order.
    pub fn sorted_rows<T: Copy>(&self, col: &'a [T]) -> Cow<'a, [T]> {
        match &self.perm {
            None => Cow::Borrowed(col),
            Some(p) => Cow::Owned(gather(col, p)),
        }
    }

    /// Per-row results back in the caller's row order.
    pub fn unsort_rows(&self, vals: Vec<f64>) -> Vec<f64> {
        match &self.perm {
            None => vals,
            Some(p) => scatter_rows(&vals, p),
        }
    }
}

/// Reusable buffers for one worker. No allocation per trial once they have grown.
#[derive(Default)]
pub struct OccScratch {
    pub totals: Vec<f64>,
    pub pos: Vec<f64>,
    pub ceded: Vec<f64>,
    pub in_buf: Vec<f64>,
    pub out_buf: Vec<f64>,
}

impl OccScratch {
    /// Sum the rows of one mapped trial into occurrence totals (`self.totals[..nocc]`).
    #[inline]
    pub fn sum_totals(&mut self, losses: &[f64], row_occ: &[u32], nocc: usize) {
        self.totals.clear();
        self.totals.resize(nocc, 0.0);
        for (&l, &o) in losses.iter().zip(row_occ.iter()) {
            self.totals[o as usize] += l;
        }
    }
}

/// Share an occurrence's result back to its rows, in proportion to each row's positive loss.
/// When the occurrence has no positive loss the result is split evenly across its rows.
#[inline]
pub fn attribute_to_rows(
    losses: &[f64],
    row_occ: &[u32],
    occ_vals: &[f64],
    pos: &mut Vec<f64>,
    out: &mut [f64],
) {
    let nocc = occ_vals.len();
    pos.clear();
    pos.resize(nocc, 0.0);
    for (&l, &o) in losses.iter().zip(row_occ.iter()) {
        pos[o as usize] += l.max(0.0);
    }
    for i in 0..losses.len() {
        let o = row_occ[i] as usize;
        let c = occ_vals[o];
        out[i] = if c == 0.0 {
            0.0
        } else if pos[o] > 1e-12 {
            c * (losses[i].max(0.0) / pos[o])
        } else {
            let cnt = row_occ.iter().filter(|&&x| x as usize == o).count();
            c / (cnt as f64)
        };
    }
}

/// Same as `attribute_to_rows` for a trial with no negative row, where the positive sum of an
/// occurrence equals its total (`totals`), so no second pass is needed.
#[inline]
fn attribute_with_totals(
    losses: &[f64],
    row_occ: &[u32],
    occ_vals: &[f64],
    totals: &[f64],
    out: &mut [f64],
) {
    for i in 0..losses.len() {
        let o = row_occ[i] as usize;
        let c = occ_vals[o];
        out[i] = if c == 0.0 {
            0.0
        } else if totals[o] > 1e-12 {
            c * (losses[i] / totals[o])
        } else {
            let cnt = row_occ.iter().filter(|&&x| x as usize == o).count();
            c / (cnt as f64)
        };
    }
}

/// Result of one treaty term over all trials.
pub struct TermOutput {
    /// Per-row ceded loss, when asked for.
    pub ev: Option<Vec<f64>>,
    pub ann: Vec<f64>,
    pub mx: Vec<f64>,
    pub rip: Vec<f64>,
}

/// A fused stage chain: it fills the buffer with the staged values of one trial's rows.
/// Arguments: first row of the trial, the trial's root rows, the number of occurrences in the
/// trial (0 for a plain trial), the occurrence rank of each row (empty for a plain trial), the
/// buffer to fill, and a scratch buffer. A stage that decides on size reads the occurrence
/// total, so it gets the occurrences of the trial, not single rows.
///
/// Stage type for callers that have no fused stage.
pub type NoStage = fn(usize, &[f64], usize, &[u32], &mut Vec<f64>, &mut Vec<f64>);

/// Run one term over trials `t_start..t_end`.
/// `ev` covers exactly the rows of those trials when `want_ev`, and is empty otherwise.
#[allow(clippy::too_many_arguments)]
fn term_chunk<G, S, P>(
    g: &G,
    root: &[f64],
    t_start: usize,
    ev: &mut [f64],
    want_ev: bool,
    ann: &mut [f64],
    mx: &mut [f64],
    rip: &mut [f64],
    stage: Option<&S>,
    period: &P,
) where
    G: TrialGroups + ?Sized,
    S: Fn(usize, &[f64], usize, &[u32], &mut Vec<f64>, &mut Vec<f64>),
    P: Fn(&[f64], &mut [f64]) -> (f64, f64, f64),
{
    let offsets = g.offsets();
    let row_base = offsets[t_start];
    let mut sc = OccScratch::default();
    let mut gs = GroupScratch::default();
    for lt in 0..ann.len() {
        let t = t_start + lt;
        let s = offsets[t];
        let e = offsets[t + 1];
        if s >= e {
            continue;
        }
        let len = e - s;
        let (nocc, ro) = g.trial(t, &mut gs);
        let in_slice: &[f64] = match stage {
            None => &root[s..e],
            Some(st) => {
                st(s, &root[s..e], nocc, ro, &mut sc.in_buf, &mut sc.pos);
                &sc.in_buf
            }
        };
        let (a, m, r) = if nocc == 0 {
            // Plain trial: one row per occurrence, already in order.
            if want_ev {
                period(in_slice, &mut ev[(s - row_base)..(e - row_base)])
            } else {
                sc.out_buf.resize(len, 0.0);
                period(in_slice, &mut sc.out_buf[..len])
            }
        } else {
            sc.totals.clear();
            sc.totals.resize(nocc, 0.0);
            let mut any_negative = false;
            for (&l, &o) in in_slice.iter().zip(ro.iter()) {
                sc.totals[o as usize] += l;
                any_negative |= l < 0.0;
            }
            sc.ceded.resize(nocc, 0.0);
            let res = period(&sc.totals, &mut sc.ceded[..nocc]);
            if want_ev {
                let dst = &mut ev[(s - row_base)..(e - row_base)];
                if res.0 == 0.0 && res.1 == 0.0 && sc.ceded[..nocc].iter().all(|&c| c == 0.0) {
                    // Nothing ceded in this trial.
                    dst.fill(0.0);
                } else if any_negative {
                    attribute_to_rows(in_slice, ro, &sc.ceded[..nocc], &mut sc.pos, dst);
                } else {
                    // No negative row: the positive sum of an occurrence is its total.
                    attribute_with_totals(in_slice, ro, &sc.ceded[..nocc], &sc.totals, dst);
                }
            }
            res
        };
        ann[lt] = a;
        mx[lt] = m;
        rip[lt] = r;
    }
}

/// Run one treaty term over every trial of a table.
///
/// - `stage`: optional transform applied to the rows of each trial before the term (fused
///   filters and uplifts). It is given the trial's occurrences, see `NoStage`.
/// - `period`: the term for one trial; it gets one loss per occurrence, in order, and returns
///   `(annual ceded, largest occurrence ceded, reinstatement premium)`.
/// - `parallel`: split the trials across Rayon workers. A trial is never cut.
pub fn eval_term_trials<G, S, P>(
    g: &G,
    root: &[f64],
    want_ev: bool,
    parallel: bool,
    stage: Option<&S>,
    period: &P,
) -> TermOutput
where
    G: TrialGroups + ?Sized,
    S: Fn(usize, &[f64], usize, &[u32], &mut Vec<f64>, &mut Vec<f64>) + Sync,
    P: Fn(&[f64], &mut [f64]) -> (f64, f64, f64) + Sync,
{
    let num_trials = g.num_trials();
    let offsets = g.offsets();
    let mut ev = if want_ev {
        vec![0.0_f64; root.len()]
    } else {
        Vec::new()
    };
    let mut ann = vec![0.0_f64; num_trials];
    let mut mx = vec![0.0_f64; num_trials];
    let mut rip = vec![0.0_f64; num_trials];

    if !parallel || num_trials == 0 {
        term_chunk(g, root, 0, &mut ev, want_ev, &mut ann, &mut mx, &mut rip, stage, period);
    } else {
        let chunk = (num_trials / (rayon::current_num_threads() * 4).max(1)).max(256);
        let mut ev_parts: Vec<&mut [f64]> = Vec::with_capacity(num_trials / chunk + 1);
        let mut rest: &mut [f64] = &mut ev[..];
        let mut t0 = 0usize;
        while t0 < num_trials {
            let t1 = (t0 + chunk).min(num_trials);
            let len = if want_ev {
                offsets[t1] - offsets[t0]
            } else {
                0
            };
            let (head, tail) = std::mem::take(&mut rest).split_at_mut(len);
            ev_parts.push(head);
            rest = tail;
            t0 = t1;
        }
        ann.par_chunks_mut(chunk)
            .zip(mx.par_chunks_mut(chunk))
            .zip(rip.par_chunks_mut(chunk))
            .zip(ev_parts.into_par_iter())
            .enumerate()
            .for_each(|(c, (((a, m), r), e))| {
                term_chunk(g, root, c * chunk, e, want_ev, a, m, r, stage, period);
            });
    }

    TermOutput {
        ev: if want_ev { Some(ev) } else { None },
        ann,
        mx,
        rip,
    }
}

/// Run a per-row filter that decides per occurrence, over every trial of a table.
/// `plain` handles a plain trial; `mapped` gets the occurrence totals and fills one keep flag
/// per occurrence. Rows of a kept occurrence keep their loss, the others become zero.
pub fn eval_filter_trials<G, A, B>(
    g: &G,
    losses: &[f64],
    parallel: bool,
    plain: &A,
    mapped: &B,
) -> Vec<f64>
where
    G: TrialGroups + ?Sized,
    A: Fn(&[f64], &mut [f64]) + Sync,
    B: Fn(&[f64], &mut Vec<bool>) + Sync,
{
    let num_trials = g.num_trials();
    let offsets = g.offsets();
    let mut out = vec![0.0_f64; losses.len()];
    let run = |t_start: usize, t_end: usize, out: &mut [f64]| {
        let row_base = offsets[t_start];
        let mut sc = OccScratch::default();
        let mut gs = GroupScratch::default();
        let mut keep: Vec<bool> = Vec::new();
        for t in t_start..t_end {
            let s = offsets[t];
            let e = offsets[t + 1];
            if s >= e {
                continue;
            }
            let dst = &mut out[(s - row_base)..(e - row_base)];
            let (nocc, ro) = g.trial(t, &mut gs);
            if nocc == 0 {
                plain(&losses[s..e], dst);
            } else {
                sc.sum_totals(&losses[s..e], ro, nocc);
                keep.clear();
                mapped(&sc.totals, &mut keep);
                for (j, &o) in ro.iter().enumerate() {
                    dst[j] = if keep[o as usize] { losses[s + j] } else { 0.0 };
                }
            }
        }
    };
    if !parallel || num_trials == 0 {
        run(0, num_trials, &mut out);
    } else {
        let chunk = (num_trials / (rayon::current_num_threads() * 4).max(1)).max(256);
        let mut parts: Vec<(usize, usize, &mut [f64])> = Vec::with_capacity(num_trials / chunk + 1);
        let mut rest: &mut [f64] = &mut out[..];
        let mut t0 = 0usize;
        while t0 < num_trials {
            let t1 = (t0 + chunk).min(num_trials);
            let (head, tail) = std::mem::take(&mut rest).split_at_mut(offsets[t1] - offsets[t0]);
            parts.push((t0, t1, head));
            rest = tail;
            t0 = t1;
        }
        parts.into_par_iter().for_each(|(a, b, dst)| run(a, b, dst));
    }
    out
}

/// Run a per-row transform that needs the occurrences of each trial, over every trial.
///
/// `f` gets the row range `s..e` of one trial, the number of occurrences in it (0 for a plain
/// trial), the occurrence rank of each row (empty for a plain trial), the output rows of the
/// trial and a scratch buffer. `parallel` splits the trials across Rayon workers; a trial is
/// never cut. Rows of an empty table stay untouched.
pub fn eval_rows_trials<G, F>(g: &G, n_rows: usize, parallel: bool, f: &F) -> Vec<f64>
where
    G: TrialGroups + ?Sized,
    F: Fn(usize, usize, usize, &[u32], &mut [f64], &mut OccScratch) + Sync,
{
    let num_trials = g.num_trials();
    let offsets = g.offsets();
    let mut out = vec![0.0_f64; n_rows];
    let run = |t_start: usize, t_end: usize, out: &mut [f64]| {
        let row_base = offsets[t_start];
        let mut sc = OccScratch::default();
        let mut gs = GroupScratch::default();
        for t in t_start..t_end {
            let s = offsets[t];
            let e = offsets[t + 1];
            if s >= e {
                continue;
            }
            let (nocc, ro) = g.trial(t, &mut gs);
            f(s, e, nocc, ro, &mut out[(s - row_base)..(e - row_base)], &mut sc);
        }
    };
    if !parallel || num_trials == 0 {
        run(0, num_trials, &mut out);
    } else {
        let chunk = (num_trials / (rayon::current_num_threads() * 4).max(1)).max(256);
        let mut parts: Vec<(usize, usize, &mut [f64])> = Vec::with_capacity(num_trials / chunk + 1);
        let mut rest: &mut [f64] = &mut out[..];
        let mut t0 = 0usize;
        while t0 < num_trials {
            let t1 = (t0 + chunk).min(num_trials);
            let (head, tail) = std::mem::take(&mut rest).split_at_mut(offsets[t1] - offsets[t0]);
            parts.push((t0, t1, head));
            rest = tail;
            t0 = t1;
        }
        parts.into_par_iter().for_each(|(a, b, dst)| run(a, b, dst));
    }
    out
}

/// Loss-size test on the occurrence total: rows of an occurrence whose total is outside
/// `min_loss..=max_loss` become zero, the others keep their value. `vals` holds the rows of one
/// mapped trial and `row_occ` the occurrence rank of each row.
#[inline]
pub fn loss_size_rows(
    vals: &mut [f64],
    row_occ: &[u32],
    nocc: usize,
    min_loss: f64,
    max_loss: Option<f64>,
    totals: &mut Vec<f64>,
) {
    totals.clear();
    totals.resize(nocc, 0.0);
    for (&v, &o) in vals.iter().zip(row_occ.iter()) {
        totals[o as usize] += v;
    }
    for (v, &o) in vals.iter_mut().zip(row_occ.iter()) {
        let t = totals[o as usize];
        let ok = match max_loss {
            Some(mx) => (min_loss..=mx).contains(&t),
            None => t >= min_loss,
        };
        if !ok {
            *v = 0.0;
        }
    }
}

/// Uplift of one row that is its own occurrence: scale, add the load, floor at zero.
/// A row with no positive loss stays zero.
#[inline]
pub fn uplift_row(v: f64, factor: f64, additive_load: f64) -> f64 {
    if v > 0.0 {
        (v * factor + additive_load).max(0.0)
    } else {
        0.0
    }
}

/// Uplift with an additive load on the rows of one mapped trial, in place.
///
/// Each positive row is scaled by `factor`. The load is added once per occurrence, not once per
/// row, and shared across the occurrence's positive rows in proportion to their scaled loss
/// (evenly when the scaled losses are all zero). The occurrence is floored at zero. Rows with no
/// positive loss become zero and take no share. An occurrence with one row gets exactly
/// `uplift_row`.
#[inline]
pub fn uplift_additive_rows(
    vals: &mut [f64],
    row_occ: &[u32],
    nocc: usize,
    factor: f64,
    additive_load: f64,
    scratch: &mut Vec<f64>,
) {
    // scratch[o] is the scaled positive total of occurrence o, scratch[nocc + o] its number of
    // positive rows.
    scratch.clear();
    scratch.resize(2 * nocc, 0.0);
    for (&v, &o) in vals.iter().zip(row_occ.iter()) {
        if v > 0.0 {
            scratch[o as usize] += v * factor;
            scratch[nocc + o as usize] += 1.0;
        }
    }
    for (v, &o) in vals.iter_mut().zip(row_occ.iter()) {
        if *v > 0.0 {
            let scaled = *v * factor;
            let total = scratch[o as usize];
            let share = if total > 0.0 {
                scaled / total
            } else {
                1.0 / scratch[nocc + o as usize]
            };
            *v = (scaled + additive_load * share).max(0.0);
        } else {
            *v = 0.0;
        }
    }
}

/// Largest occurrence total in each trial.
pub fn max_occurrence_by_trial(g: &OccGrouping, values: &[f64]) -> Vec<f64> {
    let num_trials = g.num_trials();
    let mut mx = vec![0.0_f64; num_trials];
    let mut sc = OccScratch::default();
    for (t, slot) in mx.iter_mut().enumerate() {
        let s = g.offsets[t];
        let e = g.offsets[t + 1];
        if s >= e {
            continue;
        }
        let nocc = g.nocc(t);
        let mut m = 0.0_f64;
        if nocc == 0 {
            for &v in &values[s..e] {
                if v > m {
                    m = v;
                }
            }
        } else {
            sc.sum_totals(&values[s..e], &g.row_occ[s..e], nocc);
            for &v in &sc.totals {
                if v > m {
                    m = v;
                }
            }
        }
        *slot = m;
    }
    mx
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build(
        trials: &[u32],
        events: &[u64],
        days: Option<&[u16]>,
        num_trials: usize,
    ) -> OccGrouping {
        OccGrouping::for_sorted_table(trials, Some(events), days, num_trials, false)
            .unwrap()
            .unwrap()
    }

    #[test]
    fn plain_table_has_no_mapping() {
        let g = build(&[1, 1, 2, 3, 3], &[5, 6, 7, 1, 2], Some(&[10, 10, 3, 4, 9]), 4);
        assert!(!g.any_mapped);
        assert!(g.row_occ.is_empty());
        assert_eq!(g.offsets, vec![0, 2, 3, 5, 5]);
    }

    #[test]
    fn rows_of_one_occurrence_share_trial_event_and_day() {
        // Trial 1: event 7 on day 10 (two rows), event 7 again on day 200 (one row).
        // Same event id on two days is two occurrences.
        let g = build(&[1, 1, 1, 2], &[7, 7, 7, 7], Some(&[10, 10, 200, 10]), 2);
        assert!(g.any_mapped);
        assert_eq!(g.trial_nocc, vec![2, 0]);
        assert_eq!(&g.row_occ[0..3], &[0, 0, 1]);
        // Without the day column the three rows are one occurrence.
        let g2 = build(&[1, 1, 1, 2], &[7, 7, 7, 7], None, 2);
        assert_eq!(g2.trial_nocc, vec![1, 0]);
    }

    #[test]
    fn occurrences_are_ordered_by_day_then_first_row() {
        // Rows out of day order and interleaved: (ev 9, day 50), (ev 4, day 20), (ev 9, day 50),
        // (ev 8, day 20). Order: ev 4 (day 20, row 1), ev 8 (day 20, row 3), ev 9 (day 50).
        let g = build(&[1, 1, 1, 1], &[9, 4, 9, 8], Some(&[50, 20, 50, 20]), 1);
        assert_eq!(g.trial_nocc, vec![3]);
        assert_eq!(g.row_occ, vec![2, 0, 2, 1]);
        // One row per occurrence but out of day order is still mapped.
        let g2 = build(&[1, 1], &[1, 2], Some(&[90, 30]), 1);
        assert_eq!(g2.trial_nocc, vec![2]);
        assert_eq!(g2.row_occ, vec![1, 0]);
        // Same day, event ids falling, no repeat: row order is already the right order.
        let g3 = build(&[1, 1], &[9, 3], Some(&[30, 30]), 1);
        assert!(!g3.any_mapped);
    }

    #[test]
    fn unsorted_trials_and_bad_ids_are_caught() {
        let r = OccGrouping::for_sorted_table(&[2, 1], Some(&[1, 2]), None, 2, false).unwrap();
        assert!(r.is_none());
        let bad = OccGrouping::for_sorted_table(&[1, 3], Some(&[1, 2]), None, 2, false);
        assert!(bad.is_err());
        let zero = OccGrouping::for_sorted_table(&[0, 1], Some(&[1, 2]), None, 2, false);
        assert!(zero.is_err());
        let short = OccGrouping::for_sorted_table(&[1, 1], Some(&[1]), None, 2, false);
        assert!(short.is_err());
    }

    #[test]
    fn sorted_table_sorts_once_and_restores_row_order() {
        let trials = [2u32, 1, 2, 1];
        let events = [5u64, 6, 5, 7];
        let days = [10u16, 20, 10, 5];
        let tab = SortedTable::new(&trials, Some(&events), Some(&days), 2).unwrap();
        assert!(!tab.was_sorted());
        assert_eq!(&*tab.trial_ids, &[1, 1, 2, 2]);
        let losses = [1.0, 2.0, 3.0, 4.0];
        let sorted = tab.sorted_rows(&losses);
        assert_eq!(&*sorted, &[2.0, 4.0, 1.0, 3.0]);
        assert_eq!(tab.unsort_rows(sorted.to_vec()), losses.to_vec());
        // Trial 1: day 20 row then day 5 row -> mapped, day 5 first. Trial 2: one occurrence.
        let groups = tab.groups();
        let mut gs = GroupScratch::default();
        let (n1, r1) = groups.trial(0, &mut gs);
        assert_eq!((n1, r1.to_vec()), (2, vec![1, 0]));
        let (n2, r2) = groups.trial(1, &mut gs);
        assert_eq!((n2, r2.to_vec()), (1, vec![0, 0]));
    }

    /// Brute-force rank of each row: occurrences ordered by (day, first row).
    fn brute_ranks(events: &[u64], days: Option<&[u16]>) -> (usize, Vec<u32>) {
        let day = |i: usize| days.map(|d| d[i]).unwrap_or(0);
        let mut keys: Vec<(u16, usize, u64)> = Vec::new();
        for i in 0..events.len() {
            if !keys.iter().any(|k| k.2 == events[i] && k.0 == day(i)) {
                keys.push((day(i), i, events[i]));
            }
        }
        keys.sort();
        let ranks = (0..events.len())
            .map(|i| keys.iter().position(|k| k.2 == events[i] && k.0 == day(i)).unwrap() as u32)
            .collect();
        (keys.len(), ranks)
    }

    #[test]
    fn long_trials_and_tables_without_days_match_brute_force() {
        let mut x = 777u64;
        let mut next = || {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            x
        };
        // Trial 1: 70 rows on 2 days (long same-day runs). Trial 2: 90 rows, rows in any order.
        // Trial 3: 40 rows, sorted, with repeats. Trial 4: empty. Trial 5: one row.
        let mut trials = Vec::new();
        let mut events = Vec::new();
        let mut days: Vec<u16> = Vec::new();
        for _ in 0..70 {
            trials.push(1u32);
            events.push(next() % 9);
            days.push((next() % 2) as u16 + 1);
        }
        for _ in 0..90 {
            trials.push(2);
            events.push(next() % 20);
            days.push((next() % 30) as u16 * 40 + 1);
        }
        let mut rows: Vec<(u16, u64)> = (0..40).map(|_| ((next() % 6) as u16 + 1, next() % 4)).collect();
        rows.sort();
        for (d, e) in rows {
            trials.push(3);
            events.push(e);
            days.push(d);
        }
        trials.push(5);
        events.push(1);
        days.push(9);
        for with_days in [true, false] {
            let d = if with_days { Some(&days[..]) } else { None };
            let g = OccGrouping::for_sorted_table(&trials, Some(&events), d, 5, false)
                .unwrap()
                .unwrap();
            for t in 0..5 {
                let (s, e) = (g.offsets[t], g.offsets[t + 1]);
                let (n, want) = brute_ranks(&events[s..e], d.map(|d| &d[s..e]));
                let identity = n == e - s && want.iter().enumerate().all(|(j, &r)| r as usize == j);
                if identity {
                    assert_eq!(g.trial_nocc[t], 0, "trial {t} days {with_days}");
                } else {
                    assert_eq!(g.trial_nocc[t] as usize, n, "trial {t} days {with_days}");
                    assert_eq!(&g.row_occ[s..e], &want[..], "trial {t} days {with_days}");
                }
            }
        }
    }

    #[test]
    fn parallel_build_matches_sequential_on_a_large_table() {
        let num_trials = 80_000usize;
        let mut trials = Vec::new();
        let mut events = Vec::new();
        let mut days = Vec::new();
        let mut x = 12345u64;
        let mut next = || {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            x
        };
        for t in 1..=num_trials {
            let k = (next() % 9) as usize;
            // Three kinds of trial: rows in any order, rows sorted by (day, event) with
            // repeats, and rows spread over many days (mostly one row per occurrence).
            let kind = t % 3;
            let mut rows: Vec<(u16, u64)> = (0..k)
                .map(|_| {
                    if kind == 2 {
                        ((next() % 300) as u16 + 1, next() % 50)
                    } else {
                        ((next() % 4) as u16 + 1, next() % 5)
                    }
                })
                .collect();
            if kind >= 1 {
                rows.sort();
            }
            for (d, e) in rows {
                trials.push(t as u32);
                events.push(e);
                days.push(d);
            }
        }
        let a = OccGrouping::for_sorted_table(&trials, Some(&events), Some(&days), num_trials, false)
            .unwrap()
            .unwrap();
        let b = OccGrouping::for_sorted_table(&trials, Some(&events), Some(&days), num_trials, true)
            .unwrap()
            .unwrap();
        assert!(trials.len() >= PARALLEL_BUILD_MIN_ROWS);
        let lazy = LazyGroups {
            offsets: &a.offsets,
            event_ids: Some(&events),
            day_of_year: Some(&days),
        };
        let mut gs = GroupScratch::default();
        assert_eq!(a.trial_nocc, b.trial_nocc);
        assert_eq!(a.row_occ, b.row_occ);
        // Brute force: rank occurrences by (day, first row) per trial.
        for t in 0..num_trials {
            let (s, e) = (a.offsets[t], a.offsets[t + 1]);
            let mut keys: Vec<(u16, usize, u64)> = Vec::new();
            for i in s..e {
                if !keys.iter().any(|k| k.2 == events[i] && k.0 == days[i]) {
                    keys.push((days[i], i, events[i]));
                }
            }
            keys.sort();
            let want: Vec<u32> = (s..e)
                .map(|i| {
                    keys.iter()
                        .position(|k| k.2 == events[i] && k.0 == days[i])
                        .unwrap() as u32
                })
                .collect();
            let identity = keys.len() == e - s && want.iter().enumerate().all(|(j, &r)| r as usize == j);
            if identity {
                assert_eq!(a.trial_nocc[t], 0);
            } else {
                assert_eq!(a.trial_nocc[t] as usize, keys.len());
                assert_eq!(&a.row_occ[s..e], &want[..]);
            }
            // The trial-by-trial source gives the same answer as the stored grouping.
            let (n_lazy, r_lazy) = lazy.trial(t, &mut gs);
            assert_eq!(n_lazy, a.trial_nocc[t] as usize);
            if n_lazy > 0 {
                assert_eq!(r_lazy, &a.row_occ[s..e]);
            }
        }
        assert!(a.trial_nocc.iter().any(|&n| n == 0) && a.trial_nocc.iter().any(|&n| n > 0));
    }

    #[test]
    fn checks_find_the_first_bad_row_and_pass_every_good_value() {
        let n = PARALLEL_BUILD_MIN_ROWS + 5_000;
        for len in [7usize, n] {
            let good: Vec<f64> = (0..len)
                .map(|i| match i % 5 {
                    0 => 0.0,
                    1 => -0.0,
                    2 => f64::MAX,
                    3 => f64::MIN,
                    _ => f64::MIN_POSITIVE / 2.0,
                })
                .collect();
            assert!(check_finite(&good).is_ok());
            for v in [f64::NAN, -f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
                let mut bad = good.clone();
                bad[len - 2] = v;
                let want = format!("loss at row {} is", len - 2);
                assert!(check_finite(&bad).unwrap_err().contains(&want));
            }
            let ids: Vec<u32> = (0..len as u32).map(|i| i % 3 + 1).collect();
            assert!(check_trial_ids(&ids, 3).is_ok());
            for t in [0u32, 4, 1 << 31, (1 << 31) + 1, u32::MAX] {
                let mut bad = ids.clone();
                bad[len - 2] = t;
                let want = format!("trial_id {t} at row {}", len - 2);
                assert!(check_trial_ids(&bad, 3).unwrap_err().contains(&want));
            }
        }
        assert!(check_trial_ids(&[], 0).is_ok() && check_trial_ids(&[1], 0).is_err());
    }
}
