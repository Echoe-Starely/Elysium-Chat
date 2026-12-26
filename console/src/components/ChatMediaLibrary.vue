<script setup lang="ts">
import { ref, watch } from "vue";
import type { ChatLibraryAsset, ChatLibraryUpload } from "@elysium/os-contracts";
import ActionButton from "./ActionButton.vue";
import OsGlass from "./OsGlass.vue";
import OsSelect from "./OsSelect.vue";
import { readChatImage } from "../services/chatMedia";

const props = defineProps<{
  accountId: string; assets: ChatLibraryAsset[]; busy: boolean;
  save: (asset: ChatLibraryUpload) => Promise<boolean>;
  remove: (accountId: string, id: string) => Promise<boolean>;
}>();
const input = ref<HTMLInputElement>(), file = ref<File>();
const name = ref(""), description = ref(""), error = ref(""), deleting = ref("");
const kind = ref<ChatLibraryAsset["kind"]>("sticker"), reading = ref(false);
const kinds = [{ value:"sticker", label:"表情包" }, { value:"image", label:"图片" }, { value:"reference", label:"角色参考图" }];
function clear() {
  file.value = undefined;
  name.value = description.value = error.value = deleting.value = "";
  if (input.value) input.value.value = "";
}
watch(() => props.accountId, clear);
function choose(event: Event) {
  const selected = (event.target as HTMLInputElement).files?.[0];
  if (!selected) return;
  file.value = selected;
  if (!name.value.trim()) name.value = selected.name.replace(/\.[^.]+$/, "").slice(0, 40);
  error.value = "";
}
async function save() {
  const accountId = props.accountId, selected = file.value;
  if (!accountId || !selected || reading.value || props.busy) return;
  reading.value = true;
  error.value = "";
  try {
    const dataUrl = await readChatImage(selected);
    if (props.accountId !== accountId || file.value !== selected) return;
    const ok = await props.save({ accountId, name:name.value.trim(), description:description.value.trim(), kind:kind.value, dataUrl });
    if (ok && accountId === props.accountId) clear();
  } catch (failure) {
    if (accountId === props.accountId) error.value = failure instanceof Error ? failure.message : "读取素材失败";
  } finally { reading.value = false; }
}
</script>

<template>
  <OsGlass class="card form-stack chat-form-card">
    <h2>图片与表情包素材</h2>
    <p v-if="!accountId">登录 QQ 后可管理该账号的素材。</p>
    <template v-else>
      <div class="form-actions">
        <ActionButton glass :disabled="busy || reading" :action="() => input?.click()">选择图片</ActionButton>
        <span v-if="file">{{ file.name }}</span>
        <input ref="input" type="file" hidden accept="image/png,image/jpeg,image/gif,image/webp" aria-label="上传图片素材" @change="choose">
      </div>
      <small>每份最多 4 MiB，每个 QQ 账号最多 40 份、合计 64 MiB。GIF 保留动画。</small>
      <label class="field">素材名称<input v-model="name" maxlength="40" :disabled="busy || reading"></label>
      <label class="field">内容与适用场合<textarea v-model="description" rows="2" maxlength="200" :disabled="busy || reading"></textarea></label>
      <OsSelect label="用途" :options="kinds" :model-value="kind" :disabled="busy || reading" @update:model-value="kind = $event as ChatLibraryAsset['kind']" />
      <small v-if="kind === 'reference'">开启图片理解后，这个账号的模型每次可参考最多三张角色图，聊天来图优先。</small>
      <div class="form-actions">
        <ActionButton glass :disabled="busy || reading || !file || !name.trim() || assets.length >= 40" :action="save">保存素材</ActionButton>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <h3>已保存素材（{{ assets.length }}）</h3>
      <p v-if="!assets.length">暂无素材。开启自动选图后，模型也可以使用 QQ 内置表情。</p>
      <div v-for="asset in assets" :key="asset.id" class="service-line">
        <div><strong>{{ asset.name }}</strong> · {{ kinds.find(k => k.value === asset.kind)?.label }} · {{ Math.ceil(asset.bytes / 1024) }} KiB
          <p v-if="asset.description">{{ asset.description }}</p>
        </div>
        <div class="form-actions">
          <ActionButton v-if="deleting !== asset.id" glass :disabled="busy" :action="() => { deleting = asset.id }">移除</ActionButton>
          <template v-else>
            <ActionButton glass :disabled="busy" :action="async () => { if (await remove(accountId, asset.id)) deleting = '' }">确认移除</ActionButton>
            <ActionButton glass :disabled="busy" :action="() => { deleting = '' }">取消</ActionButton>
          </template>
        </div>
      </div>
    </template>
  </OsGlass>
</template>
