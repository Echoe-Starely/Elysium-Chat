<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from "vue";
import ActionButton from "./ActionButton.vue";
import OsGlass from "./OsGlass.vue";
import OsTabs from "./OsTabs.vue";
import cover from "./fish-writing-scene.webp";
import { ChatRequestError, createChatRequest } from "../services/chatGateway";
import { biliDiaryGateway, fishMessages, publicationLabels, validFishDate, type DiaryPart, type FishDiary, type FishReady } from "../services/chatBiliFish";

const props = defineProps<{ account?: FishReady; companion?: string; csrfToken?: string | null; active: boolean; biliIdle: boolean; biliError: string; diaryTime: string; disabled: boolean; retryDate: string; notice: string }>();
const emit = defineEmits<{ write: [date: string]; settled: [date: string]; refreshAccount: []; login: [] }>();
const transport = createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null });
const request = biliDiaryGateway(transport);
const tabs = computed(() => [
  { value: "impressions", label: "感想" },
  { value: "reader", label: "写给你的日记" },
  { value: "personal", label: author.value ? "私人日记" : "她自己的日记" },
  { value: "conversation", label: author.value ? "今日分享" : "朋友对话" },
]);
const sizes = [{ value: 16, label: "小" }, { value: 18, label: "标准" }, { value: 21, label: "大" }];
const id = useId();
const chapter = ref("reader");
const articleSize = ref(18);
const calendar = ref<HTMLDialogElement>();
const appearance = ref<HTMLDialogElement>();
const references = ref<HTMLDialogElement>();
const referencePart = ref<DiaryPart | null>(null);
const selectedDate = ref("");
const serverDate = ref("");
const entry = ref<FishDiary>();
const problem = ref("");
let revision = 0;

const beijingDay = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" });
const chineseDay = new Intl.DateTimeFormat("zh-CN", { timeZone: "UTC", year: "numeric", month: "long", day: "numeric", weekday: "long" });
const today = computed(() => props.account?.quota?.date || serverDate.value || beijingDay.format(new Date()));
const shownDate = computed(() => selectedDate.value || entry.value?.date || today.value);
const author = computed(() => {
  const day = entry.value;
  if (day?.companion || day?.reply || day?.summary || day?.publicDiary || (day?.pending === false && day.count)) {
    return day.companion;
  }
  return shownDate.value === today.value ? props.companion : undefined;
});
const waiting = computed(() => entry.value?.diaryStatus);
const diaryWait = computed(() => {
  if (waiting.value === "waiting_for_reading") return "等今天安排的阅读结束后，再写日记。";
  if (waiting.value !== "collecting") return "";
  return props.diaryTime
    ? `今天的日记会在北京时间 ${props.diaryTime} 后整理。`
    : "到了设定的时间，伙伴会整理今天的日记。";
});
const recordDays = computed(() => {
  const dates = new Set<string>();
  for (const record of props.account?.records ?? []) {
    const time = new Date(record.createdAt * 1000);
    if (record.status !== "no_evidence" && Number.isFinite(time.getTime())) dates.add(beijingDay.format(time));
  }
  return [...dates].filter(validFishDate).sort().reverse();
});
const mostRecent = computed(() => recordDays.value.find(date => date <= today.value) ?? "");

function formatDay(date: string) {
  return chineseDay.format(new Date(date + "T12:00:00Z")).replace(/(星期.)$/u, " · $1");
}
const month = ref(today.value.slice(0, 7));
const monthLabel = computed(() => Number(month.value.slice(0, 4)) + " 年 " + Number(month.value.slice(5)) + " 月");
const days = computed(() => {
  const start = new Date(month.value + "-01T00:00:00Z");
  const count = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
  return [
    ...Array<string>((start.getUTCDay() + 6) % 7).fill(""),
    ...Array.from({ length: count }, (_, index) => month.value + "-" + String(index + 1).padStart(2, "0")),
  ];
});
function showCalendar() {
  month.value = shownDate.value.slice(0, 7);
  calendar.value?.showModal();
}
function moveMonth(offset: number) {
  const date = new Date(month.value + "-01T00:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + offset);
  month.value = date.toISOString().slice(0, 7);
}
function hasReading(date: string) {
  return recordDays.value.includes(date) || (entry.value?.date === date && entry.value.count > 0);
}
function choose(value: string) {
  if (validFishDate(value) && value >= "1970-01-01" && value <= today.value) selectedDate.value = value;
  calendar.value?.close();
}
async function loadDate(date: string, turn: number): Promise<FishDiary | undefined> {
  const uid = props.account?.uid;
  problem.value = props.biliError;
  if (!uid) return;
  try {
    const reply = await request(uid, date);
    if (turn !== revision) return;
    if (reply.status === "idle" || (reply.status === "diary" && reply.uid !== uid)) {
      problem.value = "B 站账号已变化，请刷新账号状态。";
      emit("refreshAccount");
    } else if (reply.status === "error") {
      problem.value = fishMessages[reply.error] ?? "暂时无法读取日记。";
      if (reply.error === "bili_uid_mismatch") emit("refreshAccount");
    } else if (!date || reply.date === date) {
      return reply;
    } else {
      problem.value = "暂时无法读取这一天的日记。";
    }
  } catch (error) {
    if (turn !== revision) return;
    problem.value = error instanceof ChatRequestError && (error.status === 401 || error.status === 403)
      ? "请重新登录 Elysium OS。" : "暂时无法读取这一天的日记。";
  }
}
async function read(clear = false) {
  const turn = ++revision;
  if (clear) {
    entry.value = undefined;
    references.value?.close();
    referencePart.value = null;
  }
  let day = await loadDate(selectedDate.value, turn);
  if (turn !== revision || !day) return;
  if (!selectedDate.value) {
    serverDate.value = day.date;
    const previous = recordDays.value.find(date => date < serverDate.value);
    if (!problem.value && !day.count && previous &&
        day.diaryStatus !== "waiting_for_reading" && day.diaryStatus !== "collecting") {
      day = await loadDate(previous, turn);
      if (turn !== revision || !day) return;
    }
  }
  entry.value = day;
  if (!diaryWait.value && day.pending === false) emit("settled", day.date);
}
watch([selectedDate, () => props.csrfToken, () => props.account?.uid, () => props.account?.settings.thoughts,
  () => props.account?.quota?.date, () => props.biliIdle, () => props.biliError], () => read(true), { immediate: true });
watch(() => props.diaryTime, () => { if (props.active) void read(); });
watch(() => [props.account?.job.status, props.account?.job.requestId, props.account?.records[0]?.createdAt].join("/"), () => {
  if (props.account && props.account.job.status !== "running") void read();
});
function refreshVisible() { if (props.active && !document.hidden) void read(); }
watch(() => props.active, active => { if (active) refreshVisible(); });
let refreshTimer: ReturnType<typeof setInterval>;
onMounted(() => {
  document.addEventListener("visibilitychange", refreshVisible);
  refreshTimer = setInterval(refreshVisible, 60_000);
});
onBeforeUnmount(() => { revision++; clearInterval(refreshTimer); document.removeEventListener("visibilitychange", refreshVisible); });
const activityKinds = [
  { key: "comment", label: "评论" },
  { key: "danmaku", label: "弹幕" },
] as const;
const impressions = computed(() => {
  const diary = entry.value;
  if (!diary) return [];
  const saved = new Map(diary.impressions?.map(row => [row.bvid, row]));
  const recent = new Map((props.account?.records ?? [])
    .filter(row => beijingDay.format(new Date(row.createdAt * 1000)) === diary.date)
    .map(row => [row.bvid, row]));
  return diary.sources.map(source => {
    const material = saved.get(source.bvid) ?? recent.get(source.bvid);
    return { ...source, thought: diary.privateEnabled ? material?.thought : undefined,
      activity: activityKinds.map(action => {
        const status = material?.publications?.[action.key];
        return { ...action, status: status ? publicationLabels[status] : "无发送记录" };
      }) };
  });
});
const privateEnabled = computed(() => entry.value?.privateEnabled !== false && props.account?.settings.thoughts !== false);
const sections = computed(() => {
  const day = entry.value;
  const finished = day && day.count > 0 && day.pending === false;
  const wait = diaryWait.value;
  return [
    { key: "reader", part: wait ? null : day?.publicDiary,
      empty: wait || (finished ? "这天没有特别想分享的事。" : "这一天还没有写给你的日记。") },
    { key: "personal", part: !wait && privateEnabled.value ? day?.privateDiary : null,
      empty: !privateEnabled.value ? "私人日记已关闭。" : wait || (finished ? "这天的私人日记留白了。" : "这一天还没有私人日记。") },
  ];
});
const referenceSources = computed(() => (entry.value?.sources ?? []).filter(source => referencePart.value?.refs.includes(source.bvid)));
const platform = computed(() => ({
    name: "哔哩哔哩",
    homepage: "https://www.bilibili.com/",
    profile: entry.value?.uid ? { url: `https://space.bilibili.com/${entry.value.uid}`, label: `UID ${entry.value.uid}` } : null,
    listLabel: "这天看过的视频",
    sources: (entry.value?.sources ?? []).slice(0, 3).map(source => ({
      url: source.url, label: source.title,
      excerpt: props.account?.records.find(record => record.bvid === source.bvid && record.page === source.page &&
        beijingDay.format(new Date(record.createdAt * 1000)) === shownDate.value)?.summary ?? "",
    })),
}));
function showSources(part: DiaryPart) {
  referencePart.value = part;
  references.value?.showModal();
}
const paragraphs = (text: string) => text.split(/\r?\n\s*\r?\n/u);
const coverQuote = computed(() => {
  if (diaryWait.value) return "";
  const reply = entry.value?.reply?.text.trim();
  if (!reply) return "";
  const sentence = reply.match(/[^。！？；\r\n]+[。！？；]?[”’」』]?/gu)?.at(-1)?.trim() || reply;
  const characters = Array.from(sentence);
  return characters.length > 56 ? characters.slice(0, 55).join("") + "…" : sentence;
});
const canWrite = computed(() => {
  const day = entry.value;
  if (!day?.count) return false;
  return day.pending ?? (!day.summary || !day.publicDiary || !day.reply ||
    (day.privateEnabled && props.account?.settings.thoughts && !day.privateDiary));
});
</script>

<template>
  <section class="fish-day" :aria-labelledby="id + '-title'" :style="{ '--journal-type-size': articleSize + 'px' }">
    <header class="day-stage">
      <div class="day-stage-content">
        <h1 :id="id + '-title'">{{ author || "大肥鱼" }}的一天</h1>
        <div class="day-date">
          <time :datetime="shownDate">{{ formatDay(shownDate) }}</time>
          <button type="button" class="pill calendar-launch" aria-haspopup="dialog" :aria-controls="id + '-calendar'" @click="showCalendar">
            <svg viewBox="0 0 20 20" aria-hidden="true"><rect x="3" y="4.5" width="14" height="12" rx="2" /><path d="M6.5 3v3m7-3v3M3 8h14" /></svg>
            翻日历
          </button>
        </div>
        <OsGlass v-if="coverQuote" as="blockquote" class="daily-line" tint="#112142" :opacity="56" :blur="13" :optical="false">
          <p>「{{ coverQuote }}」</p>
        </OsGlass>
      </div>
      <img class="day-art" :src="cover" width="2172" height="724" :alt="author ? '蓝发女孩坐在书桌前写日记' : '大肥鱼坐在书桌后的椅子上，低头在摊开的手记上写字'" fetchpriority="high">
    </header>

    <div v-if="entry" class="journal-spread">
      <article class="reading-sheet" :aria-label="author ? '当天日记与分享' : '当天日记与朋友对话'">
        <OsTabs v-model="chapter" :place-on-first-layout="!author" :items="tabs" label="当天分册" class="reading-tabs">
          <template #rail-end>
            <button type="button" class="pill type-trigger" aria-haspopup="dialog" aria-label="调整正文字号" @click="appearance?.showModal()">字号</button>
          </template>
          <template #impressions>
            <div class="reading-content">
              <p v-if="!impressions.length" class="day-status">这一天还没有视频阅读记录。</p>
              <ul v-else class="impression-list">
                <li v-for="video in impressions" :key="video.bvid">
                  <h3><a :href="video.url" target="_blank" rel="noreferrer">{{ video.title }}</a></h3>
                  <p v-if="video.thought" class="journal-prose">{{ video.thought }}</p>
                  <p v-else class="impression-note">{{ privateEnabled ? "没有保存感想。" : "感想保存已关闭。" }}</p>
                  <dl class="impression-activity">
                    <div v-for="action in video.activity" :key="action.key">
                      <dt>{{ action.label }}</dt>
                      <dd>{{ action.status }}</dd>
                    </div>
                  </dl>
                </li>
              </ul>
            </div>
          </template>
          <template v-for="section in sections" :key="section.key" #[section.key]>
            <div class="reading-content">
              <template v-if="section.part">
                <div class="journal-prose">
                  <p v-for="(line, i) in paragraphs(section.part.text)" :key="i">{{ line }}</p>
                </div>
                <button class="text-action" type="button" aria-haspopup="dialog" @click="showSources(section.part)">查看文中来源</button>
              </template>
              <p v-if="!section.part"
                class="day-status" :role="diaryWait ? 'status' : undefined">{{ section.empty }}</p>
            </div>
          </template>
          <template #conversation>
            <div class="reading-content">
              <p v-if="diaryWait" class="day-status" role="status">{{ diaryWait }}</p>
              <template v-else-if="entry?.reply">
                <section v-if="!author" class="dialogue-turn">
                  <h3>爱莉希雅</h3>
                  <p class="journal-prose">{{ entry.question }}</p>
                </section>
                <section class="dialogue-turn">
                  <h3>{{ author || "大肥鱼" }}</h3>
                  <p class="journal-prose">{{ entry.reply.text }}</p>
                </section>
                <button class="text-action" type="button" aria-haspopup="dialog" @click="showSources(entry.reply)">{{ author ? "查看视频来源" : "查看对话来源" }}</button>
              </template>
              <p v-else class="day-status">{{ author ? "这一天还没有可分享的视频。" : entry?.count && entry.pending === false ? "这天大肥鱼没有留下公开答话。" : "这一天还没有基于公开阅读的对话。" }}</p>
            </div>
          </template>
        </OsTabs>
        <footer v-if="entry && !diaryWait && (canWrite || retryDate === entry.date || notice)" class="day-operations">
          <button v-if="canWrite || retryDate === entry.date" type="button" class="pill" :disabled="disabled || (!!retryDate && retryDate !== entry.date)"
            @click="emit('write', entry.date)">{{ retryDate === entry.date ? "重试日记请求" : "补写这一天的日记" }}</button>
          <p v-if="notice" role="status">{{ notice }}</p>
        </footer>
      </article>

      <aside class="day-notes" aria-label="当天小结与阅读来源">
        <OsGlass class="day-recap" :opacity="66" :blur="17">
          <h3>当天小结</h3>
          <p v-if="diaryWait">小结会随日记一起更新。</p>
          <template v-else-if="entry?.summary">
            <p v-for="(line, i) in paragraphs(entry.summary.text)" :key="i">{{ line }}</p>
            <button class="text-action" type="button" aria-haspopup="dialog" @click="showSources(entry.summary)">查看小结来源</button>
          </template>
          <p v-else>{{ !entry?.count ? "这一天没有可用于日记的阅读材料。" : entry.pending === false ? "这一天的小结留白了。" : "当天小结还没有写好。" }}</p>
          <button v-if="!entry?.count && mostRecent && mostRecent !== shownDate" class="text-action" type="button" @click="choose(mostRecent)">翻回最近有记录的一天</button>
        </OsGlass>
        <section v-if="entry?.sources.length" class="day-sources">
          <header class="sources-heading"><h3>看过的视频</h3><small>{{ entry.sources.length }} 部</small></header>
          <ul>
            <li v-for="source in entry.sources" :key="source.bvid">
              <a :href="source.url" target="_blank" rel="noreferrer">{{ source.title }}</a>
            </li>
          </ul>
        </section>
        <p v-if="problem" role="status" class="day-status">{{ problem }}
          <button type="button" class="text-action" @click="read()">重新读取日记</button>
        </p>
      </aside>
    </div>
    <div v-else class="reading-sheet day-loading">
      <template v-if="problem">
        <p role="alert">{{ problem }}</p>
        <ActionButton glass class="self-start" :action="() => read()">重新读取日记</ActionButton>
      </template>
      <template v-else-if="biliIdle">
        <p>登录哔哩哔哩后，可以查看{{ companion || "大肥鱼" }}的阅读日记。</p>
        <ActionButton glass class="self-start" :action="() => emit('login')">前往账号登录</ActionButton>
      </template>
      <p v-else role="status">正在读取这一天的日记…</p>
    </div>

    <nav class="journal-platforms" aria-label="阅读平台">
      <OsGlass class="journal-platform"
        :opacity="62" :blur="12" :optical="false" tint="var(--journal-rail)">
        <a class="journal-homepage" :href="platform.homepage" target="_blank" rel="noreferrer"
          aria-label="打开哔哩哔哩主页">
          <span>{{ platform.name }}</span>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 12 12 4M5 4h7v7" /></svg>
        </a>
        <div class="journal-platform-detail">
          <a v-if="platform.profile" class="platform-profile" :href="platform.profile.url" target="_blank"
            rel="noreferrer" :aria-label="platform.name + ' 账号主页 ' + platform.profile.label">{{ platform.profile.label }}</a>
          <h3 v-if="platform.sources.length">{{ platform.listLabel }}</h3>
        </div>
        <ul v-if="platform.sources.length" class="journal-platform-sources" :aria-label="platform.name + '这天的浏览记录'">
          <li v-for="source in platform.sources" :key="source.url">
            <a :href="source.url" :aria-label="source.label" target="_blank" rel="noreferrer">
              <span>{{ source.label }}</span>
              <small v-if="source.excerpt">{{ source.excerpt }}</small>
            </a>
          </li>
        </ul>
      </OsGlass>
    </nav>

    <dialog :id="id + '-calendar'" ref="calendar" class="journal-dialog" :aria-labelledby="id + '-calendar-title'">
      <header><h3 :id="id + '-calendar-title'">日记日历</h3><button type="button" class="pill" @click="calendar?.close()">关闭</button></header>
      <div class="month-controls">
        <button type="button" class="pill" :disabled="month <= '1970-01'" @click="moveMonth(-1)">上个月</button>
        <strong aria-live="polite">{{ monthLabel }}</strong>
        <button type="button" class="pill" :disabled="month >= today.slice(0, 7)" @click="moveMonth(1)">下个月</button>
      </div>
      <div class="calendar-grid weekdays" aria-hidden="true"><span v-for="week in ['一','二','三','四','五','六','日']" :key="week">{{ week }}</span></div>
      <div class="calendar-grid">
        <template v-for="(date, i) in days" :key="date || 'gap-' + i">
          <span v-if="!date" aria-hidden="true"></span>
          <button v-else type="button" :class="{ 'has-reading': hasReading(date) }" :aria-pressed="date === shownDate" :disabled="date > today"
            :aria-label="formatDay(date) + (hasReading(date) ? '，有阅读记录' : '')" @click="choose(date)">{{ Number(date.slice(-2)) }}</button>
        </template>
      </div>
      <footer class="calendar-help"><span class="calendar-legend">有阅读记录</span><button class="pill" type="button" @click="choose(today)">回到今天</button></footer>
    </dialog>
    <dialog ref="appearance" class="journal-dialog" :aria-labelledby="id + '-type'">
      <header><h3 :id="id + '-type'">正文字号</h3><button type="button" class="pill" @click="appearance?.close()">关闭</button></header>
      <div class="size-options">
        <button v-for="size in sizes" :key="size.value" type="button" class="pill" :aria-pressed="articleSize === size.value" @click="articleSize = size.value">{{ size.label }}</button>
      </div>
    </dialog>
    <dialog ref="references" class="journal-dialog" :aria-labelledby="id + '-sources'" @close="referencePart = null">
      <header><h3 :id="id + '-sources'">本篇来源</h3><button type="button" class="pill" @click="references?.close()">关闭</button></header>
      <ul class="reference-items">
        <li v-for="source in referenceSources" :key="source.bvid"><a :href="source.url" target="_blank" rel="noreferrer">{{ source.title }}</a></li>
      </ul>
    </dialog>
  </section>
</template>

<style scoped>
.fish-day {
  --journal-paper: #fbfbfe;
  --journal-rail: #edf0f7;
  --journal-ink: #222a41;
  --journal-muted: #4b556e;
  --journal-link: #31569d;
  --journal-divider: #d6dceb;
  --journal-shadow: #28325225;
  --cover-ink: #151b36;
  position: relative;
  min-width: 0;
}
:global(.console[data-eu-resolved-theme="dark"] .fish-day) {
  --journal-paper: #242836;
  --journal-rail: #303547;
  --journal-ink: #f4f6ff;
  --journal-muted: #c4cce0;
  --journal-link: #adc5ff;
  --journal-divider: #47516b;
  --journal-shadow: #0507115e;
}
.day-stage {
  position: relative;
  isolation: isolate;
  display: flex;
  align-items: center;
  min-height: clamp(326px, 26vw, 390px);
  padding: 38px clamp(25px, 5.4vw, 74px) 60px;
  overflow: hidden;
  border-radius: 30px;
  background-color: var(--cover-ink);
  color: #fbfcff;
}
.day-art {
  position: absolute;
  z-index: -2;
  inset: 0 0 auto auto;
  width: auto;
  max-width: none;
  height: 100%;
}
.day-stage::before {
  content: "";
  position: absolute;
  z-index: -1;
  inset: 0;
  background: linear-gradient(90deg, var(--cover-ink) 9%, #151b36e8 32%, #151b3659 53%, transparent 73%);
}
.day-stage-content { position: relative; min-width: 0; max-width: 55%; }
.day-stage h1 {
  overflow-wrap: anywhere;
  font-size: clamp(44px, 5.5vw, 72px);
  line-height: 1.14;
  font-weight: 720;
  letter-spacing: -.035em;
}
.day-date { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 13px; margin-top: 9px; }
.day-date time { color: #d9e4ff; font-size: 15px; font-variant-numeric: tabular-nums; }
.calendar-launch.pill {
  gap: 6px;
  min-height: 44px;
  padding-inline: 11px;
  border: 1px solid #a8b9d052;
  background: #222f51;
  color: #f1f6ff;
  box-shadow: none;
  font-size: 14px;
  white-space: nowrap;
}
.calendar-launch.pill:hover { background: #314165; }
.calendar-launch svg { width: 16px; fill: none; stroke: currentColor; stroke-width: 1.45; stroke-linecap: round; }
.daily-line {
  width: fit-content;
  max-width: 100%;
  margin: 14px 0 0;
  padding: 10px 15px;
  border-radius: 15px;
  color: #f5f7ff;
  font-size: 17px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.daily-line :deep(.os-glass__rim) { border-color: #dbe5ff4d; }
.journal-spread {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 2.1fr) minmax(275px, 1fr);
  align-items: start;
  gap: clamp(20px, 3vw, 36px);
  margin: -25px 24px 0;
}
.reading-sheet {
  min-width: 0;
  overflow: clip;
  border-radius: 23px;
  background: var(--journal-paper);
  color: var(--journal-ink);
  box-shadow: 0 13px 32px -17px var(--journal-shadow);
}
.reading-tabs :deep(> div:first-child) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 10px clamp(12px, 2.25vw, 28px);
  background: var(--journal-rail);
}
.reading-tabs :deep(.os-tabs__list) { flex-wrap: wrap; gap: 3px; }
.reading-tabs :deep(.os-tabs__list button) { min-width: 0; padding-inline: 13px; font-size: 14px; white-space: nowrap; }
.reading-tabs :deep(.os-tabs__list button:focus-visible) { outline-offset: -2px; }
.reading-tabs :deep(.os-tabs__list [aria-selected="true"]) { color: var(--journal-ink); }
.type-trigger { min-height: 44px; white-space: nowrap; }
.reading-content { padding: 31px clamp(23px, 4vw, 52px) 30px; }
.journal-prose {
  max-width: 38em;
  font-size: var(--journal-type-size);
  line-height: 1.93;
  letter-spacing: .016em;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}
.journal-prose p + p { margin-top: 1.1em; }
.impression-list { list-style: none; margin: 0; padding: 0; }
.impression-list > li + li {
  margin-block-start: 22px;
  padding-block-start: 20px;
  border-block-start: 1px solid var(--journal-divider);
}
.impression-list h3 { margin: 0 0 6px; font-size: 16px; line-height: 1.5; overflow-wrap: anywhere; }
.impression-list h3 a { color: var(--journal-link); text-underline-offset: .18em; }
.impression-note { color: var(--journal-muted); font-size: 14px; }
.impression-activity { display: flex; flex-wrap: wrap; gap: 4px 18px; margin: 9px 0 0; font-size: 13px; }
.impression-activity div { display: flex; gap: 6px; }
.impression-activity dt { color: var(--journal-muted); }
.impression-activity dd { margin: 0; }
.reading-content ::selection { background: var(--journal-divider); color: var(--journal-ink); }
.fish-day .text-action {
  min-height: 44px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--journal-link);
  font-size: 14px;
  font-weight: 650;
}
.fish-day .text-action:hover { text-decoration: underline; text-underline-offset: .22em; }
.reading-content > .text-action { margin-top: 12px; }
.dialogue-turn + .dialogue-turn { margin-top: 23px; }
.dialogue-turn h3 { margin-bottom: 4px; color: var(--journal-link); font-size: 15px; font-weight: 700; }
.day-operations { padding: 0 clamp(23px, 4vw, 52px) 24px; }
.day-operations p { margin-top: 7px; }
.day-loading { position: relative; margin: -25px 24px 0; padding: 25px; }
.day-loading .pill { margin-top: 10px; }
.day-status { color: var(--journal-muted); }

.day-notes { min-width: 0; padding-top: 45px; }
.day-recap { padding: 23px 24px; }
.day-notes h3 { font-size: 19px; letter-spacing: -.015em; }
.day-recap p { margin-top: 10px; color: var(--os-muted); font-size: 15px; line-height: 1.8; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
.day-recap .text-action { margin-block: 4px -8px; }
.day-sources { padding: 24px 15px 0; }
.sources-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.sources-heading small { flex: none; color: var(--os-muted); }
.day-sources ul, .reference-items { list-style: none; margin: 10px 0 0; padding: 0; }
.day-sources li, .reference-items li { border-top: 1px solid var(--os-divider); overflow-wrap: anywhere; }
.day-sources a, .reference-items a {
  display: block;
  min-height: 44px;
  padding-block: 10px;
  color: var(--journal-link);
  font-size: 14px;
  line-height: 1.65;
  text-decoration: underline;
  text-underline-offset: .22em;
}
.day-sources a:hover, .reference-items a:hover { color: var(--os-text); }

.journal-platforms {
  max-inline-size: 22rem;
  margin: 24px clamp(3px, 2vw, 24px) 0;
}
.journal-platform { min-width: 0; padding-inline: 16px; border-radius: 16px; }
.journal-homepage {
  display: flex;
  min-height: 44px;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--journal-ink);
  font-size: 15px;
  font-weight: 700;
  text-decoration: none;
}
.journal-homepage svg {
  width: 14px;
  flex: none;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.4;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.journal-homepage:hover { color: var(--journal-link); }
.journal-platform-sources, .journal-platform-detail { display: none; }

@media (min-width: 1728px) {
  .journal-platforms { display: block; margin: 0; }
  .journal-platform {
    --platform-width: clamp(158px, calc((100vw - 1288px) / 2 - 80px), 340px);
    --platform-gap: max(24px, calc((100vw - 1288px - 2 * var(--platform-width)) * .22));
    position: absolute;
    inset-block-start: 58px;
    width: var(--platform-width);
    padding: 12px clamp(16px, 1.3vw, 26px) 18px;
    inset-inline-end: calc(100% + var(--platform-gap));
    transform: perspective(930px) rotateY(15deg);
  }
  .journal-homepage { min-height: 65px; font-size: clamp(21px, 1.2vw, 32px); }
  .journal-platform-detail { display: block; }
  .platform-profile { display: inline-block; max-width: 100%; padding-block: 6px 10px; color: var(--journal-link); font-size: 14px; overflow-wrap: anywhere; }
  .journal-platform-detail h3 { margin: 16px 0 8px; font-size: 14px; color: var(--journal-muted); }
  .journal-platform-sources { display: block; margin: 0; padding: 0; list-style: none; }
  .journal-platform-sources li { border-block-start: 1px solid var(--journal-divider); }
  .journal-platform-sources a {
    display: grid;
    align-content: center;
    gap: 6px;
    min-height: 44px;
    padding-block: 8px;
    color: var(--journal-muted);
    font-size: 14px;
    line-height: 1.5;
    text-decoration: none;
    overflow-wrap: anywhere;
  }
  .journal-platform-sources span, .journal-platform-sources small { display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
  .journal-platform-sources span { color: var(--journal-ink); }
  .journal-platform-sources small { font-size: 13px; line-height: 1.6; -webkit-line-clamp: 3; }
  .journal-platform-sources a:hover { color: var(--journal-link); text-decoration: underline; text-underline-offset: .18em; }
}

.journal-dialog {
  width: min(410px, calc(100% - 24px));
  max-height: calc(100dvh - 30px);
  padding: 22px;
  border: 0;
  border-radius: 24px;
  background: var(--os-solid);
  color: var(--os-text);
  box-shadow: 0 20px 62px #050b1a52;
}
.journal-dialog::backdrop { background: #141b315e; backdrop-filter: blur(6px); }
.journal-dialog header, .month-controls, .size-options, .calendar-help { display: flex; align-items: center; gap: 8px; }
.journal-dialog header, .month-controls, .calendar-help { justify-content: space-between; }
.journal-dialog .pill { min-height: 44px; padding-inline: 11px; white-space: nowrap; }
.month-controls { margin-block: 16px 12px; }
.calendar-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 3px; text-align: center; }
.weekdays { padding-bottom: 8px; color: var(--os-muted); }
.calendar-grid button {
  position: relative;
  min-height: 42px;
  padding: 0;
  color: var(--os-text);
  background: transparent;
  border: 0;
  border-radius: 10px;
  font-variant-numeric: tabular-nums;
}
.calendar-grid button:hover:not(:disabled) { background: var(--control-fill); }
.calendar-grid button[aria-pressed="true"] { background: var(--os-blue); color: var(--os-canvas); }
.calendar-grid button:disabled { opacity: .36; }
.calendar-grid .has-reading::after, .calendar-legend::before { content: ""; width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.calendar-grid .has-reading::after { position: absolute; bottom: 3px; inset-inline-start: calc(50% - 2.5px); }
.calendar-help { margin-top: 12px; font-size: 14px; color: var(--os-muted); }
.calendar-legend { display: inline-flex; align-items: center; gap: 6px; }
.size-options { margin-top: 16px; }
.size-options button { flex: 1; }
.size-options [aria-pressed="true"] { font-weight: 700; border-color: var(--os-blue); color: var(--os-blue); }

@media (max-width: 925px) {
  .day-stage { min-height: clamp(244px, 35.4vw, 290px); padding-block: 24px 44px; }
  .day-stage-content { max-width: 46%; }
  .day-stage h1 { font-size: clamp(34px, 5.4vw, 49px); }
  .daily-line { font-size: 16px; }
}
@media (max-width: 860px) {
  .journal-spread { grid-template-columns: minmax(0, 1fr); gap: 19px; margin-inline: 7px; }
  .day-notes { padding-top: 0; }
}
@media (max-width: 620px) {
  .day-stage { display: block; min-height: 0; padding: 0; border-radius: 23px; }
  .day-stage::before { display: none; }
  .day-stage-content { max-width: none; padding: 15px 17px 12px; }
  .day-stage h1 { font-size: clamp(27px, 6.5vw, 34px); }
  .day-date { margin-top: 4px; }
  .day-date time { font-size: 13px; }
  .daily-line { padding: 6px 9px; margin-top: 5px; font-size: 13px; line-height: 1.55; }
  .day-art { position: static; display: block; width: 100%; height: clamp(168px, 52vw, 218px); object-fit: cover; object-position: right center; }
  .journal-spread { margin: -11px 3px 0; }
  .reading-sheet { border-radius: 18px; }
  .reading-tabs :deep(> div:first-child) { padding: 6px 7px; gap: 4px; }
  .reading-tabs :deep(.os-tabs__list) { gap: 1px; }
  .reading-tabs :deep(.os-tabs__list button) { padding-inline: 4px; font-size: 13px; }
  .type-trigger { padding-inline: 8px; font-size: 13px; }
  .reading-content { padding: 21px 17px 19px; }
  .journal-prose { font-size: calc(var(--journal-type-size) - 1px); }
  .day-recap { padding: 17px 18px; }
  .day-loading { margin: -11px 3px 0; padding: 20px; }
}
</style>
