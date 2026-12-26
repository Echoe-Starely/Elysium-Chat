<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from "vue";
import type { ChatKind } from "@elysium/os-contracts";
import { createChatRequest } from "../services/chatGateway";
import { interfaceLocale, interfaceTimeZone } from "../services/interfacePreferences";
import ActionButton from "./ActionButton.vue";

interface Memory {
  seq: string; version: string; id: string; at: number; direction: "incoming" | "outgoing";
  text: string; original: string | null; pinned: boolean;
}
interface Trace {
  id: string; at: number; updated: number; stage: string; detail: string; steps: string; confirmed: number;
  prepareMs?: number; modelMs?: number; sendMs?: number; totalMs?: number;
  recall?: { recent: number; older: number; pinned: number };
}
interface Retention { stored: number; limit: number | null }
type Change = "correct" | "revert" | "pin" | "unpin" | "forget";
const props = defineProps<{ account: string; target: string; kind: ChatKind; mode: "trace" | "memory";
  name?: string; csrfToken?: string | null }>();
const titleId = useId();
const dialog = ref<HTMLDialogElement>();
const editor = ref<HTMLTextAreaElement>();
const listing = ref<HTMLElement>();
const memory = computed(() => props.mode === "memory");
const request = createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null });
const rows = ref<Memory[]>([]);
const events = ref<Trace[]>([]);
const retention = ref<Retention>();
const search = ref("");
const filter = ref("");
const pins = ref(false);
const cursors = ref([""]);
const next = ref("");
const selected = ref<Memory>();
const change = ref<Change>();
const correction = ref("");
const busy = ref(false);
const failure = ref("");
const note = ref("");
const labels = { correct: "保存更正", revert: "恢复原文", pin: "固定", unpin: "取消固定", forget: "确认移除" };
const date = new Intl.DateTimeFormat(interfaceLocale, { timeZone: interfaceTimeZone, month:"numeric",
  day:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false });
let generation = 0;
let trigger: HTMLElement | null = null;
function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
function memories(value: unknown): value is { items: Memory[]; next: string } {
  return record(value) && typeof value.next === "string" && Array.isArray(value.items) && value.items.length <= 12
    && value.items.every(r => record(r) && typeof r.seq === "string" && typeof r.version === "string"
      && typeof r.id === "string" && Number.isSafeInteger(r.at) && typeof r.text === "string"
      && (r.original === null || typeof r.original === "string") && typeof r.pinned === "boolean"
      && (r.direction === "incoming" || r.direction === "outgoing"));
}
function count(n: unknown): n is number {
  return typeof n === "number" && Number.isSafeInteger(n) && n >= 0;
}
function elapsed(ms: number) {
  return ms < 1000 ? ms + " 毫秒" : (ms / 1000).toFixed(2) + " 秒";
}
function traces(value: unknown): value is { items: Trace[]; memory?: Retention } {
  return record(value) && Array.isArray(value.items) && value.items.length <= 50
    && (value.memory === undefined || (record(value.memory) && count(value.memory.stored)
      && (value.memory.limit === null || count(value.memory.limit))))
    && value.items.every(r => record(r) && typeof r.id === "string" && Number.isSafeInteger(r.at)
      && Number.isSafeInteger(r.updated) && typeof r.stage === "string" && typeof r.steps === "string"
      && typeof r.detail === "string" && count(r.confirmed)
      && [r.prepareMs,r.modelMs,r.sendMs,r.totalMs].every(x => x === undefined || count(x))
      && (r.recall === undefined || (record(r.recall) && count(r.recall.recent)
        && count(r.recall.older) && count(r.recall.pinned))));
}
function reset() {
  generation++;
  retention.value = undefined;
  rows.value = []; events.value = []; selected.value = undefined; change.value = undefined;
  filter.value = search.value = correction.value = note.value = failure.value = next.value = "";
  cursors.value = [""]; pins.value = busy.value = false;
  trigger = null;
}
function close() { dialog.value?.close(); reset(); }
watch(() => [props.account, props.kind, props.target, props.mode, props.csrfToken], close);
onBeforeUnmount(close);

async function load(op?: Change, row?: Memory, pages = cursors.value) {
  if (busy.value || !dialog.value?.open) return;
  const token = ++generation;
  busy.value = true;
  failure.value = note.value = "";
  const scope = { accountId: props.account, kind: props.kind, targetId: props.target };
  try {
    if (memory.value) {
      const result = await request("/notebook", { ...scope, op: op ?? "memory", query: filter.value,
        before: pages[pages.length - 1], pins: pins.value, seq: row?.seq, version: row?.version,
        text: op === "correct" ? correction.value.trim() : undefined }, memories);
      if (token !== generation) return;
      rows.value = result.items;
      next.value = result.next;
      cursors.value = pages;
      if (op) {
        note.value = op === "forget" ? "已从长期记忆移除，聊天原文保留。" : "记忆已更新。";
        cancelEdit();
      }
    } else {
      const result = await request("/notebook", { ...scope, op: "trace" }, traces);
      if (token !== generation) return;
      events.value = result.items;
      retention.value = result.memory;
    }
    if (!op && listing.value) listing.value.scrollTop = 0;
  } catch (error) {
    if (token !== generation) return;
    failure.value = error instanceof Error ? error.message : "读取失败，请重新加载。";
    if (!op || (error instanceof Error && "status" in error && [401,403].includes(Number(error.status)))) {
      rows.value = []; events.value = []; retention.value = undefined; next.value = "";
      cancelEdit();
    }
  } finally {
    if (token === generation) busy.value = false;
  }
}
function open() { dialog.value?.showModal(); return load(); }
function applySearch(onlyPins = pins.value) {
  if (busy.value) return;
  pins.value = onlyPins; filter.value = search.value.trim();
  return load(undefined, undefined, [""]);
}
function edit(row: Memory, op: Change) {
  trigger = document.activeElement as HTMLElement;
  selected.value = row; change.value = op; correction.value = op === "correct" ? row.text : "";
  note.value = failure.value = "";
  void nextTick(() => (editor.value ?? listing.value)?.focus());
}
function cancelEdit() {
  selected.value = undefined; change.value = undefined; correction.value = "";
  const previous = trigger;
  trigger = null;
  void nextTick(() => { if (dialog.value?.open && previous) (previous.isConnected ? previous : listing.value)?.focus(); });
}
</script>

<template>
  <ActionButton glass class="self-start" aria-haspopup="dialog" :action="open">{{ memory ? "管理长期记忆" : "回复记录" }}</ActionButton>
  <dialog ref="dialog" class="notebook" :aria-labelledby="titleId" @input.stop @change.stop @close="reset">
    <header>
      <div>
        <h2 :id="titleId">{{ memory ? "主号长期记忆" : "自动回复记录" }}</h2>
        <small>{{ name || (memory ? "主号" : "当前会话") }} · {{ target }}</small>
      </div>
      <ActionButton :action="close">关闭</ActionButton>
    </header>
    <div v-if="memory && !selected" class="tools">
      <label class="field">查找记忆
        <input v-model="search" type="search" maxlength="80" placeholder="输入原文或更正后的关键词"
          :disabled="busy" @keydown.enter.prevent="applySearch()" />
      </label>
      <ActionButton :disabled="busy" :action="() => applySearch()">搜索</ActionButton>
      <ActionButton :aria-pressed="pins" :disabled="busy" :action="() => applySearch(!pins)">{{ pins ? "显示全部" : "只看固定" }}</ActionButton>
    </div>
    <div v-if="!selected" class="summary">
      <small v-if="!memory && retention">
        主号记忆 · 已保存 {{ retention.stored.toLocaleString(interfaceLocale) }} 条<br />
        {{ retention.limit === null ? "长期存档已开启" : "长期存档已关闭，仅保留最近 " + retention.limit.toLocaleString(interfaceLocale) + " 条" }}
      </small>
      <small v-else>{{ memory ? "最多固定 4 条。更正会保留来源，后续回忆使用更正内容。" : "最近 50 条收件的处理结果，按接收时间倒序排列。" }}</small>
      <ActionButton :disabled="busy" :action="() => load()">刷新</ActionButton>
    </div>
    <p v-if="failure" role="alert">{{ failure }}</p>
    <p v-if="busy || note" role="status">{{ busy ? "正在处理…" : note }}</p>
    <section ref="listing" tabindex="0" :aria-label="memory ? '记忆内容' : '消息处理结果'" :aria-busy="busy">
      <template v-if="selected && change">
        <h3>{{ change === "correct" ? "更正记忆" : change === "forget" ? "从长期记忆移除？" : "恢复为聊天原文？" }}</h3>
        <p>{{ change === "revert" ? selected.original : selected.text }}</p>
        <label v-if="change === 'correct'" class="field">更正内容（最多 500 字）
          <textarea ref="editor" v-model="correction" rows="4" maxlength="500" :disabled="busy"></textarea>
        </label>
        <p v-if="change === 'forget'">这份记忆和更正将永久移除。普通聊天记录和已写好的日记会保留。</p>
        <footer>
          <ActionButton :disabled="busy" :action="cancelEdit">取消</ActionButton>
          <ActionButton :class="{ danger: change === 'forget' }"
            :disabled="busy || (change === 'correct' && (!correction.trim() || correction.length > 500 || correction.trim() === selected.text))"
            :action="() => load(change, selected)">{{ labels[change] }}</ActionButton>
        </footer>
      </template>
      <template v-else-if="memory">
        <article v-for="row in rows" :key="row.seq">
          <small>{{ row.direction === "incoming" ? "主号" : "我" }} · {{ date.format(row.at * 1000) }} · 消息 {{ row.id }}</small>
          <p><strong v-if="row.pinned">已固定 · </strong>{{ row.text }}</p>
          <details v-if="row.original !== null"><summary>查看更正前的原文</summary><p>{{ row.original }}</p></details>
          <footer>
            <ActionButton :disabled="busy" :action="() => load(row.pinned ? 'unpin' : 'pin', row)">{{ row.pinned ? "取消固定" : "固定" }}</ActionButton>
            <ActionButton :disabled="busy" :action="() => edit(row, 'correct')">更正</ActionButton>
            <ActionButton v-if="row.original !== null" :disabled="busy" :action="() => edit(row, 'revert')">恢复原文</ActionButton>
            <ActionButton :disabled="busy" :action="() => edit(row, 'forget')">移除</ActionButton>
          </footer>
        </article>
        <p v-if="!busy && !failure && !rows.length">{{ filter || pins ? "没有匹配的记忆。" : "暂无记忆，新的主号私聊会保存在这里。" }}</p>
      </template>
      <template v-else>
        <article v-for="event in events" :key="event.id">
          <small>{{ date.format(event.at * 1000) }} · 消息 {{ event.id }}</small>
          <p><strong>{{ event.detail }}</strong>{{ event.confirmed ? " · " + event.confirmed + " 条" : "" }}</p>
          <details v-if="event.totalMs !== undefined || event.recall">
            <summary>{{ event.totalMs !== undefined ? "总耗时 " + elapsed(event.totalMs) : "处理详情" }}<span v-if="event.recall"> · 召回旧消息 {{ event.recall.older }} 条</span></summary>
            <small>{{ event.steps }}</small>
            <div class="timings">
              <small v-if="event.prepareMs !== undefined">排队与准备 {{ elapsed(event.prepareMs) }}</small>
              <small v-if="event.modelMs !== undefined">模型 {{ elapsed(event.modelMs) }}</small>
              <small v-if="event.sendMs !== undefined">发送与回执 {{ elapsed(event.sendMs) }}</small>
            </div>
            <small v-if="event.recall">本轮检索 · 近期 {{ event.recall.recent }} 条，旧消息 {{ event.recall.older }} 条，另取固定记忆 {{ event.recall.pinned }} 条</small>
          </details>
          <small v-else>{{ event.steps }}</small>
        </article>
        <p v-if="!busy && !failure && !events.length">还没有处理记录。收到新消息后可刷新查看。</p>
      </template>
    </section>
    <footer v-if="memory && !selected && (next || cursors.length > 1)">
      <ActionButton :disabled="busy || cursors.length < 2" :action="() => load(undefined, undefined, cursors.slice(0, -1))">上一页</ActionButton>
      <span>第 {{ cursors.length }} 页</span>
      <ActionButton :disabled="busy || !next" :action="() => load(undefined, undefined, [...cursors, next])">下一页</ActionButton>
    </footer>
  </dialog>
</template>

<style scoped>
.notebook {
  color: var(--os-text); background: var(--os-canvas); border: 1px solid var(--os-divider); border-radius: 16px;
  margin: auto; inline-size: min(42rem, calc(100% - 24px)); max-block-size: calc(100dvh - 32px);
  padding: clamp(12px, 3vw, 24px); overflow-wrap: anywhere; text-align: start;
}
.notebook[open] { display: flex; flex-direction: column; gap: 12px; }
.notebook::backdrop { background: rgb(12 15 26 / 52%); }
.notebook :is(header, footer, .summary, .tools) { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.notebook :is(header,.summary) { justify-content: space-between; }
.notebook header > div, .notebook .summary small { flex: 1; min-width: 0; }
.notebook .tools { align-items: end; }
.notebook .tools label { flex: 1 1 14rem; min-width: 0; }
.notebook .tools [aria-pressed="true"] { background: var(--os-selection); }
.notebook section { overflow-y: auto; overscroll-behavior: contain; min-height: 5rem; padding: 4px; }
.notebook article { padding-block: 14px; border-top: 1px solid var(--os-divider); }
.notebook p { line-height: 1.7; white-space: pre-wrap; margin-block: 4px; }
.notebook :is(footer,details) { margin-block-start: 8px; }
.notebook small { font-variant-numeric: tabular-nums; }
.notebook summary { cursor: pointer; line-height: 1.7; font-variant-numeric: tabular-nums; }
.notebook .timings { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-block: 4px; }
.notebook :is([role="alert"],.danger) { color: var(--bad, var(--os-text)); }
@media (max-height: 520px) {
  .notebook[open] { display: block; }
  .notebook > * + * { margin-block-start: 12px; }
}
</style>
