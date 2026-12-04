import { apiFetch, json } from './client'

export type DemoVerdict = 'no_obstacles_found' | 'conditional' | 'obstacle_found' | 'insufficient_data'
export const DEMO_VERDICTS: Record<DemoVerdict, string> = {
  no_obstacles_found: 'Препятствий не выявлено',
  conditional: 'Допустимо при условиях',
  obstacle_found: 'Выявлено препятствие',
  insufficient_data: 'Недостаточно данных',
}

export interface SyntheticReport {
  card_id: string
  cadastral_number: string
  model_version: string
  model_status: 'synthetic_demo'
  demo_verdict: DemoVerdict
  demo_verdict_label: string
  requires_review: true
  generated_at: string
  guidance: string
  notice: string
  facts: { label: string; value: string }[]
  explanation: string[]
  class_shares: Record<DemoVerdict, number>
  scores_meaning: string
  expected_label: string | null
  matches_target: boolean | null
}

interface Examples {
  model_version: string
  training_cards: number
  notice: string
  examples: { title: string; card: Record<string, unknown> }[]
}

export const getSyntheticExamples = () => apiFetch<Examples>('/synthetic-model/examples')
export const checkSyntheticCards = (cards: Record<string, unknown>[]) =>
  apiFetch<{ reports: SyntheticReport[] }>('/synthetic-model/reports', { method: 'POST', ...json({ cards }) })
