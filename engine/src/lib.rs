pub mod copula;
pub mod dag;
pub mod elt;
pub mod metrics;
pub mod occurrence;
pub mod terms;

#[cfg(feature = "python")]
mod py_bindings {
    use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
    use pyo3::prelude::*;

    use crate::copula::{
        emit_mapped_years_core, iman_conover_sources_core, map_cross_vendor_groups_core,
        map_cross_vendor_perils_core, oep_aep_and_rps_occurrences_core, sort_yelt_parallel_core,
        GroupCopulaSpec, PerilCopulaSpec, RegionScaling,
    };
    use crate::dag::{eval_dag_core, eval_dags_batch_core, BatchDagInput, DagEvalOutput, DagPlan};
    use crate::elt::{
        aggregate_yelt_rows_parallel_core, elt_input_report_core,
        reconcile_area_yelt_to_all_occurrences_core, simulate_elt_beta_keyed_core,
    };
    use crate::metrics::{
        compute_ep_stats, compute_euler_cotvar, compute_euler_cotvar_multi,
        compute_loss_covariance_f32, compute_portfolio_ep_splits_occurrences,
        compute_portfolio_tvar_weighted_f32, eval_retro_cat_xl_batch_occurrences,
    };
    use crate::occurrence::check_finite;
    use crate::terms::{
        apply_uplifts_and_thin_occurrences, apply_uplifts_and_thin_parallel,
        apply_uplifts_parallel, eval_agg_xl_occurrences,
        eval_cascading_occurrences, eval_event_order_filter_occurrences, eval_occ_xl_occurrences,
        eval_quota_share_occurrences, eval_surplus_share_occurrences, trace_agg_xl_deterministic,
        trace_occ_xl_deterministic, AggXlParams, EventOrderParams, OccXlParams, QuotaShareParams,
        SurplusShareParams, UpliftRule,
    };

    #[allow(clippy::type_complexity)]
    type PyDagEvalOutput<'py> = (
        Vec<(String, Bound<'py, PyArray1<f64>>)>,
        Vec<(String, Bound<'py, PyArray1<f64>>)>,
        Vec<(String, Bound<'py, PyArray1<f64>>)>,
        Vec<(String, Bound<'py, PyArray1<f64>>)>,
    );

    #[allow(clippy::type_complexity)]
    type PyYeltWithGroups<'py> = (
        Bound<'py, PyArray1<u32>>,
        Bound<'py, PyArray1<u64>>,
        Bound<'py, PyArray1<u16>>,
        Bound<'py, PyArray1<i32>>,
        Bound<'py, PyArray1<f64>>,
        Vec<Bound<'py, PyArray1<f64>>>,
    );

    fn dag_output_to_py<'py>(py: Python<'py>, out: DagEvalOutput) -> PyDagEvalOutput<'py> {
        (
            out.annual
                .into_iter()
                .map(|(k, v)| (k, v.into_pyarray_bound(py)))
                .collect(),
            out.rip
                .into_iter()
                .map(|(k, v)| (k, v.into_pyarray_bound(py)))
                .collect(),
            out.events
                .into_iter()
                .map(|(k, v)| (k, v.into_pyarray_bound(py)))
                .collect(),
            out.occurrence
                .into_iter()
                .map(|(k, v)| (k, v.into_pyarray_bound(py)))
                .collect(),
        )
    }

    #[pyfunction]
    fn apply_uplifts_yelt<'py>(
        py: Python<'py>,
        losses: PyReadonlyArray1<'py, f64>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        rules_json: &str,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let rules: Vec<UpliftRule> = serde_json::from_str(rules_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let l_slice = losses.as_slice()?;
        let rp_slice = rp_ids.as_slice()?;
        let out = py.allow_threads(|| apply_uplifts_parallel(l_slice, rp_slice, &rules));
        Ok(out.into_pyarray_bound(py))
    }

    fn validate_event_ids_slice<'a>(
        event_ids: &'a Option<PyReadonlyArray1<'_, u64>>,
        expected_len: usize,
    ) -> PyResult<Option<&'a [u64]>> {
        match event_ids {
            Some(arr) => {
                let s = arr.as_slice()?;
                if s.len() != expected_len {
                    return Err(PyErr::new::<pyo3::exceptions::PyValueError, _>(format!(
                        "event_ids length ({}) does not match losses length ({})",
                        s.len(),
                        expected_len
                    )));
                }
                Ok(Some(s))
            }
            None => Ok(None),
        }
    }

    /// The day column of the occurrence key `(trial_id, event_id, day_of_year)`.
    /// It only makes sense together with `event_ids`.
    fn validate_day_slice<'a>(
        day_of_year: &'a Option<PyReadonlyArray1<'_, u16>>,
        has_event_ids: bool,
        expected_len: usize,
    ) -> PyResult<Option<&'a [u16]>> {
        match day_of_year {
            Some(arr) => {
                let s = arr.as_slice()?;
                if !has_event_ids {
                    return Err(PyErr::new::<pyo3::exceptions::PyValueError, _>(
                        "day_of_year was given without event_ids; occurrences need both",
                    ));
                }
                if s.len() != expected_len {
                    return Err(PyErr::new::<pyo3::exceptions::PyValueError, _>(format!(
                        "day_of_year length ({}) does not match losses length ({})",
                        s.len(),
                        expected_len
                    )));
                }
                Ok(Some(s))
            }
            None => Ok(None),
        }
    }

    fn value_err(msg: String) -> PyErr {
        PyErr::new::<pyo3::exceptions::PyValueError, _>(msg)
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, params_json, event_ids=None, day_of_year=None))]
    fn eval_occ_xl_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        params_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let params: OccXlParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let (ev, ann, mx, rip) = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_occ_xl_occurrences(t_slice, e_slice, d_slice, l_slice, num_trials, &params)
            })
            .map_err(value_err)?;
        Ok((
            ev.into_pyarray_bound(py),
            ann.into_pyarray_bound(py),
            mx.into_pyarray_bound(py),
            rip.into_pyarray_bound(py),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, params_json, event_ids=None, day_of_year=None))]
    fn eval_agg_xl_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        params_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let params: AggXlParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let (ev, ann, mx) = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_agg_xl_occurrences(t_slice, e_slice, d_slice, l_slice, num_trials, &params)
            })
            .map_err(value_err)?;
        Ok((
            ev.into_pyarray_bound(py),
            ann.into_pyarray_bound(py),
            mx.into_pyarray_bound(py),
        ))
    }

    #[pyfunction]
    fn trace_occ_xl(losses: Vec<f64>, params_json: &str) -> PyResult<String> {
        let params: OccXlParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let steps = trace_occ_xl_deterministic(&losses, &params);
        serde_json::to_string(&steps)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))
    }

    #[pyfunction]
    fn trace_agg_xl(losses: Vec<f64>, params_json: &str) -> PyResult<String> {
        let params: AggXlParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let steps = trace_agg_xl_deterministic(&losses, &params);
        serde_json::to_string(&steps)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))
    }

    #[pyfunction]
    fn ep_stats<'py>(
        py: Python<'py>,
        values: PyReadonlyArray1<'py, f64>,
        return_periods: Vec<f64>,
    ) -> PyResult<String> {
        let v_slice = values.as_slice()?;
        let stats = py.allow_threads(|| compute_ep_stats(v_slice, &return_periods));
        serde_json::to_string(&stats)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))
    }

    #[pyfunction]
    #[pyo3(signature = (events, trial_ids, event_ids, rp_ids, num_trials, return_periods, region_peril_keys, region_names=None, day_of_year=None))]
    #[allow(clippy::too_many_arguments)]
    fn portfolio_ep_splits<'py>(
        py: Python<'py>,
        events: PyReadonlyArray1<'py, f64>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        num_trials: usize,
        return_periods: Vec<f64>,
        region_peril_keys: Vec<String>,
        region_names: Option<Vec<String>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<String> {
        let events_slice = events.as_slice()?;
        let trial_slice = trial_ids.as_slice()?;
        let event_slice = event_ids.as_slice()?;
        let rp_slice = rp_ids.as_slice()?;
        let day_slice = match &day_of_year {
            Some(arr) => Some(arr.as_slice()?),
            None => None,
        };
        let splits = py
            .allow_threads(|| {
                compute_portfolio_ep_splits_occurrences(
                    events_slice,
                    trial_slice,
                    event_slice,
                    day_slice,
                    rp_slice,
                    num_trials,
                    &return_periods,
                    &region_peril_keys,
                    region_names.as_deref(),
                )
            })
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e))?;
        serde_json::to_string(&splits)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))
    }

    #[pyfunction]
    fn euler_cotvar<'py>(
        py: Python<'py>,
        layer_matrix: PyReadonlyArray2<'py, f64>,
        return_period: f64,
    ) -> PyResult<(f64, f64, Bound<'py, PyArray1<f64>>)> {
        let shape = layer_matrix.shape();
        let num_layers = shape[0];
        let num_trials = shape[1];
        let slice = layer_matrix.as_slice()?;
        let (var, tvar, co) = py
            .allow_threads(|| compute_euler_cotvar(slice, num_layers, num_trials, return_period));
        Ok((var, tvar, co.into_pyarray_bound(py)))
    }

    #[pyfunction]
    fn euler_cotvar_multi<'py>(
        py: Python<'py>,
        layer_matrix: PyReadonlyArray2<'py, f64>,
        return_periods: Vec<f64>,
    ) -> PyResult<Vec<(f64, f64, Bound<'py, PyArray1<f64>>)>> {
        let shape = layer_matrix.shape();
        let num_layers = shape[0];
        let num_trials = shape[1];
        let slice = layer_matrix.as_slice()?;
        let results = py.allow_threads(|| {
            compute_euler_cotvar_multi(slice, num_layers, num_trials, &return_periods)
        });
        Ok(results
            .into_iter()
            .map(|(var, tvar, co)| (var, tvar, co.into_pyarray_bound(py)))
            .collect())
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, params_json, event_ids=None, day_of_year=None))]
    fn eval_quota_share_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        params_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let params: QuotaShareParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let (ev, ann, mx) = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_quota_share_occurrences(t_slice, e_slice, d_slice, l_slice, num_trials, &params)
            })
            .map_err(value_err)?;
        Ok((
            ev.into_pyarray_bound(py),
            ann.into_pyarray_bound(py),
            mx.into_pyarray_bound(py),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, params_json, event_ids=None, day_of_year=None))]
    fn eval_surplus_share_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        params_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let params: SurplusShareParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let (ev, ann, mx) = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_surplus_share_occurrences(t_slice, e_slice, d_slice, l_slice, num_trials, &params)
            })
            .map_err(value_err)?;
        Ok((
            ev.into_pyarray_bound(py),
            ann.into_pyarray_bound(py),
            mx.into_pyarray_bound(py),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, params_json, event_ids=None, day_of_year=None))]
    fn eval_event_order_filter_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        params_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let params: EventOrderParams = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let out = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_event_order_filter_occurrences(
                    t_slice, e_slice, d_slice, l_slice, num_trials, &params,
                )
            })
            .map_err(value_err)?;
        Ok(out.into_pyarray_bound(py))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, layers_json, event_ids=None, day_of_year=None))]
    fn eval_cascading_yelt<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        layers_json: &str,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let layers: Vec<OccXlParams> = serde_json::from_str(layers_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let t_slice = trial_ids.as_slice()?;
        let l_slice = losses.as_slice()?;
        let e_slice = validate_event_ids_slice(&event_ids, l_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, e_slice.is_some(), l_slice.len())?;
        let (ev, ann, mx, rip) = py
            .allow_threads(|| {
                check_finite(l_slice)?;
                eval_cascading_occurrences(t_slice, e_slice, d_slice, l_slice, num_trials, &layers)
            })
            .map_err(value_err)?;
        Ok((
            ev.into_pyarray_bound(py),
            ann.into_pyarray_bound(py),
            mx.into_pyarray_bound(py),
            rip.into_pyarray_bound(py),
        ))
    }

    #[pyfunction]
    fn portfolio_tvar_weighted_f32<'py>(
        py: Python<'py>,
        mat: PyReadonlyArray2<'py, f32>,
        weights: PyReadonlyArray1<'py, f64>,
        return_periods: Vec<f64>,
    ) -> PyResult<Vec<(f64, f64)>> {
        let shape = mat.shape();
        let (num_layers, num_trials) = (shape[0], shape[1]);
        let m_slice = mat.as_slice()?;
        let w_slice = weights.as_slice()?;
        check_finite(&w_slice[..num_layers.min(w_slice.len())])
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(format!("Invalid layer weight: {e}")))?;
        let out = py.allow_threads(|| {
            compute_portfolio_tvar_weighted_f32(m_slice, num_layers, num_trials, w_slice, &return_periods)
        });
        Ok(out)
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_subject, num_trials, specs, event_ids=None, day_of_year=None))]
    fn eval_retro_cat_xl_batch<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_subject: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        specs: Vec<(f64, f64, f64)>,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<Vec<Bound<'py, PyArray1<f64>>>> {
        let t_slice = trial_ids.as_slice()?;
        let e_slice = event_subject.as_slice()?;
        let ev_ids = validate_event_ids_slice(&event_ids, e_slice.len())?;
        let d_slice = validate_day_slice(&day_of_year, ev_ids.is_some(), e_slice.len())?;
        let batches = py
            .allow_threads(|| {
                eval_retro_cat_xl_batch_occurrences(
                    t_slice, ev_ids, d_slice, e_slice, num_trials, &specs,
                )
            })
            .map_err(value_err)?;
        Ok(batches.into_iter().map(|v| v.into_pyarray_bound(py)).collect())
    }

    #[pyfunction]
    fn loss_covariance_f32<'py>(
        py: Python<'py>,
        mat: PyReadonlyArray2<'py, f32>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let shape = mat.shape();
        let (num_layers, num_trials) = (shape[0], shape[1]);
        let m_slice = mat.as_slice()?;
        let cov = py.allow_threads(|| compute_loss_covariance_f32(m_slice, num_layers, num_trials));
        Ok(cov.into_pyarray_bound(py))
    }

    /// `row_keys` (optional, one uint64 per ELT row): a stable key for the row, such as
    /// a hash of its region-peril key. With it the same rows in another order give the
    /// same losses. Without it the independent draw is seeded by the row position.
    #[pyfunction]
    #[pyo3(signature = (event_ids, annual_rates, mean_losses, sd_indep, sd_corr, max_losses, days, rp_ids, existing_occ_events, existing_occ_trials, existing_occ_days, existing_occ_z_corr, num_trials, catalog_seed, deal_seed, max_rate, max_expected_events, row_keys=None))]
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn simulate_elt_beta_parallel<'py>(
        py: Python<'py>,
        event_ids: PyReadonlyArray1<'py, u64>,
        annual_rates: PyReadonlyArray1<'py, f64>,
        mean_losses: PyReadonlyArray1<'py, f64>,
        sd_indep: PyReadonlyArray1<'py, f64>,
        sd_corr: PyReadonlyArray1<'py, f64>,
        max_losses: PyReadonlyArray1<'py, f64>,
        days: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        existing_occ_events: PyReadonlyArray1<'py, u64>,
        existing_occ_trials: PyReadonlyArray1<'py, u32>,
        existing_occ_days: PyReadonlyArray1<'py, u16>,
        existing_occ_z_corr: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        catalog_seed: u64,
        deal_seed: u64,
        max_rate: f64,
        max_expected_events: f64,
        row_keys: Option<PyReadonlyArray1<'py, u64>>,
    ) -> PyResult<(
        (
            Bound<'py, PyArray1<u32>>,
            Bound<'py, PyArray1<u64>>,
            Bound<'py, PyArray1<u16>>,
            Bound<'py, PyArray1<i32>>,
            Bound<'py, PyArray1<f64>>,
        ),
        (
            Bound<'py, PyArray1<u32>>,
            Bound<'py, PyArray1<u64>>,
            Bound<'py, PyArray1<u16>>,
            Bound<'py, PyArray1<f64>>,
        ),
        f64,
    )> {
        let keys_s = match &row_keys {
            Some(arr) => Some(arr.as_slice()?),
            None => None,
        };
        let ev_s = event_ids.as_slice()?;
        let rt_s = annual_rates.as_slice()?;
        let mn_s = mean_losses.as_slice()?;
        let si_s = sd_indep.as_slice()?;
        let sc_s = sd_corr.as_slice()?;
        let mx_s = max_losses.as_slice()?;
        let dy_s = days.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ex_ev = existing_occ_events.as_slice()?;
        let ex_tr = existing_occ_trials.as_slice()?;
        let ex_dy = existing_occ_days.as_slice()?;
        let ex_zc = existing_occ_z_corr.as_slice()?;

        let sim = py
            .allow_threads(|| {
                simulate_elt_beta_keyed_core(
                    ev_s,
                    rt_s,
                    mn_s,
                    si_s,
                    sc_s,
                    mx_s,
                    dy_s,
                    rp_s,
                    ex_ev,
                    ex_tr,
                    ex_dy,
                    ex_zc,
                    num_trials,
                    catalog_seed,
                    deal_seed,
                    max_rate,
                    max_expected_events,
                    keys_s,
                )
            })
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e))?;

        Ok((
            (
                sim.trial_ids.into_pyarray_bound(py),
                sim.event_ids.into_pyarray_bound(py),
                sim.day_of_year.into_pyarray_bound(py),
                sim.rp_ids.into_pyarray_bound(py),
                sim.losses.into_pyarray_bound(py),
            ),
            (
                sim.new_occ_trials.into_pyarray_bound(py),
                sim.new_occ_events.into_pyarray_bound(py),
                sim.new_occ_days.into_pyarray_bound(py),
                sim.new_occ_z_corr.into_pyarray_bound(py),
            ),
            sim.theoretical_aal,
        ))
    }

    /// Counts the ELT rows the simulator has to cut and gives the AAL it aims at.
    /// Returns (sd_cut_rows, first_sd_cut_row, exposure_below_mean_rows,
    /// first_exposure_below_mean_row, stated_aal, simulated_aal). A "first row" is a
    /// 0-based row position, or -1 when there is none.
    #[pyfunction]
    fn elt_input_report<'py>(
        py: Python<'py>,
        annual_rates: PyReadonlyArray1<'py, f64>,
        mean_losses: PyReadonlyArray1<'py, f64>,
        sd_indep: PyReadonlyArray1<'py, f64>,
        sd_corr: PyReadonlyArray1<'py, f64>,
        max_losses: PyReadonlyArray1<'py, f64>,
    ) -> PyResult<(usize, i64, usize, i64, f64, f64)> {
        let rt_s = annual_rates.as_slice()?;
        let mn_s = mean_losses.as_slice()?;
        let si_s = sd_indep.as_slice()?;
        let sc_s = sd_corr.as_slice()?;
        let mx_s = max_losses.as_slice()?;
        let rep = py
            .allow_threads(|| elt_input_report_core(rt_s, mn_s, si_s, sc_s, mx_s))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e))?;
        Ok((
            rep.sd_cut_rows,
            rep.first_sd_cut_row.map_or(-1, |v| v as i64),
            rep.exposure_below_mean_rows,
            rep.first_exposure_below_mean_row.map_or(-1, |v| v as i64),
            rep.stated_aal,
            rep.simulated_aal,
        ))
    }

    /// `area_days` / `all_days` (optional): the day of year of each row. Give both so
    /// that two occurrences of one event in one trial are scaled one by one.
    #[pyfunction]
    #[pyo3(signature = (area_trials, area_events, area_losses, all_trials, all_events, all_losses, area_days=None, all_days=None))]
    #[allow(clippy::too_many_arguments)]
    fn reconcile_area_yelt_to_all<'py>(
        py: Python<'py>,
        area_trials: PyReadonlyArray1<'py, u32>,
        area_events: PyReadonlyArray1<'py, u64>,
        area_losses: PyReadonlyArray1<'py, f64>,
        all_trials: PyReadonlyArray1<'py, u32>,
        all_events: PyReadonlyArray1<'py, u64>,
        all_losses: PyReadonlyArray1<'py, f64>,
        area_days: Option<PyReadonlyArray1<'py, u16>>,
        all_days: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let a_tr = area_trials.as_slice()?;
        let a_ev = area_events.as_slice()?;
        let a_ls = area_losses.as_slice()?;
        let p_tr = all_trials.as_slice()?;
        let p_ev = all_events.as_slice()?;
        let p_ls = all_losses.as_slice()?;
        let a_dy = match &area_days {
            Some(arr) => Some(arr.as_slice()?),
            None => None,
        };
        let p_dy = match &all_days {
            Some(arr) => Some(arr.as_slice()?),
            None => None,
        };
        let out = py
            .allow_threads(|| {
                reconcile_area_yelt_to_all_occurrences_core(
                    a_tr, a_ev, a_dy, a_ls, p_tr, p_ev, p_dy, p_ls,
                )
            })
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e))?;
        Ok(out.into_pyarray_bound(py))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_ids, day_of_year, rp_ids, losses, rp_lut=None))]
    #[allow(clippy::type_complexity)]
    fn aggregate_yelt_rows_parallel<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        losses: PyReadonlyArray1<'py, f64>,
        rp_lut: Option<PyReadonlyArray1<'py, i32>>,
    ) -> PyResult<(
        Bound<'py, PyArray1<u32>>,
        Bound<'py, PyArray1<u64>>,
        Bound<'py, PyArray1<u16>>,
        Bound<'py, PyArray1<i32>>,
        Bound<'py, PyArray1<f64>>,
    )> {
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let lut_s = match &rp_lut {
            Some(arr) => Some(arr.as_slice()?),
            None => None,
        };
        let (tr, ev, dy, rp, ls) = py
            .allow_threads(|| aggregate_yelt_rows_parallel_core(tr_s, ev_s, dy_s, rp_s, ls_s, lut_s))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e))?;
        Ok((
            tr.into_pyarray_bound(py),
            ev.into_pyarray_bound(py),
            dy.into_pyarray_bound(py),
            rp.into_pyarray_bound(py),
            ls.into_pyarray_bound(py),
        ))
    }

    /// Uplift rules and frequency thinning.
    ///
    /// With `trial_ids` and `num_trials` the rules act per occurrence
    /// `(trial_id, event_id, day_of_year)`: a severity curve, an additive load and a min/max
    /// clamp read the occurrence, not a single row. Without them every row is treated as its
    /// own occurrence (the caller asks for per-row maths on purpose).
    #[pyfunction]
    #[pyo3(signature = (losses, event_ids, rp_ids, rules_json, trial_ids=None, day_of_year=None, num_trials=None))]
    #[allow(clippy::too_many_arguments)]
    fn apply_uplifts_and_thin_yelt<'py>(
        py: Python<'py>,
        losses: PyReadonlyArray1<'py, f64>,
        event_ids: PyReadonlyArray1<'py, u64>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        rules_json: &str,
        trial_ids: Option<PyReadonlyArray1<'py, u32>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
        num_trials: Option<usize>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let rules: Vec<UpliftRule> = serde_json::from_str(rules_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let l_slice = losses.as_slice()?;
        let e_slice = event_ids.as_slice()?;
        let rp_slice = rp_ids.as_slice()?;
        let out = match (&trial_ids, num_trials) {
            (Some(t), Some(nt)) => {
                let t_slice = t.as_slice()?;
                let d_slice = validate_day_slice(&day_of_year, true, l_slice.len())?;
                py.allow_threads(|| {
                    apply_uplifts_and_thin_occurrences(
                        l_slice, t_slice, e_slice, d_slice, rp_slice, &rules, nt,
                    )
                })
                .map_err(value_err)?
            }
            (None, None) => {
                if day_of_year.is_some() {
                    return Err(value_err(
                        "day_of_year was given without trial_ids and num_trials; occurrences need all three"
                            .to_string(),
                    ));
                }
                py.allow_threads(|| {
                    apply_uplifts_and_thin_parallel(l_slice, e_slice, rp_slice, &rules)
                })
            }
            _ => {
                return Err(value_err(
                    "trial_ids and num_trials must be given together".to_string(),
                ));
            }
        };
        Ok(out.into_pyarray_bound(py))
    }

    #[pyfunction]
    #[pyo3(signature = (plan_json, trial_ids, event_ids, day_of_year, rp_ids, base_losses, num_trials, external_streams=None, parallel_inner=true))]
    #[allow(clippy::too_many_arguments)]
    fn eval_dag_rust<'py>(
        py: Python<'py>,
        plan_json: &str,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        base_losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        external_streams: Option<Vec<PyReadonlyArray1<'py, f64>>>,
        parallel_inner: bool,
    ) -> PyResult<PyDagEvalOutput<'py>> {
        let plan: DagPlan = serde_json::from_str(plan_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let bl_s = base_losses.as_slice()?;
        let ext_holder = external_streams.unwrap_or_default();
        let mut ext_slices: Vec<&[f64]> = Vec::with_capacity(ext_holder.len());
        for arr in &ext_holder {
            ext_slices.push(arr.as_slice()?);
        }
        let out = py
            .allow_threads(|| {
                eval_dag_core(
                    &plan,
                    tr_s,
                    ev_s,
                    dy_s,
                    rp_s,
                    bl_s,
                    num_trials,
                    &ext_slices,
                    parallel_inner,
                )
            })
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok(dag_output_to_py(py, out))
    }

    #[pyfunction]
    #[allow(clippy::type_complexity)]
    fn eval_dags_batch_rust<'py>(
        py: Python<'py>,
        items: Vec<(
            String,
            PyReadonlyArray1<'py, u32>,
            PyReadonlyArray1<'py, u64>,
            PyReadonlyArray1<'py, u16>,
            PyReadonlyArray1<'py, i32>,
            PyReadonlyArray1<'py, f64>,
            usize,
            Vec<PyReadonlyArray1<'py, f64>>,
        )>,
    ) -> PyResult<Vec<PyDagEvalOutput<'py>>> {
        let mut plans: Vec<DagPlan> = Vec::with_capacity(items.len());
        for item in &items {
            let p: DagPlan = serde_json::from_str(&item.0)
                .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
            plans.push(p);
        }
        let mut inputs: Vec<BatchDagInput<'_>> = Vec::with_capacity(items.len());
        for (plan, item) in plans.iter().zip(items.iter()) {
            let mut ext_slices: Vec<&[f64]> = Vec::with_capacity(item.7.len());
            for arr in &item.7 {
                ext_slices.push(arr.as_slice()?);
            }
            inputs.push(BatchDagInput {
                plan,
                trial_ids: item.1.as_slice()?,
                event_ids: item.2.as_slice()?,
                day_of_year: item.3.as_slice()?,
                rp_ids: item.4.as_slice()?,
                base_losses: item.5.as_slice()?,
                num_trials: item.6,
                external_streams: ext_slices,
            });
        }
        let outputs = py
            .allow_threads(|| eval_dags_batch_core(&inputs))
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok(outputs
            .into_iter()
            .map(|o| dag_output_to_py(py, o))
            .collect())
    }

    #[pyfunction]
    fn iman_conover_sources_rust<'py>(
        py: Python<'py>,
        source_annual: PyReadonlyArray1<'py, f64>,
        target_annual: PyReadonlyArray1<'py, f64>,
        rho: f64,
        seed: u64,
    ) -> PyResult<Bound<'py, PyArray1<i32>>> {
        let s_slice = source_annual.as_slice()?;
        let t_slice = target_annual.as_slice()?;
        let out = py.allow_threads(|| iman_conover_sources_core(s_slice, t_slice, rho, seed));
        Ok(out.into_pyarray_bound(py))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_ids, day_of_year, rp_ids, losses, num_native_trials, source_year_for_dest, scale, group_cols=None))]
    #[allow(clippy::too_many_arguments)]
    fn emit_mapped_years_rust<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_native_trials: usize,
        source_year_for_dest: PyReadonlyArray1<'py, i32>,
        scale: f64,
        group_cols: Option<Vec<PyReadonlyArray1<'py, f64>>>,
    ) -> PyResult<PyYeltWithGroups<'py>> {
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let map_s = source_year_for_dest.as_slice()?;
        let grp_holder = group_cols.unwrap_or_default();
        let mut grp_slices: Vec<&[f64]> = Vec::with_capacity(grp_holder.len());
        for g in &grp_holder {
            grp_slices.push(g.as_slice()?);
        }
        let (ot, oe, od, or, ol, og) = py
            .allow_threads(|| {
                emit_mapped_years_core(
                    tr_s,
                    ev_s,
                    dy_s,
                    rp_s,
                    ls_s,
                    &grp_slices,
                    num_native_trials,
                    map_s,
                    scale,
                    RegionScaling::Exact,
                )
            })
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok((
            ot.into_pyarray_bound(py),
            oe.into_pyarray_bound(py),
            od.into_pyarray_bound(py),
            or.into_pyarray_bound(py),
            ol.into_pyarray_bound(py),
            og.into_iter().map(|v| v.into_pyarray_bound(py)).collect(),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_ids, day_of_year, rp_ids, losses, num_native_trials, book_trials, specs, group_cols=None))]
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn map_cross_vendor_perils_rust<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_native_trials: usize,
        book_trials: usize,
        specs: Vec<(i32, f64, u64, PyReadonlyArray1<'py, f64>)>,
        group_cols: Option<Vec<PyReadonlyArray1<'py, f64>>>,
    ) -> PyResult<PyYeltWithGroups<'py>> {
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let grp_holder = group_cols.unwrap_or_default();
        let mut grp_slices: Vec<&[f64]> = Vec::with_capacity(grp_holder.len());
        for g in &grp_holder {
            grp_slices.push(g.as_slice()?);
        }
        let mut rust_specs: Vec<PerilCopulaSpec<'_>> = Vec::with_capacity(specs.len());
        for sp in &specs {
            rust_specs.push(PerilCopulaSpec {
                rp_id: sp.0,
                rho: sp.1,
                seed: sp.2,
                target_annual: sp.3.as_slice()?,
            });
        }
        let (ot, oe, od, or, ol, og) = py
            .allow_threads(|| {
                map_cross_vendor_perils_core(
                    tr_s,
                    ev_s,
                    dy_s,
                    rp_s,
                    ls_s,
                    &grp_slices,
                    num_native_trials,
                    book_trials,
                    &rust_specs,
                )
            })
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok((
            ot.into_pyarray_bound(py),
            oe.into_pyarray_bound(py),
            od.into_pyarray_bound(py),
            or.into_pyarray_bound(py),
            ol.into_pyarray_bound(py),
            og.into_iter().map(|v| v.into_pyarray_bound(py)).collect(),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_ids, day_of_year, rp_ids, losses, num_native_trials, book_trials, specs, group_cols=None))]
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn map_cross_vendor_groups_rust<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_native_trials: usize,
        book_trials: usize,
        specs: Vec<(Vec<i32>, f64, u64, PyReadonlyArray1<'py, f64>)>,
        group_cols: Option<Vec<PyReadonlyArray1<'py, f64>>>,
    ) -> PyResult<PyYeltWithGroups<'py>> {
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let grp_holder = group_cols.unwrap_or_default();
        let mut grp_slices: Vec<&[f64]> = Vec::with_capacity(grp_holder.len());
        for g in &grp_holder {
            grp_slices.push(g.as_slice()?);
        }
        let mut rust_specs: Vec<GroupCopulaSpec<'_>> = Vec::with_capacity(specs.len());
        for sp in &specs {
            rust_specs.push(GroupCopulaSpec {
                rp_ids: sp.0.clone(),
                rho: sp.1,
                seed: sp.2,
                target_annual: sp.3.as_slice()?,
            });
        }
        let (ot, oe, od, or, ol, og) = py
            .allow_threads(|| {
                map_cross_vendor_groups_core(
                    tr_s,
                    ev_s,
                    dy_s,
                    rp_s,
                    ls_s,
                    &grp_slices,
                    num_native_trials,
                    book_trials,
                    &rust_specs,
                )
            })
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok((
            ot.into_pyarray_bound(py),
            oe.into_pyarray_bound(py),
            od.into_pyarray_bound(py),
            or.into_pyarray_bound(py),
            ol.into_pyarray_bound(py),
            og.into_iter().map(|v| v.into_pyarray_bound(py)).collect(),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, event_ids, day_of_year, rp_ids, losses, num_trials, group_cols=None))]
    #[allow(clippy::too_many_arguments)]
    fn sort_yelt_parallel_rust<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        event_ids: PyReadonlyArray1<'py, u64>,
        day_of_year: PyReadonlyArray1<'py, u16>,
        rp_ids: PyReadonlyArray1<'py, i32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        group_cols: Option<Vec<PyReadonlyArray1<'py, f64>>>,
    ) -> PyResult<PyYeltWithGroups<'py>> {
        let tr_s = trial_ids.as_slice()?;
        let ev_s = event_ids.as_slice()?;
        let dy_s = day_of_year.as_slice()?;
        let rp_s = rp_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let grp_holder = group_cols.unwrap_or_default();
        let mut grp_slices: Vec<&[f64]> = Vec::with_capacity(grp_holder.len());
        for g in &grp_holder {
            grp_slices.push(g.as_slice()?);
        }
        let (ot, oe, od, or, ol, og) = py
            .allow_threads(|| {
                sort_yelt_parallel_core(tr_s, ev_s, dy_s, rp_s, ls_s, &grp_slices, num_trials)
            })
            .map_err(PyErr::new::<pyo3::exceptions::PyValueError, _>)?;
        Ok((
            ot.into_pyarray_bound(py),
            oe.into_pyarray_bound(py),
            od.into_pyarray_bound(py),
            or.into_pyarray_bound(py),
            ol.into_pyarray_bound(py),
            og.into_iter().map(|v| v.into_pyarray_bound(py)).collect(),
        ))
    }

    #[pyfunction]
    #[pyo3(signature = (trial_ids, losses, num_trials, return_periods, event_ids=None, day_of_year=None))]
    #[allow(clippy::type_complexity)]
    fn oep_aep_and_rps_rust<'py>(
        py: Python<'py>,
        trial_ids: PyReadonlyArray1<'py, u32>,
        losses: PyReadonlyArray1<'py, f64>,
        num_trials: usize,
        return_periods: Vec<f64>,
        event_ids: Option<PyReadonlyArray1<'py, u64>>,
        day_of_year: Option<PyReadonlyArray1<'py, u16>>,
    ) -> PyResult<(f64, f64, Vec<(f64, f64, f64)>)> {
        let tr_s = trial_ids.as_slice()?;
        let ls_s = losses.as_slice()?;
        let ev_s = validate_event_ids_slice(&event_ids, ls_s.len())?;
        let dy_s = validate_day_slice(&day_of_year, ev_s.is_some(), ls_s.len())?;
        py.allow_threads(|| {
            oep_aep_and_rps_occurrences_core(tr_s, ev_s, dy_s, ls_s, num_trials, &return_periods)
        })
        .map_err(value_err)
    }

    #[pymodule]
    fn roaring_lion_engine(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(apply_uplifts_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(apply_uplifts_and_thin_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_dag_rust, m)?)?;
        m.add_function(wrap_pyfunction!(eval_dags_batch_rust, m)?)?;
        m.add_function(wrap_pyfunction!(iman_conover_sources_rust, m)?)?;
        m.add_function(wrap_pyfunction!(emit_mapped_years_rust, m)?)?;
        m.add_function(wrap_pyfunction!(map_cross_vendor_perils_rust, m)?)?;
        m.add_function(wrap_pyfunction!(map_cross_vendor_groups_rust, m)?)?;
        m.add_function(wrap_pyfunction!(sort_yelt_parallel_rust, m)?)?;
        m.add_function(wrap_pyfunction!(oep_aep_and_rps_rust, m)?)?;
        m.add_function(wrap_pyfunction!(eval_occ_xl_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_agg_xl_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_quota_share_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_surplus_share_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_event_order_filter_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(eval_cascading_yelt, m)?)?;
        m.add_function(wrap_pyfunction!(trace_occ_xl, m)?)?;
        m.add_function(wrap_pyfunction!(trace_agg_xl, m)?)?;
        m.add_function(wrap_pyfunction!(ep_stats, m)?)?;
        m.add_function(wrap_pyfunction!(portfolio_ep_splits, m)?)?;
        m.add_function(wrap_pyfunction!(euler_cotvar, m)?)?;
        m.add_function(wrap_pyfunction!(euler_cotvar_multi, m)?)?;
        m.add_function(wrap_pyfunction!(portfolio_tvar_weighted_f32, m)?)?;
        m.add_function(wrap_pyfunction!(eval_retro_cat_xl_batch, m)?)?;
        m.add_function(wrap_pyfunction!(loss_covariance_f32, m)?)?;
        m.add_function(wrap_pyfunction!(simulate_elt_beta_parallel, m)?)?;
        m.add_function(wrap_pyfunction!(reconcile_area_yelt_to_all, m)?)?;
        m.add_function(wrap_pyfunction!(elt_input_report, m)?)?;
        m.add_function(wrap_pyfunction!(aggregate_yelt_rows_parallel, m)?)?;
        Ok(())
    }
}
