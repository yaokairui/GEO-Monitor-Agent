export type MaterialLocation = { line_start?: number; line_end?: number; page_start?: number; page_end?: number; url?: string };
export type MaterialSegment = { id: string; path: string; text: string; location?: MaterialLocation };
export type MaterialFile = {
  id: string; path: string; status: string; error?: string; text?: string;
  location?: MaterialLocation; source_hash?: string; segments?: MaterialSegment[];
};
export type MaterialCandidate = {
  id: string; status: string; title?: string; body?: string; claim?: string;
  subject?: string; url?: string; kind?: string; source_path?: string;
  source_excerpt?: string; location?: MaterialLocation; existing_asset_id?: string;
  previous_body?: string; duplicate?: boolean; classification?: string;
};
export type MaterialModelConfig = { status: string; model?: string; provider?: string; max_documents: number; max_input_chars: number; max_output_tokens: number; input_usd_per_1m_tokens?: number | null; output_usd_per_1m_tokens?: number | null };
export type MaterialBatch = {
  id: string; brand_id: string; source: string; status: string; created_at?: string;
  files: MaterialFile[]; asset_candidates: MaterialCandidate[];
  fact_candidates: MaterialCandidate[]; errors: string[];
  analysis?: { status?: string; model?: string; provider?: string; input_tokens?: number; output_tokens?: number; error?: string; input_chars?: number; cost_usd?: number };
};
