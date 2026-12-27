<script setup lang="ts">
import { computed } from "vue";
import type { ChatBehavior, ChatContact, ChatRules, ChatTrigger } from "@elysium/os-contracts";
import ActionButton from "./ActionButton.vue";
import ChatRuleSwitch from "./ChatRuleSwitch.vue";
import OsGlass from "./OsGlass.vue";
import OsSelect from "./OsSelect.vue";

const rules = defineModel<ChatRules>({ required: true });
const props = withDefaults(defineProps<{
  formId: string; triggers: { value: string; label: string }[]; busy: boolean;
  officialTextModel: boolean; account: string; contacts: ChatContact[];
  browserSocketPresent?: boolean; shared?: boolean;
}>(), { browserSocketPresent: undefined });
const emit = defineEmits<{ edit: []; save: []; invalid: [event: Event] }>();
const behavior = computed(() => rules.value.behavior);

const scopes = [["privateReplies", "好友自动回复"], ["groupReplies", "群聊自动回复"]] as const;
const media = [
  ["vision", "理解消息中的图片"], ["readVideos", "读取视频画面"], ["sendImages", "自动选图与发表情"],
  ["webSearch", "联网搜索"], ["readWebPages", "读取消息中的公开网页"],
] as const;
const participation = [
  ["smartGroup", "允许在活跃群聊中插话"], ["continuousReply", "与同一人连续接话（5 分钟）"],
  ["followUp", "允许同轮补充相关话题"],
] as const;
const proactive = [
  ["proactiveFriends", "向已授权好友主动发起话题"], ["proactiveGroups", "在已授权群聊主动发起话题"],
] as const;
const timing = [["replyDelaySeconds", "回复前等待（秒）", 0, 30], ["cooldownSeconds", "同会话冷却（秒）", 0, 3600]] as const;
const groupLimits = [["interjectChance", "插话候选概率（%）", 0, 25], ["interjectInterval", "插话判断间隔（秒）", 60, 3600]] as const;
const splitLimits = [
  ["partChars", "单条字数", 10, 200], ["maxParts", "每轮最多条数", 1, 8], ["partIntervalMs", "分条间隔（毫秒）", 200, 10000],
] as const;
const reasoning = [
  { value: "provider", label: "模型默认" }, { value: "quick", label: "快速" },
  { value: "auto", label: "自动" }, { value: "deep", label: "深入" },
];
const splitting = [
  { value: "lines", label: "按换行" }, { value: "strict", label: "字数上限优先" }, { value: "sentence", label: "完整句子优先" },
];
const mainOptions = computed(() => [
  { value: "", label: "不设置" },
  ...props.contacts.filter(contact => contact.kind === "private")
    .map(contact => ({ value: contact.id, label: contact.name + "（" + contact.id + "）" })),
]);
const main = computed(() => behavior.value?.closeFriendAccountId === props.account ? behavior.value.closeFriendQq : "");
const contactTimes = computed(() => behavior.value?.closeFriendTimes ?? []);
const intervalMinutes = computed(() => behavior.value?.closeFriendIntervalMinutes ?? 0);
const contactMode = computed(() => contactTimes.value.length ? "fixed" : intervalMinutes.value !== 0 ? "interval" : "auto");
const retentionModes = [
  { value: "recent", label: "最近 1,000 条" }, { value: "archive", label: "长期保存私聊文字" },
];
function toggleMemory() {
  const current = rules.value;
  rules.value = { ...current, memory: !current.memory, behavior: current.behavior
    ? { ...current.behavior, longTermMemory: false } : undefined };
  emit("edit");
}
const scheduleModes = [
  { value: "auto", label: "由模型判断" }, { value: "interval", label: "按间隔" }, { value: "fixed", label: "每天固定时间" },
];

function writeRule<K extends keyof ChatRules>(key: K, value: ChatRules[K]) {
  rules.value = { ...rules.value, [key]: value };
  emit("edit");
}
function writeBehavior(patch: Partial<ChatBehavior>) {
  if (behavior.value) writeRule("behavior", { ...behavior.value, ...patch });
}
function setSchedule(mode: string) {
  writeBehavior({ closeFriendTimes: mode === "fixed" ? [""] : [], closeFriendIntervalMinutes: mode === "interval" ? 180 : 0 });
}
function updateTime(index: number, value: string) {
  const times = [...contactTimes.value];
  times[index] = value;
  writeBehavior({ closeFriendTimes: times });
}
function revealInvalid(event: Event) {
  const panel = (event.target as HTMLElement).closest("details");
  if (panel) panel.open = true;
  emit("invalid", event);
}
const enabledMedia = computed(() => media.filter(([key]) => rules.value[key]).length);
const enabledParticipation = computed(() =>
  [...participation, ...proactive].filter(([key]) => behavior.value?.[key]).length);
</script>

<template>
  <form :id="formId" class="chat-rules-form" @input="emit('edit')" @invalid.capture="revealInvalid" @submit.prevent="emit('save')">
    <div class="chat-rules-grid">
      <OsGlass class="card chat-rule-card" aria-label="触发与范围">
        <h2>触发与范围</h2>
        <OsSelect label="触发方式" :model-value="rules.trigger" :options="triggers"
          @update:model-value="writeRule('trigger', $event as ChatTrigger)" />
        <label v-if="rules.trigger === 'wake-word' || rules.trigger === 'mention-or-wake-word'" class="field">唤醒词
          <textarea v-model="rules.wakeWords" class="chat-wake-words" rows="6" :required="rules.trigger === 'wake-word'" maxlength="900"></textarea>
          <small>多个唤醒词用分号（；或 ;）分隔。逗号属于词的一部分。</small>
        </label>
        <div>
          <ChatRuleSwitch v-for="[key, label] in scopes" :key="key" :label="label" :checked="rules[key]" :disabled="busy"
            @toggle="writeRule(key, !rules[key])" />
        </div>
        <slot name="runtime" />
      </OsGlass>

      <OsGlass class="card chat-rule-card" aria-label="主号与记忆">
        <h2>主号与记忆</h2>
        <ChatRuleSwitch label="会话记忆" :checked="rules.memory" :disabled="busy" @toggle="toggleMemory" />
        <small v-if="shared">开启后，伙伴会从主号私聊中提取兴趣关键词，用于 B 站搜索。搜索时只发送关键词。只有主号能在私聊中询问伙伴当天看过的视频。</small>
        <template v-if="behavior">
          <OsSelect label="QQ 主号" :model-value="main" :options="mainOptions" :disabled="busy"
            @update:model-value="writeBehavior({ longTermMemory: false, closeFriendQq: $event, closeFriendAccountId: $event ? account : '', closeFriendTimes: [], closeFriendIntervalMinutes: 0 })" />
          <template v-if="main">
            <OsSelect label="联系时间" :model-value="contactMode" :options="scheduleModes" :disabled="busy"
              @update:model-value="setSchedule" />
            <template v-if="contactMode === 'auto'">
              <small v-if="!rules.memory">开启会话记忆后，模型才能主动联系主号。</small>
              <small v-else-if="!rules.privateReplies || rules.trigger === 'manual'">需要允许好友自动回复，并选择自动触发方式。</small>
              <small v-else>根据主号私聊里的约定和近况判断何时联系。没有合适的话题就不发，主号没回也不追问。</small>
            </template>
            <template v-else-if="contactMode === 'interval'">
              <label class="field">主动联系间隔（分钟）
                <input :value="Number.isFinite(intervalMinutes) ? intervalMinutes : ''" type="number" min="1" max="10080" step="1" required :disabled="busy"
                  @input="writeBehavior({ closeFriendIntervalMinutes: ($event.target as HTMLInputElement).valueAsNumber || NaN })">
              </label>
              <small>间隔可设为 1 分钟至 7 天。新间隔生效后开始计时，每天最多联系 3 次。安静时段或离线时错过的不会补发。</small>
            </template>
            <template v-else>
              <div v-for="(time, index) in contactTimes" :key="index" class="chat-contact-time">
                <label class="field">发送时间 {{ index + 1 }}
                  <input :value="time" type="time" required :disabled="busy"
                    @input="updateTime(index, ($event.target as HTMLInputElement).value)">
                </label>
                <ActionButton v-if="contactTimes.length > 1" glass :disabled="busy" :aria-label="'移除发送时间 ' + (index + 1)"
                  :action="() => writeBehavior({ closeFriendTimes: contactTimes.filter((_, i) => i !== index) })">移除</ActionButton>
              </div>
              <div v-if="contactTimes.length < 3" class="form-actions">
                <ActionButton glass :disabled="busy" :action="() => writeBehavior({ closeFriendTimes: [...contactTimes, ''] })">添加发送时间</ActionButton>
              </div>
              <small>按软路由系统时间，每天最多 3 次。需开启自动回复和好友回复。安静时段或离线时错过的时间不会补发。</small>
            </template>
          </template>
          <small v-if="!main">选择已授权的好友作为主号，才能安排主动联系。</small>
          <template v-if="main && rules.memory">
            <OsSelect label="主号私聊保留范围" :model-value="behavior.longTermMemory ? 'archive' : 'recent'"
              :options="retentionModes" :disabled="busy" @update:model-value="writeBehavior({ longTermMemory: $event === 'archive' })" />
            <small v-if="behavior.longTermMemory">软路由会长期保存已有和新收到的主号私聊文字。关闭长期保存、切换主号或撤权会清除这份记忆和待办。</small>
            <small v-else>只保留最近 1,000 条主号私聊和待办依据。切回此范围会清除长期记忆和待办。</small>
            <small>只把近期对话和相关片段交给 QQ 模型。普通会话记录可在会话里单独清除。</small>
            <slot v-if="behavior.longTermMemory" name="archive" />
          </template>
        </template>
      </OsGlass>

      <OsGlass class="card chat-rule-card" aria-label="回复内容">
        <h2>回复内容</h2>
        <label class="field">回复指引
          <textarea v-model="rules.instructions" rows="5" maxlength="4000" placeholder="填写希望模型在回复时遵循的规则"></textarea>
        </label>
        <div v-if="behavior" class="chat-rule-fields">
          <OsSelect label="思考模式" :model-value="behavior.reasoning" :options="reasoning"
            @update:model-value="writeBehavior({ reasoning: $event as ChatBehavior['reasoning'] })" />
          <label class="field">整轮回复字数上限
            <input :value="behavior.replyChars" type="number" min="50" max="4000" step="1" required
              @input="writeBehavior({ replyChars: ($event.target as HTMLInputElement).valueAsNumber })">
          </label>
        </div>
      </OsGlass>

      <OsGlass class="card chat-rule-card chat-rule-more">
        <details>
          <summary>图片、视频与联网<small>{{ enabledMedia ? "已开启 " + enabledMedia + " 项" : "均未开启" }}</small></summary>
          <div class="chat-rule-options">
            <div>
              <ChatRuleSwitch v-for="[key, label] in media" :key="key" :label="label" :checked="rules[key]" :disabled="busy"
                @toggle="writeRule(key, !rules[key])" />
            </div>
            <small v-if="(rules.vision || rules.readVideos) && officialTextModel">当前的 deepseek-v4-pro 仅处理文字。识别图片或视频画面可在「模型账户」选择 deepseek-flash。</small>
            <small v-else-if="rules.vision || rules.readVideos">图片和视频画面需要支持图像输入的模型。视频仅取画面。</small>
            <small v-if="rules.webSearch || rules.readWebPages">搜索关键词会发送给模型服务商。联网搜索和公开网页读取可能计费。</small>
            <p v-if="rules.readWebPages && props.browserSocketPresent === false" role="status">
              浏览组件尚未就绪，部分动态网页暂时无法读取。QQ 文字回复和 B 站直接读取不受影响。若一直如此，请检查浏览组件是否已安装并启动。
            </p>
          </div>
        </details>
      </OsGlass>

      <OsGlass v-if="behavior" class="card chat-rule-card chat-rule-more">
        <details>
          <summary>群聊与其他会话<small>{{ enabledParticipation ? "已开启 " + enabledParticipation + " 项" : "均未开启" }}</small></summary>
          <div class="chat-rule-options">
            <div>
              <ChatRuleSwitch v-for="[key, label] in participation" :key="key" :label="label" :checked="behavior[key]" :disabled="busy"
                @toggle="writeBehavior({ [key]: !behavior[key] })" />
            </div>
            <template v-if="behavior.smartGroup">
              <small>群里 90 秒内至少有两个人发出五条消息，才会按概率判断是否插话。</small>
              <div class="chat-rule-fields">
                <label v-for="[key, label, min, max] in groupLimits" :key="key" class="field">{{ label }}
                  <input :value="behavior[key]" type="number" :min="min" :max="max" step="1" required
                    @input="writeBehavior({ [key]: ($event.target as HTMLInputElement).valueAsNumber })">
                </label>
              </div>
            </template>
            <label class="field">额外群聊称呼
              <input :value="behavior.botName" maxlength="30" placeholder="可留空"
                @input="writeBehavior({ botName: ($event.target as HTMLInputElement).value })">
              <small>在「私聊、群内 @ 我或匹配唤醒词」模式下生效。</small>
            </label>
            <div>
              <ChatRuleSwitch v-for="[key, label] in proactive" :key="key" :label="label" :checked="behavior[key]" :disabled="busy"
                @toggle="writeBehavior({ [key]: !behavior[key] })" />
            </div>
          </div>
        </details>
      </OsGlass>

      <OsGlass class="card chat-rule-card chat-rule-more">
        <details>
          <summary>发送节奏与限制<small>{{ rules.quietHours ? rules.quietStart + " – " + rules.quietEnd + " 静音" : "未设安静时段" }}</small></summary>
          <div class="chat-rule-options">
            <div v-if="behavior && (behavior.proactiveGroups || behavior.proactiveFriends || main)" class="chat-rule-fields">
              <label v-if="behavior.proactiveGroups || behavior.proactiveFriends || contactMode === 'auto'" class="field">空闲时间（分钟）
                <input :value="behavior.proactiveMinutes" type="number" min="5" max="1440" step="1" required
                  @input="writeBehavior({ proactiveMinutes: ($event.target as HTMLInputElement).valueAsNumber })">
              </label>
              <label class="field">最近消息数
                <input :value="behavior.topicMessageCount" type="number" min="1" max="100" step="1" required
                  @input="writeBehavior({ topicMessageCount: ($event.target as HTMLInputElement).valueAsNumber })">
              </label>
            </div>
            <small v-if="main && contactMode === 'auto' && rules.memory">主号主动私信每天最多 2 至 3 条，两次发送至少间隔 3 小时。明确约定可提前判断。</small>
            <div class="chat-rule-fields">
              <template v-if="behavior">
                <label v-for="[key, label, min, max] in timing" :key="key" class="field">{{ label }}
                  <input :value="behavior[key]" type="number" :min="min" :max="max" step="1" required
                    @input="writeBehavior({ [key]: ($event.target as HTMLInputElement).valueAsNumber })">
                </label>
              </template>
              <label class="field">每日自动回复上限
                <input v-model.number="rules.dailyLimit" type="number" min="0" max="10000" step="1" required><small>0 表示不限量</small>
              </label>
            </div>
            <div class="form-stack">
              <ChatRuleSwitch label="分条发送" :checked="rules.splitReplies" :disabled="busy" @toggle="writeRule('splitReplies', !rules.splitReplies)" />
              <template v-if="behavior && rules.splitReplies">
                <OsSelect label="分条方式" :model-value="behavior.splitMode" :options="splitting"
                  @update:model-value="writeBehavior({ splitMode: $event as ChatBehavior['splitMode'] })" />
                <div v-if="behavior.splitMode !== 'lines'" class="chat-rule-fields">
                  <label v-for="[key, label, min, max] in splitLimits" :key="key" class="field">{{ label }}
                    <input :value="behavior[key]" type="number" :min="min" :max="max" step="1" required
                      @input="writeBehavior({ [key]: ($event.target as HTMLInputElement).valueAsNumber })">
                  </label>
                </div>
                <small v-if="behavior.splitMode === 'sentence'">完整句子可超过单条字数，整轮字数和条数仍受限。优先保留完整链接和代码。</small>
              </template>
              <ChatRuleSwitch label="安静时段" :checked="rules.quietHours" :disabled="busy" @toggle="writeRule('quietHours', !rules.quietHours)" />
              <div v-if="rules.quietHours" class="chat-rule-fields">
                <label class="field">开始时间<input v-model="rules.quietStart" type="time" required></label>
                <label class="field">结束时间<input v-model="rules.quietEnd" type="time" required></label>
              </div>
            </div>
          </div>
        </details>
      </OsGlass>
    </div>
  </form>
</template>

<style scoped>
.chat-rules-form { container-type:inline-size; }
.chat-rules-grid { display:grid; grid-template-columns:minmax(0,1fr); gap:20px; }
.chat-rule-card { display:flex; flex-direction:column; gap:14px; }
.chat-rule-card h2 { margin-block-end:3px; }
.chat-rule-card small { color:var(--os-muted); line-height:1.55; }
.chat-rule-card textarea { font:inherit; line-height:1.55; }
.chat-rule-card .chat-wake-words {
  field-sizing:content; min-height:3lh; max-height:min(12lh,50vh);
  overflow-y:auto; scrollbar-width:none; resize:none;
}
.chat-wake-words::-webkit-scrollbar { display:none; }
.chat-rule-fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr)); gap:12px 16px; align-items:start; }
.chat-contact-time { display:flex; align-items:flex-end; gap:12px; }
.chat-contact-time .field { flex:1; min-width:0; }
.chat-rule-card :deep(.service-line) { min-width:0; gap:10px; overflow-wrap:anywhere; }
.chat-rule-more { align-self:start; padding-block:0; }
.chat-rule-more summary { padding-block:18px; font-size:15px; font-weight:600; }
.chat-rule-more summary small { display:block; margin:3px 0 0 1.15rem; font-weight:400; }
.chat-rule-options { display:grid; min-width:0; gap:14px; padding-bottom:20px; }
@container (min-width:46rem) {
  .chat-rules-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
}
@container (46rem <= width < 68rem) {
  .chat-rule-card:nth-child(3), .chat-rule-more { grid-column:1 / -1; }
}
@container (min-width:68rem) {
  .chat-rules-grid { grid-template-columns:repeat(3,minmax(0,1fr)); }
}
</style>
