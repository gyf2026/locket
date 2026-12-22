export type PrivacyMode = "local" | "cloud" | "off";

export type MicState =
  | "listening"
  | "paused"
  | "disabled"
  | "local_client"
  | "error"
  | "unavailable"
  | "starting"
  | "stopped"
  | string;

export interface MicStatus {
  state: MicState;
  enabled: boolean;
  paused: boolean;
  device: string;
  running: boolean;
  local_client?: string | null;
  error: string | null;
  /** 处理跟不上时丢弃的音频时长(秒),本次运行累计 */
  dropped_seconds?: number;
}

export interface SourceStatus {
  name: string;
  kind: string;
  online: boolean;
  paused?: boolean;
  muted?: boolean;
  mode?: string | null;
  last_audio?: string | null;
  last_audio_at?: string | null;
}

export interface InputSourceStatus {
  stored_at?: string | null;
  transcribed_at?: string | null;
  name: string;
  kind: string;
  online: boolean;
  paused: boolean;
  muted: boolean;
  mode: string | null;
  state?: string;
  local_client?: string | null;
  last_audio_at: string | null;
  last_contact_at?: string | null;
  verified_at?: string | null;
  verified?: boolean;
  enabled: boolean;
}

export interface StatusResponse {
  model_configured?: Record<"ask" | "organize" | "summary", boolean>;
  serve: {
    running: boolean;
    version: string;
    git_commit?: string | null;
    pid?: number | null;
    restart_mode?: string;
    started: string | null;
    uptime_s: number | null;
    last_heartbeat: string | null;
    listen: string | null;
  };
  privacy: {
    asr: { mode: PrivacyMode; detail: string };
    llm: { mode: PrivacyMode; detail: string };
    speaker: { mode: PrivacyMode; detail: string };
  };
  storage: {
    persistent: boolean;
    warning: string | null;
    data_dir: string;
    in_container: boolean;
  };
  sources: SourceStatus[];
  pipeline: {
    alive?: boolean;
    retryable?: number;
    queued?: number;
    processed?: number;
    failed?: number;
    empty?: number;
  };
  mic: MicStatus;
  network_enabled: boolean;
  restart_needed: string[];
  counts: {
    segments: number;
    summaries: number;
    conversations: number;
    observations: number;
    profiles: number;
  };
  audio: {
    files: number;
    bytes: number;
    kept: number;
    retention_hours: number;
  };
  last: {
    segment: string | null;
    summary: string | null;
    conversation: string | null;
    profile: string | null;
  };
  timezone: string;
  update?: UpdateSummary;
}

export interface CloudRuleItem {
  current: string;
  latest: string | null;
  available: boolean;
  error: string | null;
}

export interface CloudRulesUpdateSummary {
  available: boolean;
  updatable: Array<"mcp" | "context" | "memory" | string>;
  checked_at: string | null;
}

export interface CloudRulesUpdateDetail extends CloudRulesUpdateSummary {
  error: string | null;
  items: Record<string, CloudRuleItem>;
}

export interface UpdateSummary {
  current_version: string;
  latest_version: string | null;
  available: boolean;
  release_url: string | null;
  state: "idle" | "running" | "restarting" | "error" | string;
  message: string;
  can_auto_update: boolean;
  checked_at: string | null;
  rules_update?: CloudRulesUpdateSummary | null;
}

export interface UpdateStatusResponse {
  attempted_at?: string | null;
  operation?: {
    operation_id?: string;
    kind?: string;
    target?: string;
    state?: string;
  };
  current_version: string;
  latest_version: string | null;
  available: boolean;
  release_url: string | null;
  release_notes: string;
  published_at: string | null;
  asset_name: string | null;
  checked_at: string | null;
  check_error: string | null;
  apply: {
    state: "idle" | "running" | "restarting" | "error" | string;
    message: string;
    downloaded_bytes: number;
    total_bytes: number;
    cancellable?: boolean;
  };
  rollback?: {
    available: boolean;
    version: string | null;
    target_version: string | null;
    created_at: string | null;
  };
  can_auto_update: boolean;
  auto_update_reason: string | null;
  in_container: boolean;
  platform: string;
  change_summary?: {
    total_changed: number;
    categories: string[];
    rules_only: boolean;
    deps_changed: boolean;
  } | null;
  last_diff?: {
    scope: string;
    updated_count: number;
    removed_count: number;
    unchanged_count: number;
    categories: string[];
    restart_required: boolean;
  } | null;
  settings: {
    check_enabled: boolean;
    repo: string;
    mirror: string;
  };
  rules_update?: CloudRulesUpdateDetail | null;
}

export interface KeyStatus {
  set: boolean;
  hint: string;
}

export interface ExistingEndpointInfo {
  id: string;
  label: string;
  provider: string;
  base_url: string;
  host: string;
  is_local: boolean;
  consent: boolean;
  has_key: boolean;
  key_hint: string;
}

export interface LlmFallbackConfig {
  enabled: boolean;
  provider: string;
  base_url: string;
  model: string;
  host: string;
  is_local: boolean | null;
  consent: boolean;
  key: KeyStatus;
  same_endpoint: boolean;
  context_window?: number;
  output_tokens?: number;
}

export interface LlmPreset {
  id: string;
  name: string;
  base_url: string;
  local: boolean;
  auth: "required" | "optional" | "none" | string;
  key_env: string;
  suggested?: string;
  key_url?: string;
  oauth?: boolean;
  key: KeyStatus;
  consented: boolean;
}

export interface HostHardwareInfo {
  cpu_cores: number;
  ram_gb: number;
  gpu_name: string;
  gpu_vram_gb: number;
  cuda_available: boolean;
  apple_silicon: boolean;
  platform: string;
}

export interface AsrModelInfo {
  name: string;
  label: string;
  size_mb: number;
  slow_on_cpu: boolean;
  downloaded: boolean;
  family?: string;
  recommended?: boolean;
  summary?: string;
  languages?: string;
  min_ram_gb?: number;
  recommended_vram_gb?: number;
  gpu_recommended?: boolean;
  requirements?: string;
  runtime?: string;
  fit?: "good" | "slow" | "heavy" | string;
  target_device?: "cuda" | "cpu" | string;
  fit_notice?: string;
  official_url?: string;
  mirror_url?: string;
}

export interface AsrDownloadStatus {
  state: "downloading" | "done" | "error" | string;
  done_bytes: number;
  total_bytes: number;
  error?: string;
}

export interface AsrCloudPreset {
  id: string;
  name: string;
  base_url: string;
  key_env: string;
  key: KeyStatus;
}

export interface SettingsResponse {
  modules: Array<{ id: string; name: string; state: "available" | "planned" | string; detail: string }>;
  sources: {
    inputs: InputSourceStatus[];
    mic: { enabled: boolean; auto_start?: boolean; device: string; status: MicStatus | null };
    merge: { enabled: boolean; min_similarity: number };
    network: { enabled: boolean; path: string };
    phone: { path: string; requires: string };
    esp32: { enabled: boolean; setup_path: string };
  };
  asr: {
    provider: "local" | "cloud" | string;
    model: string;
    language: string;
    models: AsrModelInfo[];
    hardware?: HostHardwareInfo;
    active_device?: "cuda" | "cpu" | string | null;
    downloads: Record<string, AsrDownloadStatus>;
    pending: string | null;
    mirror: string;
    mirrors: string[];
    recommended_for_language?: {
      primary: string;
      secondary: string;
      unsupported?: string[];
    };
    language_catalog?: Array<{ code: string; label?: string; label_en?: string }>;
    cloud: {
      provider: string;
      base_url: string;
      model: string;
      consent: boolean;
      configured: boolean;
      key: KeyStatus;
    };
    cloud_presets: AsrCloudPreset[];
  };
  llm: {
    enabled: boolean;
    provider: string;
    base_url: string;
    model: string;
    is_local: boolean | null;
    consent: boolean;
    consented: string[];
    key: KeyStatus;
    presets: LlmPreset[];
    default: string;
    context_window?: number;
    output_tokens?: number;
    fallback?: LlmFallbackConfig;
    existing_endpoints?: ExistingEndpointInfo[];
  };
  tts: { provider: string; cloud_host: string };
  speaker: {
    enabled: boolean;
    threshold: number;
    enrolled: boolean;
    active_model_id?: string;
    active_model_name?: string;
    models?: SpeakerModelInfo[];
    segmentation_enabled?: boolean;
    segmentation_ready?: boolean;
    model_state?: string;
  };
  search: { semantic: boolean; min_score: number };
  general: {
    timezone: string;
    summarize_interval_minutes: number;
    audio_hours: number;
    data_dir: string;
    config_path: string;
  };
  summarize?: {
    interval_minutes: number;
    vocabulary: string[];
    focus: string;
    ignore: string;
    window_gap_minutes: number;
    settle_minutes: number;
  };
  env_overrides: string[];
  restart_needed: string[];
  in_container: boolean;
  admin_url: string;
  settings_version?: string;
}

export type MemoryKind = "conversation" | "summary" | "observation" | "profile" | "segment" | "activity";

export interface PolishedTranscriptBlock {
  speaker: string;
  text: string;
  start_segment_id: string;
  end_segment_id?: string;
  segment_ids?: string[];
  started_at?: string;
  ended_at?: string;
  has_audio?: boolean;
  audio_segment_id?: string | null;
}

export interface MemoryDetails {
  decisions?: string[];
  my_todos?: string[];
  their_commitments?: string[];
  where?: string;
  next?: string[];
  scene?: string;
  polished_transcript?: PolishedTranscriptBlock[];
}

export interface MemoryTags {
  topic?: string[];
  person?: string[];
  keyword?: string[];
}

export interface MemorySourceRef {
  name: string;
  kind: string;
}

export interface MemoryItem {
  id: string;
  kind: MemoryKind | string;
  text: string;
  original_text?: string;
  body?: string;
  display_title?: string;
  display_summary?: string;
  source: string;
  source_kind: string;
  sources?: MemorySourceRef[];
  time: string;
  ended?: string;
  edited?: string;
  language?: string;
  confidence?: number;
  speaker?: "me" | "other" | string;
  title?: string;
  details?: MemoryDetails;
  task_keys?: Partial<Record<"my_todos" | "their_commitments", (string | null)[]>>;
  tags?: MemoryTags;
  edited_by?: string;
  speaker_label?: string;
  speaker_confirmed?: boolean;
  needs_refresh?: boolean;
  heard_by?: string[];
  has_audio?: boolean;
  propagation?: PropagationInfo;
}

export interface PropagationSample {
  kind: "fact" | "memory" | "segment" | "insight" | string;
  id: string | number;
  title?: string;
  before: string;
  after: string;
  human_edited: boolean;
}

export interface PropagationSuggestion {
  old_term: string;
  new_term: string;
  counts: {
    memories: number;
    facts: number;
    segments: number;
    insights: number;
    total: number;
    human_edited_total: number;
  };
  samples: PropagationSample[];
}

export interface PropagationBatchResult {
  batch_id: string | null;
  old_term?: string;
  new_term?: string;
  updated: {
    memories?: number;
    facts?: number;
    segments?: number;
    insights?: number;
    voice_samples?: number;
    total: number;
  };
  skipped_human_edited?: number;
}

export interface PropagationInfo {
  batch?: PropagationBatchResult;
  suggestions?: PropagationSuggestion[];
  calibration_queued?: boolean;
}

export interface MemoryEditEntry {
  id: number;
  at: string;
  editor: string;
  reason: string;
  before: {
    title?: string;
    text: string;
    details?: MemoryDetails;
    tags?: MemoryTags;
  };
}

export interface TagCount {
  name: string;
  summary?: string;
  count: number;
  last?: string | null;
}

export interface TagsResponse {
  topics: TagCount[];
  people: TagCount[];
}

export interface SourceCountItem {
  name: string;
  kind: string;
  alias?: string;
  note?: string;
  memories: number;
  segments: number;
  last?: string | null;
}

export interface SourcesResponse {
  sources: SourceCountItem[];
}

export interface DayResponse {
  date: string;
  timezone: string;
  conversations: MemoryItem[];
  summaries: MemoryItem[];
  observations: MemoryItem[];
  activities: MemoryItem[];
  topics: TagCount[];
  people: TagCount[];
  utterances: { me?: number; other?: number };
}

export interface DaysResponse {
  month: string;
  timezone: string;
  days: Record<string, { memories: number; segments: number }>;
}

export interface ConversationResponse {
  memory: MemoryItem;
  transcript: MemoryItem[];
  transcript_truncated?: boolean;
  next_cursor?: string | null;
}

export interface SegmentsResponse {
  items: MemoryItem[];
  has_more: boolean;
}

export interface SyncPolicy {
  history_backfill_days: number;
  sync_on_turn: boolean;
  sync_scheduled: boolean;
  schedule_times: string[];
  sync_profile_auto: boolean;
}

export interface AgentSyncConfig extends SyncPolicy {
  token_name: string;
  custom_prompt_zh: string | null;
  custom_prompt_en: string | null;
  client_sync_state: "unconfigured" | "awaiting_client" | "active" | "error" | string;
  schedule_confirmed_at: string | null;
  last_report_at: string | null;
  last_sync_cursor: string;
  last_sync_note: string;
  initial_full_sync_enabled?: boolean;
  initial_sync_required?: boolean;
  initial_history_backfill_required?: boolean;
  initial_history_backfill_completed_at?: string | null;
  initial_sync_completed_at?: string | null;
  initial_sync_scopes?: string[];
  updated_at: string | null;
}

export interface TokenInfo {
  name: string;
  display_name?: string;
  scopes: string[];
  created_at: string;
  revoked: boolean;
  client: string;
  via: string;
  created_by: string;
  device?: boolean;
  sync_config?: AgentSyncConfig;
}

export interface ConnectionOption {
  via: "local" | "lan" | "tailscale" | "public" | string;
  available: boolean;
  url?: string;
  other_urls?: string[];
  stdio?: boolean;
  warning?: string;
  reason?: string;
  page?: string;
}

export interface ConnectionOptionsResponse {
  options: ConnectionOption[];
  default: string;
}

export interface ConnectionSetupBlock {
  transport?: "mcp" | "skill" | string;
  api_base?: string;
  skill_url?: string;
  skill_repo_url?: string;
  skill_path?: string;
  link?: string;
  path?: string;
  json?: string;
  toml?: string;
  yaml?: string;
  snippet?: string;
  command?: string;
  env_posix?: string;
  env_windows?: string;
  stdio?: string;
  auth_header?: string;
  token_env?: string;
  stdio_command?: string;
  stdio_env?: string;
}

export interface DetectedLocalClient {
  client: string;
  name?: string;
  label?: string;
  detected?: boolean;
  already_configured?: boolean;
  can_auto_write?: boolean;
  supports_skill?: boolean;
  config_path?: string | null;
  skill_dir?: string | null;
  skill_installed?: boolean;
  reason?: string;
}

export interface OnlineClientMeta {
  client: string;
  id?: string;
  label?: string;
  transport?: "mcp" | "skill" | string;
  description?: string;
}

export interface DetectLocalResponse {
  supported: boolean;
  local_clients: DetectedLocalClient[];
  /** 后端 /connections/detect_local 返回的是对象数组(含 client/label/description)。 */
  online_clients?: OnlineClientMeta[];
}

export interface ApplyLocalResponse {
  ok: boolean;
  connection: ConnectionResult;
  applied: {
    config_path?: string | null;
    backup_path?: string | null;
    auto_written?: boolean;
    skill_installed?: boolean;
    skill_path?: string | null;
    warning?: string | null;
    note?: string | null;
  };
}

export interface RemoveLocalResponse {
  ok: boolean;
  client: string;
  removed: {
    config_path?: string | null;
    backup_path?: string | null;
    config_removed?: boolean;
    revoked_tokens?: string[];
    skill_removed?: boolean;
    skill_path?: string | null;
    skill_kept_reason?: string | null;
    note?: string | null;
  };
}

export interface DoctorCheckItem {
  id?: string;
  name: string;
  label?: string;
  status: "ok" | "pass" | "warn" | "fail" | "error" | "skip" | string;
  detail?: string;
  message?: string;
  hint?: string;
  action?: string;
  action_hash?: string;
  page?: string;
}

export interface DoctorReport {
  ok?: boolean;
  summary?: {
    ok?: number;
    warn?: number;
    fail?: number;
    error?: number;
  };
  checks: DoctorCheckItem[];
}

export interface ConnectionResult {
  name: string;
  token: string;
  client: string;
  via: string;
  url: string;
  scopes: string[];
  setup: ConnectionSetupBlock;
  clients: Record<string, ConnectionSetupBlock>;
  sync_config?: AgentSyncConfig;
  generated_prompt?: { zh: string; en: string };
  prompt: { zh: string; en: string };
  notes: string[];
  mcp_stdio?: string;
  mcp_http: string;
}

export interface ConnectionDetailResponse {
  verification?: { active: boolean; local_config_written: boolean; first_success: string | null; capabilities: string[] };
  name: string;
  client: string;
  via: string;
  scopes: string[];
  created_at: string;
  created_by: string;
  sync_config: AgentSyncConfig;
  generated_prompt: { zh: string; en: string };
  prompt: { zh: string; en: string };
  llm_is_cloud?: boolean;
}

export interface ConnectionUpdateResponse {
  ok: boolean;
  name: string;
  scopes: string[];
  sync_config: AgentSyncConfig;
  generated_prompt: { zh: string; en: string };
  prompt: { zh: string; en: string };
}

export interface DeviceInfo {
  device_id: string;
  name: string;
  state: "pending" | "approved" | string;
  approved: boolean;
  created_at: string;
  approved_at: string | null;
  last_seen_at: string | null;
  recording_http?: boolean;
}

export interface TailscaleStatus {
  installed: boolean;
  running: boolean;
  mode: "off" | "serve" | "funnel" | string;
  url: string | null;
  dns_name?: string;
  port?: number | null;
  free_ports?: number[];
  funnel_allowed?: boolean;
  error?: string;
}

export interface AccessStatus {
  port: number;
  host: string;
  lan_enabled: boolean;
  network_enabled: boolean;
  host_locked: boolean;
  in_container: boolean;
  lan_addresses: string[];
  lan_urls: Array<{ ip: string; base?: string; ws: string; ota: string }>;
  docker_lan_url: string;
  docker_lan_locked: boolean;
  tailscale: TailscaleStatus;
  desktop_bases: Array<{ url: string; via: string }>;
  public_url: string;
  require_access_token: boolean;
  https_url: string | null;
  phone_url: string | null;
  xiaozhi_enabled?: boolean;
  xiaozhi_setup_bases: string[];
  esp32_cache_minutes: number;
  esp32_cache_max_minutes: number;
  esp32_cache_locked: boolean;
  restart_needed: string[];
}

export interface SpeakerModelInfo {
  id: string;
  label: string;
  size_mb: number;
  dim: number;
  recommended: boolean;
  summary: string;
  languages: string;
  downloaded: boolean;
  active: boolean;
}

export interface VoiceSample {
  id: number;
  label: string;
  created_at: string;
  person: string;
  source: string;
  model?: string;
  compatible?: boolean;
}

export interface VoiceRecording {
  id: number;
  source: string;
  started_at: string;
  duration_s: number;
  voice_only: boolean;
}

export interface VoiceDeviceItem {
  name: string;
  kind: "macos" | "windows" | "xiaozhi" | string;
  online: boolean;
  via: string;
}

export interface PendingVoiceprint {
  id: number;
  audio_id: number;
  audio_available?: boolean;
  source: string;
  device_kind: string;
  duration_s: number;
  status?: string;
  created_at: string;
  has_vector: boolean;
  origin?: string;
  suggested_person?: string;
  evidence?: string;
  confidence?: number;
  anonymous?: string;
  memory_id?: number;
  confirmed_person?: string;
}

export interface VoiceStatus {
  enrolled: boolean;
  created_at: string | null;
  samples: VoiceSample[];
  compatible_samples?: number;
  total_samples?: number;
  devices: string[];
  device_items?: VoiceDeviceItem[];
  active_captures: Record<string, string>;
  pending_voiceprints?: PendingVoiceprint[];
  sample_text?: string;
  recordings: VoiceRecording[];
  max_samples: number;
  threshold: number;
  enabled: boolean;
  enroll_command: string;
  min_seconds: number;
  active_model_id?: string;
  active_model_name?: string;
  models?: SpeakerModelInfo[];
  segmentation_enabled?: boolean;
  segmentation_ready?: boolean;
  model_state?: string;
}

export interface OrganizeQueueItem {
  id: string;
  kind: string;
  label: string;
  target?: string | null;
  trigger: "manual" | "auto" | string;
  status: "queued" | "running" | "paused" | "cancelling" | "completed" | "failed" | "cancelled" | string;
  paused: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  detail?: string | null;
  error?: string | null;
}

export interface OrganizeQueueState {
  max_concurrency: number;
  running: number;
  queued: number;
  paused: number;
  all_paused: boolean;
  items: OrganizeQueueItem[];
}

export interface OrganizeStatus {
  pending: number;
  materials_pending?: number;
  materials_failed?: number;
  materials_paused?: boolean;
  refresh_pending: number;
  last_attempt_at?: string | null;
  last_success_at?: string | null;
  error?: "model" | "processing" | null;
  busy: boolean;
  enabled: boolean;
  queue?: OrganizeQueueState;
}

export interface SearchSettings {
  custom?: boolean;
  state: "off" | "ready" | "downloading" | "error" | "missing" | "unavailable" | string;
  enabled: boolean;
  indexed?: number;
  total?: number;
  done_bytes?: number;
  total_bytes?: number;
  error?: string;
}

export interface AutostartStatus {
  windows_install?: string;
  supported: boolean;
  installed: boolean;
  running: boolean;
  log_file?: string;
}

export interface AdminLogEntry {
  at: string;
  actor: string;
  action: string;
  detail: string;
}

export interface AudioDevice {
  name: string;
  value?: string;
  default?: boolean;
}

export interface AskMessage {
  role: "user" | "assistant";
  content: string;
}

export interface CitationItem {
  id: string;
  kind?: string;
  title?: string;
  time?: string | null;
  source?: string | null;
}

export interface CommitmentItem {
  memory_id: string;
  category: "my_todos" | "their_commitments" | "decisions" | "next" | string;
  item_key: string;
  text: string;
  done: boolean;
  updated_at?: string | null;
  updated_by?: string;
  review?: { status: "completed" | "superseded"; evidence_id: string } | null;
  memory_kind: string;
  memory_title?: string | null;
  time: string;
  source?: string;
  source_kind?: string;
  sources?: MemorySourceRef[];
  people?: string[];
}

export interface CommitmentsResponse {
  items: CommitmentItem[];
  total: number;
  has_more: boolean;
  counts: { open: number; done: number };
}

export interface BackupItem {
  name: string;
  bytes: number;
  modified_at: string;
  kind: "auto" | "migration" | "manual" | string;
}

export interface TrashItem {
  id: number;
  kind: "memory" | "segment" | string;
  original_id: string;
  title: string;
  preview: string;
  memory_kind: string;
  source: string;
  source_kind: string;
  occurred_at: string;
  deleted_at: string;
  deleted_by: string;
}

export interface TrashResponse {
  items: TrashItem[];
  total: number;
  has_more: boolean;
}

export interface AskResponse {
  answer: string;
  pending_delete?: { ids: string[]; count?: number; summary?: string } | null;
  pending_range?: { since: string; until: string; counts?: Record<string, number> } | null;
}

export interface ArchivePreview {
  scopes: string[];
  memories: number;
  segments: number;
  voiceprints: number;
  settings: string[];
  endpoints: Record<string, string>;
  cloud: string[];
  settings_error: string;
}

export interface ArchiveImportResult {
  ok: boolean;
  memories?: number;
  segments?: number;
  voiceprints?: number;
  already_imported?: boolean;
  settings_error?: string;
  restart_needed?: string[];
}

export interface PhoneAddResult {
  ok: boolean;
  name: string;
  url: string;
  qr: string;
}

export interface IngestResult {
  queued_segments: number;
  transcript_date: string | null;
  queued: boolean;
  filename: string;
}

export interface LiveEventsSnapshot {
  status?: StatusResponse;
  organize?: OrganizeStatus;
  asr_downloads?: Record<string, AsrDownloadStatus>;
  search?: SearchSettings;
}

export interface ProjectDecisionHistoryEntry {
  text: string;
  source: string;
  status: string;
  valid_from: string;
  valid_until: string | null;
  sources?: Array<{ source: string; at: string }>;
}

export interface ProjectDecision {
  key: string;
  text: string;
  status: "active" | "conflict" | "superseded" | string;
  source: string;
  valid_from: string;
  valid_until: string | null;
  sources?: Array<{ source: string; at: string }>;
  history?: ProjectDecisionHistoryEntry[];
}

export type ProjectStatus = "active" | "paused" | "done" | "archived";

export interface ProjectOrigin {
  device: string;
  sources: string[];
}

export interface WorkProject {
  id: number;
  slug: string;
  name: string;
  display_name?: string;
  sources?: string[];
  devices?: string[];
  origins?: ProjectOrigin[];
  repo_fingerprint: string;
  workspace_paths: string[];
  aliases: string[];
  goal: string;
  status: ProjectStatus | string;
  stage: string;
  current_summary: string;
  latest_summary?: string;
  display_summary?: string;
  where_to_resume: string;
  decisions: ProjectDecision[];
  completed: string[];
  blockers: string[];
  next_steps: string[];
  last_client: string;
  last_occurred_at: string | null;
  needs_organize: boolean;
  organized_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkUpdateMergedSource {
  source: string;
  device?: string;
  client_type?: string;
  at?: string;
  ingested_at?: string;
  event_id?: string;
}

export interface WorkUpdate {
  id: number;
  project_id: number | null;
  source_name: string;
  client_type: string;
  device?: string;
  event_id: string;
  session_id: string;
  turn_id: string;
  report_kind: "checkpoint" | "turn" | "digest" | "handoff" | string;
  title: string;
  summary: string;
  display_title?: string;
  display_summary?: string;
  stage: string;
  goal: string;
  decisions: Array<{ key?: string; text: string; supersedes?: string }>;
  completed: string[];
  blockers: string[];
  resolved_blockers: string[];
  next_steps: string[] | null;
  where: string;
  occurred_at: string;
  occurred_at_source: "client" | "ingested_fallback" | string;
  ingested_at: string;
  is_backfill: boolean;
  memory_id: string | null;
  merged_sources: WorkUpdateMergedSource[];
  organized_at: string | null;
}

export interface ProjectMergeRecord {
  id: number;
  source_name: string;
  target_name: string;
  merged_at: string;
  undone_at: string | null;
  can_undo: boolean;
}

export interface ProjectMergeSuggestion {
  id: number;
  source_project: WorkProject;
  target_project: WorkProject;
  confidence: number;
  reason: string;
  status: "pending" | "accepted" | "dismissed" | string;
  created_at: string;
  resolved_at: string | null;
}

export type ProfileFactCategory =
  | "identity"
  | "preference"
  | "workflow"
  | "tech_stack"
  | "constraint"
  | "goal";

export interface ProfileFact {
  id: number;
  category: ProfileFactCategory | string;
  fact_key: string;
  statement: string;
  scope_project_id: number | null;
  status: "active" | "superseded" | "conflict" | "archived" | string;
  confidence: number;
  source_name: string;
  evidence_sources: string[];
  supersedes_id: number | null;
  verified_by_owner: boolean;
  observed_at: string;
  created_at: string;
  updated_at: string;
}

export interface InputRootGrant {
  token_id: number;
  name: string;
  actions: string[];
}

export interface InputRootItem {
  id: string;
  path: string;
  enabled: boolean;
  source_kind: "directory" | "managed" | string;
  asset_count: number;
  event_count: number;
  grants: InputRootGrant[];
}

export interface InputAgentOption {
  token_id: number;
  name: string;
  client: string;
  scopes: string[];
}

export interface InputsOverviewResponse {
  items: InputSourceStatus[];
  roots?: InputRootItem[];
  agents?: InputAgentOption[];
  images_enabled?: boolean;
}

export interface InputRootEventItem {
  id: string;
  version: string;
  kind: "observation" | "inference" | "confirmation" | string;
  processor: string;
  occurred_at: string | null;
  time_basis: string;
  confidence: number | null;
  received_at: string;
  body: string;
  asset_id: string;
  relative_path: string;
  imported_at: string;
  task_state?: string | null;
  task_error?: string | null;
  confirmed?: boolean;
  needs_confirmation?: boolean;
  dimensions?: Record<string, string>;
}

export interface InputRootPendingAsset {
  asset_id: string;
  relative_path: string;
  version: string;
  imported_at: string;
  task_state?: string | null;
  task_error?: string | null;
}

export interface InputRootEventsResponse {
  root_id: string;
  items: InputRootEventItem[];
  pending_assets?: InputRootPendingAsset[];
}

export interface InsightEvidenceRef {
  kind: string;
  id: string | number;
  digest?: string;
}

export interface InsightEvidencePreview {
  kind: string;
  id: string | number;
  label: string;
  text: string;
}

export interface InsightItem {
  id: string;
  kind: string;
  category?: "connection" | "risk" | "opportunity" | "pattern" | string;
  topic_key: string;
  entity_id: number | null;
  summary: string;
  detail: string;
  origin: "observation" | "inference" | "user" | string;
  state: "active" | "confirmed" | "dismissed" | "completed" | "suppressed" | string;
  confidence: number | null;
  evidence_json?: string | InsightEvidenceRef[];
  evidence?: InsightEvidenceRef[];
  evidence_preview?: InsightEvidencePreview[];
  evidence_count?: number;
  reason?: string;
  suppressed_until?: string | null;
  created_at: string;
  updated_at: string;
}

export interface InsightsResponse {
  items: InsightItem[];
  count?: number;
  total?: number;
  next_offset?: number | null;
  available?: boolean;
  last_analyzed_at?: string | null;
  interval_hours?: number;
  model?: string;
}

export interface SessionInfo {
  can_delete_day: boolean;
  can_set_password: boolean;
  password_set: boolean;
}

export interface ManagementInfo {
  server?: { name: string; platform: string };
  name: string;
  scopes: string[];
  owner: boolean;
  mode: string;
  restart_needed: string[];
  manager_scopes: string[];
}

export interface HealthAlertDelivery {
  channel: string;
  attempted_at: number | null;
  received_at: number | null;
  visible_at: number | null;
}

export interface HealthAlert {
  id: number;
  code: string;
  level: number;
  first_at: number;
  last_at: number;
  recovered_at: number | null;
  version: number;
  action?: string | null;
  until_at?: number | null;
  impact: string;
  delivery?: HealthAlertDelivery[];
}

export interface HealthTask {
  name: string;
  success_at: number | null;
  failures: number;
  next_at: number | null;
}

export interface HealthResponse {
  alerts: HealthAlert[];
  more: boolean;
  cursor: number | null;
  storage?: string;
  preparation?: {
    operation_id?: string;
    state?: string;
    reason?: string;
    restart?: string[];
  };
  update_operation?: UpdateStatusResponse["operation"] | null;
  backup_at?: string | null;
  tasks?: HealthTask[];
  summary?: {
    last_attempt_at?: string | null;
    last_success_at?: string | null;
    pending?: number;
  };
  materials?: {
    waiting: number;
    oldest: string | null;
    retry_at: string | null;
    blocked_by?: string;
  };
}

export interface FailedMaterialSample {
  id: number;
  source_type: string;
  occurred_at: string | null;
  retry_at: string | null;
  version: number;
}

export interface FailedMaterialsResponse {
  pending: number;
  done: number;
  failed: number;
  ignored: number;
  failed_samples: FailedMaterialSample[];
}

export interface OrganizeRetryResponse {
  operation_id: string;
  material_id: number;
  state: "queued" | "running" | "completed" | "failed" | "unavailable" | string;
  replayed: boolean;
}

export interface FeatureComponentState {
  model_state?: "ready" | "downloading" | "failed" | "local_missing" | "missing";
  selected: boolean;
  reason?: "off" | "explicit" | "auto" | "scene" | "dependency" | string;
  installed: boolean;
  extra: string;
  state?: "off" | "missing_runtime" | "unconfigured" | "standby" | "running" | "degraded" | "error" | string;
  last_error?: string;
  recovery?: string;
  configured?: boolean;
  loaded?: boolean;
  worker?: boolean;
  enabled?: boolean;
}

export interface FeaturePreparePlan {
  selected?: string[];
  removed?: string[];
  changes: Record<string, unknown>;
  semantic: boolean;
  missing: string[];
  extras: string[];
  download_bytes: number | null;
  free_bytes: number;
  outbound: string[];
  restart: string[];
  models: string[];
  docker: boolean;
  instructions?: string;
  settings_version: string;
  version: string;
}

export interface FeaturePrepareJob {
  current_model?: string;
  failed_models?: string[];
  models?: string[];
  extras?: string[];
  removed?: string[];
  operation_id?: string;
  version?: string;
  settings_version?: string;
  args?: { scenes?: string[]; enabled?: string[]; disabled?: string[]; semantic?: boolean };
  restart?: string[];
  state?: "queued" | "preparing" | "applying" | "completed" | "cancelled" | "interrupted" | "failed" | string;
  reason?: string;
  restart_needed?: string[];
  applied_version?: string;
  cancel_requested?: boolean;
}

export interface RouteFallbackInfo {
  configured: boolean;
  local: boolean;
  host: string;
  model: string;
  provider?: string;
  base_url?: string;
  consent?: boolean;
  same_endpoint?: boolean;
  has_key?: boolean;
  key_hint?: string;
  context_window?: number;
  output_tokens?: number;
}

export interface RouteInfo {
  configured: boolean;
  local: boolean;
  host: string;
  model: string;
  shared?: boolean;
  provider?: string;
  base_url?: string;
  consent?: boolean;
  same_endpoint?: boolean;
  has_key?: boolean;
  context_window?: number;
  output_tokens?: number;
  fallback?: RouteFallbackInfo;
}

export interface FeatureState {
  scenes: string[];
  enabled: string[];
  disabled?: string[];
  narrators: string[];
  insights: boolean;
  recommended?: Record<string, string[]>;
  requires?: Record<string, string[]>;
  devices: Array<{ id: string; name: string }>;
  components: Record<string, FeatureComponentState>;
  routes: Record<string, RouteInfo>;
  desired_routes?: Record<string, RouteInfo>;
  effective_scenes?: string[];
  restart_required?: boolean;
  settings_version?: string;
  preparation?: FeaturePrepareJob;
}

export interface AgentGrantItem {
  name: string;
  client: string;
  scopes: string[];
  created_by_me: boolean;
  sync_policy: SyncPolicy;
  version: string;
  expires_at: string | null;
  paused_until: string | null;
  project_restricted: boolean;
}

export interface GeneralUpdateResponse {
  ok?: boolean;
  restart_needed?: string[];
  settings_version: string;
  desired: SettingsResponse["general"];
  effective: SettingsResponse["general"] | null;
  mode: "serve" | "config_only" | string;
}

export interface OAuthClientItem {
  client_id: string;
  client_name: string;
  redirect_uris: string[];
  grant_types: string[];
  response_types: string[];
  token_endpoint_auth_method: string;
  scope: string;
  source: "manual" | "dynamic";
  created_by?: string;
  created_at: string;
  active_tokens: number;
  token_names: string[];
}

export interface OAuthClientCreateResponse {
  client_id: string;
  client_secret: string;
  client_name: string;
  redirect_uris: string[];
  created_by?: string;
  created_at: string;
}
