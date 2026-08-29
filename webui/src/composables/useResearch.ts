import { ref } from 'vue'

export type ResearchEvent = {
  type: string
  [k: string]: unknown
}

export type JobStatus = 'idle' | 'running' | 'done' | 'cancelled' | 'error'

/**
 * 研究任务状态机：
 *   start()  -> POST /api/research 拿 job_id -> 打开 EventSource
 *   EventSource 断线自动重连，并自动携带 Last-Event-ID（原生行为）
 *   收到 end 事件 -> 关闭连接
 */
export function useResearch() {
  const jobId = ref<string | null>(null)
  const status = ref<JobStatus>('idle')
  const events = ref<ResearchEvent[]>([])
  const report = ref('') // 权威报告（report 事件整块）
  const streamText = ref('') // final_delta 累积（流式打字）
  const stats = ref<Record<string, unknown>>({})
  const error = ref<string | null>(null)

  let es: EventSource | null = null

  function close() {
    if (es) {
      es.close()
      es = null
    }
  }

  function handle(ev: ResearchEvent) {
    events.value.push(ev)
    switch (ev.type) {
      case 'final_delta':
        streamText.value += (ev.delta as string) || ''
        break
      case 'report':
        // 权威内容：整块替换，自愈流式中断
        report.value = (ev.content as string) || ''
        break
      case 'error':
        error.value = (ev.message as string) || '未知错误'
        break
      case 'cancelled':
        status.value = 'cancelled'
        break
      case 'end':
        status.value = (ev.cancelled as boolean) ? 'cancelled' : 'done'
        stats.value = ev
        close()
        break
    }
  }

  function connect(id: string) {
    es = new EventSource(`/api/research/${id}/events`)
    es.onmessage = (msg) => {
      try {
        handle(JSON.parse(msg.data) as ResearchEvent)
      } catch {
        /* 忽略无法解析的行 */
      }
    }
    es.onerror = () => {
      // 原生 EventSource 会自动重连并携带 Last-Event-ID；
      // 任务已收尾（收到 end）时 close 掉，避免无限重连
      if (status.value !== 'running') close()
    }
  }

  function start(query: string) {
    close()
    jobId.value = null
    events.value = []
    report.value = ''
    streamText.value = ''
    stats.value = {}
    error.value = null
    status.value = 'running'

    fetch('/api/research', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query }),
    })
      .then(async (r) => {
        if (!r.ok) throw new Error((await r.text()) || `HTTP ${r.status}`)
        const data = (await r.json()) as { job_id: string }
        jobId.value = data.job_id
        connect(data.job_id)
      })
      .catch((e: unknown) => {
        status.value = 'error'
        error.value = e instanceof Error ? e.message : String(e)
      })
  }

  function cancel() {
    if (jobId.value) {
      fetch(`/api/research/${jobId.value}/cancel`, { method: 'POST' }).catch(() => {})
    }
  }

  return { jobId, status, events, report, streamText, stats, error, start, cancel }
}
