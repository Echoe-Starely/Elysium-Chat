<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from "vue";
import { ChatRequestError, createChatRequest } from "../services/chatGateway";
import ActionButton from "./ActionButton.vue";
import OsGlass from "./OsGlass.vue";

const props = withDefaults(defineProps<{ active?: boolean; csrfToken?: string | null }>(), { active: true });
const request = createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null });
const textFields = [
  { key: "description", label: "角色简介" },
  { key: "style", label: "表达方式" },
  { key: "boundaries", label: "边界与立场" },
] as const;
type FishPersona = Record<"name" | typeof textFields[number]["key"], string>;
type PersonaResponse = { status: "persona"; profile: FishPersona };

const saved = ref<FishPersona>();
const draft = ref<FishPersona>();
const busy = ref(false);
const error = ref("");
const notice = ref("");
const issueId = useId();
let session = 0;

function validText(value: unknown, limit: number, multiline = false): value is string {
  return typeof value === "string" && Boolean(value.trim()) && [...value].length <= limit &&
    !/[\p{Cc}\p{Cs}]/u.test(multiline ? value.replace(/[\n\t]/g, "") : value);
}

function shape(value: unknown): value is PersonaResponse {
  if (!value || typeof value !== "object" || !("status" in value) || value.status !== "persona" ||
      !("profile" in value) || !value.profile || typeof value.profile !== "object") return false;
  const profile = value.profile as Record<string, unknown>;
  return validText(profile.name, 40) && textFields.every(({ key }) => validText(profile[key], 1200, true));
}

const edited = computed(() => Boolean(saved.value && draft.value && (
  saved.value.name !== draft.value.name || textFields.some(({ key }) => saved.value?.[key] !== draft.value?.[key])
)));
const cleaned = computed<FishPersona | undefined>(() => {
  const value = draft.value;
  if (!value) return;
  const clean = (text: string) => text.replace(/\r\n?/g, "\n").trim();
  return { name: clean(value.name), description: clean(value.description), style: clean(value.style), boundaries: clean(value.boundaries) };
});
const issue = computed(() => {
  const value = cleaned.value;
  if (!value) return;
  if (!validText(value.name, 40)) return { key: "name", message: "角色名称需填写 1 至 40 个字，且保持单行。" };
  const field = textFields.find(({ key }) => !validText(value[key], 1200, true));
  if (field) return { key: field.key, message: `${field.label}需填写 1 至 1200 个字。` };
});

function clearFeedback() { error.value = ""; notice.value = ""; }
function reset() {
  draft.value = saved.value && { ...saved.value };
  clearFeedback();
}

async function update(profile?: FishPersona) {
  if (!props.active || !props.csrfToken || busy.value) return;
  const generation = session;
  busy.value = true;
  clearFeedback();
  try {
    const response = await request("/bilibili-fish", profile ? { op: "persona", profile } : { op: "persona" }, shape);
    if (generation !== session) return;
    saved.value = response.profile;
    draft.value = { ...response.profile };
    if (profile) notice.value = "养鱼人设已保存。";
  } catch (cause) {
    if (generation !== session) return;
    error.value = cause instanceof ChatRequestError && (cause.status === 401 || cause.status === 403)
      ? "请重新登录 Elysium OS 后再试。"
      : profile ? "暂时无法保存养鱼人设，修改已保留，请重试。" : "暂时无法读取养鱼人设，请重试。";
  } finally {
    if (generation === session) busy.value = false;
  }
}

function save() {
  if (!edited.value || issue.value || !cleaned.value) return;
  return update(cleaned.value);
}

watch([() => props.active, () => props.csrfToken], ([active, token], [, previousToken]) => {
  if (token !== previousToken) {
    session++;
    draft.value = saved.value = undefined;
    busy.value = false;
    clearFeedback();
  }
  if (active && token && !saved.value && !error.value) void update();
}, { immediate: true });
onBeforeUnmount(() => { session++; });
</script>

<template>
  <OsGlass class="card form-stack chat-persona-card" :aria-busy="busy" @input="clearFeedback">
    <h2>角色资料</h2>
    <template v-if="draft">
      <p>用于之后的 B 站阅读、日记、朋友对话和互动草稿。已写好的日记保留原文。</p>
      <label class="field">角色名称
        <input v-model="draft.name" autocomplete="off" maxlength="80" :disabled="busy"
          :aria-invalid="issue?.key === 'name' || undefined" :aria-describedby="issue?.key === 'name' ? issueId : undefined">
      </label>
      <label v-for="field in textFields" :key="field.key" class="field">{{ field.label }}
        <textarea v-model="draft[field.key]" rows="4" maxlength="2400" :disabled="busy"
          :aria-invalid="issue?.key === field.key || undefined" :aria-describedby="issue?.key === field.key ? issueId : undefined" />
      </label>
      <p v-if="issue" :id="issueId" role="status">{{ issue.message }}</p>
      <div class="form-actions">
        <ActionButton glass :disabled="busy || !edited || !!issue" :action="save">保存养鱼人设</ActionButton>
        <ActionButton glass :disabled="busy || !edited" :action="reset">撤销未保存修改</ActionButton>
      </div>
      <p v-if="notice" role="status">{{ notice }}</p>
    </template>
    <p v-else-if="busy" role="status">正在读取养鱼人设…</p>
    <p v-else-if="active && !csrfToken" role="status">请登录 Elysium OS 后编辑养鱼人设。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <ActionButton v-if="error && !draft" glass class="self-start" :action="() => update()">重新读取</ActionButton>
  </OsGlass>
</template>
