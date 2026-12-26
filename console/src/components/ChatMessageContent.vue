<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { ChatMessage, ChatMessageSegment } from "@elysium/os-contracts";
import { mediaLabel, mediaPath } from "../services/chatMedia";

const props = defineProps<{ message: ChatMessage; accountId: string }>();
const failed = ref(new Set<string>());
const identity = computed(() => [props.accountId, props.message.kind, props.message.targetId, props.message.direction, props.message.id].join(":"));
watch(identity, () => failed.value.clear());
function path(segment: ChatMessageSegment) {
  if (segment.type === "text" || !segment.mediaId || failed.value.has(segment.mediaId)) return undefined;
  return mediaPath(props.accountId, props.message.kind, props.message.targetId, segment.mediaId);
}
</script>

<template>
  <p v-if="!message.segments?.length">{{ message.text }}</p>
  <p v-else class="chat-message-segments">
    <template v-for="(segment, index) in message.segments" :key="index">
      <span v-if="segment.type === 'text'">{{ segment.text }}</span>
      <span v-else-if="segment.mediaId && path(segment)" class="chat-media-content" :class="{ 'chat-face-content': segment.type === 'face' }">
        <img :src="path(segment)" :alt="mediaLabel(segment)"
          loading="lazy" decoding="async" @error="failed.add(segment.mediaId!)">
        <small v-if="segment.type === 'video'">视频预览</small>
      </span>
      <span v-else-if="segment.type === 'face'">［{{ mediaLabel(segment) }}］</span>
      <span v-else>［{{ mediaLabel(segment) }}暂不可用］</span>
    </template>
  </p>
</template>

<style scoped>
.chat-message-segments img { display:inline-block; max-inline-size:min(100%,22rem); max-block-size:16rem; vertical-align:middle; object-fit:contain; }
.chat-media-content { display:inline-flex; flex-direction:column; max-inline-size:100%; vertical-align:middle; }
.chat-face-content img { inline-size:1.75em; block-size:1.75em; }
</style>
