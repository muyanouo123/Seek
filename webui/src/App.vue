<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { useResearch } from './composables/useResearch'
import { buildLog } from './lib/log'

const { jobId, status, events, report, streamText, stats, error, start, cancel } = useResearch()

/** marked v12 的 parse 返回 string | Promise，强制同步。 */
function md(src: string): string {
  return marked.parse(src, { async: false }) as string
}

// ---- 输入 ----
const query = ref('')
const busy = computed(() => status.value === 'running')

function onStart() {
  const q = query.value.trim()
  if (q) start(q)
}

// ---- 报告渲染：流式防抖 + 权威整块替换 ----
const displayText = computed(() => (report.value ? report.value : streamText.value))
const rendered = ref('')
let mdTimer: ReturnType<typeof setTimeout> | null = null
watch(displayText, (text) => {
  if (mdTimer) clearTimeout(mdTimer)
  mdTimer = setTimeout(() => {
    const t = text.trim()
    rendered.value = t ? DOMPurify.sanitize(md(t)) : ''
  }, 300)
})
onBeforeUnmount(() => {
  if (mdTimer) clearTimeout(mdTimer)
})

// ---- 进度日志 ----
const log = computed(() => buildLog(events.value))

// ---- 历史报告 ----
type ReportItem = { name: string; size: number; mtime: number; lines: number }
const reports = ref<ReportItem[]>([])
const historyContent = ref<string | null>(null)
const loadingReports = ref(false)

async function loadReports() {
  loadingReports.value = true
  try {
    const r = await fetch('/api/reports')
    if (r.ok) {
      const data = (await r.json()) as { reports: ReportItem[] }
      reports.value = data.reports
    }
  } catch {
    /* 后端没起时静默 */
  } finally {
    loadingReports.value = false
  }
}

async function viewReport(name: string) {
  const r = await fetch(`/api/reports/${encodeURIComponent(name)}`)
  if (r.ok) {
    const data = (await r.json()) as { content: string }
    historyContent.value = data.content
  }
}

function backToLive() {
  historyContent.value = null
}

function fmtTime(ts: number) {
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function fmtSize(n: number) {
  return n > 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`
}

const statusLabel = computed(() => {
  const map: Record<string, string> = {
    idle: '待命',
    running: '研究中…',
    done: '已完成',
    cancelled: '已取消',
    error: '出错',
  }
  return map[status.value] || status.value
})

loadReports()
</script>

<template>
  <div class="app">
    <header class="topbar">
      <div class="title">
        <span class="logo">🔬</span>
        <span>深度研究 Agent</span>
        <span class="status-badge" :class="status">{{ statusLabel }}</span>
      </div>
      <div class="stats">
        <span v-if="jobId" class="stat">任务 <code>{{ jobId }}</code></span>
        <span v-if="stats.elapsed_seconds" class="stat">⏱ {{ stats.elapsed_seconds }}s</span>
        <span v-if="stats.iterations" class="stat">🔄 {{ stats.iterations }} 轮</span>
        <span v-if="stats.compactions" class="stat">📦 压缩 {{ stats.compactions }} 次</span>
      </div>
    </header>

    <main class="layout">
      <!-- 左列：输入 + 日志 -->
      <section class="left">
        <div class="input-box">
          <textarea
            v-model="query"
            placeholder="输入研究主题，例如：MCP（Model Context Protocol）是什么？它解决了什么问题？"
            :disabled="busy"
            rows="3"
            @keydown.ctrl.enter="onStart"
          ></textarea>
          <div class="actions">
            <button class="primary" :disabled="busy || !query.trim()" @click="onStart">
              {{ busy ? '研究中…' : '开始研究' }}
            </button>
            <button class="danger" :disabled="!busy" @click="cancel">取消</button>
          </div>
          <div v-if="error" class="error-banner">⚠ {{ error }}</div>
        </div>

        <div class="log-box">
          <div class="log-head">研究日志</div>
          <div class="log-body">
            <template v-if="log.length === 0">
              <div class="empty">输入主题，点击「开始研究」。</div>
            </template>
            <template v-for="(entry, i) in log" :key="i">
              <!-- 研究计划 -->
              <details v-if="entry.kind === 'plan'" class="log-plan" open>
                <summary>📋 研究计划（{{ entry.questions.length }} 个子问题）</summary>
                <ul>
                  <li v-for="(q, qi) in entry.questions" :key="qi">{{ q }}</li>
                </ul>
              </details>

              <!-- 工具调用（配对 tool_result 后带上摘要） -->
              <div v-else-if="entry.kind === 'tool'" class="log-tool" :class="{ err: entry.ok === false }">
                <span class="tool-ico">{{ entry.ok === false ? '✗' : '⚙' }}</span>
                <span class="tool-name">{{ entry.name }}</span>
                <span class="tool-iteration">第 {{ entry.iteration }} 轮</span>
                <div v-if="entry.summary" class="tool-summary">{{ entry.summary }}</div>
                <div v-else-if="entry.args" class="tool-args">{{ entry.args }}</div>
              </div>

              <!-- 上下文压缩 -->
              <div v-else-if="entry.kind === 'compact'" class="log-compact">
                📦 上下文已压缩：合并前 {{ entry.cut }} 轮，保留 {{ entry.kept }} 轮，节省 {{ entry.saved }} 字符
              </div>

              <!-- 错误 -->
              <div v-else-if="entry.kind === 'error'" class="log-error">⛔ {{ entry.text }}</div>

              <!-- 信息 -->
              <div v-else-if="entry.kind === 'info'" class="log-info">{{ entry.text }}</div>
            </template>
            <div v-if="busy" class="log-cursor">▋</div>
          </div>
        </div>
      </section>

      <!-- 右列：报告 + 历史 -->
      <section class="right">
        <div class="report-head">
          <span>{{ historyContent !== null ? '历史报告' : '研究报告' }}</span>
          <button v-if="historyContent !== null" class="link" @click="backToLive">← 返回实时</button>
        </div>
        <div v-if="historyContent !== null" class="report-body" v-html="DOMPurify.sanitize(md(historyContent))"></div>
        <div v-else-if="displayText" class="report-body" v-html="rendered"></div>
        <div v-else class="report-body empty">
          <div class="placeholder">报告会在这里流式生成。<br />右边可以查看历史报告。</div>
        </div>
      </section>
    </main>

    <aside class="history" v-if="!historyContent">
      <div class="report-head">
        <span>历史报告</span>
        <span v-if="loadingReports" class="dim">加载中…</span>
      </div>
      <ul class="report-list">
        <li v-for="r in reports" :key="r.name" @click="viewReport(r.name)" :title="r.name">
          <span class="rl-name">{{ r.name.replace(/^\d+_\d+_/, '').replace(/\.md$/, '') }}</span>
          <span class="rl-meta">{{ fmtTime(r.mtime) }} · {{ fmtSize(r.size) }}</span>
        </li>
        <li v-if="reports.length === 0 && !loadingReports" class="dim">暂无报告</li>
      </ul>
    </aside>
  </div>
</template>
