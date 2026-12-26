<script lang="ts">
// An unconfirmed request can be retried after navigating back to the same account.
let visualSession: { token: string; uid: string; requests: Map<string, string> } | undefined;
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ActionButton from "./ActionButton.vue";
import OsGlass from "./OsGlass.vue";
import { ChatRequestError, createChatRequest } from "../services/chatGateway";
import { biliFishGateway, fishMessages, newFishRequestId } from "../services/chatBiliFish";
import { biliLoginGateway, type BiliCommand, type BiliDiscovery, type BiliLogin, type BiliMaterial } from "../services/chatBiliLogin";

const props = defineProps<{ csrfToken?: string | null }>();
const emit = defineEmits<{
  fish: [bvid: string];
  identity: [account: { label: string; uid?: string }];
}>();
const request = createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null });
const gateway = biliLoginGateway(request);
const fish = biliFishGateway(request);
const login = ref<BiliLogin>();
const discovery = ref<BiliDiscovery>();
const parts = ref<Record<string, number>>({});
const material = ref<BiliMaterial>();
const subtitleNotice = ref<{ bvid: string; message: string; existing?: boolean }>();
const busy = ref(false);
const error = ref("");
const clock = ref(Date.now());
const labels = {
  idle: "未登录", waiting: "等待扫码", scanned: "等待手机确认", expired: "二维码已过期",
  cancelled: "登录已取消", authorized: "已登录", reconnecting: "正在核验上次登录", error: "登录暂未完成",
};
const errors: Record<string, string> = {
  bili_uid_mismatch: "扫码账号与已保存的 B 站账号不一致，请使用原账号扫码。",
  bili_network: "暂时无法连接哔哩哔哩，请稍后重试。",
  bili_credential_save: "登录状态保存失败，请重新获取二维码。",
};
const readErrors: Record<string, string> = {
  bili_network: "关注视频读取失败，暂时无法连接哔哩哔哩。请稍后重试。",
  bili_feed_invalid: "关注视频列表格式暂不兼容，请稍后重试。",
  bili_response_invalid: "哔哩哔哩暂未返回有效结果，请稍后重试。",
  bili_read_failed: "暂时无法读取关注视频，请重试。",
};
const statusError = computed(() => login.value?.status === "error"
  ? errors[login.value.error ?? ""] ?? "B 站登录未完成，请重新获取二维码。"
  : "");

const challenge = computed(() => {
  const current = login.value;
  return current?.status === "waiting" || current?.status === "scanned" ? current : undefined;
});
const qr = computed(() => challenge.value && challenge.value.expiresAt * 1000 > clock.value
  ? challenge.value.qrDataUrl : undefined);
const canStart = computed(() => login.value?.status !== "authorized" &&
  login.value?.status !== "reconnecting" && !qr.value);
const statusLabel = computed(() => {
  if (busy.value) return "正在处理…";
  if (challenge.value && !qr.value) return labels.expired;
  if (login.value) return labels[login.value.status];
  return error.value ? "状态不可用" : "正在读取状态…";
});
watch(() => ({
  label: login.value
    ? challenge.value && !qr.value ? labels.expired : labels[login.value.status]
    : error.value ? "状态不可用" : "正在读取",
  uid: login.value?.status === "authorized" ? login.value.uid : undefined,
}), identity => emit("identity", identity), { immediate: true });

watch(() => challenge.value?.expiresAt, (expiresAt, _, onCleanup) => {
  clock.value = Date.now();
  if (expiresAt === undefined) return;
  const timeout = setTimeout(() => { clock.value = Date.now(); },
    Math.min(Math.max(0, expiresAt * 1000 - clock.value), 2147483647));
  onCleanup(() => clearTimeout(timeout));
});

let revision = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
function stopPolling() {
  clearTimeout(timer);
  timer = undefined;
}

async function update(command: BiliCommand) {
  const current = ++revision;
  stopPolling();
  if (command.op !== "status") busy.value = true;
  error.value = "";
  let sessionLost = false;
  try {
    const result = await gateway(command);
    if (current !== revision) return;
    if (command.op === "material" || command.op === "read") {
      subtitleNotice.value = undefined;
      if (result.status === "error" && result.error === "bili_read_busy") {
        const message = "正在读取其他 B 站内容，请稍后再试。";
        if (command.op === "material") subtitleNotice.value = { bvid: command.bvid, message };
        else error.value = message;
        return;
      }
      material.value = undefined;
    }
    if (result.status === "material") {
      if (discovery.value?.uid === result.uid && login.value?.status === "authorized" && login.value.uid === result.uid) {
        material.value = result;
      } else {
        discovery.value = undefined;
        login.value = undefined;
        error.value = "账号状态已变更，请刷新登录状态后重新读取关注视频。";
      }
    } else if (result.status === "read") {
      login.value = { status: "authorized", uid: result.uid };
      discovery.value = result;
      parts.value = {};
    } else if (command.op === "material" && result.status === "error" &&
        !["bili_uid_mismatch", "bili_identity_invalid", "bili_cookie_invalid", "bili_storage"].includes(result.error ?? "")) {
      subtitleNotice.value = { bvid: command.bvid, message: "该分 P 的字幕读取失败，请核对分 P 后重试。" };
    } else if (command.op === "read" && result.status === "error" && result.error && readErrors[result.error]) {
      discovery.value = undefined;
      error.value = readErrors[result.error];
    } else {
      if (result.status !== "authorized" || discovery.value?.uid !== result.uid) discovery.value = undefined;
      login.value = result;
    }
  } catch (cause) {
    if (current !== revision) return;
    if (command.op === "material" || command.op === "read") {
      material.value = undefined;
      subtitleNotice.value = undefined;
    }
    sessionLost = cause instanceof ChatRequestError && (cause.status === 401 || cause.status === 403);
    if (sessionLost || command.op === "status") { login.value = undefined; discovery.value = undefined; }
    if (command.op === "read") discovery.value = undefined;
    if (!sessionLost && command.op === "material") {
      subtitleNotice.value = { bvid: command.bvid, message: "暂时无法读取该分 P 的字幕，请重试。" };
    } else {
      error.value = sessionLost ? "请重新登录 Elysium OS。" :
        command.op === "read" ? "暂时无法读取关注视频，请重试。" : "暂时无法读取 B 站登录状态，请重试。";
    }
  } finally {
    if (current === revision) {
      busy.value = false;
      clock.value = Date.now();
      if (!sessionLost && (challenge.value || login.value?.status === "reconnecting" || login.value?.status === "authorized")) {
        timer = setTimeout(() => void update({ op: "status" }), login.value?.status === "authorized" ? 30000 : 2000);
      } else if (!sessionLost && command.op === "status" && !login.value && !document.hidden) {
        timer = setTimeout(() => void update({ op: "status" }), 8000);
      }
    }
  }
}

watch(() => discovery.value?.uid, () => {
  material.value = undefined;
  subtitleNotice.value = undefined;
  parts.value = {};
});
function changePart(bvid: string, event: Event) {
  parts.value[bvid] = (event.currentTarget as HTMLInputElement).valueAsNumber;
  if (material.value?.bvid === bvid) material.value = undefined;
  if (subtitleNotice.value?.bvid === bvid) subtitleNotice.value = undefined;
}
function canReadPart(bvid: string) {
  const page = parts.value[bvid] ?? 1;
  return !busy.value && Number.isInteger(page) && page >= 1 && page <= 1000;
}
async function readVisual(bvid: string) {
  const part = material.value, token = props.csrfToken;
  if (busy.value || !token || !part || part.bvid !== bvid || part.page !== 1 || part.cues.length ||
      (parts.value[bvid] ?? 1) !== 1 || login.value?.status !== "authorized" ||
      part.uid !== login.value.uid || part.uid !== discovery.value?.uid) return;
  const uid = part.uid;
  if (visualSession?.token !== token || visualSession.uid !== uid) visualSession = { token, uid, requests: new Map() };
  const pending = visualSession.requests;
  const requestId = pending.get(bvid) ?? newFishRequestId();
  pending.set(bvid, requestId);
  const turn = ++revision;
  stopPolling();
  busy.value = true;
  subtitleNotice.value = undefined;
  try {
    const result = await fish({ op: "run", uid, requestId, bvid });
    if (turn !== revision) return;
    pending.delete(bvid);
    if (result.status === "idle" || (result.status === "ready" && result.uid !== uid) ||
        (result.status === "error" && ["bili_uid_mismatch", "bili_identity_invalid", "bili_cookie_invalid", "bili_login_pending"].includes(result.error))) {
      material.value = undefined;
      discovery.value = undefined;
      login.value = result.status === "idle" ? result : undefined;
      error.value = "账号状态已变更，请刷新登录状态后重新读取关注视频。";
    } else if (result.status === "error") {
      subtitleNotice.value = { bvid, message: fishMessages[result.error] ?? "无法开始画面阅读，请重试。" };
    } else if (result.status === "ready" && result.job.requestId === requestId) {
      emit("fish", bvid);
    } else if (result.status === "ready" && result.records.some(row => row.bvid === bvid)) {
      subtitleNotice.value = { bvid, message: "已有阅读记录，本次未开启新任务。", existing: true };
    } else {
      subtitleNotice.value = { bvid, message: "本次画面阅读尚未开始，请刷新任务状态后重试。" };
    }
  } catch (cause) {
    if (turn !== revision) return;
    if (cause instanceof ChatRequestError && (cause.status === 401 || cause.status === 403)) {
      visualSession = undefined;
      discovery.value = undefined;
      login.value = undefined;
      error.value = "请重新登录 Elysium OS。";
    } else {
      subtitleNotice.value = { bvid, message: "尚未确认任务是否开始。再次点击将重试同一请求。" };
    }
  } finally {
    if (turn === revision) {
      busy.value = false;
      if (login.value?.status === "authorized") timer = setTimeout(refreshVisible, 30000);
    }
  }
}
function timestamp(seconds: number) {
  const milliseconds = Math.round(seconds * 1000);
  const minutes = Math.floor(milliseconds / 60000);
  const remainder = String(Math.floor(milliseconds / 1000) % 60).padStart(2, "0");
  const fraction = String(milliseconds % 1000).padStart(3, "0").replace(/0+$/, "");
  return `${minutes}:${remainder}${fraction ? "." + fraction : ""}`;
}
function refreshVisible() {
  if (!document.hidden && !busy.value && props.csrfToken) void update({ op: "status" });
}
onMounted(() => { refreshVisible(); document.addEventListener("visibilitychange", refreshVisible); });
onBeforeUnmount(() => { revision++; stopPolling(); document.removeEventListener("visibilitychange", refreshVisible); });
</script>

<template>
  <OsGlass class="card form-stack">
    <div class="card-head">
      <h2>哔哩哔哩登录</h2>
      <span class="badge" :class="{ good: login?.status === 'authorized' }" role="status">
        {{ statusLabel }}
      </span>
    </div>
    <p v-if="login?.status === 'authorized'">已核验 UID {{ login.uid }}</p>
    <template v-if="qr">
      <img class="bili-qr" :src="qr" alt="哔哩哔哩登录二维码" width="240" height="240" draggable="false">
      <p>{{ login?.status === "scanned" ? "请在哔哩哔哩 App 确认登录。" : "请使用哔哩哔哩 App 扫码。" }}</p>
    </template>
    <div class="form-actions">
      <ActionButton v-if="canStart" glass :disabled="busy || !props.csrfToken" :action="() => update({ op: 'start' })">
        {{ challenge || login?.status === "expired" ? "重新获取二维码" : "获取登录二维码" }}
      </ActionButton>
      <ActionButton v-if="qr && challenge" glass :disabled="busy"
        :action="() => challenge && update({ op: 'cancel', challengeId: challenge.challengeId })">取消扫码</ActionButton>
      <ActionButton v-if="login?.status === 'authorized'" glass :disabled="busy" :action="() => update({ op: 'read' })">读取关注视频</ActionButton>
      <ActionButton v-if="error || login?.status === 'authorized' || login?.status === 'error'" glass :disabled="busy"
        :action="() => update({ op: 'status' })">刷新登录状态</ActionButton>
    </div>
    <p v-if="error || statusError" role="alert">{{ error || statusError }}</p>
    <section v-if="discovery" aria-label="本次发现的关注视频">
      <h3>本次发现的关注视频</h3>
      <p v-if="!discovery.items.length" role="status">本次未发现关注视频。</p>
      <ul v-else>
        <li v-for="item in discovery.items" :key="item.bvid">
          <a :href="item.url" target="_blank" rel="noreferrer">{{ item.title }}</a> · {{ item.author }}
          <div class="form-actions">
            <label class="field">分 P<input type="number" min="1" max="1000" step="1" :value="parts[item.bvid] ?? 1"
              :disabled="busy" @input="changePart(item.bvid, $event)"></label>
            <ActionButton glass :disabled="!canReadPart(item.bvid)"
              :action="() => update({ op: 'material', bvid: item.bvid, page: parts[item.bvid] ?? 1 })">读取字幕</ActionButton>
          </div>
          <p v-if="subtitleNotice?.bvid === item.bvid" :role="subtitleNotice.existing ? 'status' : 'alert'">{{ subtitleNotice.message }}</p>
          <section v-if="material?.bvid === item.bvid" aria-label="分 P 字幕">
            <a :href="material.url" target="_blank" rel="noreferrer">P{{ material.page }} · {{ material.title }}</a>
            <template v-if="!material.cues.length">
              <p role="status">该分 P 暂无可用字幕。</p>
              <template v-if="material.page === 1 && (parts[item.bvid] ?? 1) === 1">
                <ActionButton v-if="subtitleNotice?.bvid === item.bvid && subtitleNotice.existing" glass
                  :action="() => emit('fish', item.bvid)">查看已有阅读记录</ActionButton>
                <template v-else>
                  <ActionButton glass :disabled="busy" :action="() => readVisual(item.bvid)">从画面阅读</ActionButton>
                  <small>启动后占用今日一轮阅读。</small>
                </template>
              </template>
            </template>
            <template v-else>
              <p v-if="material.language">字幕语言 {{ material.language }}</p>
              <ul class="bili-cues">
                <li v-for="(cue, index) in material.cues" :key="index">
                  <span>{{ timestamp(cue.at) }}–{{ timestamp(cue.end) }}</span> {{ cue.text }}
                </li>
              </ul>
            </template>
          </section>
        </li>
      </ul>
    </section>
  </OsGlass>
</template>

<style scoped>
.bili-qr { display: block; max-width: 100%; height: auto; background: white; border-radius: 8px; }
.bili-cues { overflow-wrap: anywhere; }
.bili-cues span { font-variant-numeric: tabular-nums; white-space: nowrap; }
</style>
