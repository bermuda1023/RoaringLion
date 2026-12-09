import type {
  BusinessPlanEvaluateResponse,
  BusinessPlanOut,
  BusinessPlanSpec,
  BusinessPlanSummary,
  BusinessPlanWrite,
} from '../types/businessPlanning';
import { fetchJson, postJson } from './client';

export const businessPlanningApi = {
  listPlans: () => fetchJson<BusinessPlanSummary[]>('/api/business-plans'),

  getPlan: (planId: string) =>
    fetchJson<BusinessPlanOut>(`/api/business-plans/${encodeURIComponent(planId)}`),

  createPlan: (payload: BusinessPlanWrite) =>
    postJson<BusinessPlanOut>('/api/business-plans', payload),

  updatePlan: (planId: string, payload: BusinessPlanWrite) =>
    fetchJson<BusinessPlanOut>(`/api/business-plans/${encodeURIComponent(planId)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  deletePlan: (planId: string) =>
    fetchJson<{ deleted: boolean; planId: string }>(
      `/api/business-plans/${encodeURIComponent(planId)}`,
      { method: 'DELETE' },
    ),

  evaluatePlan: (spec: BusinessPlanSpec) =>
    postJson<BusinessPlanEvaluateResponse>('/api/business-plans/evaluate', spec),
};
