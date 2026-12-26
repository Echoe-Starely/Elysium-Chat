<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import {
  type ChatApplication, type ChatContact, type ChatGroupCard, type ChatMemberPage, type ChatHistoryPage,
  isChatInbox, isChatGroupCard, isChatMemberPage, isChatHistoryPage, isChatClearResult,
} from "@elysium/os-contracts";
import { createChatRequest } from "../services/chatGateway";
import { interfaceLocale, interfaceTimeZone } from "../services/interfacePreferences";
import ActionButton from "./ActionButton.vue";
import OsGlass from "./OsGlass.vue";
import OsSelect from "./OsSelect.vue";

const props = defineProps<{account: string; contacts: ChatContact[]; csrfToken?: string | null; visible: boolean}>();
const emit = defineEmits<{changed: []; sync: []}>();
const request = createChatRequest({csrfTokenProvider: () => props.csrfToken ?? null});
const inbox = ref<ChatApplication[]>([]);
const groupId = ref("");
const groupCard = ref<ChatGroupCard>();
const selection = ref("");
const query = ref("");
const person = ref("");
const members = ref<ChatMemberPage>();
const history = ref<ChatHistoryPage>();
const clearScope = ref<"account" | "session" | "">("");
const message = ref("");
const error = ref("");
const busy = ref(false);
const options = computed(() => props.contacts.map(c => ({value:c.kind + ":" + c.id, label:(c.kind === "group" ? "群聊" : "好友") + " · " + c.name + "（" + c.id + "）"})));
const selected = computed(() => props.contacts.find(c => c.kind + ":" + c.id === selection.value));
let mounted = true;
let inboxSequence = 0;
let viewVersion = 0;
let interval: ReturnType<typeof setInterval> | undefined;
function data(op: string, fields: Record<string,unknown> = {}) { return {op, accountId:props.account,...fields}; }
function failure(cause: unknown) { return cause instanceof Error ? cause.message : "QQ 操作未完成"; }
async function perform(work: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true; message.value = ""; error.value = "";
  try { await work(); } catch (cause) { if (mounted) error.value = failure(cause); }
  finally { busy.value = false; }
}
async function refreshInbox() {
  const ticket = ++inboxSequence;
  try {
    const value = await request("/social",data("pending"),isChatInbox);
    if (mounted && ticket === inboxSequence) inbox.value = value.items;
  } catch (cause) { if (mounted && ticket === inboxSequence) error.value = failure(cause); }
}
watch(() => props.visible, visible => {
  clearInterval(interval);
  if (visible) {
    void refreshInbox();
    interval = setInterval(() => { if (!busy.value && !document.hidden) void refreshInbox(); },15000);
  }
}, {immediate:true});
onBeforeUnmount(() => { mounted = false; clearInterval(interval); });
watch(() => options.value.map(item => item.value).join(","),() => {
  if (!options.value.some(item => item.value === selection.value)) selection.value = options.value[0]?.value ?? "";
}, {immediate:true});
watch([selection,query,person],() => { viewVersion++; members.value=undefined; history.value=undefined; clearScope.value=""; },{flush:"sync"});
watch(groupId,() => { groupCard.value=undefined; });
function resolve(invite: ChatApplication,approve: boolean) {
  return perform(async () => {
    ++inboxSequence;
    try {
      const next = await request("/social",data("resolve",{id:invite.id,approve}),isChatInbox);
      if (mounted) { inbox.value=next.items; message.value=approve ? "QQ 已接受，请同步并选择要授权的会话。" : "QQ 已拒绝此次申请。"; }
    } finally { await refreshInbox(); }
  });
}
function card() {
  return perform(async () => {
    const id = groupId.value.trim();
    const result = await request("/social",data("group-card",{groupId:id}),isChatGroupCard);
    if (mounted && groupId.value.trim() === id && result.id === id) groupCard.value=result;
  });
}
function lookup(mode: "members" | "history", offset=0) {
  return perform(async () => {
    const contact = selected.value;
    if (!contact) return;
    const version = viewVersion;
    if (mode === "members") {
      const result = await request("/social",data(mode,{groupId:contact.id,query:query.value,offset}),isChatMemberPage);
      if (mounted && version === viewVersion) { members.value=result; history.value=undefined; }
    } else {
      const result = await request("/social",data(mode,{kind:contact.kind,targetId:contact.id,query:query.value,offset,personId:person.value.trim()}),isChatHistoryPage);
      if (mounted && version === viewVersion) { history.value=result; members.value=undefined; }
    }
  });
}
function clear() {
  return perform(async () => {
    const scope = clearScope.value;
    if (!scope) return;
    const contact = selected.value;
    if (scope === "session" && !contact) return;
    const target = scope==="session" && contact ? {kind:contact.kind,targetId:contact.id}: {};
    const response = await request("/social",data("clear",{scope,confirmAccount:props.account,...target}),isChatClearResult);
    clearScope.value=""; history.value=undefined; message.value="已清除 " + response.removed + " 条记录，自动回复已暂停。";
    emit("changed");
  });
}
</script>

<template>
  <aside class="chat-contact-tools" aria-label="联系人操作">
    <div class="chat-inbox-tools">
      <OsGlass class="card form-stack">
        <div class="card-head"><h2>好友申请与入群邀请</h2><ActionButton glass :disabled="busy" :action="refreshInbox">刷新申请</ActionButton></div>
        <p v-if="!inbox.length">暂无待处理申请。</p>
        <div v-else class="chat-contact-results">
          <div v-for="row in inbox" :key="row.id" class="service-line">
            <div><strong>{{ row.kind === "friend" ? "好友申请 · " + row.userId : "入群邀请 · " + row.groupId }}</strong>
              <p>来自 {{ row.userId }}<span v-if="row.comment"> · {{ row.comment }}</span></p></div>
            <div v-if="row.status === 'pending'" class="form-actions">
              <ActionButton glass :disabled="busy" :action="() => resolve(row,true)">接受</ActionButton>
              <ActionButton glass :disabled="busy" :action="() => resolve(row,false)">拒绝</ActionButton>
            </div><small v-else>已提交，等待核对 QQ 结果</small>
          </div>
        </div>
      </OsGlass>
      <OsGlass class="card form-stack">
        <h2>加入群聊</h2>
        <label class="field">群号<input v-model.trim="groupId" maxlength="20" inputmode="numeric"></label>
        <div class="form-actions"><ActionButton glass :disabled="busy || !/^[1-9]\d{4,19}$/.test(groupId)" :action="card">获取群卡二维码</ActionButton>
          <ActionButton glass :disabled="busy" :action="() => emit('sync')">已加入，刷新联系人</ActionButton></div>
        <div v-if="groupCard" class="chat-qr-placeholder"><img :src="groupCard.qr" :alt="'群 ' + groupCard.id + ' 的申请二维码'"></div>
        <p v-if="groupCard">请用登录 {{ account }} 的手机 QQ 扫码申请。通过审核后，先同步再授权。</p>
      </OsGlass>
    </div>
    <OsGlass class="card form-stack">
      <h2>成员与聊天记录</h2>
      <p v-if="!options.length">授权好友或群后可查询。</p>
      <template v-else>
        <OsSelect v-model="selection" label="已授权的会话" :options="options" :disabled="busy" />
        <div class="form-columns">
          <label class="field">查找成员或消息<input v-model="query" type="search" maxlength="128" placeholder="昵称、群名片、QQ 号或消息内容"></label>
          <label class="field">按发言者查记录<input v-model="person" inputmode="numeric" maxlength="20" placeholder="可选，输入 QQ 号"></label>
        </div>
        <div class="form-actions"><ActionButton v-if="selected?.kind === 'group'" glass :disabled="busy" :action="() => lookup('members')">查询群成员</ActionButton>
          <ActionButton glass :disabled="busy || (!!person && !/^[1-9]\d{0,19}$/.test(person))" :action="() => lookup('history')">查询聊天记录</ActionButton></div>
        <template v-if="members">
          <p>匹配 {{ members.total }} 位成员<span v-if="members.partial"> · QQ 返回的列表超过读取上限</span></p>
          <div v-if="members.items.length" class="chat-contact-results" role="region" aria-label="群成员查询结果" tabindex="0">
            <div v-for="member in members.items" :key="member.id" class="service-line"><strong>{{ member.card || member.nickname || member.id }}</strong><span>{{ member.nickname }} · {{ member.id }}</span></div>
          </div>
          <div class="form-actions"><ActionButton v-if="members.offset" glass :disabled="busy" :action="() => lookup('members',Math.max(0,members!.offset-25))">上一页</ActionButton>
            <ActionButton v-if="members.nextOffset !== null" glass :disabled="busy" :action="() => lookup('members',members!.nextOffset!)">下一页</ActionButton></div>
        </template>
        <template v-if="history">
          <p>匹配 {{ history.total }} 条已保存的消息</p>
          <div v-if="history.items.length" class="chat-contact-results form-stack" role="region" aria-label="聊天记录查询结果" tabindex="0">
            <div v-for="entry in history.items" :key="entry.direction + entry.messageId">
              <small>{{ entry.displayName || entry.personId || '未记录身份' }}<span v-if="entry.personId"> · {{ entry.personId }}</span> · {{ new Date(entry.time*1000).toLocaleString(interfaceLocale, { timeZone: interfaceTimeZone }) }}</small>
              <p>{{ entry.text }}<small v-if="entry.truncated">（节选）</small></p>
            </div>
          </div>
          <div class="form-actions"><ActionButton v-if="history.offset" glass :disabled="busy" :action="() => lookup('history',Math.max(0,history!.offset-15))">上一页</ActionButton>
            <ActionButton v-if="history.nextOffset !== null" glass :disabled="busy" :action="() => lookup('history',history!.nextOffset!)">下一页</ActionButton></div>
        </template>
      </template>
      <footer class="chat-history-controls">
        <div v-if="!clearScope" class="form-actions">
          <ActionButton v-if="selected" glass :disabled="busy" :action="() => { clearScope='session' }">清除当前会话的记录</ActionButton>
          <ActionButton glass :disabled="busy" :action="() => { clearScope='account' }">清除整个账号的记录</ActionButton></div>
        <div v-else class="form-stack"><p>即将永久清除{{ clearScope === 'account' ? '账号 ' + account + ' 下所有会话' : selected?.name }}的消息和会话记忆，并暂停自动回复。</p>
          <div class="form-actions"><ActionButton glass :disabled="busy" :action="clear">确认清除</ActionButton>
            <ActionButton glass :disabled="busy" :action="() => {clearScope=''}">取消</ActionButton></div></div>
      </footer>
    </OsGlass>
    <p v-if="error" role="alert">{{ error }}</p><p v-else-if="message" role="status">{{ message }}</p>
  </aside>
</template>
