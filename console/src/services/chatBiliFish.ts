import type { createChatRequest } from "./chatGateway";

export interface FishSettings {
  interests: string[];
  exclude: string[];
  thoughts: boolean;
}
export interface FishWindow { start: string; end: string; wakes: number }
export interface FishSchedule { enabled: boolean; windows: FishWindow[]; dailyLimit: number }
export const actionKinds = ["comment", "share", "mention"] as const;
export type ActionKind = typeof actionKinds[number];
export const actionLabels = { comment: "视频评论", share: "动态分享", mention: "@ 主号提醒" };
export interface FishActions {
  comment: boolean; share: boolean; mention: boolean; ownerUid: string; ownerName: string;
  publishComment?: boolean; publishDanmaku?: boolean;
}
export const publicationLabels = { chosen: "待发表", skipped: "这次略过", sent: "已发表", unknown: "发送结果待核实", failed: "未能发表" };
export interface FishDraft { kind: ActionKind; text: string; refs: number[]; ownerUid: string; ownerName: string }
export const emptyActions = (): FishActions => ({ comment: false, share: false, mention: false, ownerUid: "", ownerName: "" });
export const readingSteps = {
  discovery: "查找候选视频", select: "筛选视频", detail: "视频详情读取", subtitle: "字幕读取",
  frames: "视频取帧", summarize: "生成摘要", validation: "摘要校验", account: "账号核验",
  draft: "起草互动文案", storage: "读写记录",
} as const;
interface ReadingReport {
  date: string;
  retries: number;
  retryAt: number;
  failures: Array<{ attempt: number; step: keyof typeof readingSteps; error: string }>;
}
export interface FishJob {
  status: "idle" | "running" | "done" | "no_match" | "error" | "interrupted";
  stage: "idle" | "discovery" | "select" | "read" | "summarize" | "draft" | "diary";
  requestId: string;
  attempted: number;
  error: string;
  trigger?: "" | "manual" | "scheduled" | "preview" | "diary";
  reading?: ReadingReport;
  selection?: {
    offered: number; excluded: number; seen: number; feedback: number;
    eligible: number; picked: number; page: number;
  };
}
export interface FishRecord {
  bvid: string;
  page: number;
  cid: string;
  title: string;
  url: string;
  createdAt: number;
  status: "summarized" | "visual_summary" | "no_evidence";
  summary: string;
  thought: string;
  evidence: Array<{ at: number; end: number; text: string }>;
  frames?: Array<{ at: number; sha256: string; description: string }>;
  drafts?: FishDraft[];
  skippedDrafts?: FishDraft[];
  publications?: Partial<Record<"comment" | "danmaku", keyof typeof publicationLabels>>;
}
export interface FishReady {
  status: "ready";
  uid: string;
  settings: FishSettings;
  job: FishJob;
  records: FishRecord[];
  feedback?: Partial<Record<string, "more" | "less">>;
  actions?: FishActions;
  schedule?: FishSchedule;
  quota?: { date: string; used: number };
  nextAt?: number;
  scheduleError?: "" | "model_required";
}
export type FishResponse = FishReady | { status: "idle" } | { status: "error"; error: string };
export interface DiaryPart { text: string; refs: string[] }
export type DiaryStatus = "collecting" | "waiting_for_reading" | "ready";
interface VideoImpression {
  bvid: string;
  thought: string;
  publications: NonNullable<FishRecord["publications"]>;
}
export interface FishDiary {
  companion?: string;
  status: "diary"; uid: string; date: string; count: number; privateEnabled: boolean; question: string; pending?: boolean;
  diaryStatus?: DiaryStatus;
  sources: { bvid: string; page: 1; title: string; url: string }[];
  impressions?: VideoImpression[];
  summary: DiaryPart | null; publicDiary: DiaryPart | null; privateDiary: DiaryPart | null; reply: DiaryPart | null;
}
type DiaryResponse = FishDiary | Exclude<FishResponse, FishReady>;
export interface FishRelay {
  status: "ready"; date: string; enabled: boolean; canEnable: boolean;
  phase: "empty" | "previous" | "available" | "writing" | "draft" | "sent" | "unconfirmed" | "failed"; text: string;
}
type RelayCommand = { op: "state" | "preview"; uid: string } | { op: "settings"; uid: string; enabled: boolean };
export type FishCommand = { op: "state" } | { op: "settings"; uid: string; settings: FishSettings } |
  { op: "run"; uid: string; requestId: string; bvid?: string } |
  { op: "schedule"; uid: string; schedule: FishSchedule } |
  { op: "actions"; uid: string; actions: FishActions } |
  { op: "draft"; uid: string; bvid: string; requestId: string } |
  { op: "diaryrun"; uid: string; date: string; requestId: string } |
  { op: "feedback"; uid: string; bvid: string; value: "more" | "less" | "none" };

export const fishMessages: Record<string, string> = {
  model_required: "请先在「模型账户」保存模型配置，再开始阅读。",
  model_vision_unavailable: "当前模型未接受图片，请在模型账户选择支持图片的模型。",
  model_auth: "模型服务未通过身份验证，请检查模型账户。",
  model_quota: "模型服务额度不足，请检查模型账户。",
  model_rate_limited: "模型服务请求过于频繁，请稍后重试。",
  model_timeout: "模型服务响应超时，请稍后重试。",
  model_unavailable: "模型服务暂不可用，请稍后重试。",
  model_response: "模型返回的内容无法依据本次素材核实，请重试。",
  bili_uid_mismatch: "B 站账号已变更，正在重新读取设置。",
  bili_login_pending: "B 站正在核验登录或等待扫码确认。",
  bili_identity_invalid: "暂时无法核验 B 站 UID，请刷新账号状态。",
  bili_cookie_invalid: "B 站登录凭据失效，请重新登录哔哩哔哩。",
  bili_network: "暂时无法连接哔哩哔哩，请稍后重试。",
  bili_response_invalid: "哔哩哔哩返回了无法识别的结果，请稍后重试。",
  bili_material_unavailable: "视频素材暂不可用，请稍后重试。",
  bili_read_busy: "正在读取其他 B 站内容，请稍后重试。",
  bili_fish_busy: "已有阅读任务在运行，请等待本轮结束。",
  bili_fish_interrupted: "上一次阅读中断，可重新开始一轮。",
  bili_daily_limit: "今日阅读轮数已达上限。",
  bili_feedback_record: "这条内容已不在当前浏览记录中，请刷新。",
  bili_draft_record: "这条日记暂时无法生成草稿。请刷新记录，旧版画面日记需要重新阅读。",
  bili_draft_disabled: "请先选择至少一种互动草稿并保存。",
  bili_storage: "暂时无法读写该账号的阅读记录，请重试。",
};
export function newFishRequestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}
export function evidenceLink(url: string, at: number, exact = false) {
  const source = new URL(url);
  source.searchParams.set("t", String(exact ? at : Math.floor(at)));
  return source.href;
}
export function stamp(at: number) {
  const ms = Math.round(at * 1000);
  const fraction = String(ms % 1000).padStart(3, "0").replace(/0+$/, "");
  return Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000) % 60).padStart(2, "0") + (fraction ? "." + fraction : "");
}

const object = (x: unknown): x is Record<string, unknown> => x !== null && typeof x === "object" && !Array.isArray(x);
const id = (x: unknown): x is string => typeof x === "string" && /^[1-9][0-9]{0,19}$/.test(x);
const text = (x: unknown, max: number): x is string => typeof x === "string" && [...x].length <= max &&
  !/[\p{Cc}\p{Cs}]/u.test(x);
const code = (x: unknown): x is string => typeof x === "string" && /^[a-z0-9_]{1,64}$/.test(x);
const terms = (x: unknown): x is string[] => Array.isArray(x) && x.length <= 12 &&
  x.every(term => text(term, 80) && term.trim());
const integer = (x: unknown, min: number, max: number): x is number =>
  typeof x === "number" && Number.isSafeInteger(x) && x >= min && x <= max;
function validOwner(uid: unknown, name: unknown) {
  return (uid === "" && name === "") || (id(uid) && text(name, 40) && Boolean(name.trim()));
}
export function actionIssue(actions: FishActions) {
  return validOwner(actions.ownerUid, actions.ownerName) ? "" : "请同时填写主号 UID 和昵称，或将两项留空。UID 为 1 至 20 位正整数，昵称最多 40 个字。";
}
function validActions(x: unknown): x is FishActions {
  return object(x) && actionKinds.every(k => typeof x[k] === "boolean") && validOwner(x.ownerUid, x.ownerName)
    && ["publishComment", "publishDanmaku"].every(k => x[k] === undefined || typeof x[k] === "boolean");
}
function copiesSubtitle(record: FishRecord, comment: string) {
  if (record.status !== "summarized") return false;
  const normalize = (value: string) => value.normalize("NFKC").trim().replace(/\p{White_Space}+/gu, " ");
  const normalizedComment = normalize(comment);
  return record.evidence.some(cue => {
    const line = normalize(cue.text).replace(/^[ "'“”‘’「」『』。！？!?.,，；;：:、…]+|[ "'“”‘’「」『』。！？!?.,，；;：:、…]+$/gu, "");
    const han = line.match(/[\u3400-\u9fff]/g)?.length ?? 0;
    const latin = line.match(/[a-z]/gi)?.length ?? 0;
    return (han >= 12 || (line.split(" ").length >= 6 && latin >= 24)) && normalizedComment.includes(line);
  });
}
export function missingDrafts(record: FishRecord, actions: FishActions) {
  const done = new Set([...(record.drafts ?? []), ...(record.skippedDrafts ?? [])].map(r => r.kind));
  const comment = record.drafts?.find(item => item.kind === "comment");
  if (actions.comment && comment && copiesSubtitle(record, comment.text)) done.delete("comment");
  return actionKinds.filter(k => actions[k] && !done.has(k));
}
function validDrafts(record: Record<string, unknown>, total: number) {
  const seen = new Set<string>();
  for (const field of ["drafts", "skippedDrafts"]) {
    const items = record[field];
    if (items === undefined) continue;
    if (!Array.isArray(items) || items.length > 3 || (!total && items.length)) return false;
    for (const item of items) {
      if (!object(item) || !actionKinds.some(k => k === item.kind) || seen.has(String(item.kind)) ||
          !text(item.text, field === "drafts" ? 300 : 120) || !item.text.trim() ||
          !Array.isArray(item.refs) || item.refs.length > 3 || (field === "drafts" && !item.refs.length) ||
          new Set(item.refs).size !== item.refs.length || !item.refs.every(ref => integer(ref, 0, total - 1)) ||
          !validOwner(item.ownerUid, item.ownerName) || (item.kind !== "mention" && item.ownerUid !== "")) return false;
      seen.add(String(item.kind));
    }
  }
  return true;
}
const clock = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
export const validDiaryClock = (value: unknown): value is string => typeof value === "string" && clock.test(value);
function minutes(value: string) { return Number(value.slice(0, 2)) * 60 + Number(value.slice(3)); }
export function scheduleIssue(schedule: FishSchedule): string {
  if (!integer(schedule.dailyLimit, 1, 12)) return "每日轮数上限须为 1 至 12 的整数。";
  if (schedule.windows.length > 6) return "最多可设置 6 个阅读时段。";
  if (schedule.enabled && !schedule.windows.length) return "启用定时阅读前，请添加至少一个时段。";
  const occupied: [number, number][] = [];
  for (const [index, window] of schedule.windows.entries()) {
    const label = "时段 " + (index + 1);
    if (!clock.test(window.start) || !(clock.test(window.end) || window.end === "24:00"))
      return label + " 请填写有效的开始和结束时间，如 20:30。";
    const start = minutes(window.start), end = minutes(window.end);
    if (start === end) return label + " 的开始和结束不能相同。";
    const duration = end > start ? end - start : 1440 - start + end;
    if (!integer(window.wakes, 1, Math.min(12, duration))) return label + " 的轮数须为 1 至 " + Math.min(12, duration) + " 的整数。";
    const pieces: [number, number][] = end > start ? [[start, end]] : [[start, 1440], [0, end]];
    for (const [a, b] of pieces) {
      if (a === b) continue;
      if (occupied.some(([left, right]) => a < right && left < b)) return label + " 与其他时段重叠。";
      occupied.push([a, b]);
    }
  }
  return "";
}
function validSchedule(x: unknown): x is FishSchedule {
  if (!object(x) || typeof x.enabled !== "boolean" || !integer(x.dailyLimit, 1, 12) ||
      !Array.isArray(x.windows) || x.windows.length > 6) return false;
  const windows: FishWindow[] = [];
  for (const w of x.windows) {
    if (!object(w) || typeof w.start !== "string" || typeof w.end !== "string" || !integer(w.wakes, 1, 12)) return false;
    windows.push({ start: w.start, end: w.end, wakes: w.wakes });
  }
  return !scheduleIssue({ enabled: x.enabled, windows, dailyLimit: x.dailyLimit });
}
export function validFishDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const day = new Date(value + "T00:00:00.000Z");
  return Number.isFinite(day.valueOf()) && day.toISOString().slice(0, 10) === value;
}
function validQuota(x: unknown) {
  return object(x) && integer(x.used, 0, 12) && validFishDate(x.date);
}
function diaryProse(value: unknown, max: number) {
  return typeof value === "string" && Boolean(value.trim()) && [...value].length <= max &&
    !/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\p{Cs}]/u.test(value);
}
function validDiaryStatus(value: unknown): value is DiaryStatus | undefined {
  return value === undefined || value === "collecting" || value === "waiting_for_reading" || value === "ready";
}
function validDiary(value: unknown): value is DiaryResponse {
  if (!object(value)) return false;
  if (value.status === "idle") return true;
  if (value.status === "error") return code(value.error);
  if (value.status !== "diary" || !id(value.uid) || !validFishDate(value.date) || !integer(value.count, 0, 36) ||
      (value.companion !== undefined && (!text(value.companion, 80) || !value.companion.trim())) ||
      !validDiaryStatus(value.diaryStatus) ||
      (value.pending !== undefined && typeof value.pending !== "boolean") ||
      !Array.isArray(value.sources) || value.sources.length !== value.count || typeof value.privateEnabled !== "boolean" ||
      !text(value.question, 240) || !value.question.trim() || (!value.privateEnabled && value.privateDiary !== null)) return false;
  const sourceIds = new Set<string>();
  for (const row of value.sources) {
    if (!object(row) || typeof row.bvid !== "string" || !/^BV[A-Za-z0-9]{10}$/.test(row.bvid) || sourceIds.has(row.bvid) ||
        row.page !== 1 || row.url !== `https://www.bilibili.com/video/${row.bvid}/?p=1` || !text(row.title, 240) || !row.title.trim()) return false;
    sourceIds.add(row.bvid);
  }
  if (value.impressions !== undefined) {
    if (!Array.isArray(value.impressions) || value.impressions.length !== sourceIds.size) return false;
    const seen = new Set<string>();
    for (const row of value.impressions) {
      if (!object(row) || typeof row.bvid !== "string" || !sourceIds.has(row.bvid) || seen.has(row.bvid) ||
          !text(row.thought, 400) || (!value.privateEnabled && row.thought !== "") ||
          !validPublications(row.publications)) return false;
      seen.add(row.bvid);
    }
  }
  return ([[value.summary,800],[value.publicDiary,1200],[value.privateDiary,1200],[value.reply,500]] as const).every(([part,max]) =>
    part === null || (object(part) && diaryProse(part.text, max) && Array.isArray(part.refs) && part.refs.length >= 1 &&
      part.refs.length <= 8 && new Set(part.refs).size === part.refs.length && part.refs.every(ref => sourceIds.has(ref))));
}
function validPublications(value: unknown): boolean {
  return object(value) && Object.entries(value).every(([kind, status]) =>
    (kind === "comment" || kind === "danmaku") && typeof status === "string" && Object.hasOwn(publicationLabels, status));
}
function validRecord(x: unknown): x is FishRecord {
  if (object(x) && x.publications !== undefined && !validPublications(x.publications)) return false;
  if (!object(x) || typeof x.bvid !== "string" || !/^BV[A-Za-z0-9]{10}$/.test(x.bvid) || x.page !== 1 ||
      x.url !== `https://www.bilibili.com/video/${x.bvid}/?p=1` || !text(x.title, 240) || !x.title.trim() ||
      typeof x.createdAt !== "number" || !Number.isSafeInteger(x.createdAt) || x.createdAt < 0 ||
      !text(x.summary, 1200) || !text(x.thought, 400) || !Array.isArray(x.evidence) || x.evidence.length > 5) return false;
  if (!id(x.cid)) return false;
  if (x.status === "visual_summary") {
    if (!x.summary.trim() || x.evidence.length || !Array.isArray(x.frames) || x.frames.length < 1 || x.frames.length > 3) return false;
    let previous = -1;
    for (const frame of x.frames) {
      if (!object(frame) || typeof frame.at !== "number" || !Number.isFinite(frame.at) || frame.at < 0 || frame.at > 604800 ||
          frame.at <= previous || typeof frame.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(frame.sha256) ||
          !text(frame.description, 180) || !frame.description.trim()) return false;
      previous = frame.at;
    }
    return validDrafts(x, x.frames.length);
  }
  if (x.frames !== undefined && !(Array.isArray(x.frames) && x.frames.length === 0)) return false;
  if (x.status === "no_evidence") return !x.summary && !x.thought && x.evidence.length === 0 && validDrafts(x, 0);
  return x.status === "summarized" && Boolean(x.summary.trim()) && x.evidence.length > 0 &&
    validDrafts(x, x.evidence.length) && x.evidence.every(cue => object(cue) && typeof cue.at === "number" && typeof cue.end === "number" &&
      Number.isFinite(cue.at) && Number.isFinite(cue.end) && cue.at >= 0 && cue.end >= cue.at &&
      text(cue.text, 300) && cue.text.trim());
}
function validReading(x: unknown, job: Record<string, unknown>, attempted: number): x is ReadingReport {
  return (job.trigger === "manual" || job.trigger === "scheduled") && object(x) && validFishDate(x.date) &&
    integer(x.retries, 0, 4) && integer(x.retryAt, 0, 253402300799) &&
    (!x.retryAt || (x.retries < 4 && job.status === "interrupted")) &&
    Array.isArray(x.failures) && x.failures.length <= 7 && x.failures.every(f =>
      object(f) && integer(f.attempt, 0, attempted) && typeof f.step === "string" &&
      Object.hasOwn(readingSteps, f.step) && code(f.error));
}
function validSelection(s: unknown) {
  return object(s) && integer(s.page, 1, 3) && integer(s.offered, 0, 20)
    && integer(s.seen, 0, 20) && integer(s.feedback, 0, 20) && integer(s.excluded, 0, 20)
    && integer(s.eligible, 0, 20) && integer(s.picked, 0, Math.min(3,s.eligible))
    && s.offered === s.excluded + s.seen + s.feedback + s.eligible;
}
function validResponse(x: unknown): x is FishResponse {
  if (!object(x)) return false;
  if (x.status === "idle") return true;
  if (x.status === "error") return code(x.error);
  if (x.status !== "ready" || !id(x.uid) || !object(x.settings) || !object(x.job)) return false;
  const settings = x.settings, job = x.job;
  const planning = ["schedule", "quota", "nextAt", "scheduleError"].some(key => key in x);
  if (planning && !(validSchedule(x.schedule) && validQuota(x.quota) && integer(x.nextAt, 0, 253402300799) &&
      (x.schedule.enabled || x.nextAt === 0 || (job.trigger === "manual" && job.status === "interrupted")) &&
      (x.scheduleError === "" || x.scheduleError === "model_required") &&
      "trigger" in job && object(x.feedback))) return false;
  return (x.actions === undefined || validActions(x.actions)) && terms(settings.interests) && terms(settings.exclude) && typeof settings.thoughts === "boolean" &&
    ["idle", "running", "done", "no_match", "error", "interrupted"].includes(String(job.status)) &&
    ["idle", "discovery", "select", "read", "summarize", "draft", "diary"].includes(String(job.stage)) &&
    typeof job.attempted === "number" && Number.isInteger(job.attempted) && job.attempted >= 0 && job.attempted <= 3 &&
    (job.reading === undefined || validReading(job.reading, job, job.attempted)) &&
    (job.selection === undefined || ((job.trigger === "scheduled" || job.trigger === "manual") && validSelection(job.selection))) &&
    (job.trigger === undefined || (job.status === "idle" ? job.trigger === "" : ["manual", "scheduled", "preview", "diary"].includes(String(job.trigger)))) &&
    (job.error === "" || code(job.error)) && typeof job.requestId === "string" &&
    (job.status === "idle" ? job.requestId === "" : /^[a-f0-9]{32}$/.test(job.requestId)) &&
    Array.isArray(x.records) && x.records.length <= 20 && x.records.every(validRecord) &&
    ((!planning && x.feedback === undefined) || validFeedback(x.feedback, x.records));
}
function validFeedback(feedback: unknown, records: FishRecord[]) {
  if (!object(feedback)) return false;
  const visible = new Set(records.map(record => record.bvid));
  return Object.entries(feedback).every(([bvid, value]) => visible.has(bvid) && (value === "more" || value === "less"));
}
export function biliFishGateway(request: ReturnType<typeof createChatRequest>) {
  return (command: FishCommand) => request("/bilibili-fish", command, validResponse);
}
export async function readFishName(request: ReturnType<typeof createChatRequest>) {
  const response = await request("/bilibili-fish", { op: "persona" },
    (value: unknown): value is { status: "persona"; profile: { name: string } } =>
      object(value) && value.status === "persona" && object(value.profile) && text(value.profile.name, 40));
  return response.profile.name.trim();
}
export function biliDiaryGateway(request: ReturnType<typeof createChatRequest>) {
  return (uid: string, date?: string) => request("/bilibili-fish", { op: "diary", uid, ...(date ? { date } : {}) }, validDiary);
}
export function diaryClockGateway(request: ReturnType<typeof createChatRequest>) {
  return (time?: string) => request("/bilibili-fish", { op: "diaryclock", ...(time === undefined ? {} : { time }) },
    (value: unknown): value is { status: "diaryclock"; time: string } =>
      object(value) && value.status === "diaryclock" && validDiaryClock(value.time));
}
export function biliRelayGateway(request: ReturnType<typeof createChatRequest>) {
  function valid(value: unknown): value is FishRelay {
    return object(value) && value.status === "ready" && typeof value.enabled === "boolean" && typeof value.canEnable === "boolean" &&
      (value.date === "" || validFishDate(value.date)) && ["empty", "previous", "available", "writing", "draft", "sent", "unconfirmed", "failed"].includes(String(value.phase)) &&
      typeof value.text === "string";
  }
  return (command: RelayCommand) => request("/bilibili-relay", command, valid);
}
