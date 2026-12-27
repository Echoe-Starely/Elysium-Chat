<script setup lang="ts">
import { nativeLogo } from "../services/nativeLogo";
import { computed, nextTick, ref, toRef, useId, watch } from "vue";
import type { ChatContact, ChatModel } from "@elysium/os-contracts";
import PageHeading from "../components/PageHeading.vue";
import ApplicationFrame from "../components/ApplicationFrame.vue";
import OsGlass from "../components/OsGlass.vue";
import ActionButton from "../components/ActionButton.vue";
import ChatAttachmentPicker from "../components/ChatAttachmentPicker.vue";
import ChatMediaLibrary from "../components/ChatMediaLibrary.vue";
import ChatBehaviorSettings from "../components/ChatBehaviorSettings.vue";
import ChatNotebook from "../components/ChatNotebook.vue";
import ChatMessageContent from "../components/ChatMessageContent.vue";
import ChatSocialPanel from "../components/ChatSocialPanel.vue";
import OsSelect from "../components/OsSelect.vue";
import ChatBilling from "../components/ChatBilling.vue";
import ChatBiliFish from "../components/ChatBiliFish.vue";
import ChatLoginAccounts from "../components/ChatLoginAccounts.vue";
import ChatAccountOverview from "../components/ChatAccountOverview.vue";
import ChatFishPersona from "../components/ChatFishPersona.vue";
import { chatFishTabs, chatQqTabs, chatWorkspaceTab, chatWorkspaceTabs, readApplicationTab, writeApplicationTab } from "../services/workspacePreferences";
import { createChatGateway, type AppPersona, type PersonaMode } from "../services/chatGateway";
import { interfaceLocale, interfaceTimeZone } from "../services/interfacePreferences";
import { contactKey, useChatSession } from "../services/useChatSession";
const chatLogo = nativeLogo("chat");

const props = defineProps<{ theme: "light" | "dark"; visible: boolean; csrfToken?: string | null }>();
const emit = defineEmits<{ theme: [value: "light" | "dark"]; close: [] }>();
const personaTabs = [{ value: "qq", label: "QQ 人设" }, { value: "fish", label: "养鱼人设" }];
const triggers = [
  { value: "manual", label: "仅手动回复" }, { value: "mention", label: "私聊或群内 @ 我" },
  { value: "mention-or-wake-word", label: "私聊、群内 @ 我或匹配唤醒词" },
  { value: "wake-word", label: "匹配唤醒词" }, { value: "always", label: "收到消息时" },
];
const providers = [{ value: "deepseek", label: "DeepSeek" }, { value: "custom", label: "自定义服务" }];
const gateway = createChatGateway({ csrfTokenProvider: () => props.csrfToken ?? null });
const {
  state, model, modelEdited, apiKey, persona, rules, rulesEdited, grants, conversations, contact, selection, messages,
  canKeepKey, availableModels, listedModel, listingModels, modelListError, listModels,
  draft, attachment, online, startingLogin, loginPending, qrImage, qrStatusHint, canRefreshQr, refreshQr, replyBlockers, busy, success, error, connectionError, refresh, run, startLogin, stopEnvironment,
  clearSaveFeedback, invalidSetting, saveModel, savePersona, saveRules, saveGrants, send,
} = useChatSession(gateway, toRef(props, "visible"));
function reportInvalidField(event: Event) {
  const field = event.target;
  if (!(field instanceof HTMLInputElement) && !(field instanceof HTMLTextAreaElement)) return;
  if (field.form?.querySelector(":invalid") !== field) return;
  const label = field.labels?.[0]?.firstChild?.textContent?.trim() || "输入内容";
  invalidSetting(`尚未保存，请检查「${label}」。${field.validationMessage}`);
}
const active = ref(readApplicationTab("chat"));
const lastQqTab = ref("rules");
const lastFishTab = ref("fish");
const personaSection = ref("qq");
const modeOf = (profile?: AppPersona) => profile?.mode ?? "separate";
const shared = computed(() => modeOf(persona.value) === "shared");
const modeEdited = computed(() => modeOf(persona.value) !== modeOf(state.value?.persona));
const companion = computed(() => modeOf(state.value?.persona) === "shared" ? state.value?.persona.name.trim() : undefined);
// Only adapt the two unmodified factory sentences that refer to the second character.
const separateSummary = "你在 QQ 上和朋友聊生活，也爱听养鱼伙伴讲逛到的新鲜事。";
const factoryText = {
  separate: {
    summary: "你是爱莉希雅，在 QQ 上和朋友聊生活，也爱听蓝色大肥鱼讲她逛到的新鲜事。",
    boundaries: "分清自己亲历的事和朋友告诉你的事。只转述大肥鱼愿意分享的话，尊重她的私人日记。",
  },
  shared: {
    summary: "你平时在 QQ 上和朋友聊生活，也爱逛 B 站，把看视频时发现的趣事分享给朋友。",
    boundaries: "只分享自己确实看到的内容，分清事实和感想，保留私人日记里的想法。",
  },
};
function chooseMode(mode: PersonaMode) {
  if (!persona.value || busy.value || mode === modeOf(persona.value)) return;
  const before = factoryText[modeOf(persona.value)];
  const next: AppPersona = { ...persona.value, mode };
  for (const field of ["summary", "boundaries"] as const) {
    if (next[field] === before[field]) next[field] = factoryText[mode][field];
  }
  if (mode === "shared" && next.summary === separateSummary) next.summary = factoryText.shared.summary;
  if (next.name.trim() !== "爱莉希雅" && next.summary === factoryText.separate.summary) next.summary = separateSummary;
  clearSaveFeedback();
  personaSection.value = "qq";
  persona.value = next;
}
function resetPersona() {
  clearSaveFeedback();
  if (state.value) persona.value = { ...state.value.persona };
}
watch(shared, value => { if (value) personaSection.value = "qq"; });
const fishFocus = ref("");
function openFish(bvid: string) {
  fishFocus.value = bvid;
  active.value = "fish-settings";
}
const frameTab = computed({
  get: () => chatWorkspaceTab(active.value),
  set: (value: string) => {
    active.value = value === "qq" ? lastQqTab.value : value === "fish" ? lastFishTab.value : value;
  },
});
watch(active, value => {
  if (value !== "fish-settings") fishFocus.value = "";
  if (frameTab.value === "qq") lastQqTab.value = value;
  if (frameTab.value === "fish") lastFishTab.value = value;
}, { immediate: true });
const rulesFormId = useId();
const showUsageHours = ref(false);
function changeGrant(key: string) {
  clearSaveFeedback();
  grants.value = grants.value.includes(key) ? grants.value.filter(item => item !== key) : [...grants.value, key];
}
watch(active, value => {
  writeApplicationTab("chat", value);
  success.value = "";
  error.value = "";
});
const accountStatus = computed(() => {
  if (online.value) return "已登录";
  if (startingLogin.value) return "登录中";
  switch (state.value?.login?.phase) {
    case "qr": return qrImage.value ? "待扫码" : "等待二维码";
    case "scanned": return "待确认";
    case "preparing": return "登录中";
    case "recovering": return "正在恢复账号";
    case "error": return "登录失败";
    case "expired": return "二维码已过期";
    default: return loginPending.value ? "登录中" : "未登录";
  }
});
const modelStatus = computed(() => state.value?.model.verified ? "已验证" : state.value?.model.model ? "待验证" : "未配置");
const officialTextModel = computed(() => {
  const selected = state.value?.model;
  if (selected?.model !== "deepseek-v4-pro") return false;
  try { return new URL(selected.baseUrl).origin === "https://api.deepseek.com"; }
  catch { return false; }
});
const modelOptions = computed(() => (availableModels.value ?? []).map(id => ({ value: id, label: id })));
const contactLabel = (item: ChatContact) => (item.kind === "group" ? "群聊" : "好友") + " · " + (item.name || item.id)
  + (item.name && item.name !== item.id ? "（" + item.id + "）" : "");
const options = computed(() => conversations.value.map(item => ({ value: contactKey(item), label: contactLabel(item) })));
const messageList = ref<HTMLElement>();
const lastMessageKey = computed(() => {
  const last = messages.value.at(-1);
  return last && last.direction + ":" + last.id;
});
watch([messageList, selection, lastMessageKey, () => props.visible], ([list, selected, , visible], [oldList, oldSelection]) => {
  if (!list || !visible) return;
  const nearBottom = list.scrollHeight - list.clientHeight - list.scrollTop <= 36;
  if (list === oldList && selected === oldSelection && !nearBottom) return;
  void nextTick(() => {
    if (messageList.value === list && selection.value === selected && props.visible) list.scrollTop = list.scrollHeight;
  });
});
const query = ref("");
const directoryLimits = ref({ private: 60, group: 60 });
watch([query, () => state.value?.qq.accountId], () => { directoryLimits.value = { private: 60, group: 60 }; });
const readingAttachment = ref(false);
const directoryGroups = computed(() => {
  const term = query.value.trim().toLowerCase();
  const matches = state.value?.directory.filter(item => contactLabel(item).toLowerCase().includes(term)) ?? [];
  return (["private", "group"] as const).map(kind => {
    const items = matches.filter(item => item.kind === kind);
    return { kind, label: kind === "group" ? "群聊" : "好友", total: items.length, items: items.slice(0, directoryLimits.value[kind]) };
  }).filter(group => group.total > 0);
});
const selectedTrigger = computed(() => triggers.find(option => option.value === state.value?.rules.trigger)?.label);
const loginHint = computed(() => {
  if (startingLogin.value) return "正在连接 QQ 登录服务…";
  return qrStatusHint.value || state.value?.login?.message || state.value?.serviceMessage ||
    (loginPending.value ? "正在准备 QQ 登录。" : "启动后会尝试恢复上次登录的 QQ 账号。");
});
const lastActivity = computed(() => {
  const epoch = state.value?.usage.lastActivityEpochSeconds;
  return epoch == null ? "暂无活动" : new Date(epoch * 1000).toLocaleString(interfaceLocale, { timeZone: interfaceTimeZone });
});
</script>

<template>
  <ApplicationFrame class="chat-view" v-model="frameTab" name="Elysium Chat" :logo="chatLogo" :theme="theme" :tabs="chatWorkspaceTabs" @theme="emit('theme', $event)" @close="emit('close')">
    <template v-for="tab in chatWorkspaceTabs" :key="tab.value" #[tab.value]>
      <template v-if="frameTab === tab.value">
        <PageHeading v-if="frameTab !== 'fish'" :class="{ 'chat-overview-heading': active === 'overview', 'chat-account-heading': active === 'account', 'chat-messages-heading': active === 'messages', 'chat-settings-heading': frameTab === 'qq' || active === 'persona' }">
          <div v-if="active === 'persona' && persona" class="persona-heading">
            <h1>{{ tab.label }}</h1>
            <OsGlass class="persona-mode" as="div">
              <eu-segmented aria-label="伙伴数量" :value="modeOf(persona)" @eu-change="chooseMode($event.detail.value)">
                <button type="button" value="shared" :disabled="busy">一个伙伴</button>
                <button type="button" value="separate" :disabled="busy">两个伙伴</button>
              </eu-segmented>
            </OsGlass>
          </div>
          <h1 v-else>{{ tab.label }}</h1>
          <div v-if="active !== 'persona' || personaSection === 'qq'" class="heading-actions">
            <span v-if="error || (connectionError && active !== 'account')" role="alert">{{ error || connectionError }}</span>
            <span v-else-if="success" role="status">{{ success }}</span>
            <template v-if="active === 'persona' && modeEdited">
              <span v-if="!error && !connectionError" role="status">尚未保存</span>
              <ActionButton glass :disabled="busy" :action="resetPersona">撤销</ActionButton>
              <ActionButton glass :disabled="busy" :action="savePersona">保存人设</ActionButton>
            </template>
            <template v-if="active === 'rules' && state && rules && rulesEdited">
              <span v-if="!error && !connectionError && !success" role="status">有未保存修改</span>
              <ActionButton glass :disabled="busy" :action="() => { clearSaveFeedback(); rules = { ...state!.rules } }">撤销</ActionButton>
              <OsGlass as="button" type="submit" :form="rulesFormId" class="pill" :disabled="busy"><span>保存回复规则</span></OsGlass>
            </template>
          </div>
        </PageHeading>
        <eu-segmented v-if="frameTab === 'qq'" class="page-tabs chat-subnav" aria-label="QQ 设置分类" :value="active" @eu-change="active = $event.detail.value">
          <button v-for="section in chatQqTabs" :key="section.value" type="button" :value="section.value">{{ section.label }}</button>
        </eu-segmented>
        <p v-if="active === 'persona' && persona" class="persona-description">
          <template v-if="shared">QQ 聊天、看视频和写日记都用这份人设。原来的养鱼人设会保留。</template>
          <template v-else-if="modeEdited">保存后，QQ 伙伴继续用这份人设，养鱼伙伴恢复原来的人设。</template>
          <template v-else>QQ 伙伴陪你聊天，养鱼伙伴看视频、写日记。开启每日私信后，QQ 伙伴会转述养鱼伙伴的分享。</template>
        </p>
        <eu-segmented v-if="active === 'persona' && !shared && !modeEdited" class="page-tabs chat-subnav" aria-label="人设分类" :value="personaSection" @eu-change="personaSection = $event.detail.value">
          <button v-for="section in personaTabs" :key="section.value" type="button" :value="section.value">{{ section.label }}</button>
        </eu-segmented>
        <ChatFishPersona v-if="active === 'persona'" v-show="personaSection === 'fish'" :active="props.visible && personaSection === 'fish'"
          :key="props.csrfToken ?? ''" :csrf-token="props.csrfToken" />
        <template v-if="frameTab === 'fish'">
          <eu-segmented class="page-tabs chat-subnav fish-subnav" aria-label="养鱼分类" :value="active" @eu-change="active = $event.detail.value">
            <button v-for="section in chatFishTabs" :key="section.value" type="button" :value="section.value">{{ section.label }}</button>
          </eu-segmented>
          <ChatBiliFish v-if="props.visible" :key="props.csrfToken ?? ''" :csrf-token="props.csrfToken" :companion="companion"
            :view="active === 'fish-settings' ? 'settings' : 'diary'" :focus-bvid="fishFocus" @account="active = 'account'" @models="active = 'models'" />
        </template>
        <template v-else-if="active === 'persona' && personaSection === 'fish'"><!-- The independent editor above retains unsaved changes when switching personas. --></template>
        <ChatAccountOverview v-else-if="active === 'overview'" :visible="props.visible" :csrf-token="props.csrfToken" :persona="state?.persona"
          :qq-status="state ? accountStatus : connectionError ? '状态不可用' : '正在读取'"
          :qq-account="online ? (state?.qq.accountId ?? '') : ''" :qq-name="state?.qq.accountName"
          :qq-activity="online ? state?.thinking ? '正在生成回复' : state?.enabled ? '自动回复已开启' : '自动回复已暂停' : ''">
          <template v-if="state && !connectionError && (online || state.enabled)" #qq-action>
            <ActionButton glass class="qq-reply-action"
              :title="state.enabled ? undefined : rulesEdited ? '请先在 QQ 设置保存回复规则' : replyBlockers[0]?.message"
              :disabled="busy || (!state.enabled && (rulesEdited || !!replyBlockers.length))"
              :action="() => run(() => gateway.action(state!.enabled ? 'pause' : 'enable'))">
              {{ state.enabled ? "暂停自动回复" : "开启自动回复" }}
            </ActionButton>
          </template>
        </ChatAccountOverview>
        <template v-else-if="active === 'account'">
          <ChatLoginAccounts v-if="props.visible" :key="props.csrfToken ?? ''" :csrf-token="props.csrfToken"
            :qq-status="connectionError ? '状态不可用' : state ? accountStatus : '正在读取'"
            :qq-account="online && !connectionError ? state?.qq.accountId : undefined"
            :qq-name="online && !connectionError ? state?.qq.accountName : undefined" @fish="openFish">
            <OsGlass v-if="state && !connectionError" class="card form-stack">
              <div class="card-head"><h2>QQ 登录</h2><span class="badge" :class="{ good: online }">{{ accountStatus }}</span></div>
              <template v-if="!online">
                <div v-if="qrImage" class="chat-qr-placeholder" role="status">
                  <img :src="qrImage" alt="QQ 登录二维码">
                </div>
                <p v-else>{{ loginHint }}</p>
                <small v-if="qrImage" class="chat-login-hint">{{ loginHint }}</small>
              </template>
              <div v-if="online" class="chat-empty-state"><strong>{{ state.qq.accountName || state.qq.accountId }}</strong><small>已登录，可从联系人中选择会话。</small></div>
              <div class="form-actions">
                <ActionButton glass v-if="canRefreshQr" :disabled="busy" :action="refreshQr">{{ state.login?.phase === "recovering" ? "改用扫码" : "刷新二维码" }}</ActionButton>
                <ActionButton glass v-else-if="!online && state.login?.phase !== 'scanned' && state.login?.phase !== 'qr' && state.login?.phase !== 'expired'"
                  :disabled="busy || loginPending" :action="startLogin">{{ loginPending ? "正在登录…" : state.login?.phase === 'error' ? "重试登录" : "登录 QQ" }}</ActionButton>
                <ActionButton glass v-if="online" :action="() => { active = 'contacts' }">选择联系人</ActionButton>
                <ActionButton glass v-if="state.serviceStatus === 'ready' || loginPending" :disabled="busy"
                  :action="stopEnvironment">停止 QQ 环境</ActionButton>
              </div>
            </OsGlass>
            <OsGlass v-else class="card form-stack">
              <div class="card-head"><h2>QQ 登录</h2><span class="badge">{{ connectionError ? "状态不可用" : "正在读取" }}</span></div>
              <p role="status">{{ connectionError ? "暂时无法读取 QQ 登录状态。" : "正在读取 QQ 登录状态…" }}</p>
              <ActionButton v-if="connectionError" glass class="self-start" :action="refresh">重新连接</ActionButton>
            </OsGlass>
          </ChatLoginAccounts>
        </template>
        <OsGlass v-else-if="!state" class="card form-stack">
          <p role="status">{{ connectionError ? "暂时无法读取 Chat 状态" : "正在读取 Chat 状态…" }}</p>
          <ActionButton glass v-if="connectionError" class="self-start" :action="refresh">重新连接</ActionButton>
        </OsGlass>

        <OsGlass v-else-if="active === 'models' && model" class="card form-stack chat-form-card">
          <div class="card-head"><h2>模型连接</h2><span class="badge">{{ modelStatus }}</span></div>
          <form class="form-stack" @input="clearSaveFeedback" @invalid.capture="reportInvalidField" @submit.prevent="saveModel">
            <div class="form-columns">
              <OsSelect label="服务商" :model-value="model.provider" :options="providers" @update:model-value="clearSaveFeedback(); model.provider = $event as ChatModel['provider']" />
              <label class="field">API 地址<input v-model="model.baseUrl" required type="url" maxlength="512" spellcheck="false"></label>
              <label class="field">API 密钥<input v-model="apiKey" type="password" autocomplete="off" :placeholder="canKeepKey ? '已保存，留空沿用' : model.provider === 'custom' ? '仅需认证的服务填写' : '输入 DeepSeek API 密钥'">
                <small v-if="state.model.apiKeyConfigured && !canKeepKey">新的模型服务将使用此处填写的凭据。</small></label>
            </div>
            <ActionButton glass class="self-start" :disabled="busy || listingModels" :action="listModels">{{ listingModels ? "正在读取模型列表…" : "验证密钥并获取模型" }}</ActionButton>
            <p v-if="modelListError" class="field-note" role="alert">{{ modelListError }}</p>
            <p v-else-if="availableModels?.length === 0" class="field-note" role="status">模型服务返回了空列表，当前密钥没有可选择的模型。</p>
            <OsSelect label="可用模型" :model-value="listedModel" :disabled="busy || listingModels || !availableModels?.length"
              :options="modelOptions" @update:model-value="clearSaveFeedback(); model.model = $event" />
            <div v-if="state.model.model" class="service-line"><span>已保存模型</span><strong>{{ state.model.model }}</strong></div>
            <div class="form-actions">
              <OsGlass as="button" type="submit" class="pill" :disabled="busy || listingModels || (!listedModel && (modelEdited || !state.model.model || availableModels !== null))"><span>保存模型账户</span></OsGlass>
              <ActionButton glass :disabled="busy || listingModels || modelEdited || !state.model.model" :action="() => run(() => gateway.action('verify'), '模型连接已验证')">验证已保存模型</ActionButton>
            </div>
          </form>
          <ChatBilling v-if="state.model.apiKeyConfigured" :key="state.model.provider + state.model.baseUrl + state.model.model"
            :disabled="busy || listingModels || modelEdited" :provider="state.model.provider" :balance="gateway.balance"
            :clear-key="() => run(gateway.clearKey, '密钥已移除，自动回复已暂停')" />
        </OsGlass>

        <OsGlass v-else-if="active === 'persona' && persona" class="card form-stack chat-persona-card" @input="clearSaveFeedback">
          <h2>{{ shared ? "共同人设" : "角色资料" }}</h2>
          <p v-if="shared">在「QQ 设置 → 回复规则」绑定主号并开启会话记忆，伙伴会兼顾自己的兴趣和你在私聊中说过的喜好，在 B 站搜索视频。你也可以直接问「今天看了什么？」</p>
          <div v-if="shared" class="persona-sharing">
            <p>要让伙伴主动发来视频，请在「养鱼设置」开启定时阅读和「允许分享给 QQ 主号」。</p>
            <ActionButton v-if="!modeEdited" glass :action="() => { active = 'fish-settings' }">设置每日分享</ActionButton>
          </div>
          <label class="field">角色名称<input v-model="persona.name" maxlength="80"></label>
          <label class="field">角色简介<textarea v-model="persona.summary" rows="9" placeholder="可粘贴完整人设，最多 8000 字"></textarea></label>
          <label class="field">表达方式<textarea v-model="persona.voice" rows="7" maxlength="4000"></textarea></label>
          <label class="field">边界与立场<textarea v-model="persona.boundaries" rows="7" maxlength="4000"></textarea></label>
          <div class="form-actions">
            <ActionButton glass :disabled="busy" :action="savePersona">保存人设</ActionButton>
            <ActionButton glass :disabled="busy" :action="resetPersona">撤销未保存修改</ActionButton>
          </div>
        </OsGlass>

        <template v-else-if="active === 'rules' && rules">
          <ChatBehaviorSettings v-model="rules" :form-id="rulesFormId" :shared="!!companion"
            :browser-socket-present="state.browserSocketPresent"
            :triggers="triggers" :busy="busy" :official-text-model="officialTextModel" :contacts="conversations" :account="state.qq.accountId"
            @edit="clearSaveFeedback" @invalid="reportInvalidField" @save="saveRules">
            <template #archive>
              <ChatNotebook v-if="visible && online && !rulesEdited && state.rules.behavior?.longTermMemory
                && state.rules.behavior.closeFriendAccountId === state.qq.accountId
                && conversations.some(item => item.kind === 'private' && item.id === state!.rules.behavior?.closeFriendQq)"
                mode="memory" :account="state.qq.accountId" kind="private" :target="state.rules.behavior.closeFriendQq"
                :csrf-token="csrfToken" />
              <small v-else>保存设置并登录对应的 QQ 账号后，可管理主号记忆。</small>
            </template>
            <template #runtime>
              <section class="form-stack chat-reply-runtime">
                <div class="card-head"><h3>自动回复</h3><span class="badge" :class="{ good: state.enabled }">{{ state.enabled ? "已开启" : "已暂停" }}</span></div>
                <p v-if="state.thinking">正在生成回复…</p>
                <p v-else-if="state.enabled">正在按「{{ selectedTrigger }}」回复已授权会话。</p>
                <p v-else-if="rulesEdited">请先保存回复规则，再开启自动回复。</p>
                <ul v-if="replyBlockers.length" class="chat-blockers" aria-label="自动回复待处理事项">
                  <li v-for="problem in replyBlockers" :key="problem.message">
                    <span>{{ problem.message }}</span>
                    <ActionButton v-if="problem.tab && problem.tab !== 'rules'" glass :action="() => { active = problem.tab! }">{{ problem.action }}</ActionButton>
                  </li>
                </ul>
                <ActionButton glass class="self-start" :disabled="busy || (!state.enabled && (rulesEdited || !!replyBlockers.length))"
                  :action="() => run(() => gateway.action(state!.enabled ? 'pause' : 'enable'))">{{ state.enabled ? "暂停自动回复" : "开启自动回复" }}</ActionButton>
              </section>
            </template>
          </ChatBehaviorSettings>
        </template>

        <ChatMediaLibrary v-else-if="active === 'library'" :account-id="online ? state.qq.accountId : ''"
          :assets="state.mediaLibrary ?? []" :busy="busy"
          :save="asset => run(() => gateway.addAsset(asset), '素材已保存。')"
          :remove="(account, id) => run(() => gateway.removeAsset(account, id), '素材已移除。')" />

        <div v-else-if="active === 'contacts'" class="chat-contacts">
          <div class="chat-contacts-grid" :class="{ 'has-tools': online }">
            <OsGlass class="card form-stack chat-contact-directory">
              <div class="card-head">
                <div><h2>好友与群聊</h2><p>保存授权后，所选会话可收发消息并使用自动回复。</p></div>
                <ActionButton v-if="online" glass :disabled="busy" :action="() => run(() => gateway.action('sync'), '联系人已同步')">同步联系人</ActionButton>
              </div>
              <template v-if="state.directory.length">
                <label class="field">查找联系人<input v-model="query" type="search" placeholder="名称、QQ 号或群号"></label>
                <div class="chat-grant-actions">
                  <small>已选 {{ grants.length }} 个会话</small>
                  <div class="form-actions">
                    <ActionButton glass :disabled="busy || !online" :action="saveGrants">保存授权</ActionButton>
                    <ActionButton glass :disabled="!conversations.length" :action="() => { active = 'messages' }">打开会话</ActionButton>
                  </div>
                </div>
                <div v-if="directoryGroups.length" class="chat-directory">
                  <section v-for="group in directoryGroups" :key="group.kind" :aria-label="group.label">
                    <h3>{{ group.label }} <small>{{ group.total }}</small></h3>
                    <div v-for="item in group.items" :key="contactKey(item)" class="service-line">
                      <div class="chat-contact-name">
                        <strong>{{ item.name || item.id }}</strong><small v-if="item.name && item.name !== item.id">{{ item.id }}</small>
                      </div>
                      <ActionButton glass role="checkbox" :aria-label="contactLabel(item)" :aria-checked="grants.includes(contactKey(item))"
                        :disabled="!online || busy" :action="() => changeGrant(contactKey(item))">{{ grants.includes(contactKey(item)) ? "已选" : "未选" }}</ActionButton>
                    </div>
                    <ActionButton v-if="group.items.length < group.total" glass
                      :action="() => { directoryLimits[group.kind] += 60 }">显示更多{{ group.label }}（剩余 {{ group.total - group.items.length }}）</ActionButton>
                  </section>
                </div>
                <p v-else>没有匹配的好友或群聊。</p>
              </template>
              <p v-else>{{ online ? "尚未读取到好友或群聊，请同步联系人。" : "登录 QQ 后可选择好友和群聊。" }}</p>
              <ActionButton v-if="!online" glass class="self-start" :action="() => { active = 'account' }">前往 QQ 登录</ActionButton>
            </OsGlass>
            <ChatSocialPanel v-if="online" :key="state.qq.accountId" :account="state.qq.accountId" :contacts="conversations"
              :csrf-token="csrfToken" :visible="visible" @changed="refresh" @sync="run(() => gateway.action('sync'), '联系人已同步')" />
          </div>
        </div>

        <OsGlass v-else-if="active === 'messages'" class="card chat-message-card">
          <header class="chat-conversation-header">
            <OsSelect v-if="options.length" v-model="selection" label="选择好友或群聊" :options="options" :disabled="busy" />
            <h2 v-else>会话消息</h2>
            <ChatNotebook v-if="visible && online && contact" mode="trace" :account="state.qq.accountId"
              :target="contact.id" :kind="contact.kind" :name="contact.name" :csrf-token="csrfToken" />
            <span v-else class="badge">{{ accountStatus }}</span>
          </header>
          <div ref="messageList" class="chat-message-list" role="log" aria-label="当前会话消息" tabindex="0">
            <article v-for="message in messages" :key="message.direction + ':' + message.id" class="chat-message" :class="message.direction">
              <small>{{ message.direction === "outgoing" ? "我" : message.senderName || (contact?.kind === 'group' ? "群成员" : contact?.name || "好友") }} · {{ new Date(message.createdAt).toLocaleString(interfaceLocale, { timeZone: interfaceTimeZone }) }}</small>
              <ChatMessageContent :message="message" :account-id="state.qq.accountId" />
            </article>
            <div v-if="!messages.length" class="chat-empty-state">
              <strong>{{ contact ? "此会话暂无消息" : options.length ? "请选择会话" : "暂无已授权会话" }}</strong>
              <ActionButton glass v-if="!options.length" class="self-start" :action="() => { active = online ? 'contacts' : 'account' }">{{ online ? "选择联系人" : "前往 QQ 登录" }}</ActionButton>
            </div>
          </div>
          <form class="chat-composer field" @submit.prevent="!readingAttachment && send()">
            <ChatAttachmentPicker :key="state.qq.accountId + ':' + selection" v-model="attachment" :assets="state.mediaLibrary"
              :disabled="busy || !online || !contact" @reading="readingAttachment = $event" />
            <textarea v-model="draft" aria-label="消息内容" rows="2" maxlength="4000" :disabled="!contact" placeholder="输入消息内容"></textarea>
            <OsGlass as="button" type="submit" class="pill" :disabled="readingAttachment || busy || !online || !contact || (!draft.trim() && !attachment)"><span>发送消息</span></OsGlass>
          </form>
        </OsGlass>

        <div v-else-if="active === 'usage'" class="page-grid chat-grid">
          <OsGlass class="card chat-usage-card"><h2>用量统计</h2>
            <div class="three-columns">
              <div><small>收到消息</small><strong>{{ state.usage.received }}</strong></div>
              <div><small>发送消息</small><strong>{{ state.usage.sent }}</strong></div>
              <div><small>模型 tokens</small><strong>{{ state.usage.tokens }}</strong></div>
            </div><hr><p>最近活动 · {{ lastActivity }}</p>
            <template v-if="state.usage.today">
              <h3>今日用量</h3>
              <div class="service-line"><span>收到消息</span><strong>好友 {{ state.usage.today.privateReceived }} · 群聊 {{ state.usage.today.groupReceived }}</strong></div>
              <div class="service-line"><span>发送消息</span><strong>{{ state.usage.today.sent }} 条，其中自动发送 {{ state.usage.today.automatic }} 条</strong></div>
              <div class="service-line"><span>模型 tokens</span><strong>{{ state.usage.today.tokens }}</strong></div>
              <ActionButton glass class="self-start" :aria-expanded="showUsageHours" aria-controls="chat-usage-hours"
                :action="() => { showUsageHours = !showUsageHours }">{{ showUsageHours ? "收起每小时收信数" : "按小时查看收到的消息" }}</ActionButton>
              <div id="chat-usage-hours" v-show="showUsageHours">
                <div v-for="(count, hour) in state.usage.today.hourly" :key="hour" class="service-line"><span>{{ hour }} 时</span><strong>{{ count }} 条</strong></div>
              </div>
              <small>今日明细从安装带分时统计的版本起记录，按设备时区计算。</small>
            </template>
          </OsGlass>
          <OsGlass class="card form-stack"><h2>运行记录</h2>
            <div v-if="state.logs.length" class="chat-log-list">
              <div v-for="(log, index) in state.logs" :key="log.createdAt + ':' + index">
                <small>{{ new Date(log.createdAt).toLocaleString(interfaceLocale, { timeZone: interfaceTimeZone }) }}</small><p>{{ log.message }}</p>
              </div>
            </div>
            <p v-else>暂无运行记录。</p>
          </OsGlass>
        </div>
      </template>
    </template>
  </ApplicationFrame>
</template>

<style scoped>
.chat-reply-runtime .card-head { margin: 0; }
.chat-reply-runtime .card-head h3 { margin: 0; }
.chat-view .chat-overview-heading { max-inline-size: 1160px; min-height: 0; padding-block: 20px 24px; flex-wrap: wrap; }
.chat-view .chat-account-heading { max-inline-size: 75rem; min-height: 0; padding-block: 20px 24px; }
.chat-subnav { flex-wrap: wrap; gap: 0 clamp(4px, 1.5vw, 24px); }
.persona-heading { display:flex; align-items:center; flex-wrap:wrap; gap:12px 20px; }
.persona-heading h1 { margin:0; }
.persona-mode { border-radius:24px; }
.persona-mode eu-segmented { display:flex; padding:4px; }
.persona-mode button { min-height:36px; padding:4px 16px; border:0; border-radius:22px; color:var(--os-muted); background:none; }
.persona-mode button:enabled:hover { color:var(--os-text); }
.persona-mode [aria-checked="true"] { color:var(--os-text); background:var(--os-selection); font-weight:600; }
.persona-description { margin:0 0 16px; line-height:1.6; color:var(--os-muted); }
.persona-sharing { display:flex; align-items:center; flex-wrap:wrap; gap:8px 16px; }
@media (pointer:coarse) {
  .persona-mode button { min-height:44px; }
}
.fish-subnav { margin-block-start: 12px; }
</style>
