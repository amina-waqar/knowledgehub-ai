export type Incident = {
  id: number
  title: string
  description: string | null
  status: string
  severity: string | null
  created_at: string
  started_at?: string | null
  creator_id: number
}

export type IncidentListResponse = {
  count: number
  incidents: Incident[]
}
