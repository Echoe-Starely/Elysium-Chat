<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import OsGlass from "./OsGlass.vue";
import { createChatRequest, type AppPersona } from "../services/chatGateway";

const props = defineProps<{
  visible: boolean;
  csrfToken?: string | null;
  qqStatus: string;
  qqAccount: string;
  qqName?: string;
  qqActivity: string;
  persona?: Pick<AppPersona, "mode" | "name">;
}>();

const biliLabels = {
  idle: "未登录", expired: "二维码已过期", cancelled: "登录已取消", reconnecting: "正在核验",
  error: "登录异常", waiting: "等待扫码", scanned: "等待手机确认", authorized: "已登录",
};
const biliActivities = {
  discovery: "正在找视频", select: "正在找视频", read: "正在看视频",
  summarize: "正在整理观看心得", draft: "正在写互动草稿", diary: "正在写日记",
};
type BiliStatus = { status: Exclude<keyof typeof biliLabels, "authorized"> } |
  { status: "authorized"; uid: string; fishName?: string; stage?: keyof typeof biliActivities };
type Request = ReturnType<typeof createChatRequest>;
const isObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
function isBiliStatus(value: unknown): value is BiliStatus {
  if (!isObject(value) || typeof value.status !== "string" || !Object.hasOwn(biliLabels, value.status)) return false;
  return value.status !== "authorized" ||
    (typeof value.uid === "string" && /^[1-9]\d{0,19}$/.test(value.uid) &&
      (value.fishName === undefined || typeof value.fishName === "string") &&
      (value.stage === undefined || typeof value.stage === "string" && Object.hasOwn(biliActivities, value.stage)));
}

const foreground = ref(!document.hidden);
function updateVisibility() { foreground.value = !document.hidden; }
onMounted(() => document.addEventListener("visibilitychange", updateVisibility));
onBeforeUnmount(() => document.removeEventListener("visibilitychange", updateVisibility));

function poll<T>(read: (request: Request) => Promise<T>) {
  const status = shallowRef<T | null>();
  watch([() => props.visible && foreground.value, () => props.csrfToken], ([visible, token], _, cleanup) => {
    status.value = undefined;
    if (!visible || !token) return;
    const controller = new AbortController();
    const request = createChatRequest({
      csrfTokenProvider: () => token,
      fetcher: (input, init) => fetch(input, {
        ...init, signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8_000)]),
      }),
    });
    let timer: ReturnType<typeof setTimeout>;
    cleanup(() => { controller.abort(); clearTimeout(timer); });
    async function refresh() {
      const result = await read(request).catch(() => null);
      if (controller.signal.aborted) return;
      status.value = result;
      timer = setTimeout(refresh, 4_000);
    }
    void refresh();
  }, { immediate: true });
  return status;
}

const bili = poll(request => request("/bilibili-auth", { op: "overview" }, isBiliStatus));

const biliLogin = computed(() => bili.value ? biliLabels[bili.value.status] : bili.value === null ? "状态不可用" : "正在读取");
const biliAccount = computed(() => bili.value?.status === "authorized" ? bili.value : undefined);
const biliActivity = computed(() => {
  const account = biliAccount.value;
  if (!account) return "";
  const name = props.persona && (props.persona.mode === "shared" ? props.persona.name : account.fishName);
  return (name?.trim() || "") + (account.stage ? biliActivities[account.stage] : "正在休息");
});
</script>

<template>
  <div class="chat-platform-accounts">
    <OsGlass as="section" class="card chat-platform-account">
      <div class="card-head">
        <h2>QQ 账户</h2><span class="badge" :class="{ good: qqAccount }" role="status">{{ qqStatus }}</span>
      </div>
      <p v-if="qqAccount" class="account-identity">{{ qqName || `QQ ${qqAccount}` }}</p>
      <div v-if="qqActivity || $slots['qq-action']" class="account-reply">
        <p v-if="qqActivity" class="account-activity" role="status">{{ qqActivity }}</p>
        <slot name="qq-action" />
      </div>
    </OsGlass>
    <OsGlass as="section" class="card chat-platform-account">
      <div class="card-head">
        <h2>B 站账户</h2><span class="badge" :class="{ good: biliAccount }" role="status">{{ biliLogin }}</span>
      </div>
      <p v-if="biliAccount" class="account-identity">UID {{ biliAccount.uid }}</p>
      <p class="account-activity" role="status">{{ biliActivity }}</p>
    </OsGlass>

  </div>
</template>

<style scoped>
.chat-platform-accounts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  max-inline-size: 1160px;
}
.chat-platform-account { display: flex; flex-direction: column; gap: 8px; min-inline-size: 0; }
.chat-platform-account .card-head { margin: 0 0 4px; flex-wrap: wrap; gap: 8px 12px; }
.chat-platform-account .card-head h2 { margin: 0; }
.chat-platform-account p { margin: 0; overflow-wrap: anywhere; }
.account-identity { color: var(--os-muted); }
.account-activity:empty { display: none; }
.account-reply { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: 8px 12px; }
.account-reply :deep(.qq-reply-action) { margin-inline-start: auto; max-inline-size: 100%; }
@media (max-width: 800px) {
  .chat-platform-accounts { grid-template-columns: minmax(0, 1fr); gap: 12px; }
}
</style>
