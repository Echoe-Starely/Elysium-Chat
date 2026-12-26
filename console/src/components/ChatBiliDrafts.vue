<script setup lang="ts">
import { computed } from "vue";
import { actionKinds, actionLabels, evidenceLink, missingDrafts, stamp, type FishActions, type FishRecord } from "../services/chatBiliFish";

const props = defineProps<{ record: FishRecord; actions: FishActions; disabled: boolean; retry: boolean; notice: string }>();
const emit = defineEmits<{ generate: [] }>();
const results = computed(() => actionKinds.flatMap(kind => {
  const draft = props.record.drafts?.find(r => r.kind === kind);
  const skipped = props.record.skippedDrafts?.find(r => r.kind === kind);
  const item = draft ?? skipped;
  return item ? [{ item, skipped: !draft }] : [];
}));
const pending = computed(() => missingDrafts(props.record, props.actions));
const refs = computed(() => (props.record.status === "visual_summary" ? props.record.frames ?? [] : props.record.evidence)
  .map(ref => ({ href: evidenceLink(props.record.url, ref.at, true), label: stamp(ref.at) })));
</script>

<template>
  <section v-if="results.length || pending.length" class="form-stack draft-preview" aria-label="互动草稿">
    <h3>互动草稿</h3>
    <article v-for="{ item, skipped } in results" :key="item.kind" class="form-stack">
      <h4>{{ actionLabels[item.kind] }}</h4>
      <small v-if="item.kind === 'mention'">{{ item.ownerUid ? '@' + item.ownerName + ' · UID ' + item.ownerUid : '主号未设置' }}</small>
      <p>{{ skipped ? '已跳过：' : '' }}{{ item.text }}</p>
      <a v-if="item.kind === 'share' && !skipped" :href="record.url" target="_blank" rel="noreferrer">分享草稿中的视频</a>
      <div v-if="item.refs.length" class="draft-refs"><span>草稿依据</span>
        <a v-for="i in item.refs" :key="i" :href="refs[i].href" target="_blank" rel="noreferrer">{{ refs[i].label }}</a>
      </div>
    </article>
    <p v-if="record.status === 'no_evidence'">这条日记缺少可引用的素材。</p>
    <button v-else-if="pending.length" type="button" class="pill self-start" :disabled="disabled" @click="emit('generate')">
      {{ retry ? '重试起草请求' : results.length ? '补齐互动草稿' : '生成互动草稿' }}
    </button>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>

<style scoped>
.draft-preview { border-top: 1px solid currentColor; padding-top: .8rem; }
.draft-preview article { gap: .4rem; }
.draft-preview p { white-space: pre-wrap; overflow-wrap: anywhere; }
.draft-refs { display: flex; flex-wrap: wrap; gap: .45rem .8rem; }
</style>
