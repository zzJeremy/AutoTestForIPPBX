/** 固定场景矩阵 API：目录、单例映射、覆盖报告。 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope } from '@/api/core'

export interface MatrixSummary {
  version: number
  endpoint_types: number
  observations: number
  call_paths: number
  call_flows: number
  call_cells: number
  signaling_scenarios: number
  routing_scenarios: number
}

export interface EndpointType {
  id: string
  label: string
  aliases: string[]
}

export interface Observation {
  id: string
  label: string
  description: string
  evidence: string[]
}

export type ObservationRow = Observation

export interface CallPath {
  id: string
  caller: string
  callee: string
  direction: string
  scope?: string
  protocols: string[]
  required_observations: string[]
  recommended_observations: string[]
  source: string[]
}

export interface CallFlow {
  id: string
  outcome: string
  terminate_by?: string
  keywords: string[]
  expected: string
  required_observations: string[]
  applies_to_callee?: string[]
  source: string[]
}

export interface SignalingScenario {
  id: string
  protocols: string[]
  direction: string
  expected?: string
  expected_messages?: string[]
  keywords?: string[]
  required_observations: string[]
  source: string[]
}

export interface RoutingScenario {
  id: string
  operation: string
  keywords: string[]
  expected: string
  required_observations: string[]
  source: string[]
}

export interface ScenarioMatrixData {
  version: number
  title: string
  source: string[]
  endpoint_types: Record<string, Omit<EndpointType, 'id'>>
  observations: Record<string, Omit<Observation, 'id'>>
  call_paths: CallPath[]
  call_flows: CallFlow[]
  signaling_scenarios: SignalingScenario[]
  routing_scenarios: RoutingScenario[]
}

export interface MatrixCatalogData {
  matrix: ScenarioMatrixData
  summary: MatrixSummary
  digest: string
}

export interface MatrixCell {
  path_id: string
  flow_id: string
  required_observations: string[]
  recommended_observations: string[]
}

export interface CaseMatrixMapping {
  matrix_version: number
  matrix_digest: string
  case_id: string | null
  family: string
  paths: string[]
  flows: string[]
  cells: MatrixCell[]
  observations: string[]
  signaling: string[]
  routing: string[]
  needs_review: boolean
  needs_split: boolean
  reasons: string[]
}

export interface CoverageSummary {
  cases: number
  mapped_cases: number
  unmapped_cases: number
  bundled_cases: number
  call_cells_expected: number
  call_cells_covered: number
  call_coverage: number
  signaling_expected: number
  signaling_covered: number
  routing_expected: number
  routing_covered: number
}

export interface CoverageReport {
  matrix_version: number
  matrix_digest: string
  summary: CoverageSummary
  missing_call_cells: MatrixCell[]
  missing_signaling: string[]
  missing_routing: string[]
  mappings?: CaseMatrixMapping[]
}

export const scenarioMatrixApi = {
  catalog: () => apiClient.get<ApiEnvelope<MatrixCatalogData>>('/scenario/matrix'),
  mapCase: (testCase: Record<string, unknown>) =>
    apiClient.post<ApiEnvelope<CaseMatrixMapping>>('/scenario/map', { case: testCase }),
  coverage: (cases: Record<string, unknown>[], includeMappings = false) =>
    apiClient.post<ApiEnvelope<CoverageReport>>('/scenario/coverage', {
      cases,
      include_mappings: includeMappings,
    }),
}
