<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import type { ChatAttachment, ChatLibraryAsset } from "@elysium/os-contracts";
import ActionButton from "./ActionButton.vue";
import OsSelect from "./OsSelect.vue";
import { chatFaceOptions, mediaLabel, readChatImage } from "../services/chatMedia";

const props = defineProps<{ modelValue: ChatAttachment | null; disabled?: boolean; assets?: ChatLibraryAsset[] }>();
const emit = defineEmits<{ "update:modelValue": [value: ChatAttachment | null]; reading: [value: boolean] }>();
const fileInput = ref<HTMLInputElement>();
const preview = ref<HTMLCanvasElement>();
const reading = ref(false), showFaces = ref(false), search = ref(""), error = ref("");
const attachmentName = ref("");
const showLibrary = ref(false);
let mode: "image" | "sticker" = "image";
let generation = 0;
const options = computed(() => {
  const term = search.value.trim().toLocaleLowerCase();
  return chatFaceOptions.filter(x => x.label.toLocaleLowerCase().includes(term) || x.value === term);
});
const label = computed(() => {
  const item = props.modelValue;
  if (!item) return "";
  if (item.type === "library") return props.assets?.find(asset => asset.id === item.id)?.name ?? "素材已移除";
  if (item.type === "face") return "QQ 表情 · " + mediaLabel(item);
  const kind = item.type === "image" ? "图片" : "表情包";
  return attachmentName.value ? kind + " · " + attachmentName.value : kind;
});
function pick(type: typeof mode) {
  mode = type;
  showFaces.value = false;
  fileInput.value?.click();
}
async function picked() {
  const input = fileInput.value;
  const file = input?.files?.[0];
  if (!input || !file || props.disabled) return;
  input.value = "";
  const token = ++generation;
  const type = mode;
  reading.value = true;
  emit("reading", true);
  error.value = "";
  try {
    const dataUrl = await readChatImage(file);
    if (token !== generation || props.disabled) return;
    attachmentName.value = file.name;
    emit("update:modelValue", { type, dataUrl });
  } catch (e) {
    if (token === generation) error.value = e instanceof Error ? e.message : "图片读取失败";
  } finally {
    if (token === generation) {
      reading.value = false;
      emit("reading", false);
    }
  }
}
function selectFace(id: string) {
  if (props.disabled || !chatFaceOptions.some(entry => entry.value === id)) return;
  error.value = "";
  attachmentName.value = "";
  showFaces.value = false;
  search.value = "";
  emit("update:modelValue", { type: "face", id });
}
function remove() { attachmentName.value = ""; error.value = ""; emit("update:modelValue", null); }
onBeforeUnmount(() => { ++generation; if (reading.value) emit("reading", false); });

// Render a local thumbnail without assigning a data URL or remote URL to a message image.
watch([preview, () => props.modelValue], async ([canvas, item], _, onCleanup) => {
  if (!item) attachmentName.value = "";
  if (!canvas || !item || !("dataUrl" in item) || !item.dataUrl) return;
  let current = true;
  onCleanup(() => { current = false; });
  canvas.hidden = true;
  if (typeof createImageBitmap !== "function") return;
  try {
    const [prefix, data] = item.dataUrl.split(",", 2);
    const blob = new Blob([Uint8Array.from(atob(data), byte => byte.charCodeAt(0))], { type: prefix.slice(5, -7) });
    const bitmap = await createImageBitmap(blob);
    try {
      if (!current) return;
      const scale = Math.min(1, 96 / bitmap.width, 72 / bitmap.height);
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext("2d");
      if (context) { context.drawImage(bitmap, 0, 0, canvas.width, canvas.height); canvas.hidden = false; }
    } finally { bitmap.close(); }
  } catch { /* A valid original can still be sent on browsers without thumbnail support. */ }
}, { flush: "post" });
</script>

<template>
  <div class="chat-attachments">
    <div class="form-actions">
      <ActionButton glass :action="() => pick('image')" :disabled="disabled || reading">图片</ActionButton>
      <ActionButton glass :action="() => pick('sticker')" :disabled="disabled || reading">表情包</ActionButton>
      <ActionButton glass :action="() => { showFaces = !showFaces }" :disabled="disabled || reading" :aria-expanded="showFaces">QQ 表情</ActionButton>
      <ActionButton v-if="assets?.length" glass :action="() => { showLibrary = !showLibrary }" :disabled="disabled || reading" :aria-expanded="showLibrary">从素材库选择</ActionButton>
      <input ref="fileInput" hidden type="file" accept="image/png,image/jpeg,image/gif,image/webp" aria-label="选择图片文件" @change="picked">
    </div>
    <OsSelect v-if="showLibrary && assets?.length" label="已保存素材" :options="assets.map(a => ({ value:a.id, label:a.name }))"
      model-value="" :disabled="disabled || reading" @update:model-value="id => { if (assets?.some(a => a.id === id)) { emit('update:modelValue', { type:'library', id }); showLibrary = false } }" />
    <div v-if="showFaces" class="chat-face-picker">
      <label class="field">查找 QQ 表情<input v-model="search" type="search" placeholder="名称或编号" :disabled="disabled"></label>
      <OsSelect v-if="options.length" label="QQ 表情" model-value="" :options="options" :disabled="disabled" @update:model-value="selectFace" />
      <small v-else>没有匹配的 QQ 表情</small>
    </div>
    <div v-if="modelValue" class="chat-attachment-preview">
      <canvas v-if="'dataUrl' in modelValue && modelValue.dataUrl" ref="preview" hidden aria-hidden="true"></canvas>
      <span>{{ label }}</span>
      <ActionButton glass :action="remove" :disabled="disabled || reading" aria-label="移除待发送附件">移除</ActionButton>
    </div>
    <small v-if="reading" role="status">正在读取图片…</small>
    <small v-if="error" role="alert">{{ error }}</small>
  </div>
</template>

<style scoped>
.chat-attachments { grid-column:1 / -1; display:grid; gap:.4rem; min-inline-size:0; }
.chat-attachments .form-actions { margin:0; }
.chat-face-picker { display:flex; align-items:end; flex-wrap:wrap; gap:.75rem; }
.chat-face-picker > * { flex:1 1 12rem; }
.chat-attachment-preview { display:flex; align-items:center; gap:.6rem; min-inline-size:0; }
.chat-attachment-preview span { overflow-wrap:anywhere; }
</style>
