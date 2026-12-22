export type Document = {
  id: number
  title: string
  type: string
  status: string
  uploaded_at: string
  chunk_count: number | null
  entry_count: number | null
  original_filename: string | null
  size_bytes: number | null
}

export type DocumentListResponse = {
  count: number
  documents: Document[]
  // Whether this user may upload and delete here; the server decides.
  can_manage: boolean
}
