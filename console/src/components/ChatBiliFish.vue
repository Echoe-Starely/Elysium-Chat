<script lang="ts">
// Keep an unconfirmed start id across navigation within the current administrator session.
let pendingRun: { session: string; uid: string; id: string } | undefined;
let pendingDraft: { session: string; uid: string; bvid: string; id: string } | undefined;
let pendingDiary: { session: string; uid: string; date: string; id: string } | undefined;
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import ActionButton from "./ActionButton.vue";
import OsCheckbox from "./OsCheckbox.vue";
import OsGlass from "./OsGlass.vue";
import ChatBiliDrafts from "./ChatBiliDrafts.vue";
import ChatBiliDay from "./ChatBiliDay.vue";
import ChatBiliRelay from "./ChatBiliRelay.vue";
import { createChatRequest, ChatRequestError, type AppPersona } from "../services/chatGateway";
import { actionIssue, actionKinds, actionLabels, publicationLabels, biliFishGateway, diaryClockGateway, emptyActions, evidenceLink, fishMessages as messages, missingDrafts, validDiaryClock,
  newFishRequestId, readFishName, readingSteps, scheduleIssue, stamp, type FishActions, type FishCommand, type FishReady, type FishRecord,
  type FishSchedule, type FishSettings } from "../services/chatBiliFish";
import { interfaceLocale, interfaceTimeZone } from "../services/interfacePreferences";

const props = defineProps<{ view: "diary" | "settings"; csrfToken?: string | null; focusBvid?: string; persona?: Pick<AppPersona, "mode" | "name"> }>();
const emit = defineEmits<{ account: []; models: [] }>();
// Mount each view on first use and retain the journal location and form drafts when switching.
const visited = reactive({ diary: false, settings: false });
watch(() => props.view, view => { visited[view] = true; }, { immediate: true });
const transport = createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null });
const companion = computed(() => props.persona?.mode === "shared" ? props.persona.name.trim() : undefined);
const fishName = ref("");
const partnerName = computed(() => companion.value || fishName.value || "伙伴");
const separate = computed(() => props.persona && props.persona.mode !== "shared");
watch([() => props.csrfToken, separate], async ([token, useFishPersona], _, onCleanup) => {
  fishName.value = "";
  if (!token || !useFishPersona) return;
  let active = true;
  onCleanup(() => { active = false; });
  const name = await readFishName(transport).catch(() => "");
  if (active) fishName.value = name;
}, { immediate: true });
const call = biliFishGateway(transport);
const diaryClock = diaryClockGateway(transport);
const savedDiaryTime = ref("");
const diaryTime = ref("");
const diaryClockBusy = ref(false);
const diaryClockProblem = ref("");
const diaryClockSaved = ref(false);
let diaryClockRevision = 0;
const canSaveDiaryTime = computed(() => Boolean(savedDiaryTime.value && !diaryClockBusy.value &&
  validDiaryClock(diaryTime.value) && diaryTime.value !== savedDiaryTime.value));
async function updateDiaryClock(time?: string) {
  if (time !== undefined && !canSaveDiaryTime.value) return;
  const turn = ++diaryClockRevision;
  diaryClockBusy.value = true;
  diaryClockProblem.value = "";
  diaryClockSaved.value = false;
  try {
    const saved = await diaryClock(time);
    if (turn !== diaryClockRevision) return;
    if (time !== undefined && saved.time !== time) throw new Error("Diary clock confirmation differs");
    savedDiaryTime.value = diaryTime.value = saved.time;
    diaryClockSaved.value = time !== undefined;
  } catch {
    if (turn === diaryClockRevision) diaryClockProblem.value = time === undefined
      ? "暂时无法读取写日记时间。" : "写日记时间未确认，请重新读取后核对。";
  } finally {
    if (turn === diaryClockRevision) diaryClockBusy.value = false;
  }
}
watch(() => props.csrfToken, token => {
  diaryClockRevision++;
  savedDiaryTime.value = diaryTime.value = diaryClockProblem.value = "";
  diaryClockBusy.value = diaryClockSaved.value = false;
  if (token) void updateDiaryClock();
}, { immediate: true });
const presets = ["科技", "游戏", "音乐", "动画", "影视", "知识", "生活", "美食", "旅行", "运动"];
const current = ref<FishReady>();
const idle = ref(false);
const selected = ref<string[]>([]);
const custom = ref("");
const excluded = ref("");
const thoughts = ref(false);
const notice = ref("");
const failure = ref("");
const sending = ref(false);
const retryId = ref("");
const openRecord = computed(() => current.value?.records.find(row => row.bvid === props.focusBvid) ?? current.value?.records[0]);
const schedule = ref<FishSchedule>({ enabled: false, windows: [], dailyLimit: 3 });
const scheduleNotice = ref("");
const feedbackNotice = ref<{ bvid: string; message: string }>();
const actions = ref<FishActions>(emptyActions());
const actionNotice = ref("");
const draftNotice = ref<{ bvid: string; requestId?: string; message: string }>();
const retryDraft = ref("");
const retryDiary = ref("");
const diaryNotice = ref("");
let revision = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
// The parent keys this component to the administrator session. Keep drafts only in this instance.
let hiddenDraft: { uid: string; settings: boolean; schedule: boolean; actions: boolean } | undefined;

const stages = { idle: "正在准备", discovery: "读取关注视频", select: "按兴趣筛选", read: "读取视频素材", summarize: "整理摘要和来源", draft: "正在起草互动文案", diary: "正在整理这一天的日记" };
const reading = computed(() => current.value?.job.reading);
const selection = computed(() => current.value?.job.selection);
const retryAt = computed(() => reading.value?.retryAt ?? 0);
const draftIssue = computed(() => {
  const job = current.value?.job;
  const last = job?.reading?.failures.at(-1);
  // Older workers marked the whole job as failed after saving the reading.
  if (!job || last?.step !== "draft" || !last.error.startsWith("model_")) return;
  if (job.status === "done" || (job.status === "error" && job.error === last.error)) return last.error;
});
const jobText = computed(() => {
  const job = current.value?.job;
  if (!job) return "";
  const last = job.reading?.failures.at(-1);
  const step = last ? readingSteps[last.step] + "失败。" : "";
  if (retryAt.value) return step + "预计 " + date(retryAt.value) + " 自动续读。";
  if (draftIssue.value) return "本轮阅读已保存，互动草稿未完成。可在「浏览记录」中单独补写，不占阅读轮数。";
  if (job.trigger === "preview" && job.status === "error") return "互动草稿未完成。" + (messages[job.error] ?? "请稍后重试。");
  if (job.status === "done" && last) {
    return (last.attempt && last.attempt < job.attempted ? "已换片" : "已续读") + "，本轮阅读已结束。";
  }
  switch (job.status) {
    case "idle": return "尚未开始阅读";
    case "running": return stages[job.stage] + (job.attempted ? " · 已尝试 " + job.attempted + " 个视频" : "");
    case "done": return job.trigger === "diary" ? "本次日记整理已结束" : job.trigger === "preview" ? "本次起草已结束" : "本轮阅读已结束";
    case "no_match": {
      const s = job.selection;
      if (!s) return "本轮没有找到合适的阅读内容。";
      if (!s.offered) return "本轮没有获取到候选视频。";
      if (s.seen === s.offered) return "本轮视频都看过或尝试过了。";
      if (s.eligible === 0) return "按排除词、观看记录和反馈筛选后，没有剩余视频。";
      return "模型从 " + s.eligible + " 个候选中没有选出符合兴趣的视频。";
    }
    case "interrupted": return messages.bili_fish_interrupted;
    case "error": return step + (messages[job.error] ?? "本轮阅读失败，可重试。");
  }
});
const modelIssue = computed(() => !!draftIssue.value || current.value?.job.error.startsWith("model_") ||
  failure.value === messages.model_required || failure.value === messages.model_auth);
const locked = computed(() => sending.value || current.value?.job.status === "running");
const taskPending = computed(() => locked.value || !!retryAt.value);
const splitTerms = (value: string) => [...new Set(value.split(/\r?\n/).map(s => s.trim()).filter(Boolean))];
const draft = computed<FishSettings>(() => ({
  interests: [...new Set([...selected.value, ...splitTerms(custom.value)])],
  exclude: splitTerms(excluded.value), thoughts: thoughts.value,
}));
const validation = computed(() => {
  for (const [label, words] of [["兴趣", draft.value.interests], ["排除词", draft.value.exclude]] as const) {
    if (words.length > 12) return label + "最多 12 项。";
    if (words.some(word => [...word].length > 80)) return "每个" + label + "最多 80 个字。";
    if (words.some(word => /[\p{Cc}\p{Cs}]/u.test(word))) return label + "中包含无效字符。";
  }
  return "";
});
function equalSettings(a: FishSettings, b: FishSettings) {
  const same = (x: string[], y: string[]) => x.length === y.length && x.every(word => y.includes(word));
  return a.thoughts === b.thoughts && same(a.interests, b.interests) && same(a.exclude, b.exclude);
}
const preferences = current;
const edited = computed(() => Boolean(preferences.value && !equalSettings(preferences.value.settings, draft.value)));
const scheduleValidation = computed(() => scheduleIssue(schedule.value));
const cleanActions = computed(() => ({ ...actions.value, ownerUid: actions.value.ownerUid.trim(), ownerName: actions.value.ownerName.trim() }));
const actionValidation = computed(() => actionIssue(cleanActions.value));
function equalActions(a: FishActions, b: FishActions) {
  return actionKinds.every(k => a[k] === b[k]) && a.ownerUid === b.ownerUid && a.ownerName === b.ownerName &&
    a.publishComment === b.publishComment && a.publishDanmaku === b.publishDanmaku;
}
const actionsEdited = computed(() => Boolean(current.value?.actions && !equalActions(current.value.actions, cleanActions.value)));
function equalSchedule(a: FishSchedule, b: FishSchedule) {
  return a.enabled === b.enabled && a.dailyLimit === b.dailyLimit && a.windows.length === b.windows.length &&
    a.windows.every(w => b.windows.some(v => w.start === v.start && w.end === v.end && w.wakes === v.wakes));
}
const scheduleEdited = computed(() => Boolean(preferences.value?.schedule && !equalSchedule(preferences.value.schedule, schedule.value)));
const quotaFull = computed(() => Boolean(current.value?.quota && current.value.schedule && current.value.quota.used >= current.value.schedule.dailyLimit));
function editSchedule(value: FishSchedule) {
  schedule.value = { ...value, windows: value.windows.map(window => ({ ...window })) };
}
function edit(settings: FishSettings) {
  selected.value = settings.interests.filter(word => presets.includes(word));
  custom.value = settings.interests.filter(word => !presets.includes(word)).join("\n");
  excluded.value = settings.exclude.join("\n");
  thoughts.value = settings.thoughts;
}
function clearAccount(keepDraft = false) {
  if (!keepDraft) hiddenDraft = undefined;
  else if (current.value) hiddenDraft = { uid: current.value.uid, settings: edited.value, schedule: scheduleEdited.value, actions: actionsEdited.value };
  current.value = undefined;
  idle.value = false;
  retryId.value = "";
  notice.value = "";
  scheduleNotice.value = "";
  feedbackNotice.value = undefined;
  actionNotice.value = "";
  draftNotice.value = undefined;
  retryDraft.value = "";
  retryDiary.value = "";
  diaryNotice.value = "";
  if (!hiddenDraft?.actions) actions.value = emptyActions();
  if (!hiddenDraft?.settings) edit({ interests: [], exclude: [], thoughts: false });
  if (!hiddenDraft?.schedule) editSchedule({ enabled: false, windows: [], dailyLimit: 3 });
}
function date(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(interfaceLocale, { timeZone: interfaceTimeZone });
}

async function update(command: FishCommand) {
  clearTimeout(timer);
  const turn = ++revision;
  if (command.op !== "state") {
    sending.value = true;
    notice.value = "";
    scheduleNotice.value = "";
    feedbackNotice.value = undefined;
    actionNotice.value = "";
    draftNotice.value = undefined;
    diaryNotice.value = "";
  }
  let delay = 30000;
  let expired = false;
  try {
    const reply = await call(command);
    if (turn !== revision) return;
    failure.value = "";
    if (reply.status === "idle") {
      pendingRun = undefined;
      pendingDraft = undefined;
      pendingDiary = undefined;
      if (!idle.value) clearAccount();
      idle.value = true;
      return;
    }
    if (reply.status === "error") {
      const uncertainAccount = ["bili_uid_mismatch", "bili_login_pending", "bili_identity_invalid", "bili_cookie_invalid"].includes(reply.error);
      if (command.op === "state" || uncertainAccount) clearAccount(!uncertainAccount);
      if (command.op === "run" || uncertainAccount) { retryId.value = ""; pendingRun = undefined; }
      if (command.op === "draft" || uncertainAccount) { retryDraft.value = ""; pendingDraft = undefined; }
      if (command.op === "diaryrun" || uncertainAccount) { retryDiary.value = ""; pendingDiary = undefined; }
      failure.value = messages[reply.error] ?? "暂时无法完成阅读操作，请重试。";
      if (command.op === "schedule") scheduleNotice.value = failure.value;
      if (command.op === "actions") actionNotice.value = failure.value;
      if (command.op === "diaryrun" && !uncertainAccount) diaryNotice.value = failure.value;
      if (command.op === "draft" && !uncertainAccount) draftNotice.value = { bvid: command.bvid, message: failure.value };
      if (command.op === "feedback" && !uncertainAccount) feedbackNotice.value = { bvid: command.bvid, message: failure.value };
      if (reply.error === "bili_uid_mismatch" || reply.error === "bili_fish_busy") delay = 500;
      return;
    }
    if (command.op !== "state" && reply.uid !== command.uid) {
      pendingRun = undefined;
      pendingDraft = undefined;
      pendingDiary = undefined;
      clearAccount();
      failure.value = messages.bili_uid_mismatch;
      delay = 500;
      return;
    }
    const switched = current.value?.uid !== reply.uid;
    const restore = command.op === "state" && hiddenDraft?.uid === reply.uid ? hiddenDraft : undefined;
    if (switched) clearAccount(Boolean(restore));
    if (!restore?.settings && (switched || command.op === "settings" || !edited.value)) edit(reply.settings);
    const scheduleSaved = command.op === "schedule" && reply.schedule && equalSchedule(reply.schedule, command.schedule);
    if (reply.schedule && !restore?.schedule && (switched || scheduleSaved || !scheduleEdited.value)) editSchedule(reply.schedule);
    const actionsSaved = command.op === "actions" && reply.actions && equalActions(reply.actions, command.actions);
    if (reply.actions && !restore?.actions && (switched || actionsSaved || !actionsEdited.value)) actions.value = { ...reply.actions };
    hiddenDraft = undefined;
    idle.value = false;
    current.value = reply;
    if (pendingRun && (pendingRun.session !== props.csrfToken || pendingRun.uid !== reply.uid ||
        pendingRun.id === reply.job.requestId || command.op === "run")) pendingRun = undefined;
    retryId.value = pendingRun?.id ?? "";
    if (pendingDraft && (pendingDraft.session !== props.csrfToken || pendingDraft.uid !== reply.uid ||
        pendingDraft.id === reply.job.requestId || command.op === "draft")) pendingDraft = undefined;
    retryDraft.value = pendingDraft?.bvid ?? "";
    if (pendingDiary && (pendingDiary.session !== props.csrfToken || pendingDiary.uid !== reply.uid ||
        pendingDiary.id === reply.job.requestId || command.op === "diaryrun")) pendingDiary = undefined;
    retryDiary.value = pendingDiary?.date ?? "";
    if (command.op === "settings") notice.value = "阅读设置已保存";
    if (command.op === "schedule") scheduleNotice.value = scheduleSaved ? "定时与配额已保存" : "定时设置尚未确认，请刷新后核对。";
    if (command.op === "actions") actionNotice.value = actionsSaved ? "互动设置已保存" : "设置尚未确认，请刷新核对。";
    if (command.op === "diaryrun") diaryNotice.value = reply.job.requestId !== command.requestId
      ? "已检查当天材料，本次没有新增写作任务。" : reply.job.status === "running" ? "正在整理日记。" : "已读取本次日记任务的结果。";
    if (command.op === "draft") {
      draftNotice.value = { bvid: command.bvid, requestId: command.requestId, message: "已刷新互动草稿。" };
    }
    if (draftNotice.value?.requestId === reply.job.requestId && reply.job.trigger === "preview") {
      draftNotice.value.message = reply.job.status === "running" ? "正在生成互动草稿。" : jobText.value;
    }
    if (command.op === "feedback") {
      const saved = reply.feedback ? (reply.feedback[command.bvid] ?? "none") : undefined;
      feedbackNotice.value = { bvid: command.bvid, message: saved !== command.value ? "反馈尚未确认，请刷新。" :
        saved === "none" ? "已撤销阅读偏好" : "已保存阅读偏好" };
    }
    if (reply.job.status === "running") delay = 2000;
    else if (reply.job.reading?.retryAt) delay = Math.max(5000, Math.min(delay, reply.job.reading.retryAt * 1000 - Date.now() + 1000));
  } catch (error) {
    if (turn !== revision) return;
    expired = error instanceof ChatRequestError && (error.status === 401 || error.status === 403);
    if (expired) { pendingRun = undefined; pendingDraft = undefined; pendingDiary = undefined; }
    if (expired || command.op === "state") clearAccount(!expired);
    failure.value = expired ? "请重新登录 Elysium OS。" : command.op === "run"
      ? "本轮请求尚未确认，请重试或刷新任务状态。" : "暂时无法读取或保存养鱼设置，请重试。";
    if (!expired && command.op === "schedule") scheduleNotice.value = "定时设置尚未确认，请刷新后核对。";
    if (!expired && command.op === "draft") draftNotice.value = { bvid: command.bvid, message: "起草请求尚未确认，可重试同一请求。" };
    if (!expired && command.op === "diaryrun") diaryNotice.value = "整理请求尚未确认，可重试同一请求。";
    if (!expired && command.op === "feedback") feedbackNotice.value = { bvid: command.bvid, message: "反馈尚未确认，请刷新后核对。" };
  } finally {
    if (turn === revision) {
      sending.value = false;
      if (!expired) timer = setTimeout(refresh, delay);
    }
  }
}
function refresh() {
  if (!document.hidden && !sending.value && props.csrfToken) void update({ op: "state" });
}
function save() {
  if (current.value && !locked.value && edited.value && !validation.value)
    return update({ op: "settings", uid: current.value.uid, settings: draft.value });
}
function run() {
  if (!current.value || taskPending.value || edited.value || (quotaFull.value && !retryId.value)) return;
  if (!retryId.value || !pendingRun) {
    retryId.value = newFishRequestId();
    pendingRun = { session: props.csrfToken ?? "", uid: current.value.uid, id: retryId.value };
  }
  return update({ op: "run", uid: current.value.uid, requestId: retryId.value });
}
function saveSchedule() {
  if (current.value?.schedule && !sending.value && scheduleEdited.value && !scheduleValidation.value)
    return update({ op: "schedule", uid: current.value.uid, schedule: schedule.value });
}
function writeDiary(date: string) {
  if (!current.value || taskPending.value || (retryDiary.value && retryDiary.value !== date)) return;
  pendingDiary ??= { session: props.csrfToken ?? "", uid: current.value.uid, date, id: newFishRequestId() };
  retryDiary.value = date;
  return update({ op: "diaryrun", uid: current.value.uid, date, requestId: pendingDiary.id });
}
function settleDiary(date: string) {
  if (pendingDiary?.uid === current.value?.uid && pendingDiary?.date === date && pendingDiary.session === props.csrfToken) {
    pendingDiary = undefined;
    retryDiary.value = "";
  }
}
function saveActions() {
  if (current.value?.actions && !sending.value && actionsEdited.value && !actionValidation.value)
    return update({ op: "actions", uid: current.value.uid, actions: cleanActions.value });
}
function generateDrafts(record: FishRecord) {
  const account = current.value;
  if (!account?.actions || record.status === "no_evidence" || taskPending.value || actionsEdited.value ||
      !missingDrafts(record, account.actions).length || (retryDraft.value && retryDraft.value !== record.bvid)) return;
  pendingDraft ??= { session: props.csrfToken ?? "", uid: account.uid, bvid: record.bvid, id: newFishRequestId() };
  retryDraft.value = pendingDraft.bvid;
  return update({ op: "draft", uid: account.uid, bvid: record.bvid, requestId: pendingDraft.id });
}
function setFeedback(bvid: string, value: "more" | "less" | "none") {
  if (current.value?.schedule && current.value.feedback && !sending.value) return update({ op: "feedback", uid: current.value.uid, bvid, value });
}
onMounted(() => { refresh(); document.addEventListener("visibilitychange", refresh); });
onBeforeUnmount(() => { revision++; diaryClockRevision++; clearTimeout(timer); document.removeEventListener("visibilitychange", refresh); });
</script>

<template>
  <div v-if="visited.diary" v-show="props.view === 'diary'" class="fish-diary">
    <ChatBiliDay :key="current?.uid" :account="current" :companion="companion" :partner-name="partnerName"
      :qq-name="separate ? persona?.name.trim() : undefined" :active="props.view === 'diary'" :bili-idle="idle" :bili-error="failure" :diary-time="savedDiaryTime"
      :csrf-token="props.csrfToken" :disabled="taskPending" :retry-date="retryDiary" :notice="diaryNotice" @login="emit('account')"
      @write="writeDiary" @settled="settleDiary" @refresh-account="refresh" />
  </div>
  <div v-if="visited.settings" v-show="props.view === 'settings'" class="chat-grid fish-settings">
    <OsGlass v-if="current" as="section" class="card fish-controls" aria-labelledby="fish-reading-controls">
      <div class="fish-control-status">
        <h2 id="fish-reading-controls">阅读操作</h2>
        <p role="status">{{ jobText }}</p>
        <small v-if="current.job.trigger">最近任务来源 · {{ current.job.trigger === "diary" ? "整理日记" : current.job.trigger === "preview" ? "互动草稿" : current.job.trigger === "scheduled" ? "定时阅读" : "手动开始" }}</small>
        <details v-if="selection" class="reading-report">
          <summary>选片明细 · {{ selection.offered }} 个候选，选中 {{ selection.picked }} 个</summary>
          <p v-if="selection.offered">匹配排除词 {{ selection.excluded }} 个，已看或已尝试 {{ selection.seen }} 个，按反馈过滤 {{ selection.feedback }} 个。剩余 {{ selection.eligible }} 个供模型选择。</p>
          <p v-if="current.settings.interests.length">本轮兴趣搜索使用第 {{ selection.page }} 页。</p>
        </details>
        <details v-if="reading" class="reading-report">
          <summary>阅读详情 · {{ current.job.attempted ? "已尝试 " + current.job.attempted + " 个视频" : "尚未开始读视频" }}<span v-if="reading.retries">，续读 {{ reading.retries }} 次</span></summary>
          <p>{{ reading.date }} 已计入 1 轮，换片和续读不另计。</p>
          <ol v-if="reading.failures.length">
            <li v-for="(item, index) in reading.failures" :key="index">
              {{ item.attempt ? "第 " + item.attempt + " 个视频" : "选片前" }} · {{ readingSteps[item.step] }}失败
              <span v-if="item.error !== 'bili_material_unavailable' && messages[item.error]">（{{ messages[item.error].split(/[，。]/)[0] }}）</span>
            </li>
          </ol>
        </details>
        <p v-if="quotaFull && !retryAt" role="status">今日阅读轮数已达上限。</p>
      </div>
      <div class="form-actions">
        <ActionButton glass :disabled="taskPending || edited || (quotaFull && !retryId)" :action="run">{{ retryId ? "重试本轮请求" : "开始一轮" }}</ActionButton>
        <ActionButton glass :disabled="sending" :action="refresh">刷新任务状态</ActionButton>
        <ActionButton v-if="modelIssue" glass :action="() => emit('models')">前往模型账户</ActionButton>
      </div>
    </OsGlass>
    <OsGlass class="card form-stack fish-setup">
        <div class="card-head"><h2>哔哩哔哩阅读</h2><span v-if="current" class="badge good">已授权</span></div>
        <p v-if="!current && !idle && !failure" role="status">正在读取账号设置…</p>
        <template v-if="preferences">
          <p v-if="current">当前 B 站 UID {{ current.uid }}</p>
          <fieldset :disabled="locked" class="fish-interests"><legend>感兴趣的主题</legend>
            <label v-for="topic in presets" :key="topic">
              <OsCheckbox><input v-model="selected" type="checkbox" :value="topic"></OsCheckbox>
              {{ topic }}
            </label>
          </fieldset>
          <div class="fish-reading-words">
            <label class="field">自定义兴趣（每行一项）<textarea v-model="custom" rows="3" :disabled="locked"></textarea></label>
            <label class="field">排除词（每行一项）<textarea v-model="excluded" rows="3" :disabled="locked"></textarea></label>
          </div>
          <label>
            <OsCheckbox><input v-model="thoughts" type="checkbox" :disabled="locked"></OsCheckbox>
            保存私人日记和观看感想
          </label>
          <p v-if="validation" role="alert">{{ validation }}</p>
          <p v-else-if="edited" role="status">有未保存的修改</p>
          <p v-else-if="notice" role="status">{{ notice }}</p>
          <small v-if="retryAt && edited">保存新的阅读设置会取消本轮续读。</small>
          <ActionButton glass class="self-start" :disabled="locked || !edited || !!validation" :action="save">保存阅读设置</ActionButton>
        </template>
        <ActionButton v-if="idle" glass class="self-start" :action="() => emit('account')">前往账号登录</ActionButton>
        <p v-if="failure" role="alert">{{ failure }}</p>
        <ActionButton v-if="!current && failure" glass class="self-start" :disabled="sending" :action="refresh">重新读取设置</ActionButton>
    </OsGlass>
    <OsGlass class="card form-stack fish-schedule">
      <h2>定时与配额</h2>
      <dl v-if="preferences?.schedule && preferences.quota" class="fish-schedule-state">
        <dt>今日用量</dt><dd>{{ preferences.quota.used }} / {{ preferences.schedule.dailyLimit }} 轮 · {{ preferences.quota.date }}</dd>
        <template v-if="current?.schedule"><dt>{{ retryAt ? "本轮预计续读" : "B 站下次定时阅读" }}</dt><dd>{{ retryAt ? date(retryAt) : !current.schedule.enabled ? "定时已关闭" : current.nextAt ? date(current.nextAt) : "暂无已安排的时间" }}</dd></template>
      </dl>
      <div class="fish-diary-clock">
        <div class="fish-setting-line">
          <label class="field">写日记时间（北京时间）
            <input v-model="diaryTime" type="time" step="60" :disabled="diaryClockBusy || !savedDiaryTime" @input="diaryClockSaved = false">
          </label>
          <ActionButton glass :disabled="!canSaveDiaryTime" :action="() => updateDiaryClock(diaryTime)">保存写日记时间</ActionButton>
        </div>
        <small>到点后，等这一天安排的阅读结束，再一起整理小结和日记。</small>
        <p v-if="diaryClockProblem" role="alert">{{ diaryClockProblem }}</p>
        <p v-else-if="diaryClockSaved" role="status">写日记时间已保存。</p>
        <ActionButton v-if="diaryClockProblem" glass class="self-start" :action="() => updateDiaryClock()">重新读取写日记时间</ActionButton>
      </div>
      <div class="fish-platform-schedule">
        <label v-if="current?.schedule">
          <OsCheckbox><input v-model="schedule.enabled" type="checkbox" :disabled="sending"></OsCheckbox>
          启用 B 站定时阅读
        </label>
      </div>
      <template v-if="preferences?.schedule && preferences.quota">
        <small>时段按北京时间，可跨午夜，结束时间可以填写 24:00。</small>
        <div class="fish-time-windows">
          <fieldset v-for="(window, i) in schedule.windows" :key="i" class="fish-window fish-time-window" :disabled="sending">
            <legend class="fish-window-name">时段 {{ i + 1 }}</legend>
            <span aria-hidden="true" class="fish-window-index">{{ i + 1 }}</span>
            <label class="field">开始时间<input v-model.trim="window.start" type="text" autocomplete="off" maxlength="5" placeholder="20:00"></label>
            <label class="field">结束时间<input v-model.trim="window.end" type="text" autocomplete="off" maxlength="5" placeholder="24:00"></label>
            <label class="field">时段轮数<input v-model.number="window.wakes" type="number" min="1" max="12" step="1"></label>
            <button type="button" class="pill" :aria-label="'移除时段 ' + (i + 1)" @click="schedule.windows.splice(i, 1)">移除</button>
          </fieldset>
        </div>
        <button type="button" class="pill self-start" :disabled="sending || schedule.windows.length >= 6"
          @click="schedule.windows.push({ start: '', end: '', wakes: 1 })">添加时段</button>
        <div class="fish-setting-line">
          <label class="field">每日轮数上限<input v-model.number="schedule.dailyLimit" type="number" min="1" max="12" step="1" :disabled="sending"></label>
          <ActionButton glass :disabled="sending || !scheduleEdited || !!scheduleValidation" :action="saveSchedule">保存定时与配额</ActionButton>
        </div>
        <small>每轮开始时计入用量。未选中视频或阅读失败也计 1 轮，换片和续读不另计。</small>
        <p v-if="scheduleValidation" role="alert">{{ scheduleValidation }}</p>
        <p v-else-if="scheduleEdited" role="status">定时与配额有未保存的修改</p>
        <p v-if="scheduleNotice" role="status">{{ scheduleNotice }}</p>
        <template v-if="current?.scheduleError === 'model_required'">
          <p role="alert">定时阅读需要先保存模型账户。</p>
          <ActionButton glass class="self-start" :action="() => emit('models')">配置定时阅读模型</ActionButton>
        </template>
      </template>
    </OsGlass>
    <div class="fish-interactions">
      <OsGlass v-if="current?.actions" class="card form-stack">
        <h2>B 站互动设置</h2>
        <fieldset v-if="current.actions.publishDanmaku !== undefined && current.actions.publishComment !== undefined"
          class="fish-interests" :disabled="sending">
          <legend>公开发表</legend>
          <label>
            <OsCheckbox><input type="checkbox" v-model="actions.publishDanmaku"></OsCheckbox>
            主动发弹幕
          </label>
          <label>
            <OsCheckbox><input type="checkbox" v-model="actions.publishComment"></OsCheckbox>
            主动发评论
          </label>
          <p>开启后，{{ partnerName }}会用当前 B 站账号，自行决定哪些片段值得发弹幕、哪些视频值得留言。</p>
        </fieldset>
        <fieldset class="fish-interests" :disabled="sending">
          <legend>本地草稿</legend>
          <small>草稿格式有误时，最多再请求模型一次。补写不占阅读轮数，也不会发布。</small>
          <label v-for="kind in actionKinds" :key="kind">
            <OsCheckbox><input type="checkbox" v-model="actions[kind]"></OsCheckbox>
            {{ actionLabels[kind] }}
          </label>
        </fieldset>
        <fieldset class="fish-window" :disabled="sending">
          <legend>B 站主号</legend>
          <label class="field">主号 UID<input v-model="actions.ownerUid" type="text" inputmode="numeric" autocomplete="off" placeholder="可留空"></label>
          <label class="field">主号昵称<input v-model="actions.ownerName" type="text" autocomplete="off" placeholder="可留空"></label>
        </fieldset>
        <p v-if="actionValidation" role="alert">{{ actionValidation }}</p>
        <p v-else-if="actionsEdited" role="status">互动设置有未保存的修改</p>
        <p v-else-if="actionNotice" role="status">{{ actionNotice }}</p>
        <ActionButton glass class="self-start" :disabled="sending || !actionsEdited || !!actionValidation" :action="saveActions">保存互动设置</ActionButton>
      </OsGlass>
      <OsGlass v-if="current" class="card form-stack fish-relay">
        <ChatBiliRelay :key="current.uid" :uid="current.uid" :csrf-token="props.csrfToken" :companion="companion"
          :refresh-key="[current.quota?.date, current.job.status, current.job.requestId].join('/')" />
      </OsGlass>
    </div>
    <OsGlass v-if="current" class="card form-stack fish-history">
      <h2>浏览记录</h2><p v-if="!current.records.length">暂无阅读记录。</p>
      <details v-for="record in current.records" :key="record.bvid + ':' + record.cid + ':' + record.createdAt" :open="record.bvid === openRecord?.bvid">
        <summary>{{ record.title }}</summary>
        <div class="form-stack fish-record">
          <small>{{ date(record.createdAt) }} · P{{ record.page }}</small>
          <a :href="record.url" target="_blank" rel="noreferrer">查看视频原页</a>
          <p v-if="record.status === 'no_evidence'">本次阅读缺少可核实的材料，没有生成摘要。</p>
          <template v-else>
            <h3>阅读摘要</h3><p class="fish-prose">{{ record.summary }}</p>
            <template v-if="record.status === 'visual_summary'">
              <h3>取材画面</h3>
              <ul><li v-for="frame in record.frames" :key="frame.at">
                <a :href="evidenceLink(record.url, frame.at, true)" target="_blank" rel="noreferrer">{{ stamp(frame.at) }}</a>
                {{ frame.description }}
              </li></ul>
            </template>
            <template v-else>
              <h3>引用字幕</h3>
              <ul><li v-for="(cue, i) in record.evidence" :key="i">
                <a :href="evidenceLink(record.url, cue.at)" target="_blank" rel="noreferrer">{{ stamp(cue.at) }}–{{ stamp(cue.end) }}</a>
                {{ cue.text }}
              </li></ul>
            </template>
            <template v-if="current.settings.thoughts && record.thought"><h3>私人想法</h3><p class="fish-prose">{{ record.thought }}</p></template>
          </template>
          <template v-if="record.publications">
            <h3>公开互动</h3>
            <p v-if="record.publications.danmaku">弹幕 · {{ publicationLabels[record.publications.danmaku] }}</p>
            <p v-if="record.publications.comment">评论 · {{ publicationLabels[record.publications.comment] }}</p>
          </template>
          <ChatBiliDrafts v-if="current.actions" :record="record" :actions="current.actions" :retry="retryDraft === record.bvid"
            :disabled="taskPending || actionsEdited || Boolean(retryDraft && retryDraft !== record.bvid)"
            :notice="draftNotice?.bvid === record.bvid ? draftNotice.message : ''" @generate="generateDrafts(record)" />
          <fieldset v-if="current.schedule && current.feedback" class="fish-feedback" :disabled="sending">
            <legend>本地阅读偏好</legend>
            <small>用于这个账号下次选片。</small>
            <div class="form-actions">
              <button type="button" class="pill" :aria-pressed="current.feedback[record.bvid] === 'more'"
                @click="setFeedback(record.bvid, 'more')">愿意多看</button>
              <button type="button" class="pill" :aria-pressed="current.feedback[record.bvid] === 'less'"
                @click="setFeedback(record.bvid, 'less')">愿意少看</button>
              <button type="button" class="pill" :disabled="!current.feedback[record.bvid]"
                @click="setFeedback(record.bvid, 'none')">撤销偏好</button>
            </div>
            <p v-if="feedbackNotice?.bvid === record.bvid" role="status">{{ feedbackNotice.message }}</p>
          </fieldset>
        </div>
      </details>
    </OsGlass>
  </div>
</template>

<style scoped>
.fish-platform-schedule { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.fish-platform-schedule { justify-content: space-between; }
.fish-diary, .fish-settings { max-width: 1288px; margin: 22px auto 0; }
.fish-settings { display: grid; grid-template-columns: minmax(0, 1fr); align-items: start; }
.fish-settings > *, .fish-interactions > * { min-width: 0; }
.fish-interactions { display: grid; align-items: start; gap: inherit; }
.fish-settings > .fish-controls { flex-direction: row; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px 24px; }
.fish-control-status { display: grid; gap: 4px; }
.fish-control-status > * { margin: 0; }
.reading-report { font-variant-numeric: tabular-nums; line-height: 1.6; }
.reading-report summary { cursor: pointer; padding-block: 6px; }
.reading-report p, .reading-report ol { margin: 4px 0; }
.reading-report ol { padding-inline-start: 1.5em; }
.fish-reading-words, .fish-setting-line { display: grid; gap: 12px; }
.fish-reading-words > .field, .fish-setting-line > .field { min-inline-size: 0; }
.fish-setting-line { grid-template-columns: minmax(0, 1fr) auto; align-items: end; }
.fish-diary-clock { display: grid; gap: 8px; border-block: 1px solid var(--border, #8886); padding-block: 12px; }
.fish-diary-clock p { margin: 0; }
.fish-diary-clock .field, .fish-setting-line .field, .fish-time-window .field { gap: 4px; }
.fish-time-windows { display: grid; gap: 8px; }
.fish-time-windows:empty { display: none; }
@media (min-width: 900px) {
  .fish-settings {
    grid-template-columns: minmax(0, 7fr) minmax(0, 6fr);
    grid-template-rows: max-content max-content minmax(0, 1fr);
    grid-template-areas: "setup schedule" "interactions schedule" "history schedule";
  }
  .fish-settings:has(> .fish-controls) {
    grid-template-rows: max-content max-content max-content minmax(0, 1fr);
    grid-template-areas: "controls controls" "setup schedule" "interactions schedule" "history schedule";
  }
  .fish-settings > .fish-controls { grid-area: controls; }
  .fish-setup { grid-area: setup; }
  .fish-schedule { grid-area: schedule; }
  .fish-interactions { grid-area: interactions; }
  .fish-history { grid-area: history; }
  .fish-reading-words { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.fish-relay :deep(.relay-section) { padding-block-start: 0; border-top: 0; }
.fish-interests { display: flex; flex-wrap: wrap; gap: .5rem 1.25rem; margin: 0; padding: 0; border: 0; }
.fish-interests legend { margin-bottom: .5rem; }
.fish-interests label { white-space: nowrap; }
.fish-interests p { flex-basis: 100%; margin: 0; }
.fish-settings summary { cursor: pointer; font-weight: 600; }
.fish-record { padding-block: .75rem; }
.fish-record ul { padding-inline-start: 1.4rem; }
.fish-record li + li { margin-top: .45rem; }
.fish-prose { white-space: pre-wrap; overflow-wrap: anywhere; }
.fish-window, .fish-feedback { min-width: 0; margin: 0; padding: 0; border: 0; }
.fish-window { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr)); gap: .65rem; align-items: end; }
.fish-window legend, .fish-feedback legend { font-weight: 600; margin-bottom: .4rem; }
.fish-window input { width: 100%; min-width: 0; }
.fish-time-window {
  grid-template-columns: 1.25rem repeat(2, minmax(0, 1fr)) minmax(4rem, .8fr) auto;
  gap: 8px;
}
.fish-time-window .pill { padding-inline: 12px; }
.fish-window-index { align-self: center; margin-block-start: 1.45em; color: var(--os-muted); font-variant-numeric: tabular-nums; }
.fish-window-name { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.fish-time-window .field { font-size: .875rem; }
.fish-time-window input { font-size: 1rem; font-variant-numeric: tabular-nums; padding-inline: 10px; }
.fish-schedule-state { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 12px; margin: 0; }
.fish-schedule-state dt { color: var(--os-muted); }
.fish-schedule-state dd { margin: 0; font-variant-numeric: tabular-nums; }
.fish-feedback .form-actions { margin-top: .4rem; }
.fish-feedback [aria-pressed="true"] { outline: 2px solid currentColor; outline-offset: -2px; font-weight: 700; }
@media (max-width: 520px) {
  .fish-time-window { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; }
  .fish-window-index { grid-column: 1 / -1; margin-block-start: 0; }
  .fish-setting-line { grid-template-columns: minmax(0, 1fr); justify-items: start; }
  .fish-setting-line > .field { width: 100%; }
  .fish-schedule-state { grid-template-columns: minmax(0, 1fr); gap: 4px; }
  .fish-schedule-state dd:not(:last-child) { margin-block-end: 4px; }
}
</style>
